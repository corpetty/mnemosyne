"""Meeting type playbooks (services/meeting_types.py): presets, the suggestion made during a
recording, and "Use for this series"."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ... import access
from ...config import MeetingType, Settings, save_settings
from ...models.base import ApiModel
from ...models.session import Session
from ...services.meeting_type_presets import presets
from ...services.meeting_types import available_types
from ...services.type_suggest import TypeSuggestion
from ..auth import require_owner_channel
from ..context import AppContext, get_ctx

router = APIRouter(prefix="/api", tags=["meeting-types"])


@router.get("/meeting-types/presets", response_model=list[MeetingType])
async def list_presets():
    """Starter types to copy into Settings → Meeting types (never applied directly)."""
    return presets()


def _session(ctx: AppContext, session_id: str) -> Session:
    session = ctx.sessions.get_session(session_id)  # 404 for a meeting the caller cannot see
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@router.get("/sessions/{session_id}/type-suggestion", response_model=TypeSuggestion | None)
async def get_suggestion(session_id: str, ctx: AppContext = Depends(get_ctx)):
    """The type suggested during the meeting's recording, while it has none ("" type)."""
    session = _session(ctx, session_id)
    found = ctx.type_suggestions.get(session_id)
    if found is None or session.meeting_type:
        return None
    return found


@router.post("/sessions/{session_id}/type-suggestion/dismiss", response_model=None)
async def dismiss_suggestion(session_id: str, ctx: AppContext = Depends(get_ctx)) -> None:
    _session(ctx, session_id)
    ctx.type_suggestions.pop(session_id, None)


class SeriesChoice(ApiModel):
    name: str  # the meeting type that this meeting's calendar series gets


@router.post(
    "/sessions/{session_id}/meeting-type/series",
    response_model=Session,
    dependencies=[Depends(require_owner_channel), Depends(access.require_admin)],
)
async def use_for_series(
    session_id: str, request: SeriesChoice, ctx: AppContext = Depends(get_ctx)
):
    """Every meeting of this meeting's calendar series gets the type (MeetingType.match_series),
    this one included. A series belongs to one type: it leaves any other."""
    session = _session(ctx, session_id)
    if not session.series:
        raise HTTPException(status_code=409, detail="This meeting is not part of a calendar series")
    types = available_types(ctx.settings)
    if request.name not in {t.name for t in types}:
        raise HTTPException(status_code=400, detail="No such meeting type")
    changed = []
    for t in types:
        wanted = [s for s in t.match_series if s != session.series]
        if t.name == request.name:
            wanted.append(session.series)
        changed.append(t.model_copy(update={"match_series": wanted}))
    new_settings = Settings.model_validate(
        {**ctx.settings.model_dump(), "meeting_types": [t.model_dump() for t in changed]}
    )
    save_settings(new_settings)
    await ctx.apply_settings(new_settings)
    updated = ctx.sessions.set_meeting_type(session_id, request.name)
    if updated is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return updated
