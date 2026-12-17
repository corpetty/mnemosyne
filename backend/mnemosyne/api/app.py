from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .. import access
from ..config import Settings, load_settings
from .app_watch import outlives_app, watch_app
from .auth import LockedMiddleware, TokenAuthMiddleware
from .context import AppContext
from .notes_ws import router as notes_ws_router
from .routes.ask import router as ask_router
from .routes.assets import router as assets_router
from .routes.audio import router as audio_router
from .routes.backup import router as backup_router
from .routes.bookmarks import router as bookmarks_router
from .routes.calendar import router as calendar_router
from .routes.clips import router as clips_router
from .routes.comments import router as comments_router
from .routes.compute import router as compute_router
from .routes.connections import router as connections_router
from .routes.contacts import router as contacts_router
from .routes.demo import router as demo_router
from .routes.devices import router as devices_router
from .routes.digests import router as digests_router
from .routes.encryption import router as encryption_router
from .routes.export import router as export_router
from .routes.external_notes import router as external_notes_router
from .routes.glossary import router as glossary_router
from .routes.google_docs import router as google_docs_router
from .routes.guest_notes import router as guest_notes_router
from .routes.handoff import router as handoff_router
from .routes.history import router as history_router
from .routes.integrations import router as integrations_router
from .routes.jobs import router as jobs_router
from .routes.links import router as links_router
from .routes.live_flags import edits_router as live_edits_router
from .routes.live_flags import router as live_flags_router
from .routes.local_model import router as local_model_router
from .routes.meeting_types import router as meeting_types_router
from .routes.mobile import router as mobile_router
from .routes.models import router as models_router
from .routes.notes_media import router as notes_media_router
from .routes.notion import router as notion_router
from .routes.organizations import router as organizations_router
from .routes.pairing import router as pairing_router
from .routes.peer_shares import router as peer_shares_router
from .routes.people import router as people_router
from .routes.publishing import router as publishing_router
from .routes.record import router as record_router
from .routes.records import router as records_router
from .routes.satellite import router as satellite_router
from .routes.search import router as search_router
from .routes.segments import router as segments_router
from .routes.sessions import router as sessions_router
from .routes.settings import router as settings_router
from .routes.share import router as share_router
from .routes.share_status import router as share_status_router
from .routes.sharing import router as sharing_router
from .routes.speakers import router as speakers_router
from .routes.storage import router as storage_router
from .routes.supervision import router as supervision_router
from .routes.sync import router as sync_router
from .routes.system import router as system_router
from .routes.tasks import router as tasks_router
from .routes.team import router as team_router
from .routes.team_member import router as team_member_router
from .routes.topics import router as topics_router
from .routes.users import router as users_router
from .routes.voices import router as voices_router
from .websocket import router as ws_router


def create_app(settings: Settings | None = None, keystore=None) -> FastAPI:
    ctx = AppContext.build(settings or load_settings(), keystore)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ctx.app = app  # the team listener serves this same app (services/team_host.py)
        await ctx.startup()
        watching = watch_app(ctx)
        yield
        if watching is not None:
            watching[1].cancel()
        await ctx.shutdown()

    app = FastAPI(title="Mnemosyne Backend", version="0.38.0", lifespan=lifespan)
    app.state.ctx = ctx
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Filename"],  # a download's name (routes/export.py), read by the window
    )

    @app.exception_handler(access.Forbidden)
    async def forbidden(_request, exc: access.Forbidden):
        status = 404 if isinstance(exc, access.Hidden) else 403
        return JSONResponse(status_code=status, content={"detail": str(exc)})

    app.add_middleware(LockedMiddleware, ctx=ctx)
    app.add_middleware(TokenAuthMiddleware, ctx=ctx)

    app.include_router(devices_router)
    app.include_router(audio_router)
    app.include_router(record_router)
    app.include_router(records_router)
    app.include_router(team_router)
    app.include_router(local_model_router)
    app.include_router(sharing_router)
    app.include_router(peer_shares_router)
    app.include_router(share_router)
    app.include_router(share_status_router)
    app.include_router(organizations_router)
    app.include_router(supervision_router)
    app.include_router(sessions_router)
    app.include_router(notes_media_router)
    app.include_router(clips_router)
    app.include_router(publishing_router)
    app.include_router(guest_notes_router)
    app.include_router(encryption_router)
    app.include_router(models_router)
    app.include_router(export_router)
    app.include_router(settings_router)
    app.include_router(meeting_types_router)
    app.include_router(jobs_router)
    app.include_router(speakers_router)
    app.include_router(segments_router)
    app.include_router(bookmarks_router)
    app.include_router(comments_router)
    app.include_router(live_flags_router)
    app.include_router(live_edits_router)
    app.include_router(assets_router)
    app.include_router(external_notes_router)
    app.include_router(links_router)
    app.include_router(glossary_router)
    app.include_router(search_router)
    app.include_router(ask_router)
    app.include_router(digests_router)
    app.include_router(tasks_router)
    app.include_router(people_router)
    app.include_router(topics_router)
    app.include_router(mobile_router)
    app.include_router(pairing_router)
    app.include_router(connections_router)
    app.include_router(handoff_router)
    app.include_router(satellite_router)
    app.include_router(team_member_router)
    app.include_router(contacts_router)
    app.include_router(demo_router)
    app.include_router(sync_router)
    app.include_router(compute_router)
    app.include_router(notion_router)
    app.include_router(google_docs_router)
    app.include_router(users_router)
    app.include_router(voices_router)
    app.include_router(system_router)
    app.include_router(storage_router)
    app.include_router(history_router)
    app.include_router(backup_router)
    app.include_router(calendar_router)
    app.include_router(integrations_router)
    app.include_router(ws_router)
    app.include_router(notes_ws_router)

    @app.get("/health")
    async def health():
        import os
        import socket

        return {
            "status": "ok",
            "version": app.version,
            "host": socket.gethostname(),
            "auth_required": bool(ctx.settings.api_token) or ctx.settings.team_mode,
            "team_mode": ctx.settings.team_mode,
            "cloud_models": ctx.settings.cloud_models,
            # Recording needs a word on how the people in it agreed (routes/audio.py).
            "consent_required": ctx.settings.require_consent,
            # For the desktop shell, which finds this backend already running after a crash.
            "pid": os.getpid(),
            "recording": any(r.is_recording for r in ctx.active_recordings.values()),
            # The shell leaves this backend running when the app quits (api/app_watch.py).
            "outlives_app": outlives_app(ctx),
        }

    if ctx.settings.web_dir:
        from .web import mount_web

        mount_web(app, ctx.settings.web_dir)  # last: every other route wins
    return app
