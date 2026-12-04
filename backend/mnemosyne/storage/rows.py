"""Helpers shared by SessionRepository (sqlite.py) and its mixins: row conversions, JSON
encodings of stored values, full-text query building and meta key prefixes.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

from ..models.session import (
    Asset,
    NotesItem,
)

# Meta key prefix of the last of my notes frames the owner accepted, per meeting shared with me.
PUSHED_SEQ_PREFIX = "share_pushed_seq:"
REFUSED_NOTES_PREFIX = "share_notes_refused:"  # ... and why the owner refused them

# Fields of a meeting that do not travel in library sync: changing only these is no new version.
LOCAL_FIELDS = frozenset({"status", "audio_file"})


def _ranges_json(comments: dict | None) -> str | None:
    """A fold's comment ranges ({id: [start, end] | None}) as stored; None = not known."""
    return None if comments is None else json.dumps(comments, sort_keys=True)


def _refs_json(refs: list | None) -> str | None:
    """A fold's line refs (the sidecar's `refs` list) as stored; None = not known."""
    return None if refs is None else json.dumps(refs)


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


_TERM = re.compile(r"[\w']+", re.UNICODE)
_MEDIA_SHA = re.compile(r"^[0-9a-f]{64}$")


# Words that carry no retrieval signal in questions about meetings.
STOPWORDS = frozenset(
    """a about above after again against all am an and any are as at be because been before
    being below between both but by can could did do does doing down during each few for from
    further had has have having he her here hers him his how i if in into is it its itself
    just me more most my no nor not now of off on once only or other our ours out over own
    same she should so some such than that the their theirs them then there these they this
    those through to too under until up very was we were what when where which while who whom
    why will with would you your yours yourself anything something everything tell said say
    says talk talked talking discuss discussed meeting meetings call calls did we us last
    week weeks month months day days ago recently""".split()
)


def fts_any_query(question: str) -> str:
    """OR-query of the question's meaningful words (prefix-matched when long enough),
    for ranking passages by relevance rather than requiring every word."""
    terms = []
    for t in _TERM.findall(question.lower()):
        t = t.strip("'")
        if len(t) < 3 or t in STOPWORDS or t in terms:
            continue
        terms.append(t)
    return " OR ".join(f'"{t}"*' if len(t) >= 4 else f'"{t}"' for t in terms[:24])


def fts_query(user_query: str) -> str:
    """Turn free text into a safe FTS5 query: every term quoted and required,
    the last one as a prefix so results appear while typing."""
    terms = _TERM.findall(user_query)
    if not terms:
        return ""
    quoted = [f'"{t}"' for t in terms]
    quoted[-1] = quoted[-1] + "*"
    return " ".join(quoted)


def _asset(r) -> Asset:
    return Asset(
        id=r["id"],
        kind=r["kind"],
        title=r["title"],
        url=r["url"],
        filename=r["filename"],
        size=r["size"],
        created_at=_dt(r["created_at"]),
        source=r["source"],
        has_text=r["text"] is not None,
    )


def _notes_items(raw: str | None) -> list[NotesItem]:
    """`sessions.notes_items` read back; an unreadable entry is skipped (they are derived again
    at the next fold)."""
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    out: list[NotesItem] = []
    for d in data if isinstance(data, list) else []:
        try:
            out.append(NotesItem.model_validate(d))
        except ValueError:
            continue
    return out


def _local_naive(dt: datetime) -> datetime:
    """Local meetings store naive local times; a timezone-aware one (shared in) becomes the same."""
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo is not None else dt
