"""Live lines marked "Not said" and live lines corrected (routes/live_flags.py), applied to a
final transcription.

A flag is a span of the live transcript on one source ("mic" or "system"), in seconds into
the recording (part) it was heard in. The final transcript of that part is on the same
timeline (it comes from the part's own files, before `shift` puts it on the meeting's), so a
final line goes when it comes from the flag's source and at least half of its own duration
lies inside the flag's span. The flags stay: a later transcription drops the lines again.

A correction (LiveEdit) is the words changed between what the live transcript heard and what
the person typed, each change taken with a neighbouring word when it only adds or only removes
words (`edit_pairs`). The final lines of the same source that overlap the corrected line get
each change once, where they have the same words as the live line had (case and punctuation
aside). A final transcript that heard it differently, or already right, is left as it is.
"""

from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from ..models.live_flag import LiveEdit, LiveFlag
from ..models.transcript import TranscriptSegment

if TYPE_CHECKING:
    from ..api.context import AppContext

logger = logging.getLogger(__name__)

MIN_OVERLAP = 0.5  # of the final line's own duration


def covered(seg: TranscriptSegment, flag: LiveFlag) -> bool:
    """Does the flag's span cover at least half of the segment's own duration?"""
    duration = seg.end - seg.start
    if duration <= 0:  # a point in time: inside the span
        return flag.start <= seg.start <= flag.end
    overlap = min(seg.end, flag.end) - max(seg.start, flag.start)
    return overlap >= MIN_OVERLAP * duration


def drop_flagged(
    segments: list[TranscriptSegment],
    kinds: dict[int, str],
    flags: list[LiveFlag],
) -> tuple[list[TranscriptSegment], int]:
    """(segments without the flagged ones, how many went). `kinds` maps id(segment) to the
    source it came from. A segment of the "mixed" file (one file for every source) is
    matched against flags of any source; one whose source is not known is kept."""
    if not flags:
        return segments, 0
    kept = []
    for seg in segments:
        kind = kinds.get(id(seg))
        hit = kind is not None and any(
            (kind == "mixed" or f.source == kind) and covered(seg, f) for f in flags
        )
        if not hit:
            kept.append(seg)
    return kept, len(segments) - len(kept)


def apply(
    app: AppContext,
    session_id: str,
    part: int,
    segments: list[TranscriptSegment],
    engine,
) -> tuple[list[TranscriptSegment], int]:
    """The segments one part's transcription gave, without the lines marked "Not said"
    while that part was recorded. Never raises: the transcription must not fail for this."""
    try:
        flags = [f for f in app.repo.list_live_flags(session_id) if f.part == part]
        if not flags:
            return segments, 0
        kinds = {id(seg): kind for seg, kind in getattr(engine, "last_segment_sources", [])}
        return drop_flagged(segments, kinds, flags)
    except Exception:
        logger.warning("Could not apply the lines marked Not said to %s", session_id, exc_info=True)
        return segments, 0


_EDGE = re.compile(r"^\W+|\W+$")


def _bare(word: str) -> str:
    return _EDGE.sub("", word)


def edit_pairs(heard: str, text: str) -> list[tuple[list[str], list[str]]]:
    """(words heard, words they become) for each change from `heard` to `text`. A change that
    only removes or only adds words takes the word before it along (or after, at the start),
    so it has words to be found by."""
    old, new = heard.split(), text.split()
    matcher = SequenceMatcher(a=[_bare(w) for w in old], b=[_bare(w) for w in new], autojunk=False)
    out: list[tuple[list[str], list[str]]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if i1 == i2 or j1 == j2:  # only added or only removed: anchor on a word kept
            if i1 > 0:
                i1, j1 = i1 - 1, j1 - 1
            elif i2 < len(old):
                i2, j2 = i2 + 1, j2 + 1
            else:
                continue  # nothing was heard to find it by
        out.append((old[i1:i2], new[j1:j2]))
    return out


def _replace(words: list[str], heard: list[str], new: list[str]) -> list[str] | None:
    """`words` with the first run matching `heard` (case and punctuation aside) made `new`."""
    want = [_bare(w).lower() for w in heard]
    have = [_bare(w).lower() for w in words]
    for i in range(len(have) - len(want) + 1):
        if have[i : i + len(want)] == want:
            tail = re.search(r"[.,;:!?]+$", words[i + len(want) - 1])
            new = list(new)
            if tail and new and not re.search(r"[.,;:!?]$", new[-1]):
                new[-1] += tail.group(0)  # the final transcript's own punctuation stays
            return words[:i] + new + words[i + len(want) :]
    return None


def correct(
    segments: list[TranscriptSegment], kinds: dict[int, str], edits: list[LiveEdit]
) -> tuple[list[TranscriptSegment], int]:
    """(segments with the corrections made, how many corrections found their words)."""
    if not edits:
        return segments, 0
    out = list(segments)
    made = 0
    for edit in edits:
        near = [
            i
            for i, seg in enumerate(out)
            if kinds.get(id(segments[i])) in (edit.source, "mixed")
            and min(seg.end, edit.end) - max(seg.start, edit.start) > 0
        ]
        found = False
        for heard, new in edit_pairs(edit.heard, edit.text):
            for i in near:
                words = _replace(out[i].text.split(), heard, new)
                if words is not None:
                    out[i] = out[i].model_copy(update={"text": " ".join(words), "words": None})
                    found = True
                    break
        made += found
    return out, made


def apply_edits(
    app: AppContext,
    session_id: str,
    part: int,
    segments: list[TranscriptSegment],
    engine,
) -> tuple[list[TranscriptSegment], int]:
    """The segments one part's transcription gave, with the corrections made to its live lines.
    Never raises: the transcription must not fail for this."""
    try:
        edits = [e for e in app.repo.list_live_edits(session_id) if e.part == part]
        if not edits:
            return segments, 0
        kinds = {id(seg): kind for seg, kind in getattr(engine, "last_segment_sources", [])}
        return correct(segments, kinds, edits)
    except Exception:
        logger.warning("Could not apply the live corrections to %s", session_id, exc_info=True)
        return segments, 0
