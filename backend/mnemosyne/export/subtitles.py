"""A transcript as SRT or WebVTT subtitles (api/routes/export.py)."""

from typing import Literal


def _stamp(seconds: float, sep: str) -> str:
    ms = max(0, round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def subtitles(segments: list, fmt: Literal["srt", "vtt"] = "srt", speakers: bool = True) -> str:
    """One cue per transcript line, in time order. A line without length (or ending before it
    starts) is shown for a second. VTT escapes the characters its cue text reserves."""
    sep = "," if fmt == "srt" else "."
    out = ["WEBVTT", ""] if fmt == "vtt" else []
    n = 0
    for seg in sorted(segments, key=lambda s: s.start):
        text = " ".join(seg.text.split())
        if not text:
            continue
        if speakers and seg.speaker:
            text = f"{seg.speaker}: {text}"
        if fmt == "vtt":
            text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        end = seg.end if seg.end > seg.start else seg.start + 1
        n += 1
        if fmt == "srt":
            out.append(str(n))
        out.append(f"{_stamp(seg.start, sep)} --> {_stamp(end, sep)}")
        out.append(text)
        out.append("")
    return "\n".join(out)
