"""Live lines marked "Not said" while recording (keyboard noise heard as "yeah"), and live lines
corrected while recording. A final transcription drops the lines the marks cover and makes the
corrections where it heard the same words (services/live_flags.py)."""

from fastapi import APIRouter, Depends, HTTPException

from ...models.live_flag import LiveEdit, LiveEditSet, LiveFlag, LiveFlagCreate
from ..context import AppContext, get_ctx

router = APIRouter(prefix="/api/sessions/{session_id}/live-flags", tags=["live-flags"])
edits_router = APIRouter(prefix="/api/sessions/{session_id}/live-edits", tags=["live-flags"])


def _require_session(ctx: AppContext, session_id: str) -> None:
    if ctx.sessions.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")


def _part(ctx: AppContext, session_id: str, part: int | None) -> int:
    """The part a line is in: as given, else the one being recorded now."""
    if part is not None:
        return part
    recording = ctx.active_recordings.get(session_id)
    return recording.part if recording is not None and recording.is_recording else 0


def _show(
    ctx: AppContext, session_id: str, part: int, source: str, start: float, end: float, text: str
) -> None:
    """Give the live transcriber the line's new text (the copilot reads it) and tell the windows."""
    recording = ctx.active_recordings.get(session_id)
    live = ctx.live.get(session_id)
    if live is not None and recording is not None and recording.part == part:
        live.set_text(source, start, end, text)
    ctx.bus.publish({"type": "live_edits", "session_id": session_id})


@router.get("", response_model=list[LiveFlag])
async def list_flags(session_id: str, ctx: AppContext = Depends(get_ctx)):
    _require_session(ctx, session_id)
    return ctx.repo.list_live_flags(session_id)


@router.post("", response_model=LiveFlag)
async def add(session_id: str, request: LiveFlagCreate, ctx: AppContext = Depends(get_ctx)):
    _require_session(ctx, session_id)
    if not request.source.strip():
        raise HTTPException(status_code=422, detail="source is required")
    if request.end < request.start or request.start < 0:
        raise HTTPException(status_code=422, detail="The line's times are not valid")
    part = _part(ctx, session_id, request.part)
    return ctx.repo.add_live_flag(
        session_id, request.source.strip(), request.start, request.end, request.text, part
    )


@router.delete("/{flag_id}")
async def delete(session_id: str, flag_id: str, ctx: AppContext = Depends(get_ctx)):
    _require_session(ctx, session_id)
    if not ctx.repo.delete_live_flag(session_id, flag_id):
        raise HTTPException(status_code=404, detail="Flag not found")
    return {"deleted": True}


@edits_router.get("", response_model=list[LiveEdit])
async def list_edits(session_id: str, ctx: AppContext = Depends(get_ctx)):
    _require_session(ctx, session_id)
    return ctx.repo.list_live_edits(session_id)


@edits_router.put("", response_model=LiveEdit | None)
async def set_edit(session_id: str, request: LiveEditSet, ctx: AppContext = Depends(get_ctx)):
    """Correct a live line. Its text set back to what was heard takes the correction back (null)."""
    _require_session(ctx, session_id)
    source = request.source.strip()
    if not source:
        raise HTTPException(status_code=422, detail="source is required")
    if request.end < request.start or request.start < 0:
        raise HTTPException(status_code=422, detail="The line's times are not valid")
    text = " ".join(request.text.split())
    if not text:
        raise HTTPException(status_code=422, detail="To drop a line, mark it Not said")
    part = _part(ctx, session_id, request.part)
    edit = ctx.repo.set_live_edit(
        session_id, source, request.start, request.end, request.heard, text, part
    )
    shown = edit.text if edit is not None else request.heard
    _show(ctx, session_id, part, source, request.start, request.end, shown)
    return edit


@edits_router.delete("/{edit_id}")
async def delete_edit(session_id: str, edit_id: str, ctx: AppContext = Depends(get_ctx)):
    _require_session(ctx, session_id)
    gone = ctx.repo.delete_live_edit(session_id, edit_id)
    if gone is None:
        raise HTTPException(status_code=404, detail="Correction not found")
    _show(ctx, session_id, gone.part, gone.source, gone.start, gone.end, gone.heard)
    return {"deleted": True}
