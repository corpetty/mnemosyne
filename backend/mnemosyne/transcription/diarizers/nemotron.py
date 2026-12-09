"""NVIDIA Nemotron 3 Diarization (Streaming Sortformer, up to 8 speakers) via NeMo.

Trial implementation: needs NeMo from git main (PyPI 3.0.0 lacks the model's RoPE
attention), which is not in any extra yet. The model gives no speaker embeddings, so
voice profiles are served by embedding each speaker's longest clean turns with the
pyannote embedding model (`embedder`); without one, `embeddings` stays empty.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from typing import Any

import numpy as np

from ...audio.mixer import decode_audio
from ..engine import DiarizationResult, SpeakerTurn

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "nvidia/Nemotron-3-Diarization"
MAX_SPEAKERS = 8
RATE = 16000

# Streaming parameters in 80 ms frames: the model card's "offline" (30.4 s) setting.
OFFLINE = {
    "spkcache_len": 264,
    "fifo_len": 40,
    "chunk_len": 340,
    "chunk_right_context": 40,
    "spkcache_update_period": 300,
}

# Longer recordings go through the same streaming pass chunk by chunk (`_chunked`, driven by
# nemotron_stream.NemotronStream). NeMo's whole-file pass computes the STFT of the entire recording
# on the GPU at once: a 3.6 h recording asked for 2.49 GiB in one piece and failed on an 11 GiB card
# holding the other speech models (2026-12-09). The chunked pass needs the same memory however long
# the recording is; it is also what a whole-file pass that runs out of GPU memory falls back to.
LONG_SECONDS = 45 * 60
PIECE = 60 * RATE  # samples handed to the chunked pass at a time, so it never copies the whole file

# Per speaker, embed up to this much of their longest non-overlapping turns.
EMBED_MIN_TURN = 1.0
EMBED_MAX_TURNS = 8
EMBED_MAX_SECONDS = 60.0


class NemotronDiarizer:
    name = "nemotron"

    def __init__(self, model: str = DEFAULT_MODEL, device: str = "cuda", embedder: Any = None):
        self.model = model
        self.device = device
        self.embedder = embedder
        self._model: Any = None

    def is_loaded(self) -> bool:
        return self._model is not None

    async def load(self) -> None:
        if self._model is not None:
            return
        logger.info("Loading diarization model %s", self.model)

        def _load():
            import torch

            try:
                from nemo.collections.asr.models import SortformerEncLabelModel
            except ImportError as e:
                raise RuntimeError(
                    "diarizer=nemotron needs NVIDIA NeMo (nemo_toolkit[asr] from git main)"
                ) from e
            device = "cuda" if self.device == "cuda" and torch.cuda.is_available() else "cpu"
            model = SortformerEncLabelModel.from_pretrained(self.model, map_location=device)
            model.eval()
            for key, value in OFFLINE.items():
                setattr(model.sortformer_modules, key, value)
            model._check_streaming_parameters()
            return model

        self._model = await asyncio.to_thread(_load)
        if self.embedder is not None:
            try:
                await self.embedder.load()
            except Exception:
                logger.warning(
                    "Speaker embedder unavailable; voice profiles will not match", exc_info=True
                )
                self.embedder = None

    async def unload(self) -> None:
        self._model = None
        if self.embedder is not None:
            await self.embedder.unload()
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    async def diarize(
        self,
        audio_path: str,
        min_speakers: int | None = None,
        max_speakers: int | None = None,
        progress=None,
    ) -> DiarizationResult:
        if max_speakers is not None and max_speakers > MAX_SPEAKERS:
            logger.debug("Nemotron tracks at most %d speakers", MAX_SPEAKERS)
        pcm = decode_audio(audio_path, sample_rate=RATE).astype(np.float32)
        return await self.diarize_pcm(pcm, RATE, progress=progress)

    async def diarize_pcm(self, pcm: np.ndarray, sample_rate: int, progress=None):
        """Diarize mono audio already in memory (float32 in [-1, 1] or int16), e.g. a
        recording still being written (the live transcript's re-diarization)."""
        if not self.is_loaded():
            await self.load()
        pcm = await asyncio.to_thread(_to_float, pcm)  # large: not on the event loop
        if sample_rate != RATE:
            pcm = await asyncio.to_thread(_resample, pcm, sample_rate, RATE)

        def _run():
            if pcm.size > LONG_SECONDS * RATE:
                return parse_segments(self._chunked(pcm, progress))
            try:
                return parse_segments(self._whole(pcm))
            except Exception as e:
                if not _out_of_memory(e):
                    raise
            # Outside the except block: its traceback holds the failed pass's tensors.
            logger.warning(
                "Nemotron ran out of GPU memory on %.0f min of audio; diarizing it in chunks",
                pcm.size / RATE / 60,
            )
            _empty_cache()
            return parse_segments(self._chunked(pcm, progress))

        turns = await asyncio.to_thread(_run)
        if progress is not None:
            progress(0.9)
        embeddings = await self._embed_speakers(pcm, turns) if self.embedder else {}
        if progress is not None:
            progress(1.0)
        space = getattr(self.embedder, "space", "") if self.embedder is not None else ""
        return DiarizationResult(turns=turns, embeddings=embeddings, space=space)

    def _whole(self, pcm: np.ndarray) -> list[str]:
        try:
            import torch

            no_grad = torch.inference_mode()
        except ImportError:  # only in tests with a stand-in model (NeMo needs torch)
            no_grad = contextlib.nullcontext()
        with no_grad:
            segments = self._model.diarize(
                audio=[pcm], sample_rate=RATE, batch_size=1, verbose=False
            )
        return segments[0]

    def _chunked(self, pcm: np.ndarray, progress=None) -> list[str]:
        """NeMo's own streaming loop (forward_streaming: OFFLINE chunks, no left context) one
        chunk at a time, features computed per chunk as the live model does, so GPU memory
        does not grow with the recording. Same segments as `_whole` up to float noise."""
        from .nemotron_stream import NemotronStream

        backend = ChunkBackend(self._model)
        stream = NemotronStream(backend)
        parts = []
        for i in range(0, pcm.size, PIECE):
            got = stream._push(pcm[i : i + PIECE], RATE)
            if got is not None:
                parts.append(got.probs)
            if progress is not None:
                progress(0.9 * min(1.0, (i + PIECE) / pcm.size))
        got = stream._flush()
        if got is not None:
            parts.append(got.probs)
        logger.info("Nemotron in chunks: %s", stream.stats())
        probs = np.concatenate(parts) if parts else np.zeros((0, MAX_SPEAKERS), np.float32)
        return segment_lines(probs, backend.unit)

    async def _embed_speakers(self, pcm: np.ndarray, turns: list[SpeakerTurn]):
        out: dict[str, list[float]] = {}
        for speaker, spans in embedding_spans(turns).items():
            vecs = []
            for start, end in spans:
                vec = await self.embedder.embed(pcm[int(start * RATE) : int(end * RATE)], RATE)
                if vec is not None:
                    vecs.append(np.asarray(vec) / (np.linalg.norm(vec) or 1.0))
            if vecs:
                out[speaker] = np.mean(vecs, axis=0).tolist()
        return out


class ChunkBackend:
    """nemotron_stream.StreamBackend over the offline diarizer's model and its OFFLINE settings."""

    def __init__(self, model: Any):
        self.model = model
        sub = model.sortformer_modules.subsampling_factor
        self.chunk_frames = model.sortformer_modules.chunk_len * sub
        self.right_frames = model.sortformer_modules.chunk_right_context * sub
        self.unit = model.output_subsampling_factor  # 10 ms frames per prediction
        self.lock = threading.Lock()

    def init_state(self) -> Any:
        from .nemotron_stream import init_state

        return init_state(self.model)

    def run_chunk(self, state, audio, valid, frames, right, start):
        from .nemotron_stream import run_chunk

        return run_chunk(self.model, state, audio, valid, frames, right)


def segment_lines(probs: np.ndarray, unit: int) -> list[str]:
    """Speaker probabilities per frame -> NeMo's "begin end speaker_N" lines, with the
    post-processing `diarize()` applies (its default parameters)."""
    import torch
    from nemo.collections.asr.parts.utils.speaker_utils import generate_diarization_output_lines
    from nemo.collections.asr.parts.utils.vad_utils import (
        load_postprocessing_from_yaml,
        predlist_to_timestamps,
    )

    stamps = predlist_to_timestamps(
        batch_preds_list=[torch.from_numpy(probs).unsqueeze(0)],
        audio_rttm_map_dict={"audio": {"offset": 0.0}},
        cfg_vad_params=load_postprocessing_from_yaml(None),
        unit_10ms_frame_count=unit,
    )[0]
    return generate_diarization_output_lines(speaker_timestamps=stamps, model_spk_num=len(stamps))


def _out_of_memory(e: BaseException) -> bool:
    # torch.OutOfMemoryError, by name: the tests' stand-in models have no torch.
    return type(e).__name__ == "OutOfMemoryError"


def _empty_cache() -> None:
    try:
        import torch
    except ImportError:
        return
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _to_float(pcm: np.ndarray) -> np.ndarray:
    if pcm.dtype == np.int16:
        return pcm.astype(np.float32) / 32768.0
    return pcm.astype(np.float32, copy=False)


def _resample(pcm: np.ndarray, rate: int, target: int) -> np.ndarray:
    import torch
    import torchaudio.functional as F

    return F.resample(torch.from_numpy(pcm), rate, target).numpy()


def parse_segments(lines: list[str]) -> list[SpeakerTurn]:
    """NeMo's "begin end speaker_N" strings -> turns labelled like pyannote's."""
    turns = []
    for line in lines:
        start, end, speaker = line.split()
        index = int(speaker.rsplit("_", 1)[-1])
        turns.append(
            SpeakerTurn(start=float(start), end=float(end), speaker=f"SPEAKER_{index:02d}")
        )
    turns.sort(key=lambda t: t.start)
    return turns


def embedding_spans(turns: list[SpeakerTurn]) -> dict[str, list[tuple[float, float]]]:
    """Per speaker, their longest turns that overlap no other speaker, capped in count
    and total length, so each embedding is one clean voice."""
    clean: dict[str, list[tuple[float, float]]] = {}
    for t in turns:
        if t.end - t.start < EMBED_MIN_TURN:
            continue
        overlapped = any(
            o.speaker != t.speaker and o.start < t.end and t.start < o.end for o in turns
        )
        if not overlapped:
            clean.setdefault(t.speaker, []).append((t.start, t.end))
    out = {}
    for speaker, spans in clean.items():
        spans.sort(key=lambda s: s[0] - s[1])  # longest first
        picked, total = [], 0.0
        for start, end in spans[:EMBED_MAX_TURNS]:
            end = min(end, start + EMBED_MAX_SECONDS - total)
            picked.append((start, end))
            total += end - start
            if total >= EMBED_MAX_SECONDS:
                break
        out[speaker] = picked
    return out
