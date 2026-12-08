"""A meeting type suggested from the first minutes of a recording (meeting type playbooks).

While a meeting without a type is recorded with live transcription, the `type_suggest` job waits
until the recording has run `AFTER_SECONDS` and the live transcript has `MIN_CHARS`, then asks the
default model once, without thinking, which of the user's types it is. The answer is shown as
"This looks like a 1:1. Use that type?"; nothing is set until the user says so. Not for a
local-only meeting when the default provider is a cloud one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import Field

from ..config import MeetingType
from ..models.base import ApiModel
from ..summarization.privacy import is_cloud
from ..summarization.prompts import extract_object, mmss
from .meeting_types import available_types

if TYPE_CHECKING:
    from ..api.context import AppContext
    from ..jobs import JobContext
    from ..models.transcript import TranscriptSegment

logger = logging.getLogger(__name__)

AFTER_SECONDS = 180.0
MIN_CHARS = 400
MAX_CHARS = 6000  # of transcript sent

Complete = Callable[[str, str], Awaitable[str]]


class TypeSuggestion(ApiModel):
    session_id: str
    name: str  # one of settings.meeting_types
    reason: str = ""
    at: datetime = Field(default_factory=datetime.now)


SYSTEM = """\
Which meeting type is this conversation? You get the user's meeting types (name and what each
is for) and the first minutes of a transcript. Answer with ONLY a JSON object:
{"type": "<one of the names exactly, or none>", "reason": "<at most 12 words>"}
Say none unless one type clearly fits."""


def describe(kind: MeetingType) -> str:
    """One line per type for the model: its name and what tells it apart."""
    hints = [
        h
        for h in (
            kind.summary_style and f"style {kind.summary_style}",
            kind.match and f"titles like {kind.match}",
            kind.instructions.strip().splitlines()[0][:120] if kind.instructions.strip() else "",
            ", ".join(s.title for s in kind.sections[:4]),
        )
        if h
    ]
    return f"- {kind.name}" + (f": {'; '.join(hints)}" if hints else "")


def user_prompt(types: list[MeetingType], segments: list[TranscriptSegment]) -> str:
    lines, size = [], 0
    for s in segments:
        line = f"[{mmss(s.start)}] {s.speaker}: {s.text.strip()}"
        if size + len(line) > MAX_CHARS:
            break
        lines.append(line)
        size += len(line) + 1
    return (
        "Meeting types:\n"
        + "\n".join(describe(k) for k in types)
        + "\n\nTranscript so far:\n"
        + "\n".join(lines)
    )


async def suggest(
    complete: Complete, session_id: str, types: list[MeetingType], segments
) -> TypeSuggestion | None:
    """Ask once; None when the model names no type (or one that does not exist)."""
    if not types or not segments:
        return None
    raw = await complete(SYSTEM, user_prompt(types, segments))
    obj = extract_object(raw) or {}
    name = obj.get("type")
    if not isinstance(name, str):
        return None
    kind = next((k for k in types if k.name.lower() == name.strip().lower()), None)
    if kind is None:
        return None
    reason = obj.get("reason")
    reason = " ".join(reason.split())[:160] if isinstance(reason, str) else ""
    return TypeSuggestion(session_id=session_id, name=kind.name, reason=reason)


def wanted(app: AppContext, session_id: str) -> bool:
    """A suggestion is worth asking for: the meeting has no type and the user has types."""
    session = app.repo.get(session_id)
    return (
        session is not None
        and not session.meeting_type
        and not session.shared_from
        and bool(available_types(app.settings))
        and app.settings.meeting_type_suggest
    )


def suggest_runner(
    app: AppContext, session_id: str, tick: float = 5.0, after: float = AFTER_SECONDS
):
    """Waits for enough of the recording, suggests once, ends with the recording."""

    async def run(ctx: JobContext) -> dict:
        from .prefs import for_meeting

        session = app.repo.get(session_id)
        st = for_meeting(app, session)
        provider = st.default_provider
        if session is not None and session.local_only and is_cloud(provider):
            return {"skipped": "local-only"}
        started = time.monotonic()
        ctx.update("Waiting for the first minutes")
        try:
            while session_id in app.active_recordings:
                await asyncio.sleep(tick)
                if not wanted(app, session_id):
                    return {"skipped": "typed"}
                live = app.live.get(session_id)
                if live is None or time.monotonic() - started < after:
                    continue
                segments = list(live.committed)
                if sum(len(s.text) for s in segments) < MIN_CHARS:
                    continue

                async def complete(system: str, user: str) -> str:
                    return await app.summarizer.complete(
                        system, user, provider, st.default_model, think=False
                    )

                try:
                    found = await suggest(
                        complete, session_id, available_types(app.settings), segments
                    )
                except Exception as e:  # the model is down: no suggestion, nothing else changes
                    logger.warning("Meeting type suggestion failed: %s", e)
                    return {"error": str(e)}
                if found is None or not wanted(app, session_id):
                    return {"suggested": None}
                app.type_suggestions[session_id] = found
                ctx.emit({"type": "meeting_type_suggestion", **found.model_dump(mode="json")})
                return {"suggested": found.name}
        except asyncio.CancelledError:
            pass
        return {"suggested": None}

    return run
