"""Sending meetings to Notion (services/notion.py). Personal: on a computer that hosts a team only
its owner (the token is theirs)."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from ...jobs import Job
from ...models.base import ApiModel
from ...services import history, notion
from ..auth import require_owner_channel
from ..context import AppContext, get_ctx
from .export import TranscriptOptions, _layout, _render_one

router = APIRouter(prefix="/api", tags=["notion"], dependencies=[Depends(require_owner_channel)])


class NotionCheck(ApiModel):
    ok: bool
    kind: str = ""  # "page" | "database"
    error: str = ""


class NotionManyRequest(ApiModel):
    session_ids: list[str] = Field(min_length=1, max_length=500)


def _markdown(ctx: AppContext, session) -> str:
    """The page's content: the Notion template, else the Notion parts, without the note's own
    `# title` (the page's title is the meeting's) and without frontmatter (Notion has
    properties)."""
    st = ctx.settings
    layout = _layout(ctx, st.notion_template, None) if st.notion_template else None
    parts = [p for p in st.notion_parts if p != "properties"] or ["summary"]
    made = _render_one(ctx, session, parts, False, TranscriptOptions(), layout, heading=False)
    return made.markdown


async def send(ctx: AppContext, session_id: str) -> notion.NotionResult:
    session = ctx.sessions.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.shared_from:
        raise HTTPException(status_code=409, detail="This meeting is someone else's to export")
    client = notion.client_for(ctx)
    if client.validate():
        raise HTTPException(status_code=409, detail=client.validate())
    markdown = await asyncio.to_thread(_markdown, ctx, session)
    state = notion.load_state(ctx, session_id)
    try:
        result, state = await client.push(
            ctx.settings.notion_parent, session.name, session.created_at, markdown, state
        )
    except notion.NotionError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    notion.save_state(ctx, session_id, state)
    history.log(ctx, session_id, "notion_sent", url=result.url, created=result.created)
    return result


@router.post("/sessions/{session_id}/export/notion", response_model=notion.NotionResult)
async def send_to_notion(session_id: str, ctx: AppContext = Depends(get_ctx)):
    """The meeting as a Notion page: made the first time, its content replaced after."""
    return await send(ctx, session_id)


@router.get("/sessions/{session_id}/export/notion", response_model=notion.NotionState)
async def notion_state(session_id: str, ctx: AppContext = Depends(get_ctx)):
    """Where the meeting went in Notion (empty when never sent)."""
    if ctx.sessions.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return notion.load_state(ctx, session_id)


@router.post("/export/notion/check", response_model=NotionCheck)
async def check_notion(ctx: AppContext = Depends(get_ctx)):
    """Can the token reach the configured page or database (Settings' Test)."""
    try:
        kind = await notion.client_for(ctx).check(ctx.settings.notion_parent)
    except notion.NotionError as e:
        return NotionCheck(ok=False, error=str(e))
    return NotionCheck(ok=True, kind=kind)


@router.post("/export/notion", response_model=Job)
async def send_many_to_notion(body: NotionManyRequest, ctx: AppContext = Depends(get_ctx)):
    """Several meetings to Notion, one page each, as a `notion_export` job; its result is
    {sent, failed, total, errors}. Meetings shared with you are skipped."""
    client = notion.client_for(ctx)
    if client.validate():
        raise HTTPException(status_code=409, detail=client.validate())
    ids = list(dict.fromkeys(body.session_ids))

    async def run(job) -> dict:
        sent = failed = 0
        errors: list[str] = []
        for n, sid in enumerate(ids, start=1):
            job.update(f"Sending to Notion ({n} of {len(ids)})", progress=(n - 1) / len(ids))
            try:
                await send(ctx, sid)
                sent += 1
            except HTTPException as e:
                failed += 1
                if len(errors) < 5:
                    errors.append(str(e.detail))
        job.update(f"Sent {sent} of {len(ids)}", progress=1.0)
        return {"sent": sent, "failed": failed, "total": len(ids), "errors": errors}

    return ctx.jobs.submit("notion_export", run)
