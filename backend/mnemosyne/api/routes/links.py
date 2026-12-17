"""Meetings from media links (services/media_link.py) and the link downloader they use
(services/media_tool.py)."""

import asyncio
from datetime import datetime
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request

from ... import access
from ...config import hosts_team
from ...jobs import Job
from ...models.base import ApiModel
from ...models.session import Session, SessionStatus
from ...services import history, media_link, media_tool
from ..auth import is_owner_channel
from ..context import AppContext, get_ctx

router = APIRouter(prefix="/api/links", tags=["links"])
ADMIN = [Depends(access.require_admin)]


class ImportLinkRequest(ApiModel):
    url: str
    name: str | None = None  # the meeting's name; None = the title the link gives
    # Summarize once transcribed: None = when a summary model answers.
    summarize: bool | None = None


class ImportLinkResponse(ApiModel):
    session: Session
    job_id: str  # the `import_link` job (download, transcription, type, then the summary)


class LinkTool(ApiModel):
    installed: bool
    version: str | None  # yt-dlp's
    updated_at: datetime | None  # last installed or brought up to date
    installable: bool  # uv is there
    bytes: int  # on disk; direct audio and video files (a podcast's episode) need no tool


def _restricted(ctx: AppContext, request: Request) -> bool:
    """Only a team's host owner may make this computer fetch from private addresses."""
    s = ctx.settings
    return s.team_mode and not (hosts_team(s) and is_owner_channel(ctx, request.state))


@router.post("/import", response_model=ImportLinkResponse)
async def import_link(
    body: ImportLinkRequest, request: Request, ctx: AppContext = Depends(get_ctx)
):
    """A meeting from a video, podcast episode or audio file link: made at once, then the
    `import_link` job downloads, transcribes, picks a meeting type and summarizes it."""
    try:
        url = media_link.check_url(body.url)
    except media_link.LinkError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not media_link.is_direct(url) and not media_tool.installed(ctx.settings.data_dir):
        if not media_tool.installable():
            raise HTTPException(
                status_code=409,
                detail="Importing this link needs yt-dlp, which needs uv to install",
            )
    host = urlparse(url).hostname or "a link"
    name = (body.name or "").strip()
    session = ctx.sessions.create_session(name or f"Importing from {host}")
    ctx.sessions.set_status(session.id, SessionStatus.ENCODING)
    history.log(ctx, session.id, "link_import", url=url)
    job = ctx.jobs.submit(
        "import_link",
        media_link.import_runner(
            ctx,
            session.id,
            url,
            keep_name=bool(name),
            summarize=body.summarize,
            restricted=_restricted(ctx, request),
        ),
        session.id,
    )
    return ImportLinkResponse(session=ctx.sessions.get_session(session.id), job_id=job.id)


def _tool(ctx: AppContext) -> LinkTool:
    d = ctx.settings.data_dir
    at = media_tool.updated_at(d)
    return LinkTool(
        installed=media_tool.installed(d),
        version=media_tool.version(d),
        updated_at=datetime.fromtimestamp(at) if at else None,
        installable=media_tool.installable(),
        bytes=media_tool.size_bytes(d),
    )


@router.get("/tool", response_model=LinkTool)
async def tool_status(ctx: AppContext = Depends(get_ctx)):
    return await asyncio.to_thread(_tool, ctx)


@router.post("/tool", response_model=Job, dependencies=ADMIN)
async def update_tool(ctx: AppContext = Depends(get_ctx)):
    """Install yt-dlp and Deno, or bring them up to date (an `install_link_tool` job)."""
    if not media_tool.installable():
        raise HTTPException(status_code=409, detail="Installing yt-dlp needs uv")
    if any(j.kind == "install_link_tool" for j in ctx.jobs.list(active_only=True)):
        raise HTTPException(status_code=409, detail="Already being installed")

    async def run(job) -> dict:
        found = await media_tool.install(
            ctx.settings.data_dir, lambda message, frac: job.update(message, progress=frac)
        )
        return {"version": found}

    return ctx.jobs.submit("install_link_tool", run)


@router.delete("/tool", dependencies=ADMIN)
async def remove_tool(ctx: AppContext = Depends(get_ctx)):
    if any(j.kind == "import_link" for j in ctx.jobs.list(active_only=True)):
        raise HTTPException(status_code=409, detail="Not while a link is being imported")
    await asyncio.to_thread(media_tool.remove, ctx.settings.data_dir)
    return {"message": "The link downloader was removed"}
