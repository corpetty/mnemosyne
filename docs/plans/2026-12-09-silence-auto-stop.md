# Stopping recordings nobody speaks in (2026-12-09)

## Why
Meeting a984386cc6ff (2026-12-04) was left recording after the call: 53 minutes of meeting, then
2 h 44 min more. Its transcription then failed three times (the Nemotron diarizer asked for 2.49 GiB
of GPU memory at once, fixed separately by diarizing long recordings in chunks), and its summary
would have been about nothing. Only auto-started recordings had a silence stop, in the window, by
level (> -50 dBFS); a recording started by hand never stopped.

## What the audio looked like
- System audio after the meeting: -52 to -72 dBFS for hours, some stretches of exact zeros. A level
  rule at -50 dB would have stopped it, but a quiet real call sits in the same range: level does not
  separate the two.
- Speech (Silero VAD, 32 ms frames, a second is speech with >= 3 speech frames): 60 such seconds in
  the 2.7 silent hours on the system audio, never more than 5 in a minute; 1 on the microphone.
  Each would restart a "no speech for N minutes" clock: with single seconds counting, a 10-minute
  rule would have stopped it at 1 h 55 min, an hour late.

## The rule
`audio/silence_watch.py`, run by the recording's level loop (routes/audio.py `_stream_levels`), for
every recording:
1. Speech counts only in a burst: a speech second is heard when it is at least the 5th speech second
   within 30 s, on any source (microphone or call audio).
2. After `auto_stop_silence_minutes` (default 10) without heard speech: a `silence_warning` event,
   an amber notice in the window (Keep recording / Stop now) and a desktop notification.
3. Two minutes of recording after the warning (always, however much audio one check judged), the
   recording stops (`reason: "silence"`) unless speech was heard (`silence_cleared`) or the person
   pressed Keep recording (no silence stop for the rest of that recording).
4. The saved audio ends one minute after the last heard speech: the encoder cuts each source
   (`ffmpeg -t`) before anything is mixed, sealed or transcribed. History has `silence_warning`,
   `silence_kept`, and `recording_stopped` with `kept_seconds`.
5. Without Silero nothing is stopped.

## Evaluation
Every recording in the owner's library was scanned with Silero (40 parts over 2 minutes, 23.8 h)
and replayed through `SilenceWatch` itself:

| limit | real meetings warned | real meetings stopped | accidental recording |
|------:|---------------------:|----------------------:|----------------------|
| 3 min | 2 (near their ends)  | 0 | warned 56.9, stopped 58.9, kept 54.9 min |
| 5 min | 0 | 0 | warned 58.9, stopped 60.9, kept 54.9 min |
| 10 min (default) | 0 | 0 | warned 63.9, stopped 65.9, kept 54.9 min |

The longest stretch without a burst inside any real meeting was 2.6 minutes (with single seconds
counting, 3.5); no real meeting had more than a minute of silence at its end. The default keeps
about four times that margin, and the warning plus the two minutes leave the person time to keep a
deliberately quiet recording (a silent work session, a long break) going.

Not covered: a meeting with more than 10 minutes in which nobody speaks at all (a break in a
workshop); the warning is the safeguard there. Satellite (laptop) recordings are watched by the main
computer's level loop only when streamed; the laptop's own recorder is not watched yet.
