"""Sending meetings to Google Docs (services/google_docs.py). Personal: on a computer that hosts a
team only its owner (the account is theirs). Signing in needs a browser on this computer: Google
sends the answer to a loopback port here."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from ...jobs import Job
from ...models.base import ApiModel
from ...services import google_docs, history
from ..auth import require_owner_channel
from ..context import AppContext, get_ctx
from .export import _this_computer, destination_markdown

router = APIRouter(
    prefix="/api", tags=["google-docs"], dependencies=[Depends(require_owner_channel)]
)


class GoogleConnect(ApiModel):
    auth_url: str  # open it in the browser; Google comes back to a port on this computer


class GoogleManyRequest(ApiModel):
    session_ids: list[str] = Field(min_length=1, max_length=500)


def _client(ctx: AppContext) -> google_docs.GoogleClient:
    return google_docs.GoogleClient(ctx, ctx.http_transport)


@router.get("/export/google/status", response_model=google_docs.GoogleStatus)
async def google_status(ctx: AppContext = Depends(get_ctx)):
    return google_docs.status(ctx)


@router.post("/export/google/connect", response_model=GoogleConnect)
async def google_connect(request: Request, ctx: AppContext = Depends(get_ctx)):
    """Start signing in. Only from this computer: the browser must reach its loopback port."""
    _this_computer(request)
    if not _client(ctx).configured():
        raise HTTPException(status_code=409, detail="Set the Google OAuth client in Settings first")
    return GoogleConnect(auth_url=await google_docs.start(ctx))


@router.post("/export/google/disconnect", response_model=google_docs.GoogleStatus)
async def google_disconnect(ctx: AppContext = Depends(get_ctx)):
    await _client(ctx).disconnect()
    return google_docs.status(ctx)


async def send(ctx: AppContext, session_id: str) -> google_docs.GoogleDocResult:
    session = ctx.sessions.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.shared_from:
        raise HTTPException(status_code=409, detail="This meeting is someone else's to export")
    client = _client(ctx)
    if not client.connected():
        raise HTTPException(status_code=409, detail="Connect a Google account in Settings first")
    st = ctx.settings
    markdown = await asyncio.to_thread(
        destination_markdown, ctx, session, st.google_docs_template, st.google_docs_parts
    )
    state = google_docs.load_state(ctx, session_id)
    try:
        result, state = await client.push(session.name, markdown, state)
    except google_docs.GoogleError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    google_docs.save_state(ctx, session_id, state)
    history.log(ctx, session_id, "google_docs_sent", url=result.url, created=result.created)
    return result


@router.post(
    "/sessions/{session_id}/export/google-docs", response_model=google_docs.GoogleDocResult
)
async def send_to_google_docs(session_id: str, ctx: AppContext = Depends(get_ctx)):
    """The meeting as a Google Doc: made the first time, its content replaced after."""
    return await send(ctx, session_id)


@router.get("/sessions/{session_id}/export/google-docs", response_model=google_docs.GoogleDocState)
async def google_docs_state(session_id: str, ctx: AppContext = Depends(get_ctx)):
    if ctx.sessions.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return google_docs.load_state(ctx, session_id)


@router.post("/export/google-docs", response_model=Job)
async def send_many_to_google_docs(body: GoogleManyRequest, ctx: AppContext = Depends(get_ctx)):
    """Several meetings to Google Docs, one Doc each, as a `google_docs_export` job; its result is
    {sent, failed, total, errors}."""
    if not _client(ctx).connected():
        raise HTTPException(status_code=409, detail="Connect a Google account in Settings first")
    ids = list(dict.fromkeys(body.session_ids))

    async def run(job) -> dict:
        sent = failed = 0
        errors: list[str] = []
        for n, sid in enumerate(ids, start=1):
            job.update(f"Sending to Google Docs ({n} of {len(ids)})", progress=(n - 1) / len(ids))
            try:
                await send(ctx, sid)
                sent += 1
            except HTTPException as e:
                failed += 1
                if len(errors) < 5:
                    errors.append(str(e.detail))
        job.update(f"Sent {sent} of {len(ids)}", progress=1.0)
        return {"sent": sent, "failed": failed, "total": len(ids), "errors": errors}

    return ctx.jobs.submit("google_docs_export", run)
