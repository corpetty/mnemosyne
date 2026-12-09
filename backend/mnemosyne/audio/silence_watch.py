"""Stop a recording nobody is speaking in any more.

A recording left running after a meeting (2026-12-04: 53 minutes of meeting, then 2 h 44 min more
until someone noticed) costs disk, a transcription that runs out of GPU memory, and a summary of
nothing. This watches every source of a recording for SPEECH, not sound: that recording's system
audio sat at -52 to -72 dBFS for hours (another app, room noise), so a level rule would either
never fire or fire in a quiet real meeting. Silero VAD (transcription/speech_gate.py) decides,
one second at a time: a second is speech when at least MIN_FRAMES of its 32 ms frames are. Silero
also fires on the odd second of noise (60 seconds in that recording's silent 2.7 hours, never more
than 5 in a minute), and each would start the wait again; so speech only counts in a burst: a
speech second is heard when it is at least the BURST-th within WINDOW seconds, on any source.

The rule (`SilenceWatch.check`):
- After `minutes` with no speech on ANY source, warn (`silence_warning` event, a notice in the
  window) and stop GRACE seconds of recording later unless someone speaks or "Keep recording"
  is pressed (`keep()`: no silence stop for the rest of this recording).
- When it stops, the saved audio ends KEEP_AFTER seconds after the last speech (`keep_seconds`):
  the silent tail is cut before anything is encoded or sealed, so the record never had it.
- Without Silero (not installed, not downloadable) nothing is ever stopped: a stop must never
  rest on a guess.

The numbers come from replaying every recording in the owner's library through this class
(2026-12-09, docs/plans/2026-12-09-silence-auto-stop.md): 39 real meetings (20 h) never went more
than 2.6 minutes without a burst, against the default 10; the accidental one would have stopped
13 minutes after its meeting ended instead of 2 h 44 min later.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

logger = logging.getLogger(__name__)

MIN_FRAMES = 3  # speech frames (of 31 in a second) for a second to count as speech
BURST = 5  # speech seconds within WINDOW for them to count as someone speaking
WINDOW = 30
GRACE = 120.0  # seconds between the warning and the stop
KEEP_AFTER = 60.0  # seconds of audio kept after the last speech when stopping
CHECK_EVERY = 5.0  # seconds of audio buffered per source before Silero runs on it

# (samples, rate) -> speech frames per whole second, or None when Silero is unavailable.
Detector = Callable[[np.ndarray, int], "np.ndarray | None"]


def speech_per_second(samples: np.ndarray, rate: int) -> np.ndarray | None:
    from ..transcription import speech_gate

    probs = speech_gate.speech_frames(samples, rate)
    if probs is None:
        return None
    seconds = int(samples.size / rate)
    # Frame i starts at i * 32 ms: second s holds frames 31.25 s .. 31.25 (s + 1).
    starts = (np.arange(probs.size) * speech_gate.FRAME / speech_gate.RATE).astype(int)
    hits = probs > speech_gate.THRESHOLD
    return np.bincount(starts[hits], minlength=seconds)[:seconds]


@dataclass
class _Source:
    rate: int = 0
    heard: float = 0.0  # seconds of this source already judged
    buffer: list[np.ndarray] = field(default_factory=list)
    buffered: int = 0  # samples in buffer


@dataclass
class Verdict:
    action: str  # "warn", "clear" or "stop"
    silent_seconds: float
    stop_in: float = 0.0  # for "warn": seconds until the stop


class SilenceWatch:
    """Speech on any of a recording's sources, and what to do when there has been none."""

    def __init__(self, minutes: float, detector: Detector = speech_per_second):
        self.limit = max(0.0, minutes) * 60.0
        self.detector = detector
        self.sources: dict[int, _Source] = {}
        self.last_speech = 0.0  # recording seconds: end of the last speech second heard
        self.spoken: set[int] = set()  # recent speech seconds (any source), for bursts
        self.kept = False
        self.warned_at: float | None = None  # recording seconds when the warning went out
        self.unavailable = False

    @property
    def enabled(self) -> bool:
        return self.limit > 0 and not self.kept and not self.unavailable

    @property
    def position(self) -> float:
        """Seconds of the recording judged so far (the furthest source)."""
        return max((s.heard for s in self.sources.values()), default=0.0)

    @property
    def silent_seconds(self) -> float:
        return max(0.0, self.position - self.last_speech)

    def keep_seconds(self) -> float:
        """How much of the recording to save when stopping for silence."""
        return min(self.position, self.last_speech + KEEP_AFTER)

    @property
    def warned(self) -> bool:
        return self.warned_at is not None

    def _heard_speech(self, seconds) -> None:
        new = sorted(set(seconds) - self.spoken)
        if not new:
            return
        self.spoken.update(new)
        # A second counts when it is at least the BURST-th in its WINDOW; another source's
        # seconds may complete a burst of seconds already seen, so look at all from new[0] on.
        for t in sorted(u for u in self.spoken if u >= new[0]):
            if sum(1 for u in range(t - WINDOW + 1, t + 1) if u in self.spoken) >= BURST:
                self.last_speech = max(self.last_speech, t + 1.0)
        # Only the last WINDOW seconds can still make a burst with seconds to come.
        horizon = max(new) - 2 * WINDOW
        self.spoken = {u for u in self.spoken if u > horizon}

    def keep(self) -> None:
        """The person wants this recording to go on: no silence stop until it ends."""
        self.kept = True
        self.warned_at = None

    def feed(self, source: int, pcm: np.ndarray | None, rate: int) -> None:
        if not self.enabled or pcm is None or pcm.size == 0 or rate <= 0:
            return
        s = self.sources.setdefault(source, _Source())
        if s.rate and s.rate != rate:  # cannot happen with one WAV per source; be safe
            s.buffer, s.buffered = [], 0
        s.rate = rate
        s.buffer.append(pcm)
        s.buffered += pcm.size

    async def check(self, final: bool = False) -> Verdict | None:
        """Judge the buffered audio (whole seconds, CHECK_EVERY at a time) and decide."""
        if not self.enabled:
            return None
        for s in self.sources.values():
            if s.rate == 0 or s.buffered < (1 if final else CHECK_EVERY) * s.rate:
                continue
            pcm = np.concatenate(s.buffer)
            whole = pcm.size // s.rate * s.rate
            if whole == 0:
                continue
            s.buffer, s.buffered = [pcm[whole:]], pcm.size - whole
            per_second = await asyncio.to_thread(self.detector, pcm[:whole], s.rate)
            if per_second is None:
                self.unavailable = True
                logger.info(
                    "No speech detection (Silero VAD): recordings are not stopped on silence"
                )
                return Verdict("clear", 0.0) if self.warned else None
            first = int(round(s.heard))
            spoken = np.flatnonzero(np.asarray(per_second) >= MIN_FRAMES)
            self._heard_speech(first + int(i) for i in spoken)
            s.heard += whole / s.rate
        silent = self.silent_seconds
        if silent < self.limit:
            if self.warned:
                self.warned_at = None
                return Verdict("clear", silent)
            return None
        # A stop always comes GRACE seconds of recording after its warning, however much audio
        # a check judged at once (a stalled tail catching up), so the notice is always seen.
        if not self.warned:
            self.warned_at = self.position
            return Verdict("warn", silent, stop_in=GRACE)
        if self.position - self.warned_at >= GRACE:
            return Verdict("stop", silent)
        return None


def wall_clock_stop(verdict: Verdict) -> float:
    """Epoch seconds the warned recording will stop at (for the window's notice)."""
    return time.time() + verdict.stop_in
