"""Nemotron diarizer glue (no NeMo, no models)."""

import wave

import numpy as np
import pytest

from mnemosyne.config import Settings
from mnemosyne.transcription.diarizers.nemotron import (
    NemotronDiarizer,
    embedding_spans,
    parse_segments,
)
from mnemosyne.transcription.engine import SpeakerTurn
from mnemosyne.transcription.registry import build_diarizer

RATE = 16000


def test_parse_segments_labels_like_pyannote():
    turns = parse_segments(["3.0 4.5 speaker_1", "0.00 2.25 speaker_0", "5 6 speaker_10"])
    assert [(t.start, t.end, t.speaker) for t in turns] == [
        (0.0, 2.25, "SPEAKER_00"),
        (3.0, 4.5, "SPEAKER_01"),
        (5.0, 6.0, "SPEAKER_10"),
    ]


def test_embedding_spans_skip_short_and_overlapping_turns():
    turns = [
        SpeakerTurn(start=0, end=3, speaker="SPEAKER_00"),
        SpeakerTurn(start=2, end=5, speaker="SPEAKER_01"),  # overlaps the first
        SpeakerTurn(start=6, end=6.5, speaker="SPEAKER_01"),  # too short
        SpeakerTurn(start=7, end=9, speaker="SPEAKER_01"),
        SpeakerTurn(start=10, end=15, speaker="SPEAKER_00"),
    ]
    assert embedding_spans(turns) == {"SPEAKER_00": [(10, 15)], "SPEAKER_01": [(7, 9)]}


def test_embedding_spans_longest_first_and_capped():
    turns = [SpeakerTurn(start=i * 50, end=i * 50 + 40, speaker="SPEAKER_00") for i in range(3)]
    turns.append(SpeakerTurn(start=200, end=245, speaker="SPEAKER_00"))
    assert embedding_spans(turns) == {"SPEAKER_00": [(200, 245), (0, 15)]}


class FakeModel:
    def __init__(self, lines):
        self.lines = lines
        self.calls = []

    def diarize(self, audio, sample_rate, batch_size, verbose):
        self.calls.append((len(audio[0]), sample_rate))
        return [self.lines]


class FakeEmbedder:
    """Embeds a constant-valued clip as a one-hot on that value."""

    def __init__(self):
        self.unloaded = False

    async def load(self):
        pass

    async def unload(self):
        self.unloaded = True

    async def embed(self, pcm, sample_rate):
        vec = [0.0] * 4
        vec[round(float(pcm.mean()) * 32768)] = 2.0
        return vec


def _wav(path, chunks):
    pcm = np.concatenate([np.full(int(RATE * s), v, dtype=np.int16) for s, v in chunks])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


@pytest.mark.anyio
async def test_diarize_returns_turns_and_per_speaker_embeddings(tmp_path):
    path = tmp_path / "sys.wav"
    _wav(path, [(2, 1), (2, 2), (1, 0)])
    diarizer = NemotronDiarizer(embedder=FakeEmbedder())
    diarizer._model = FakeModel(["0.0 2.0 speaker_0", "2.0 4.0 speaker_1"])
    progress = []

    result = await diarizer.diarize(str(path), max_speakers=10, progress=progress.append)

    assert diarizer._model.calls == [(5 * RATE, RATE)]
    assert [t.speaker for t in result.turns] == ["SPEAKER_00", "SPEAKER_01"]
    assert result.embeddings == {"SPEAKER_00": [0, 1, 0, 0], "SPEAKER_01": [0, 0, 1, 0]}
    assert progress[-1] == 1.0


@pytest.mark.anyio
async def test_diarize_without_embedder_has_no_embeddings(tmp_path):
    path = tmp_path / "sys.wav"
    _wav(path, [(2, 1)])
    diarizer = NemotronDiarizer()
    diarizer._model = FakeModel(["0.0 2.0 speaker_0"])
    result = await diarizer.diarize(str(path))
    assert len(result.turns) == 1 and result.embeddings == {}


class FakeChunks:
    """Stands in for ChunkBackend: speaker 0 for frames before 2 s, speaker 1 after."""

    chunk_frames = 72
    right_frames = 32
    unit = 1

    def __init__(self, model):
        import threading

        self.lock = threading.Lock()
        self.calls = 0

    def init_state(self):
        return None

    def run_chunk(self, state, audio, valid, frames, right, start):
        self.calls += 1
        probs = np.zeros((frames, 8), dtype=np.float32)
        idx = np.arange(start, start + frames)
        probs[idx < 200, 0] = 1.0
        probs[idx >= 200, 1] = 1.0
        return state, probs


def _lines_from(probs, unit):
    """segment_lines without NeMo: one line per speaker over the frames it is active."""
    assert unit == 1
    lines = []
    for k in range(probs.shape[1]):
        on = np.flatnonzero(probs[:, k] > 0.5)
        if on.size:
            lines.append(f"{on[0] / 100:.2f} {(on[-1] + 1) / 100:.2f} speaker_{k}")
    return lines


class OutOfMemoryError(Exception):
    """Named like torch.OutOfMemoryError (no torch in these tests)."""


class OomModel(FakeModel):
    def diarize(self, audio, sample_rate, batch_size, verbose):
        self.calls.append((len(audio[0]), sample_rate))
        raise OutOfMemoryError("CUDA out of memory. Tried to allocate 2.49 GiB")


@pytest.fixture
def chunks(monkeypatch):
    from mnemosyne.transcription.diarizers import nemotron

    monkeypatch.setattr(nemotron, "ChunkBackend", FakeChunks)
    monkeypatch.setattr(nemotron, "segment_lines", _lines_from)
    return nemotron


@pytest.mark.anyio
async def test_long_recordings_are_diarized_in_chunks(chunks, monkeypatch):
    monkeypatch.setattr(chunks, "LONG_SECONDS", 3)
    monkeypatch.setattr(chunks, "PIECE", RATE)  # one second at a time
    diarizer = NemotronDiarizer()
    diarizer._model = FakeModel(["0.0 5.0 speaker_0"])
    progress = []

    result = await diarizer.diarize_pcm(np.zeros(5 * RATE, dtype=np.float32), RATE, progress.append)

    assert diarizer._model.calls == []  # never the whole-file pass
    assert [(t.start, t.end, t.speaker) for t in result.turns] == [
        (0.0, 2.0, "SPEAKER_00"),
        (2.0, 5.0, "SPEAKER_01"),
    ]
    assert progress == sorted(progress) and len(progress) > 5 and progress[-1] == 1.0


@pytest.mark.anyio
async def test_short_recordings_take_the_whole_file_pass(chunks):
    diarizer = NemotronDiarizer()
    diarizer._model = FakeModel(["0.0 5.0 speaker_0"])
    result = await diarizer.diarize_pcm(np.zeros(5 * RATE, dtype=np.float32), RATE)
    assert diarizer._model.calls == [(5 * RATE, RATE)]
    assert [t.speaker for t in result.turns] == ["SPEAKER_00"]


@pytest.mark.anyio
async def test_out_of_gpu_memory_falls_back_to_chunks(chunks):
    diarizer = NemotronDiarizer()
    diarizer._model = OomModel([])
    result = await diarizer.diarize_pcm(np.zeros(5 * RATE, dtype=np.float32), RATE)
    assert len(diarizer._model.calls) == 1
    assert [t.speaker for t in result.turns] == ["SPEAKER_00", "SPEAKER_01"]


@pytest.mark.anyio
async def test_other_failures_are_not_retried_in_chunks(chunks):
    class Broken(FakeModel):
        def diarize(self, audio, sample_rate, batch_size, verbose):
            raise RuntimeError("bad audio")

    diarizer = NemotronDiarizer()
    diarizer._model = Broken([])
    with pytest.raises(RuntimeError, match="bad audio"):
        await diarizer.diarize_pcm(np.zeros(RATE, dtype=np.float32), RATE)


def test_registry_builds_nemotron_without_loading_nemo(tmp_path, monkeypatch):
    from mnemosyne.transcription import registry

    monkeypatch.setattr(registry, "nemotron_available", lambda: True)  # the GPU stack is here
    diarizer = build_diarizer(Settings(data_dir=tmp_path, diarizer="nemotron"))
    assert diarizer.name == "nemotron" and not diarizer.is_loaded()


@pytest.mark.parametrize(
    ("setting", "available", "expected"),
    [
        ("auto", True, "nemotron"),
        ("auto", False, "pyannote"),
        ("pyannote", True, "pyannote"),
        ("none", True, "none"),
    ],
)
def test_auto_prefers_nemotron_when_available(tmp_path, monkeypatch, setting, available, expected):
    from mnemosyne.transcription import registry

    monkeypatch.setattr(registry, "nemotron_available", lambda: available)
    monkeypatch.setattr(registry, "installed", lambda *m: True)  # pyannote and torch are here
    s = Settings(data_dir=tmp_path, diarizer=setting, hf_token="hf_x")
    assert registry.resolve_diarizer(s) == expected


def _config(tmp_path, monkeypatch, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    monkeypatch.setenv("MNEMOSYNE_CONFIG_FILE", str(path))
    return path


def test_old_config_moves_pyannote_to_auto(tmp_path, monkeypatch):
    from mnemosyne.config import CONFIG_VERSION, load_settings

    path = _config(tmp_path, monkeypatch, f'diarizer = "pyannote"\ndata_dir = "{tmp_path}"\n')
    s = load_settings()
    assert s.diarizer == "auto" and s.config_version == CONFIG_VERSION
    assert 'diarizer = "auto"' in path.read_text()
    # Choosing pyannote again after the migration sticks.
    path.write_text(path.read_text().replace('"auto"', '"pyannote"'))
    assert load_settings().diarizer == "pyannote"


def test_old_config_keeps_other_diarizers_and_env_override(tmp_path, monkeypatch):
    from mnemosyne.config import load_settings

    _config(tmp_path, monkeypatch, f'diarizer = "none"\ndata_dir = "{tmp_path}"\n')
    assert load_settings().diarizer == "none"
    _config(tmp_path, monkeypatch, f'diarizer = "pyannote"\ndata_dir = "{tmp_path}"\n')
    monkeypatch.setenv("DIARIZER", "pyannote")
    assert load_settings().diarizer == "pyannote"


def test_fresh_install_defaults_to_auto_without_writing_config(tmp_path, monkeypatch):
    from mnemosyne.config import load_settings

    monkeypatch.setenv("MNEMOSYNE_CONFIG_FILE", str(tmp_path / "config.toml"))
    monkeypatch.setenv("MNEMOSYNE_DATA_DIR", str(tmp_path / "data"))
    assert load_settings().diarizer == "auto"
    assert not (tmp_path / "config.toml").exists()


# ---- the real model -------------------------------------------------------------------


def _cuda_nemo() -> bool:
    try:
        import importlib.util

        import torch

        return importlib.util.find_spec("nemo") is not None and torch.cuda.is_available()
    except ImportError:
        return False


def _frame_labels(turns, frames):
    """Per 10 ms frame, the set of speakers the turns put there."""
    labels = [frozenset()] * frames
    for t in turns:
        for i in range(int(t.start * 100), min(frames, int(t.end * 100))):
            labels[i] = labels[i] | {t.speaker}
    return labels


@pytest.mark.skipif(
    not (
        __import__("os").environ.get("MNEMOSYNE_GPU_TESTS")
        and _cuda_nemo()
        and (__import__("pathlib").Path.home() / ".cache/mnemosyne-trials/ami/ES2004a.wav").exists()
    ),
    reason="set MNEMOSYNE_GPU_TESTS=1; needs NeMo, CUDA and AMI audio (scripts/fetch-ami.py)",
)
def test_chunked_pass_matches_the_whole_file_pass():
    """MNEMOSYNE_GPU_TESTS=1 uv run pytest tests/test_nemotron.py -s -k chunked"""
    import asyncio
    import os
    import time
    from pathlib import Path

    import torch

    seconds = float(os.environ.get("MNEMOSYNE_STREAM_SECONDS", "300"))
    with wave.open(str(Path.home() / ".cache/mnemosyne-trials/ami/ES2004a.wav")) as w:
        pcm = np.frombuffer(w.readframes(int(seconds * RATE)), dtype=np.int16)
    audio = pcm.astype(np.float32) / 32768.0

    diarizer = NemotronDiarizer()
    asyncio.run(diarizer.load())
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    whole = parse_segments(diarizer._whole(audio))
    t1 = time.perf_counter()
    whole_peak = torch.cuda.max_memory_allocated() / 2**20
    torch.cuda.reset_peak_memory_stats()
    chunked = parse_segments(diarizer._chunked(audio))
    t2 = time.perf_counter()
    chunk_peak = torch.cuda.max_memory_allocated() / 2**20

    frames = int(seconds * 100)
    a, b = _frame_labels(whole, frames), _frame_labels(chunked, frames)
    active = [i for i in range(frames) if a[i] or b[i]]
    agree = sum(a[i] == b[i] for i in active) / len(active)
    print(
        f"\n{seconds:.0f} s: {100 * agree:.2f}% of {len(active)} active frames agree; "
        f"{len(whole)} vs {len(chunked)} turns; whole {t1 - t0:.1f} s, peak {whole_peak:.0f} MiB; "
        f"chunked {t2 - t1:.1f} s, peak {chunk_peak:.0f} MiB"
    )
    asyncio.run(diarizer.unload())
    assert agree >= 0.98
