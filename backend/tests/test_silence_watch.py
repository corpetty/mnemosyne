"""Stopping a recording nobody speaks in (audio/silence_watch.py, routes/audio.py)."""

import asyncio
import shutil
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from mnemosyne.audio import silence_watch
from mnemosyne.audio.silence_watch import GRACE, KEEP_AFTER, SilenceWatch

RATE = 100  # tiny "audio": the stand-in detector only looks at each second's samples


def fake_speech(samples, rate):
    """A second is speech (31 frames) when any of its samples is non-zero."""
    seconds = samples.size // rate
    return np.array([31 if samples[i * rate : (i + 1) * rate].any() else 0 for i in range(seconds)])


def audio(seconds, speech_at=(), burst=5, blips=()):
    """Silence, with `burst` speech seconds from each of `speech_at` and single-second `blips`."""
    pcm = np.zeros(int(seconds * RATE), dtype=np.int16)
    for s in speech_at:
        for k in range(burst):
            if (s + k) * RATE < pcm.size:
                pcm[int((s + k) * RATE)] = 500
    for s in blips:
        pcm[int(s * RATE)] = 500
    return pcm


def run(watch, source_seconds, chunk=5.0):
    """Feed several sources in step, `chunk` seconds at a time; return each verdict with the
    recording position at which it came."""
    verdicts = []
    total = max(a.size for a in source_seconds.values())
    step = int(chunk * RATE)
    for at in range(0, total, step):
        for source, pcm in source_seconds.items():
            watch.feed(source, pcm[at : at + step], RATE)
        v = asyncio.run(watch.check())
        if v is not None:
            verdicts.append((v.action, round(watch.position)))
    return verdicts


def test_warns_then_stops_and_keeps_a_minute_after_the_last_speech():
    watch = SilenceWatch(10, detector=fake_speech)
    mic = audio(60 * 20, speech_at=[10, 100, 295])  # last speech in second 299
    verdicts = run(watch, {1: mic})
    assert verdicts[0] == ("warn", 900)  # 300 s + 10 min
    assert verdicts[1] == ("stop", 900 + GRACE)  # always GRACE after the warning
    assert watch.last_speech == 300.0
    assert watch.keep_seconds() == 300.0 + KEEP_AFTER


def test_speech_on_any_source_counts():
    watch = SilenceWatch(10, detector=fake_speech)
    mic = audio(60 * 20)  # the microphone hears nothing at all
    call = audio(60 * 20, speech_at=range(0, 60 * 20, 120))  # the call: someone every 2 min
    assert run(watch, {1: mic, 2: call}) == []


def test_noise_blips_do_not_count_as_speech():
    # Silero's odd second of noise: up to 4 within 30 s, every few minutes, for an hour.
    blips = [b + k * 7 for b in range(400, 3600, 180) for k in range(4)]
    watch = SilenceWatch(10, detector=fake_speech)
    verdicts = run(watch, {1: audio(3600, speech_at=[0], blips=blips)})
    assert verdicts[:2] == [("warn", 605), ("stop", 725)]
    assert watch.keep_seconds() == 5 + KEEP_AFTER


def test_a_burst_split_across_sources_counts():
    watch = SilenceWatch(10, detector=fake_speech)
    mic = audio(60 * 15, speech_at=[400], burst=3)
    call = audio(60 * 15, speech_at=[403], burst=2)  # 5 speech seconds together
    run(watch, {1: mic, 2: call})
    assert watch.last_speech == 405.0


def test_speech_after_the_warning_clears_it():
    watch = SilenceWatch(10, detector=fake_speech)
    mic = audio(60 * 11 + 30, speech_at=[0, 60 * 11])  # back 11 minutes in, before the stop
    assert run(watch, {1: mic}) == [("warn", 605), ("clear", 665)]
    assert not watch.warned


def test_kept_recordings_are_never_stopped():
    watch = SilenceWatch(10, detector=fake_speech)
    run(watch, {1: audio(60 * 10 + 5)})
    watch.keep()
    assert run(watch, {1: audio(60 * 60)}) == []


def test_never_stops_without_speech_detection():
    watch = SilenceWatch(10, detector=lambda samples, rate: None)
    assert run(watch, {1: audio(60 * 30)}) == []
    assert watch.unavailable and not watch.enabled


def test_zero_minutes_is_off():
    watch = SilenceWatch(0, detector=fake_speech)
    assert run(watch, {1: audio(60 * 30)}) == []


def test_speech_per_second_bins_silero_frames(monkeypatch):
    from mnemosyne.transcription import speech_gate

    # 3 s at 16 kHz = 93 frames of 32 ms; speech in frames 0-4 (second 0) and 70-71 (second 2).
    probs = np.zeros(93, dtype=np.float32)
    probs[0:5] = 0.9
    probs[70:72] = 0.8
    monkeypatch.setattr(speech_gate, "speech_frames", lambda s, r: probs)
    got = silence_watch.speech_per_second(np.zeros(3 * 16000, dtype=np.int16), 16000)
    assert got.tolist() == [5, 0, 2]


# ---- in the recording loop -------------------------------------------------------------


def _wav(path, seconds, rate=16000, speech_at=()):
    pcm = np.zeros(int(seconds * rate), dtype=np.int16)
    for s in speech_at:
        for k in range(5):
            pcm[int((s + k) * rate)] = 1000
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def test_one_big_read_still_warns_before_stopping():
    watch = SilenceWatch(10, detector=fake_speech)
    assert run(watch, {1: audio(60 * 60)}, chunk=3600) == [("warn", 3600)]
    assert run(watch, {1: audio(GRACE)}, chunk=GRACE) == [("stop", 3600 + GRACE)]


def test_the_level_loop_stops_a_silent_recording(tmp_path, monkeypatch, ctx, client):
    from mnemosyne.api.routes import audio as routes
    from mnemosyne.audio.capture import RecordingProcess, RecordingSession

    monkeypatch.setattr(silence_watch, "speech_per_second", fake_speech)
    monkeypatch.setattr(silence_watch, "GRACE", 0.0)
    monkeypatch.setattr(routes, "SilenceWatch", lambda m: SilenceWatch(m, fake_speech))
    ctx.settings.auto_stop_silence_minutes = 1
    wav = tmp_path / "s.wav"
    _wav(wav, 200, speech_at=[3])
    proc = RecordingProcess(device_id=2, process=SimpleNamespace(returncode=None), output_path=wav)
    sid = client.post("/api/sessions", json={"name": "left running"}).json()["id"]
    rec = RecordingSession(sid, tmp_path, [proc], is_recording=True)
    ctx.active_recordings[sid] = rec
    events, stops = [], []
    monkeypatch.setattr(ctx.bus, "publish", events.append)

    async def fake_stop(ctx_, sid, transcribe=None, reason="stop"):
        stops.append((sid, reason))

    monkeypatch.setattr(routes, "stop_active", fake_stop)

    async def go():
        await asyncio.wait_for(routes._stream_levels(ctx, sid, rec, interval=0.01), 5)
        await asyncio.sleep(0.05)  # the stop task

    asyncio.run(go())
    ctx.active_recordings.pop(sid)
    assert stops == [(sid, "silence")]
    assert rec.keep_seconds == 8.0 + KEEP_AFTER
    warning = next(e for e in events if e["type"] == "silence_warning")
    assert warning["session_id"] == sid and warning["minutes"] >= 1
    assert "silence_warning" in [e["kind"] for e in ctx.repo.events(sid)]


def test_keep_endpoint(client, ctx):
    assert client.post("/api/audio/keep/nope").status_code == 404
    watch = SilenceWatch(10, detector=fake_speech)
    rec = SimpleNamespace(
        is_recording=True, silence=watch, silence_stop_at=123.0, part=0, processes=[]
    )
    sid = client.post("/api/sessions", json={"name": "kept"}).json()["id"]
    ctx.active_recordings[sid] = rec
    try:
        r = client.post(f"/api/audio/keep/{sid}")
        assert r.status_code == 200 and r.json() == {"session_id": sid, "kept": True}
        assert watch.kept and rec.silence_stop_at is None
    finally:
        ctx.active_recordings.pop(sid)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_the_encoder_cuts_the_silent_tail(tmp_path):
    from mnemosyne.audio.capture import convert_to_opus
    from mnemosyne.services import history

    wav = tmp_path / "s.wav"
    _wav(wav, 30)
    ogg = asyncio.run(convert_to_opus(wav, seconds=12.5))
    assert not wav.exists()
    assert history.measure(ogg, None) == pytest.approx(12.5, abs=0.1)
