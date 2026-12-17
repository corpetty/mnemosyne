"""Application context: every service the routes need, built once per app."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Request, WebSocket

from .. import access
from ..audio.capture import RecordingSession
from ..audio.echo_cancel import EchoCancelManager
from ..config import Settings, hosts_team
from ..events import EventBus
from ..jobs import JobManager
from ..search.index import VectorIndex
from ..services import ours
from ..services.awake import KeepAwake
from ..services.calendar_service import CalendarService, calendar_source
from ..services.link import LinkService, RoomsLink
from ..services.main_computer import MainComputer, MainComputerStore
from ..services.meeting_types import available_types
from ..services.model_service import ModelService
from ..services.pairing import PairingService
from ..services.session_service import SessionService
from ..services.speaker_service import SpeakerService
from ..services.storage_service import StorageService
from ..services.summarization_service import SummarizationService
from ..services.sync_peers import SyncPeerStore, dial_all
from ..services.team_host import TeamHost
from ..services.tunnel_listener import TunnelListener
from ..services.users import UserService
from ..storage.sqlite import SessionRepository, import_json_sessions

logger = logging.getLogger(__name__)


@dataclass
class AppContext:
    settings: Settings
    repo: SessionRepository
    sessions: SessionService
    models: ModelService
    summarizer: SummarizationService
    speakers: SpeakerService
    storage: StorageService
    calendar: CalendarService
    bus: EventBus
    jobs: JobManager
    index: VectorIndex
    pairing: PairingService
    users: UserService
    link: LinkService
    rooms_link: RoomsLink
    sync_peers: SyncPeerStore
    active_recordings: dict[str, RecordingSession] = field(default_factory=dict)
    startup_problems: list[str] = field(default_factory=list)  # shown by the app
    starting: set[str] = field(default_factory=set)  # sessions whose recording is starting
    echo: EchoCancelManager = field(default_factory=EchoCancelManager)
    _retention_task: asyncio.Task | None = None
    _digest_task: asyncio.Task | None = None
    _apps_task: asyncio.Task | None = None
    _backup_task: asyncio.Task | None = None
    _idle_task: asyncio.Task | None = None
    _awake_task: asyncio.Task | None = None
    _vault_task: asyncio.Task | None = None
    _media_task: asyncio.Task | None = None
    # Ticks read back from the Obsidian vault (services/vault_sync.py): seconds between passes
    # (0: none; tests drive sync_vault directly) and each note's mtime at the last pass.
    vault_sync_interval: float = 300.0
    vault_seen: dict = field(default_factory=dict)
    # Unused images of the notes are swept at startup and then this often (seconds; 0: never,
    # tests call services/notes_media.py `sweep` directly).
    media_sweep_interval: float = 24 * 3600.0
    _intervals: tuple[float, float] = (6 * 3600, 900)
    capture_apps_now: list = field(default_factory=list)  # last poll, for /api/audio/apps
    live: dict = field(default_factory=dict)  # session id -> running LiveTranscriber
    # session id -> (time.monotonic() last used, voice space, {label: voice embedding}): streamed
    # speakers' voices, so the next part of a meeting gives the same person the same live label.
    # Voices of another space than the live embedder's are dropped.
    live_voices: dict = field(default_factory=dict)
    copilot_notes: dict = field(default_factory=dict)  # session id -> CopilotNotes
    # session id -> the type suggested during its recording (services/type_suggest.py)
    type_suggestions: dict = field(default_factory=dict)
    # Live shared notes (services/shared_notes.py): the open meetings' rooms and fold locks.
    notes_hub: Any = None
    # Guest notes (services/guest_notes.py): the bridges of live rooms and a lock per meeting.
    guest_bridges: Any = None
    # The notes' Summary section follows every write of a summary (services/notes_summary.py):
    # this many seconds after the last one, in a thread. The pending timers by meeting, the
    # running syncs, and the event loop (known from startup; without it nothing is scheduled).
    summary_notes_delay: float = 1.0
    _summary_notes: dict = field(default_factory=dict)
    _summary_syncs: set = field(default_factory=set)
    _loop: Any = None
    # A team server's per-person calendars (calendar_for), by ICS link.
    person_calendars: dict = field(default_factory=dict)
    team_host: TeamHost = field(default_factory=lambda: TeamHost())
    # Where the link sidecar brings tunnelled connections in (services/tunnel_listener.py).
    tunnel: TunnelListener = field(default_factory=lambda: TunnelListener())
    awake: KeepAwake = field(default_factory=lambda: KeepAwake())  # services/awake.py
    app: Any = None  # the FastAPI app, for the team listener (set by api/app.py)
    recovered: list = field(default_factory=list)  # RecoveredRecording, since this start
    # Encryption at rest: where the master key lives, the key once known, and whether the
    # meetings are encrypted but the key is missing (then only the recovery code gets in).
    keystore: Any = None
    master_key: bytes | None = None
    locked: bool = False
    level_tasks: dict[str, asyncio.Task] = field(default_factory=dict)
    http_transport: object | None = None  # tests inject an httpx transport for integrations
    app_watch: Any = None  # api/app_watch.py: the desktop app this backend belongs to
    sync: Any = None  # services/sync_service.py SyncService: library sync with the peers
    share_announce: Any = (
        None  # services/share_announce.py: pokes contacts a shared meeting changed
    )
    share_pull: Any = None  # services/share_pull.py SharePuller: meetings contacts share with us
    share_push: Any = None  # services/share_push.py SharePusher: what I did on them, sent back
    # services/live_publications.py Watcher: republishes followed publications when their
    # meeting changes. Its loop runs only while `live_watcher.interval` > 0 (tests set 0 and tick).
    live_watcher: Any = None
    # services/live_publications.py Bridges: each live hosted publication's room on its host
    # (VERSION, THREADS, META). Inert while `live_bridges.enabled` is off (tests, conftest).
    live_bridges: Any = None
    # services/record_sealer.py RecordSealer: seals a meeting the app changed after it was quiet
    # for a minute. Its loop runs only while `record_sealer.interval` > 0 (tests set 0 and tick).
    record_sealer: Any = None
    person: Any = None  # services/person.py PersonKeys: this person's signing key
    # The main computer this one uses, as the desktop shell said (services/main_computer.py);
    # made on first use when not given.
    main_store: MainComputerStore | None = None
    # services/handoff.py: recordings other computers handed to this one, by hand-off id.
    handoffs: Any = None
    # services/satellite.py: recordings this computer makes for its main computer (streamed
    # there, or waiting in <data_dir>/outbox); made on first use.
    satellite: Any = None
    # services/team_member.py TeamMember: this computer in a team another computer hosts
    # (<data_dir>/team.json), dialed through the link sidecar; set by build().
    team_member: Any = None
    # services/team_move.py TeamMoves: meetings recorded here for that team, moved there once
    # their work is done (<data_dir>/team_moves.json); set by build().
    team_moves: Any = None
    # services/peer_compute.py: transcriptions run here for the paired computers, and the
    # `peer:<id>` LLM providers that reach theirs.
    compute_host: Any = None
    peer_providers: Any = None

    def __post_init__(self) -> None:
        from ..services import peer_compute

        self.summarizer.name_source = self.known_names
        self.compute_host = peer_compute.ComputeHost(self)
        self.peer_providers = peer_compute.PeerProviders(self)
        self.summarizer.peer_source = self.peer_providers
        self.models.remote = lambda ours, sid=None: peer_compute.remote_engine(self, ours, sid)
        self.jobs.share_limit("peer_transcribe", "transcribe")
        self.sessions.type_source = lambda: available_types(self.settings)
        from ..services import meeting_types

        self.sessions.type_context = lambda session: meeting_types.match_context(self, session)
        self.sessions.on_typed = lambda sid: meeting_types.apply_playbook(self, sid)
        self.sessions.is_recording = lambda sid: sid in self.active_recordings
        self.repo.on_new_session = self._new_session
        self.repo.after_summary = self._summary_changed
        self.sessions.before_delete = self._before_meeting_delete
        self.storage.after_erase = self._forget_narrations
        # Edits in the notes' Summary section flow back into the summary from the first fold.
        from ..services import notes_summary

        notes_summary.register()
        self.follow_hosting()

    def follow_hosting(self, *, adopt: bool = False) -> None:
        """New meetings by unrestricted callers belong to the owner while this computer hosts a
        team (`repo.host_owner`), and to nobody otherwise. `adopt`: at startup, also give the
        owner the meetings that came without one (from an older peer); one UPDATE, `shared_from`
        ones left alone. Never raises."""
        owner = self.settings.team_owner_id if hosts_team(self.settings) else ""
        self.repo.host_owner = owner
        if adopt and owner and not self.locked:
            try:
                n = self.repo.adopt_unowned(owner)
                if n:
                    logger.info("Gave %d meetings without an owner to the host's owner", n)
            except Exception:
                logger.warning("Could not adopt meetings without an owner", exc_info=True)

    def on_loop(self, fn, *args) -> bool:
        """Run `fn(*args)` on the event loop: now when one is running here, soon from a worker
        thread (library sync and combining delete meetings in `asyncio.to_thread`). False when
        there is no loop to hand it to (before startup, after shutdown)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is None or loop.is_closed():
                return False
            try:
                loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:  # closed meanwhile
                return False
            return True
        fn(*args)
        return True

    def _summary_changed(self, session_id: str) -> None:
        """The repository wrote a meeting's summary (from any thread): its notes' Summary
        section is synced `summary_notes_delay` s after the last such write. Never blocks."""
        loop = self._loop
        if loop is None or loop.is_closed() or not self.settings.summary_in_notes:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._schedule_summary_notes(session_id)
            return
        try:
            loop.call_soon_threadsafe(self._schedule_summary_notes, session_id)
        except RuntimeError:  # closed meanwhile
            pass

    def _schedule_summary_notes(self, session_id: str) -> None:
        self.cancel_summary_notes(session_id)
        if self._loop is None:  # shut down meanwhile
            return
        self._summary_notes[session_id] = self._loop.call_later(
            self.summary_notes_delay, self._run_summary_notes, session_id
        )

    def cancel_summary_notes(self, session_id: str) -> None:
        """Forget a pending sync (on the loop): the summarize job runs its own."""
        handle = self._summary_notes.pop(session_id, None)
        if handle is not None:
            handle.cancel()

    def _run_summary_notes(self, session_id: str) -> None:
        from ..services import notes_summary

        self._summary_notes.pop(session_id, None)
        task = asyncio.ensure_future(
            asyncio.to_thread(notes_summary.sync, self, session_id, create=False)
        )
        self._summary_syncs.add(task)
        task.add_done_callback(self._summary_syncs.discard)

    def _forget_narrations(self, session_id: str) -> None:
        from ..services import narration

        narration.forget_meeting(self, session_id)

    def _before_meeting_delete(self, session_id: str):
        """Before a meeting is deleted: what to do once it is. Its publications and guest notes
        (`_forget_publications`), then its narrations, which go even when those could not."""
        try:
            publications = self._forget_publications(session_id)
        except Exception:
            logger.warning("Could not prepare %s for deletion", session_id, exc_info=True)
            publications = None

        def after() -> None:
            try:
                if publications is not None:
                    publications()
            finally:
                self._forget_narrations(session_id)

        return after

    def _forget_publications(self, session_id: str):
        from ..services import guest_notes
        from ..services.publishing import forget_session

        afters = [
            after
            for after in (
                forget_session(self, session_id),
                guest_notes.forget_session(self, session_id),
            )
            if after is not None
        ]
        if not afters:
            return None

        def after() -> None:
            for step in afters:
                step()

        return after

    def calendar_for(self, user_id: str) -> CalendarService:
        """Whose calendar: on a team server, a person's own ICS feed (services/prefs.py),
        else the server's."""
        if self.settings.team_mode and user_id:
            from ..services.prefs import get

            url = (get(self, user_id).calendar_ics_url or "").strip()
            if url:
                if url not in self.person_calendars:
                    self.person_calendars[url] = CalendarService(url)
                return self.person_calendars[url]
        return self.calendar

    def _new_session(self, session_id: str, owner_id: str) -> None:
        """A meeting was just created: share it when its owner always shares. Never raises."""
        from ..services.prefs import share_if_wanted

        try:
            share_if_wanted(self, session_id, owner_id)
        except Exception:
            logger.warning("Could not apply sharing preferences to %s", session_id, exc_info=True)

    def known_names(self) -> list[str]:
        """People's names, for redaction before cloud calls."""
        from ..services.people import list_people

        st = self.settings
        return [
            p.name for p in list_people(self.repo, (st.local_speaker_name, st.remote_speaker_name))
        ]

    @property
    def main_computer(self) -> MainComputer | None:
        """The main computer this one uses (url, token, name), or None: this is one."""
        return self.main_computer_store().get()

    def main_computer_store(self) -> MainComputerStore:
        if self.main_store is None:
            self.main_store = MainComputerStore(self.settings.data_dir / "main_computer.json")
        return self.main_store

    @property
    def file_key(self) -> bytes | None:
        """Key for encrypted audio files (None when encryption is off or locked)."""
        from ..storage.crypto import derive

        return derive(self.master_key, "files") if self.master_key else None

    @classmethod
    def build(cls, settings: Settings, keystore: Any = None) -> AppContext:
        from ..storage.crypto import derive, key_check, system_keystore

        settings.data_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":  # recorders (the capture sidecar) log beside the backend's
            from ..audio import coreaudio

            coreaudio.configure(settings.data_dir)
        from ..services.backup import apply_path_rebase, apply_pending_restore

        apply_pending_restore(settings)  # before the database (and its key check) is opened
        bus = EventBus()
        if keystore is None:
            from ..demo import enabled as demo_mode
            from ..storage.crypto import CredentialKeyStore, FileKeyStore

            if demo_mode():
                keystore = FileKeyStore(settings.data_dir / "demo-key")
            elif os.environ.get("MNEMOSYNE_KEY_FILE"):  # a server: systemd credential
                keystore = CredentialKeyStore(Path(os.environ["MNEMOSYNE_KEY_FILE"]))
            else:
                keystore = system_keystore(settings.data_dir)  # the app's keychain on a Mac
        master, locked = None, False
        if settings.encrypt_at_rest:
            master = keystore.get()
            if master is None or key_check(master) != settings.encryption_check:
                logger.warning("Meetings are encrypted and the key is not available: locked")
                master, locked = None, True
        if locked:  # an empty stand-in until the recovery code arrives (see unlock)
            repo = SessionRepository(Path(":memory:"))
        else:
            repo = SessionRepository(settings.db_path, derive(master, "db") if master else None)
            apply_path_rebase(repo, settings)
            import_json_sessions(repo, settings.sessions_dir)
        ctx = cls(
            keystore=keystore,
            master_key=master,
            locked=locked,
            settings=settings,
            repo=repo,
            sessions=SessionService(repo, settings.recordings_dir, bus),
            models=ModelService(settings),
            summarizer=SummarizationService(settings),
            speakers=SpeakerService(repo, settings.speaker_match_threshold),
            storage=StorageService(repo, settings.data_dir, settings.recordings_dir),
            calendar=CalendarService(calendar_source(settings)),
            bus=bus,
            index=VectorIndex(repo, settings),
            pairing=PairingService(settings.data_dir / "paired_devices.json"),
            users=UserService(settings.data_dir / "users.json"),
            link=LinkService(settings.data_dir, 0),  # the port: the tunnel listener's, at start
            rooms_link=_rooms_link(settings),
            sync_peers=SyncPeerStore(settings.data_dir / "sync_peers.json"),
            jobs=JobManager(
                bus,
                concurrency={
                    "transcribe": 1,
                    "summarize": 2,
                    "ask": 2,
                    "digest": 1,
                    "followup": 2,
                    "thread": 2,
                    "import_link": 2,  # downloads (services/media_link.py)
                },
            ),
        )

        def seal_erasure(session_id: str, by: str, reason: str, log) -> None:
            from ..services.records import seal_erasure as seal_the_erasure

            seal_the_erasure(ctx, session_id, by=by, reason=reason, deletion=log)

        # Audio is deleted only after the erasure is sealed (services/records.py seal_erasure).
        ctx.storage.before_erase = seal_erasure
        from ..services.person import PersonKeys

        ctx.person = PersonKeys(
            settings.data_dir, lambda: ctx.master_key, lambda: ctx.settings.encrypt_at_rest
        )
        if not locked:  # while locked, unlock loads it
            try:
                ctx.person.ensure()
            except Exception:
                logger.warning("Could not load the person key", exc_info=True)
        from ..services.sync_service import SyncService

        ctx.sync = SyncService(ctx)  # also names this machine in version vectors
        ctx.follow_hosting(adopt=True)  # strays from an older peer
        from ..services.share_announce import ShareAnnouncer

        ctx.share_announce = ShareAnnouncer(ctx)
        from ..services.share_pull import SharePuller

        ctx.share_pull = SharePuller(ctx)
        from ..services.share_push import SharePusher

        ctx.share_push = SharePusher(ctx)
        from ..services.live_publications import Bridges, Watcher

        ctx.live_watcher = Watcher(ctx)
        ctx.live_bridges = Bridges(ctx)
        from ..services.record_sealer import RecordSealer

        ctx.record_sealer = RecordSealer(ctx)

        # The sidecar's listeners are new each start: dial the sync peers and the contacts'
        # machines again, then pull.
        async def redial() -> None:
            from ..services.contacts import dial_contacts

            await dial_all(ctx.link, ctx.sync_peers)
            await dial_contacts(ctx)  # never raises
            ctx.sync.wake()
            ctx.share_pull.wake()

        ctx.link.on_ready.append(redial)
        from ..services.team_member import TeamMember

        ctx.team_member = TeamMember.build(ctx)
        ctx.link.on_ready.append(ctx.team_member.redial)  # its dial port is new too
        from ..services.team_move import TeamMoves

        ctx.team_moves = TeamMoves(ctx)

        async def kick_moves() -> None:
            """The team may be reachable again: waiting meetings go, once the team's own hook
            (they run side by side) has dialed it, so a move does not dial it a second time."""
            if not ctx.team_moves.store.pending:
                return
            for _ in range(100):
                if ctx.team_member.listen or not ctx.team_member.joined:
                    break
                await asyncio.sleep(0.1)
            ctx.team_moves.kick()

        ctx.link.on_ready.append(kick_moves)
        return ctx

    async def apply_settings(self, settings: Settings) -> None:
        """Swap in new settings and rebuild anything that depends on them."""
        from ..services import supervision

        before = self.settings
        self.settings = settings
        self.follow_hosting()
        if supervision.enabled(settings) and (
            not supervision.enabled(before) or settings.review_phrases != before.review_phrases
        ):
            self.submit_supervision_scan()
        self.summarizer = SummarizationService(settings)
        self.summarizer.name_source = self.known_names
        self.summarizer.peer_source = self.peer_providers
        self.speakers.threshold = settings.speaker_match_threshold
        if (settings.semantic_search, settings.embedding_model) != (
            self.index.enabled,
            self.index.model,
        ):
            await self.index.stop()
            self.index = VectorIndex(self.repo, settings)
            self.index.start(self.bus)
        self.index.include_shared(settings.shared_in_search)  # a rebuilt index has it already
        if calendar_source(settings) != self.calendar.source:
            self.calendar = CalendarService(calendar_source(settings))
        await self.models.apply_settings(settings)
        if (settings.synthesizer, settings.kitten_weights) != (
            before.synthesizer,
            before.kitten_weights,
        ):
            from ..services import narration

            narration.forget_engine(self)  # built from the new choice on the next narration
        await self.apply_remote_access()

    def submit_supervision_scan(self):
        """Every meeting against the current review phrases, as a `supervision_scan` job."""
        import asyncio

        from ..services import supervision

        async def run(job) -> dict:
            job.update("Looking for flagged phrases", progress=0.0)
            return await asyncio.to_thread(
                supervision.scan_all, self, lambda f: job.update(progress=f)
            )

        return self.jobs.submit("supervision_scan", run)

    async def apply_remote_access(self) -> None:
        """Run the link sidecar while remote access is on. It forwards tunnelled connections to
        the tunnel listener, never to the main port: without the listener it is not started
        (fail closed, the reason in its status)."""
        from ..services.link import LinkStatus

        relays = ours.relays(self.settings)
        moved = self.link.active and self.link.port != self.tunnel.port  # the listener restarted
        if self.link.active and (
            not self.settings.remote_access or relays != self.link.relays or moved
        ):
            await self.link.stop()
        self.link.relays = relays
        if self.settings.remote_access and not self.link.active:
            try:
                self.link.port = await self.tunnel.ensure(self.app)
            except RuntimeError as e:
                logger.warning("Remote access not started: %s", e)
                self.link.status = LinkStatus(error=f"remote access could not start: {e}")
                return
            self.link.start()

    async def ensure_rooms(self) -> RoomsLink:
        """Start the guest rooms sidecar if it is not running and wait for its ready line.
        Idempotent. Raises LinkError (services/link.py) when it cannot start. A running sidecar
        keeps the relays it started with."""
        link = self.rooms_link
        if not link.active or link._task.done():
            link.relays = ours.relays(self.settings)
            link.start()
        await link.wait_ready()
        return link

    def busy_sessions(self) -> set[str]:
        """Sessions whose audio must not be touched right now."""
        busy = set(self.active_recordings)
        busy |= {j.session_id for j in self.jobs.list(active_only=True) if j.session_id}
        return busy

    def _retention_pass(self):
        """What the retention pass does: (days, sessions to leave alone), or None when off. Taken
        on the event loop, so the busy set is current when the pass starts."""
        days = self.settings.audio_retention_days
        if days <= 0:
            return None
        from ..services.records import protected_ids

        return days, self.busy_sessions() | protected_ids(self)  # never records or held meetings

    def run_retention(self):
        plan = self._retention_pass()
        return self._retained(self.storage.cleanup(plan[0], busy=plan[1]) if plan else None)

    def _retained(self, result):
        if result is not None and result.sessions:
            logger.info(
                "Retention: removed audio from %d session(s), %d bytes",
                len(result.sessions),
                result.freed_bytes,
            )
            for u in result.sessions:
                self.bus.publish(
                    {"type": "session", "session_id": u.session_id, "status": "audio_deleted"}
                )
        return result

    async def _retention_loop(self, interval_seconds: float) -> None:
        while True:
            try:
                plan = self._retention_pass()
                # In a thread: each deletion seals its erasure first, which hashes the audio.
                self._retained(
                    await asyncio.to_thread(self.storage.cleanup, plan[0], busy=plan[1])
                    if plan
                    else None
                )
            except Exception:
                logger.exception("Audio retention pass failed")
            try:
                from ..services.publishing import sweep_expired

                sweep_expired(self)
            except Exception:
                logger.exception("Removing expired publications failed")
            await asyncio.sleep(interval_seconds)

    def maybe_schedule_digest(self, now: datetime | None = None):
        """Queue this week's digest if the schedule says it is due and none exists yet. On a
        team server, each person's own (their schedule, their meetings and those shared with
        them, saved as theirs); returns the jobs queued."""
        if not self.settings.team_mode:
            return self._schedule_digest(self.settings, now)
        jobs = []
        for user in self.users.list():
            if user.disabled:
                continue
            reset = access.current.set(access.Principal(user.id, user.name, user.role))
            try:
                from ..services.prefs import effective

                if job := self._schedule_digest(effective(self, user.id), now):
                    jobs.append(job)
            finally:
                access.current.reset(reset)
        return jobs

    def _schedule_digest(self, st: Settings, now: datetime | None):
        """As whoever is current (access.py): the jobs it queues and the digests it checks."""
        from ..services.digest_service import due_week, range_label
        from ..services.pipeline import make_digest

        week = due_week(now or datetime.now(), st.digest_weekday, st.digest_hour)
        if week is None or self.repo.has_digest(range_label(*week)):
            return None
        me = access.user_id()
        if any(j.kind == "digest" and j.owner_id == me for j in self.jobs.list(active_only=True)):
            return None
        from ..services import host_scope

        with host_scope.owner_digest(self):  # his digest: vault scope
            due = any(s.summary.strip() for s in self.repo.sessions_between(*week))
        if not due:
            return None
        logger.info("Scheduled digest for %s %s", range_label(*week), me)
        return self.jobs.submit("digest", make_digest(self, *week))

    def poll_capture_apps(self, dump: list | None = None, processes: list | None = None) -> None:
        """Compare the apps capturing audio with the last poll and publish changes.

        `dump` is pw-dump's output (Linux), `processes` the capture sidecar's `apps` (macOS)."""
        from ..audio.streams import capture_apps

        ignore = {x.strip() for x in self.settings.auto_record_ignore_apps.split(",") if x.strip()}
        now = capture_apps(dump, ignore, processes=processes)
        before = {a.app for a in self.capture_apps_now}
        after = {a.app for a in now}
        self.capture_apps_now = now
        for app in sorted(after - before):
            self.bus.publish({"type": "meeting_app", "status": "started", "app": app})
        for app in sorted(before - after):
            self.bus.publish({"type": "meeting_app", "status": "stopped", "app": app})

    async def _apps_loop(self, interval_seconds: float) -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            if self.settings.auto_record == "off":
                self.capture_apps_now = []
                continue
            try:
                if sys.platform == "darwin":
                    from ..audio.coreaudio import capture_processes

                    processes = await asyncio.to_thread(capture_processes)
                    self.poll_capture_apps(processes=processes)
                else:
                    dump = await asyncio.to_thread(_pw_dump)
                    self.poll_capture_apps(dump)
            except Exception as e:
                logger.debug("Capture app poll failed: %s", e)

    async def _digest_loop(self, interval_seconds: float) -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                self.maybe_schedule_digest()
            except Exception:
                logger.exception("Digest schedule check failed")

    async def _media_loop(self, interval_seconds: float) -> None:
        from ..services.notes_media import sweep

        while True:
            try:
                await asyncio.to_thread(sweep, self)
            except Exception:
                logger.exception("Sweeping unused notes images failed")
            await asyncio.sleep(interval_seconds)

    async def _idle_loop(self, interval_seconds: float) -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                busy = self.busy()
                await self.models.unload_if_idle(busy=busy)
                from ..services import narration
                from ..services.local_llm import manager

                await narration.unload_if_idle(self, busy=busy)

                idle = self.settings.unload_models_after_minutes * 60
                if not self.jobs.list(active_only=True):
                    manager(self.settings.models_dir).stop_if_idle(idle)
            except Exception:
                logger.exception("Unloading idle models failed")

    async def _awake_loop(self, interval_seconds: float) -> None:
        from ..services.awake import reason

        while True:
            try:
                self.awake.want(reason(self))
            except Exception:
                logger.exception("Keeping the computer awake failed")
            await asyncio.sleep(interval_seconds)

    def busy(self) -> bool:
        """Recording, or any job running: models may be in use."""
        return bool(self.active_recordings) or bool(self.jobs.list(active_only=True))

    async def _backup_loop(self, interval_seconds: float) -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                self.maybe_back_up()
            except Exception:
                logger.exception("Backup schedule check failed")

    def maybe_back_up(self):
        """Start an automatic backup when one is due, not while recording or backing up."""
        from ..services.backup import due

        if self.active_recordings or any(
            j.kind == "backup" for j in self.jobs.list(active_only=True)
        ):
            return None
        if not due(self.settings):
            return None
        return self.jobs.submit("backup", backup_runner(self, prune_after=True))

    async def _start_satellite(self) -> None:
        """Only when something waits (or a main computer is set): most computers never use it."""
        from ..services import satellite

        if self.main_computer is not None or (self.settings.data_dir / "outbox").is_dir():
            await satellite.service(self).ready()

    async def _try(self, what: str, step) -> None:
        """One startup step: a failure is logged and reported (/api/system), never fatal. The
        app must come up (to record, to show what went wrong) even if a side service cannot."""
        try:
            result = step()
            if asyncio.iscoroutine(result):
                await result
        except Exception as e:
            logger.exception("Startup: %s failed", what)
            self.startup_problems.append(f"{what} failed at startup: {e}")

    async def startup(
        self, retention_interval: float = 6 * 3600, digest_interval: float = 900
    ) -> None:
        from ..config import STARTUP_PROBLEMS
        from ..storage.crypto import clean_scratch

        self.startup_problems[:0] = STARTUP_PROBLEMS
        self._intervals = (retention_interval, digest_interval)
        self._loop = asyncio.get_running_loop()
        await self._try("Cleaning temporary copies", clean_scratch)
        # Also while locked: a paired computer can unlock.
        await self._try("Remote access", self.apply_remote_access)
        if self.settings.share_on_network and self.app is not None:
            await self._try("Sharing on the network", lambda: self.team_host.start(self.app, self))
        if self.locked:
            logger.warning("Waiting for the recovery code before starting")
            return
        await self._start_services()

    async def unlock(self, master: bytes) -> None:
        """The recovery code arrived: keep the key, open the real database, start up."""
        from ..services.backup import apply_path_rebase
        from ..storage.crypto import derive

        self.repo.reopen(self.settings.db_path, derive(master, "db"))
        apply_path_rebase(self.repo, self.settings)  # a restore from another machine
        self.keystore.set(master)
        self.master_key, self.locked = master, False
        self.follow_hosting(adopt=True)
        try:
            self.person.ensure()
        except Exception:
            logger.warning("Could not load the person key", exc_info=True)
        await self._start_services()

    async def _start_services(self) -> None:
        from ..services.recovery import recover_interrupted

        retention_interval, digest_interval = self._intervals
        # A transcription the last backend never finished (killed, crashed): no job runs it
        # now, so the meeting goes back to what it was, transcript or not.
        from ..models.session import SessionStatus

        def reset_transcribing():
            for s in self.sessions.list_sessions():
                if s.status == SessionStatus.TRANSCRIBING and not s.origin:
                    done = SessionStatus.COMPLETED if s.has_transcript else SessionStatus.CREATED
                    self.sessions.set_status(s.id, done)

        await self._try("Resetting unfinished transcriptions", reset_transcribing)
        # First, so retention and the index never see a half-finished recording.
        await self._try("Recovering interrupted recordings", lambda: recover_interrupted(self))
        await self._try("Recordings waiting for the main computer", self._start_satellite)
        if self.team_member is not None and self.team_member.joined:
            await self._try("The team this computer is in", self.team_member.startup)
        if self.team_moves is not None:
            await self._try("Meetings waiting to move to the team", self.team_moves.start)
        if self.settings.echo_cancel:
            await self._try("Echo cancellation", self._start_echo)
        self._retention_task = asyncio.create_task(self._retention_loop(retention_interval))
        self._digest_task = asyncio.create_task(self._digest_loop(digest_interval))
        self.index.start(self.bus)
        self._apps_task = asyncio.create_task(self._apps_loop(5.0))
        self._backup_task = asyncio.create_task(self._backup_loop(3600.0))
        self._idle_task = asyncio.create_task(self._idle_loop(60.0))
        self._awake_task = asyncio.create_task(self._awake_loop(5.0))
        if self.vault_sync_interval > 0:
            from ..services.vault_sync import sync_loop

            self._vault_task = asyncio.create_task(sync_loop(self, self.vault_sync_interval))
        if self.media_sweep_interval > 0:
            self._media_task = asyncio.create_task(self._media_loop(self.media_sweep_interval))
        # Linked tasks that disagree (a tick merged in elsewhere) settle on their head.
        await self._try("Task links", self._reconcile_tasks)
        # Library sync: claim meetings from before it, then pull from the peers and watch.
        await self._try("Library sync", self.sync.start)
        await self._try("Share announcer", self.share_announce.start)
        await self._try("Share pull", self.share_pull.start)
        await self._try("Share push", self.share_push.start)
        # Live guest notes rooms: a bridge for each, joined with the last seq it applied.
        from ..services import guest_notes

        await self._try("Guest notes", lambda: guest_notes.resume(self))
        # Followed publications: a new version by itself when their meeting changes.
        await self._try("Live publications", self.live_watcher.start)
        # Their rooms: a bridge for each live hosted publication recorded here.
        await self._try("Live publication rooms", self.live_bridges.resume)
        # Records: a meeting the app changed is sealed once it has been quiet.
        await self._try("Record sealer", self.record_sealer.start)

    async def _reconcile_tasks(self) -> None:
        from ..services import task_links, task_migration

        try:
            # Once per data dir: link what old summaries left unlinked (it reconciles itself).
            done = await asyncio.to_thread(task_migration.migrate, self)
            if not done.get("skipped") and not done.get("failed"):
                return
            n = await asyncio.to_thread(task_links.reconcile, self)
            if n:
                logger.info("Task links: %d meeting(s) brought in line", n)
        except Exception:
            logger.warning("Task links: reconcile failed", exc_info=True)

    def echo_denoise(self):
        """The noise suppressor the echo canceller should run with: None when it is off, or
        its plugin is not downloaded (turning it on downloads it) or cannot run here."""
        from ..audio import noise_suppression as ns

        if not self.settings.noise_suppression or not ns.supported()[0]:
            return None
        plugin = ns.plugin_path(self.settings.models_dir)
        return ns.Denoise(plugin, self.settings.noise_suppression_db) if plugin else None

    def recording_targets(self) -> dict[str, str]:
        """Nodes our recordings take in place of the chosen device: the noise-suppressed mic is
        recorded from before DeepFilterNet unless `noise_suppression_record` is on."""
        from ..audio import noise_suppression as ns
        from ..audio.echo_cancel import SOURCE_NODE

        if not (self.echo.active and self.echo.raw_source):
            return {}
        # The denoised audio only while DeepFilterNet runs: after a crash it is a copy of the
        # internal source, which survives the next one.
        if self.settings.noise_suppression_record and not self.echo.denoise_error:
            return {}
        return {SOURCE_NODE: ns.RAW_SOURCE_NODE}

    async def _start_echo(self) -> None:
        denoise = self.echo_denoise()
        try:
            status = await self.echo.start(
                self.settings.echo_cancel_mic or None,
                denoise,
                make_default=self.settings.virtual_mic_default,
            )
        except ValueError as e:  # a bad saved mic: fall back to the default source
            logger.warning("%s", e)
            status = await self.echo.start(
                None, denoise, make_default=self.settings.virtual_mic_default
            )
        if not status.active:
            logger.warning("Echo cancellation not started: %s", status.reason)

    async def shutdown(self) -> None:
        from ..services.local_llm import manager

        await self.team_host.stop()
        self.awake.release()

        manager(self.settings.models_dir).stop()  # the built-in model's server, if it runs
        # Recordings still running end here, their files closed properly; the next start
        # recovers them into their meetings (services/recovery.py). Left running, pw-record
        # would outlive the backend and record on with nobody to save it.
        import time

        from ..audio.capture import stop_capture
        from ..services import history

        for session_id, recording in list(self.active_recordings.items()):
            try:
                await stop_capture(recording)
            except Exception:
                logger.exception("Could not stop a recording at shutdown")
            history.log(
                self,
                session_id,
                "recording_stopped",
                recording.part,
                reason="shutdown",
                seconds=round(time.time() - recording.started_at, 1),
            )
        await self.sync.stop()
        if self.share_announce is not None:
            await self.share_announce.stop()
        if self.share_push is not None:
            await self.share_push.stop()
        if self.share_pull is not None:
            await self.share_pull.stop()
        if self.live_watcher is not None:  # before the jobs: it submits publish jobs
            await self.live_watcher.stop()
        if self.record_sealer is not None:
            await self.record_sealer.stop()
        if self.live_bridges is not None:  # the rooms stay on their hosts
            await self.live_bridges.shutdown()
        if self.team_member is not None:  # before the sidecar stops: hang up on the team
            await self.team_member.shutdown()
        await self.link.stop()
        await self.tunnel.stop()
        await self.rooms_link.stop()
        await self.index.stop()
        for task in (
            self._retention_task,
            self._digest_task,
            self._apps_task,
            self._backup_task,
            self._idle_task,
            self._awake_task,
            self._vault_task,
            self._media_task,
        ):
            if task is not None:
                task.cancel()
        await self.echo.stop()
        if self.satellite is not None:  # a recording for the main computer waits in the outbox
            await self.satellite.shutdown()
        if self.team_moves is not None:  # before the jobs: a move may be waiting on one
            await self.team_moves.stop()
        await self.jobs.shutdown()
        await self.models.unload()
        from ..services import narration

        await narration.unload(self)
        from ..services import guest_notes, shared_notes

        self._loop = None  # nothing is scheduled any more
        for session_id in list(self._summary_notes):
            self.cancel_summary_notes(session_id)
        if self._summary_syncs:  # before the database closes
            await asyncio.gather(*self._summary_syncs, return_exceptions=True)
        await guest_notes.shutdown(self)  # before the notes hub: its bridges detach from it
        await shared_notes.shutdown(self)
        self.repo.close()


def backup_runner(app: AppContext, prune_after: bool = False):
    """Job runner: write a backup (services/backup.py), then drop the oldest beyond the limit."""
    from ..services.backup import create_backup, prune

    async def run(ctx) -> dict:
        ctx.update("Backing up", progress=0.0)
        loop = asyncio.get_running_loop()
        last = [-1.0]

        def progress(frac: float) -> None:  # from the backup thread; whole percents only
            if frac - last[0] >= 0.01:
                last[0] = frac
                loop.call_soon_threadsafe(ctx.update, None, round(min(frac, 0.99), 2))

        info = await asyncio.to_thread(create_backup, app, progress)
        removed = prune(app.settings) if prune_after else []
        return {**info.model_dump(mode="json"), "removed": removed}

    return run


def _pw_dump() -> list:
    import json
    import subprocess

    out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5, check=True)
    return json.loads(out.stdout)


def _rooms_link(settings: Settings) -> RoomsLink:
    """The guest rooms sidecar (not started): it serves the same guest page and viewer builds
    the backend serves on /n/ and /p/."""
    from .routes.publishing import GUEST_DIR, VIEWER_DIR  # routes import this module

    return RoomsLink(settings.data_dir, GUEST_DIR, VIEWER_DIR)


async def ensure_rooms(ctx: AppContext) -> RoomsLink:
    """Start the guest rooms sidecar on demand (AppContext.ensure_rooms)."""
    return await ctx.ensure_rooms()


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def get_ws_ctx(ws: WebSocket) -> AppContext:
    return ws.app.state.ctx
