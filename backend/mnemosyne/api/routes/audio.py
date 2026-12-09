"""Audio recording endpoints."""

import asyncio
import json
import logging
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import Field

from ...audio.capture import (
    is_browser,
    label_of,
    list_devices,
    source_of,
    start_browser_recording,
    start_recording,
    stop_capture,
    stop_recording,
)
from ...audio.health import CaptureHealth
from ...audio.levels import Level, SelfTestResult, sample_level, self_test
from ...audio.mixer import mix_audio_files
from ...audio.silence_watch import SilenceWatch, wall_clock_stop
from ...audio.streams import CaptureApp
from ...models.base import ApiModel
from ...models.session import (
    DEFAULT_SESSION_NAME,
    CopilotNotes,
    Recording,
    Session,
    SessionStatus,
)
from ...models.transcript import TranscriptSegment
from ...services import guest_notes, history
from ...services.copilot import copilot_runner
from ...services.encryption import seal_session_audio
from ...services.origin import audio_elsewhere, is_foreign, origin_name, require_local_audio
from ...services.parts import add_part, next_part, part_start, recording_clock
from ...services.pipeline import live_transcribe, transcribe_session
from ...services.recovery import write_manifest
from ...storage.crypto import EncryptedFile, is_encrypted
from ..context import AppContext, get_ctx

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/audio", tags=["audio"])


# How the people in a recording agreed to it (require_consent): everyone on the call was told
# and agreed; everyone in the room was told; only the one recording, where the law allows.
Consent = Literal["all_parties", "in_person", "one_party"]


class StartRecordingRequest(ApiModel):
    device_ids: list[int]
    session_id: str | None = None  # Existing session ID, or create new
    consent: Consent | None = None
    # Recorded here for the team this computer is in: the meeting moves there once its work is
    # done (services/team_move.py). Nothing else about the recording changes.
    for_team: bool = False


class StartBrowserRecordingRequest(ApiModel):
    """Record from the browser that asks (a team server): it sends each source's audio to
    /api/record/{recording_id}/{source} (api/routes/record.py)."""

    sources: list[Literal["mic", "system"]]  # system: the call's audio, shared by the browser
    sample_rate: int = 48000  # of the 16-bit mono PCM it will send
    session_id: str | None = None
    labels: dict[str, str] = {}  # what the browser calls each source ("MacBook microphone")
    consent: Consent | None = None


BROWSER_GONE_SECONDS = 600.0  # a browser recording nobody sends audio to is stopped after this


def _devices() -> dict:
    return {d.id: d for d in list_devices()}


class PartClock(ApiModel):
    """Where a recording in progress is on its meeting's timeline (services/parts.py
    `recording_clock`): time chips in the notes are (part, seconds since `started_at`)."""

    part: int  # the part it records into (a capture restart is a new part)
    offset: float  # where that part starts on the meeting's joined timeline (seconds)
    started_at: str  # when capture of this part started (UTC ISO)


class StartRecordingResponse(ApiModel):
    session_id: str
    recording_id: str
    live_job_id: str | None = None
    message: str
    clock: PartClock | None = None


class StopRecordingRequest(ApiModel):
    transcribe: bool | None = None  # None = follow settings.auto_transcribe


class StopRecordingResponse(ApiModel):
    session: Session
    # Stop: the `finish` job (encode, mix, then transcribe when will_transcribe).
    # Import: the transcription job, if any.
    job_id: str | None
    will_transcribe: bool = False
    message: str


async def _stream_levels(ctx: AppContext, session_id: str, recording, interval: float = 0.25):
    """Publish per-device input levels while a recording runs (for the UI meters)."""
    from ...audio.levels import level_of
    from ...transcription.live import WavTail

    tails = {p.device_id: WavTail(p.output_path) for p in recording.processes}
    ids = [p.device_id for p in recording.processes]
    health = CaptureHealth({d: recording.labels.get(d, str(d)) for d in ids})
    browser = is_browser(recording)
    watch_zeros = await _watch_exact_zeros(recording)
    silence = recording.silence = SilenceWatch(ctx.settings.auto_stop_silence_minutes)
    last_audio = time.monotonic()
    try:
        while True:
            await asyncio.sleep(interval)
            levels = {}
            for proc in recording.processes:
                try:
                    pcm = tails[proc.device_id].read_new()
                    levels[str(proc.device_id)] = level_of(pcm).model_dump()
                    if pcm.size:
                        last_audio = time.monotonic()
                    silence.feed(proc.device_id, pcm, tails[proc.device_id].sample_rate)
                except Exception:
                    pcm = None
                exited = recording.is_recording and proc.process.returncode is not None
                change = health.update(proc.device_id, 0 if pcm is None else pcm.size, exited)
                if change is not None:
                    _report_health(ctx, session_id, recording, health, change)
                if proc.device_id in watch_zeros and pcm is not None and pcm.size:
                    rate = tails[proc.device_id].sample_rate or 1
                    change = health.observe_silence(
                        proc.device_id, pcm.size / rate, not bool(pcm.any())
                    )
                    if change is not None:
                        _report_health(ctx, session_id, recording, health, change)
            if levels:
                ctx.bus.publish({"type": "levels", "session_id": session_id, "levels": levels})
            if await _judge_silence(ctx, session_id, recording):
                return
            if browser and time.monotonic() - last_audio > BROWSER_GONE_SECONDS:
                # The browser was closed without Stop (or lost its network for good): save
                # what it sent instead of recording nothing forever.
                if ctx.active_recordings.get(session_id) is recording:
                    logger.warning("Session %s: no audio from the browser; stopping", session_id)
                    asyncio.create_task(stop_active(ctx, session_id, reason="browser_gone"))
                return
    except asyncio.CancelledError:
        pass


async def _judge_silence(ctx: AppContext, session_id: str, recording) -> bool:
    """Warn, clear the warning, or stop the recording for silence (audio/silence_watch.py).
    True when it is being stopped."""
    try:
        verdict = await recording.silence.check()
    except Exception:
        logger.exception("Session %s: speech detection failed; not stopping on silence", session_id)
        recording.silence.unavailable = True
        verdict = None
    if verdict is None:
        return False
    minutes = round(verdict.silent_seconds / 60)
    if verdict.action == "warn":
        recording.silence_stop_at = wall_clock_stop(verdict)
        logger.info("Session %s: no speech for %d minutes; stopping soon", session_id, minutes)
        history.log(ctx, session_id, "silence_warning", recording.part, minutes=minutes)
        ctx.bus.publish(
            {
                "type": "silence_warning",
                "session_id": session_id,
                "minutes": minutes,
                "stop_at": recording.silence_stop_at,
            }
        )
        return False
    if verdict.action == "clear":
        recording.silence_stop_at = None
        ctx.bus.publish({"type": "silence_cleared", "session_id": session_id, "kept": False})
        return False
    if ctx.active_recordings.get(session_id) is not recording or not recording.is_recording:
        return True
    recording.keep_seconds = recording.silence.keep_seconds()
    logger.warning(
        "Session %s: no speech for %d minutes; stopping, keeping the first %.0f s",
        session_id,
        minutes,
        recording.keep_seconds,
    )
    asyncio.create_task(stop_active(ctx, session_id, reason="silence"))
    return True


async def _watch_exact_zeros(recording) -> set[int]:
    """Sources whose exact digital silence means a denied permission: macOS system audio."""
    if sys.platform != "darwin" or is_browser(recording):
        return set()
    try:
        devices = await asyncio.to_thread(_devices)
    except Exception:
        devices = {}
    return {p.device_id for p in recording.processes if source_of(p, devices) == "system"}


def _report_health(ctx: AppContext, session_id: str, recording, health, change) -> None:
    recording.problems = health.problems()
    log = logger.info if change.state == "ok" else logger.warning
    log("Session %s: %s", session_id, change.message)
    history.log(
        ctx,
        session_id,
        "capture_ok" if change.state == "ok" else "capture_problem",
        recording.part,
        device=recording.labels.get(change.device_id, str(change.device_id)),
        state=change.state,
        message=change.message,
    )
    ctx.bus.publish(
        {
            "type": "capture_health",
            "session_id": session_id,
            "device_id": change.device_id,
            "state": change.state,
            "message": change.message,
        }
    )


async def _apply_calendar(ctx: AppContext, session: Session) -> Session:
    """Name an untitled session after the meeting in progress and keep its attendees.
    Calendar problems never block recording."""
    if session.origin:  # the computer that recorded it named it
        return session
    calendar = ctx.calendar_for(session.owner_id)  # the recorder's on a team server
    if not (calendar.configured and ctx.settings.calendar_auto_name):
        return session
    if session.name != DEFAULT_SESSION_NAME:
        return session
    try:
        # A stale copy of the feed is fine for "what is on now"; never wait for the network.
        event = await asyncio.wait_for(calendar.current(stale_ok=True), timeout=5)
    except Exception:
        logger.warning("Calendar lookup failed at recording start", exc_info=True)
        return session
    if event is None:
        return session
    from ...models.session import AgendaItem
    from ...services.calendar_service import agenda_from_description
    from ...services.meeting_types import series_of

    fields: dict = {"attendees": event.attendees, "series": series_of(event.uid)}
    if not session.agenda and (points := agenda_from_description(event.description)):
        fields["agenda"] = [AgendaItem(text=p) for p in points]
    ctx.repo.update_fields(session.id, **fields)
    ctx.repo.set_attendee_emails(session.id, event.attendee_emails)
    from ...services.sharing import share_with_invitees

    share_with_invitees(ctx, session.id)
    from ...services.assets import attach_calendar_links

    attach_calendar_links(ctx, session.id, event.description)
    return ctx.sessions.rename_session(session.id, event.title) or session


@router.post("/start", response_model=StartRecordingResponse)
async def start(request: StartRecordingRequest, ctx: AppContext = Depends(get_ctx)):
    if not request.device_ids:
        raise HTTPException(status_code=400, detail="No devices selected")
    if request.for_team:
        _check_for_team(ctx, request.session_id)
    started = await _start(
        ctx,
        request.session_id,
        lambda session: begin_recording(ctx, session, request.device_ids),
        request.consent,
    )
    if request.for_team:
        _queue_for_team(ctx, started.session_id)
    return started


def _check_for_team(ctx: AppContext, session_id: str | None) -> None:
    """Before anything is recorded or imported for the team: this computer is in one and the
    meeting (when it exists) may go there (services/team_move.py)."""
    moves = ctx.team_moves
    reason = moves.not_joined()
    if reason is None and session_id:
        session = ctx.sessions.get_session(session_id)
        reason = moves.refusal(session) if session is not None else None
    if reason:
        raise HTTPException(status_code=409, detail=reason)


def _queue_for_team(ctx: AppContext, session_id: str) -> None:
    from ...services.team_move import MoveError

    try:
        ctx.team_moves.queue(session_id)
    except MoveError as e:  # checked before: only a team left meanwhile
        logger.warning("Meeting %s not marked for the team: %s", session_id, e.detail)


@router.post("/start-browser", response_model=StartRecordingResponse)
async def start_browser(
    request: StartBrowserRecordingRequest, http: Request, ctx: AppContext = Depends(get_ctx)
):
    # A paired computer streaming its recording here (the next "uses my main computer" task):
    # its device id goes into the history, so only it may hand the complete audio over later
    # (api/routes/handoff.py).
    by_device = (http.scope.get("state") or {}).get("device_id")
    if not request.sources:
        raise HTTPException(
            status_code=400, detail="Nothing to record: no microphone or call audio"
        )
    if not 8000 <= request.sample_rate <= 96000:
        raise HTTPException(status_code=400, detail="Unsupported sample rate")
    return await _start(
        ctx,
        request.session_id,
        lambda session: begin_recording(ctx, session, [], browser=request, by_device=by_device),
        request.consent,
    )


def consent_required(ctx: AppContext) -> bool:
    return ctx.settings.require_consent


def log_consent(ctx: AppContext, session_id: str, consent: str, part: int | None = None) -> None:
    """How the people in a meeting agreed to be recorded, in its history (and so in its record,
    and wherever the meeting travels)."""
    from ... import access

    who = access.principal()
    history.log(ctx, session_id, "consent", part, consent=consent, by=who.name if who else "")


async def _start(
    ctx: AppContext, session_id: str | None, begin, consent: str | None = None
) -> StartRecordingResponse:
    if consent is None and consent_required(ctx):
        raise HTTPException(
            status_code=400, detail="Say how the people in this meeting agreed to be recorded"
        )
    if session_id:
        session = ctx.sessions.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        require_local_audio(ctx, session)  # recorded elsewhere: its audio is not here
    else:
        session = ctx.sessions.create_session()

    session = await _apply_calendar(ctx, session)

    if session.id in ctx.active_recordings or session.id in ctx.starting:
        raise HTTPException(status_code=409, detail="Session is already recording")
    ctx.starting.add(session.id)  # before any await: a second start is refused
    try:
        # The previous recording of this meeting may still be saving: its part must be in
        # the meeting before the next one is numbered and joined after it.
        for job in ctx.jobs.list(session_id=session.id, active_only=True):
            if job.kind in ("finish", "recover", "combine"):
                await ctx.jobs.wait(job.id)
        session = ctx.sessions.get_session(session.id) or session
        await _save_pending(ctx, session)
        session = ctx.sessions.get_session(session.id) or session
        started = await begin(session)
        if consent is not None:
            recording = ctx.active_recordings.get(session.id)
            log_consent(ctx, session.id, consent, recording.part if recording else None)
        return started
    finally:
        ctx.starting.discard(session.id)


async def _save_pending(ctx: AppContext, session: Session) -> None:
    """A recording of this meeting whose save failed is saved now (recovery), before another
    part is added after it; if it still cannot be, refuse rather than record over its place."""
    from ...services.recovery import pending_recordings, recover_session

    folder = ctx.settings.recordings_dir / session.id
    if not folder.is_dir() or not pending_recordings(folder, session):
        return
    job = ctx.jobs.submit("recover", recover_session(ctx, session.id), session.id)
    done = await ctx.jobs.wait(job.id)
    if done is not None and done.status != "completed":
        raise HTTPException(
            status_code=409,
            detail="The last recording of this meeting could not be saved "
            f"({done.error}); record into a new meeting",
        )


async def begin_recording(
    ctx: AppContext,
    session: Session,
    device_ids: list[int],
    keep_notes: bool = False,
    browser: StartBrowserRecordingRequest | None = None,
    by_device: str | None = None,
) -> StartRecordingResponse:
    output_dir = ctx.settings.recordings_dir / session.id
    if browser is not None:
        recording = await asyncio.to_thread(
            start_browser_recording,
            browser.sources,
            output_dir,
            browser.sample_rate,
            browser.labels,
        )
    else:
        device_ids = await _apply_echo_config(ctx, device_ids)
        try:
            recording = await start_recording(
                device_ids, output_dir, targets=ctx.recording_targets()
            )
        except (RuntimeError, FileNotFoundError) as e:
            raise HTTPException(status_code=503, detail=f"Could not start recording: {e}") from e
    if not recording.processes:
        raise HTTPException(status_code=400, detail="None of the selected devices could be opened")
    # Recording again into a meeting that has audio adds a part; nothing is replaced. A part
    # whose save failed (waiting for recovery) keeps its number.
    from ...services.recovery import pending_parts

    taken = pending_parts(ctx.settings.recordings_dir / session.id, session)
    recording.part = max(next_part(session), max(taken, default=-1) + 1)
    # The part clock (time chips, guests' META): where this part will start on the timeline.
    recording.clock_start = await part_start(ctx, session, recording.part)
    try:
        devices = {} if is_browser(recording) else await asyncio.to_thread(_devices)
    except Exception:
        devices = {}
    for proc in recording.processes:
        if (device := devices.get(proc.device_id)) is not None:
            recording.node_names[proc.device_id] = device.name
        if proc.source is not None or device is not None:
            recording.labels[proc.device_id] = label_of(proc, devices)
    try:
        write_manifest(recording, devices)
    except Exception:  # recovery then falls back to one "mic" track per file
        logger.warning("Could not write the recording manifest", exc_info=True)
    ctx.active_recordings[session.id] = recording
    ctx.sessions.set_status(session.id, SessionStatus.RECORDING)
    history.log(
        ctx,
        session.id,
        "recording_started",
        recording.part,
        devices=[recording.labels.get(p.device_id, str(p.device_id)) for p in recording.processes],
        restart=keep_notes,
        **({"by_device": by_device} if by_device else {}),
    )
    guest_notes.recording_started(ctx, session.id)  # a pending automatic end of a live room is off
    ctx.level_tasks[session.id] = asyncio.create_task(_stream_levels(ctx, session.id, recording))

    live_job_id = None
    if ctx.settings.live_transcription:
        job = ctx.jobs.submit("live", live_transcribe(ctx, session.id, recording), session.id)
        live_job_id = job.id
        if ctx.settings.copilot:
            if not keep_notes:  # a new recording; a restarted capture carries on
                old = ctx.copilot_notes.pop(session.id, None)
                if old is None:
                    stored = ctx.sessions.get_session(session.id)
                    old = stored.copilot_notes if stored else None
                # What the copilot added to the meeting's notes stays known, or the next
                # notes would add it all again (services/copilot_notes.py).
                kept = CopilotNotes(session_id=session.id, added=old.added) if old else None
                ctx.repo.update_fields(
                    session.id, copilot_notes=kept if kept and kept.added else None
                )
            ctx.jobs.submit("copilot", copilot_runner(ctx, session.id), session.id)
        from ...services.type_suggest import suggest_runner, wanted

        if not keep_notes and wanted(ctx, session.id):  # "This looks like a 1:1"
            ctx.type_suggestions.pop(session.id, None)
            ctx.jobs.submit("type_suggest", suggest_runner(ctx, session.id), session.id)

    return StartRecordingResponse(
        session_id=session.id,
        recording_id=recording.session_id,
        live_job_id=live_job_id,
        message=f"Recording started from {len(recording.processes)} device(s)",
        clock=recording_clock(ctx, session.id),
    )


@router.post("/stop/{session_id}", response_model=StopRecordingResponse)
async def stop(
    session_id: str,
    request: StopRecordingRequest | None = None,
    ctx: AppContext = Depends(get_ctx),
):
    """Stop capturing at once and answer; a `finish` job then encodes each source, mixes,
    seals and (by default) queues transcription. Encoding a long meeting takes a while (about
    18 s for 30 minutes), and the UI should not wait for it."""
    recording = ctx.active_recordings.get(session_id)
    if recording is None or not recording.is_recording or not _sees(ctx, session_id):
        raise HTTPException(status_code=404, detail="No active recording for this session")
    ctx.repo._check_write(session_id)  # reading the meeting is not enough to control its recording
    transcribe = request.transcribe if request is not None else None
    job, want_transcribe = await stop_active(ctx, session_id, transcribe)
    return StopRecordingResponse(
        session=ctx.sessions.get_session(session_id),
        job_id=job.id,
        will_transcribe=want_transcribe,
        message="Recording stopped; saving it",
    )


async def stop_active(
    ctx: AppContext, session_id: str, transcribe: bool | None = None, reason: str = "stop"
):
    """Stop an active recording now and queue its `finish` job. Returns (job, will_transcribe).
    Also used when the app went away and nobody came back for the recording (api/app_watch.py).
    `reason` goes into the meeting's history: stop, capture_restart, app_gone, browser_gone,
    silence (then `recording.keep_seconds` cuts the silent tail when it is encoded)."""
    # Taken before the first await: a second stop (tray and window at once) finds nothing.
    recording = ctx.active_recordings.pop(session_id)
    await stop_capture(recording)
    history.log(
        ctx,
        session_id,
        "recording_stopped",
        recording.part,
        reason=reason,
        seconds=round(time.time() - recording.started_at, 1),
        **({"kept_seconds": round(recording.keep_seconds, 1)} if recording.keep_seconds else {}),
    )
    guest_notes.recording_stopped(ctx, session_id)  # a live guest room ends some hours later
    task = ctx.level_tasks.pop(session_id, None)
    if task is not None:
        task.cancel()
    ctx.sessions.set_status(session_id, SessionStatus.ENCODING)

    want_transcribe = ctx.settings.auto_transcribe if transcribe is None else transcribe
    job = ctx.jobs.submit(
        "finish", _finish_recording(ctx, session_id, recording, want_transcribe), session_id
    )
    # A window showing this recording that did not stop it itself (silence, a browser gone,
    # another window or the tray) stops showing it.
    ctx.bus.publish(
        {
            "type": "recording_stopped",
            "session_id": session_id,
            "reason": reason,
            "job_id": job.id,
            "will_transcribe": want_transcribe,
        }
    )
    return job, want_transcribe


def _finish_recording(ctx: AppContext, session_id: str, recording, want_transcribe: bool):
    """Job runner: the slow part of stopping a recording."""

    async def run(job) -> dict:
        try:
            return await save(job)
        except Exception as e:
            history.log(ctx, session_id, "save_failed", recording.part, error=str(e))
            raise

    async def save(job) -> dict:
        # Live transcription reads the WAVs and makes a last pass: let it finish before the
        # encoder replaces them.
        for other in ctx.jobs.list(session_id=session_id, active_only=True):
            if other.kind in ("live", "copilot"):
                await ctx.jobs.cancel(other.id)

        job.update("Encoding the recording", progress=0.1)
        try:
            devices = {} if is_browser(recording) else await asyncio.to_thread(_devices)
        except Exception:
            devices = {}
        files = await stop_recording(recording)
        pairs = [
            (proc, path) for proc, path in zip(recording.processes, files, strict=False) if path
        ]
        individual_files = [path for _, path in pairs]
        if not individual_files:
            ctx.sessions.set_status(session_id, SessionStatus.ERROR)
            raise RuntimeError("Recording produced no audio")
        recordings: list[Recording] = []
        for proc, path in pairs:
            recordings.append(
                Recording(
                    source=source_of(proc, devices),
                    device_id=proc.device_id,
                    device_name=label_of(proc, devices),
                    path=str(path),
                )
            )

        job.update("Mixing the sources", progress=0.6)
        mixed_path = await asyncio.to_thread(
            mix_audio_files,
            individual_files,
            recording.output_dir / f"{recording.session_id}_mixed.ogg",
        )
        had_transcript = bool(ctx.sessions.get_session(session_id).transcript)
        if recording.part:
            job.update("Adding it to the meeting", progress=0.75)
        seconds = await asyncio.to_thread(history.measure, Path(recordings[0].path), None)
        offset = await add_part(ctx, session_id, recording.part, recordings, mixed_path)
        history.log(
            ctx,
            session_id,
            "part_saved",
            recordings[0].part,
            offset=round(offset, 1),
            seconds=round(seconds, 1) if seconds is not None else None,
            sources=[r.device_name for r in recordings],
        )
        job.update("Saving", progress=0.9)
        await asyncio.to_thread(seal_session_audio, ctx, session_id)
        ctx.sessions.set_status(session_id, SessionStatus.CREATED)
        from ...services.recovery import manifest_path

        manifest_path(recording).unlink(missing_ok=True)  # saved: nothing left to recover

        transcribe_job = None
        if want_transcribe:
            # A later part of a transcribed meeting: transcribe only the new part.
            parts = [recording.part] if recording.part and had_transcript else None
            transcribe_job = ctx.jobs.submit(
                "transcribe", transcribe_session(ctx, session_id, parts), session_id
            ).id
        return {"sources": len(individual_files), "transcribe_job_id": transcribe_job}

    return run


@router.post("/restart/{session_id}", response_model=StartRecordingResponse)
async def restart(session_id: str, ctx: AppContext = Depends(get_ctx)):
    """Capture failed partway (a recorder stopped, or a source went quiet: audio/health.py).
    Save what was recorded and go on recording into the same meeting as its next part, from
    the same devices, found again by name (a recreated node has a new id)."""
    recording = ctx.active_recordings.get(session_id)
    if recording is None or not recording.is_recording or not _sees(ctx, session_id):
        raise HTTPException(status_code=404, detail="No active recording for this session")
    ctx.repo._check_write(session_id)  # reading the meeting is not enough to control its recording
    if is_browser(recording):
        raise HTTPException(
            status_code=400, detail="A browser recording reconnects from the browser"
        )
    ids = [p.device_id for p in recording.processes]
    names = dict(recording.node_names)
    job, _ = await stop_active(ctx, session_id, transcribe=False, reason="capture_restart")
    saved = await ctx.jobs.wait(job.id)  # the next part starts where this one ends
    if saved is not None and saved.status != "completed":
        logger.warning("Session %s: saving before the restart failed: %s", session_id, saved.error)
    if ctx.settings.echo_cancel and not ctx.echo.active:  # it may be what went away
        try:
            await ctx.echo.start(
                _wanted_mic(ctx), ctx.echo_denoise(), make_default=ctx.settings.virtual_mic_default
            )
        except Exception as e:
            logger.warning("Echo canceller not restarted: %s", e)
    try:
        present = await asyncio.to_thread(list_devices)
    except Exception:
        present = []
    by_name = {d.name: d.id for d in present}
    ids = [by_name.get(names.get(i, ""), i) for i in ids]
    if present:
        ids = [i for i in ids if i in {d.id for d in present}]
    if not ids:
        raise HTTPException(status_code=400, detail="None of the recording's devices is there")
    session = ctx.sessions.get_session(session_id)
    return await begin_recording(ctx, session, ids, keep_notes=True)


class RecordingStatus(ApiModel):
    session_id: str
    is_recording: bool
    exists: bool
    device_count: int | None = None


class LiveSegment(ApiModel):
    source: str
    segment: TranscriptSegment


class ActiveRecording(ApiModel):
    """A recording in progress, so a UI that (re)connects can show it: after the app was
    restarted, the backend may still be recording (api/app_watch.py)."""

    session_id: str
    started_at: float  # unix time
    device_ids: list[int]
    part: int
    live: bool  # live transcription is running
    live_segments: list[LiveSegment] = []  # the live transcript so far
    problems: dict[str, str] = {}  # device id -> "stopped" | "stalled" | "silent" (audio/health.py)
    clock: PartClock | None = None
    # No speech for a while: the recording stops at this unix time unless someone speaks or it
    # is kept (POST /api/audio/keep/{id}). None while not warned.
    silence_stop_at: float | None = None


def _sees(ctx: AppContext, session_id: str) -> bool:
    """May the caller read this recording's meeting (the repository's read rule)? A recording
    is as private as its meeting: its live transcript most of all."""
    return ctx.repo.read_scope().everything or ctx.repo.exists(session_id)


@router.get("/active", response_model=list[ActiveRecording])
async def active(ctx: AppContext = Depends(get_ctx)):
    out = []
    for session_id, recording in ctx.active_recordings.items():
        if not recording.is_recording or not _sees(ctx, session_id):
            continue
        live = ctx.live.get(session_id)
        segments = (
            [
                LiveSegment(source=kind, segment=seg)
                for seg, kind in zip(live.committed, live.committed_kind, strict=False)
            ]
            if live is not None
            else []
        )
        out.append(
            ActiveRecording(
                session_id=session_id,
                started_at=recording.started_at,
                device_ids=[p.device_id for p in recording.processes],
                part=recording.part,
                live=live is not None,
                live_segments=segments,
                problems={str(d): state for d, state in recording.problems.items()},
                clock=recording_clock(ctx, session_id),
                silence_stop_at=recording.silence_stop_at,
            )
        )
    return out


class KeepRecordingResponse(ApiModel):
    session_id: str
    kept: bool


@router.post("/keep/{session_id}", response_model=KeepRecordingResponse)
async def keep_recording(session_id: str, ctx: AppContext = Depends(get_ctx)):
    """Keep recording: no stop for silence for the rest of this recording."""
    recording = ctx.active_recordings.get(session_id)
    if recording is None or not recording.is_recording or not _sees(ctx, session_id):
        raise HTTPException(status_code=404, detail="No active recording for this session")
    ctx.repo._check_write(session_id)
    if recording.silence is not None:
        recording.silence.keep()
    was_warned = recording.silence_stop_at is not None
    recording.silence_stop_at = None
    history.log(ctx, session_id, "silence_kept", recording.part, warned=was_warned)
    ctx.bus.publish({"type": "silence_cleared", "session_id": session_id, "kept": True})
    return KeepRecordingResponse(session_id=session_id, kept=True)


@router.get("/status/{session_id}", response_model=RecordingStatus)
async def status(session_id: str, ctx: AppContext = Depends(get_ctx)):
    recording = ctx.active_recordings.get(session_id)
    if recording is None or not _sees(ctx, session_id):
        return {"session_id": session_id, "is_recording": False, "exists": False}
    return {
        "session_id": session_id,
        "is_recording": recording.is_recording,
        "exists": True,
        "device_count": len(recording.processes),
    }


# ---- playback + import -------------------------------------------------------

_MEDIA_TYPES = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
}


def encrypted_response(request: Request, path: Path, key: bytes | None, filename: str) -> Response:
    """Serve an encrypted file's plaintext, honouring Range requests (the player seeks).
    Open-ended ranges get at most 4 MiB at a time."""
    if key is None:
        raise HTTPException(status_code=423, detail="Meetings are encrypted and locked")
    f = EncryptedFile(path, key)
    media = _MEDIA_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")
    headers = {"accept-ranges": "bytes", "content-disposition": f'inline; filename="{filename}"'}
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (request.headers.get("range") or "").strip())
    if m and (m.group(1) or m.group(2)):
        first, last = m.groups()
        if first:
            start = int(first)
            end = int(last) if last else min(f.size - 1, start + 4 * 1024 * 1024 - 1)
        else:  # the last N bytes
            start, end = max(0, f.size - int(last)), f.size - 1
        end = min(end, f.size - 1)
        if start > end:
            return Response(status_code=416, headers={"content-range": f"bytes */{f.size}"})
        headers["content-range"] = f"bytes {start}-{end}/{f.size}"
        return Response(f.read(start, end + 1), 206, media_type=media, headers=headers)
    return Response(f.read(), media_type=media, headers=headers)


PROXY_HEADERS = ("content-type", "content-length", "content-range", "accept-ranges")
PROXY_CONNECT_TIMEOUT = 3.0


async def _proxy_audio(ctx: AppContext, session: Session, request: Request, recording: str | None):
    """A meeting recorded on another computer: stream its audio from there (ranges included)
    when it answers, else say where the audio is."""
    import httpx

    from ...services.sync_peers import ensure_dialed

    peer = ctx.sync_peers.get(session.origin)
    if peer is None:
        raise HTTPException(409, audio_elsewhere(ctx, session))
    offline = HTTPException(409, f"{audio_elsewhere(ctx, session)}, which is offline")
    try:
        await ensure_dialed(ctx.link, ctx.sync_peers, peer)
        peer = ctx.sync_peers.get(peer.id) or peer
    except Exception:
        logger.info("Audio of %s: %s cannot be dialed", session.id, origin_name(ctx, session))
        raise offline from None
    client = ctx.sync.client_for(peer)
    headers = {"Range": request.headers["range"]} if "range" in request.headers else {}
    params = {"recording": recording} if recording else None
    try:
        req = client.build_request(
            "GET",
            f"/api/audio/file/{session.id}",
            params=params,
            headers=headers,
            timeout=httpx.Timeout(60.0, connect=PROXY_CONNECT_TIMEOUT),
        )
        resp = await client.send(req, stream=True)
    except (httpx.HTTPError, OSError):
        await client.aclose()
        raise offline from None
    if resp.status_code >= 400:
        try:
            body = await resp.aread()
            detail = json.loads(body).get("detail")
        except Exception:
            detail = None
        finally:
            await resp.aclose()
            await client.aclose()
        raise HTTPException(resp.status_code, detail or "The audio could not be played")

    async def body():
        try:
            async for chunk in resp.aiter_raw():
                yield chunk
        except httpx.HTTPError:
            return  # the origin went away mid-stream: the player sees a short body
        finally:
            await resp.aclose()
            await client.aclose()

    out = {k: resp.headers[k] for k in PROXY_HEADERS if k in resp.headers}
    media = out.pop("content-type", "application/octet-stream")
    return StreamingResponse(body(), status_code=resp.status_code, headers=out, media_type=media)


@router.get("/file/{session_id}")
async def get_audio(
    session_id: str,
    request: Request,
    recording: str | None = None,
    ctx: AppContext = Depends(get_ctx),
):
    """Stream a session's audio (the mixed file by default, or one recording by id).
    Supports HTTP range requests so the player can seek."""
    session = ctx.sessions.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if is_foreign(session):
        return await _proxy_audio(ctx, session, request, recording)
    history.log_access(ctx, session_id, "played")
    path = session.audio_file
    if recording:
        match = next((r for r in session.recordings if r.id == recording), None)
        if match is None:
            raise HTTPException(status_code=404, detail="Recording not found")
        path = match.path
    if not path or not Path(path).is_file():
        raise HTTPException(status_code=404, detail="No audio file for this session")
    if is_encrypted(path):
        name = Path(path).name[: -len(".enc")]
        return await asyncio.to_thread(encrypted_response, request, Path(path), ctx.file_key, name)
    media = _MEDIA_TYPES.get(Path(path).suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=Path(path).name)


_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
IMPORT_EXTENSIONS = {
    ".wav",
    ".ogg",
    ".opus",
    ".mp3",
    ".m4a",
    ".flac",
    ".webm",
    ".mp4",
    ".mkv",
    ".aac",
    ".wma",
    # What phones record: iOS camera and voice memos, Android recorders.
    ".mov",
    ".caf",
    ".3gp",
    ".3ga",
    ".amr",
    ".aif",
    ".aiff",
}


def _save_upload(file: UploadFile, dest: Path) -> None:
    """Copy an upload (maybe hours of audio) to disk; called in a thread."""
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f, length=1024 * 1024)


@router.post("/import", response_model=StopRecordingResponse)
async def import_audio(
    file: UploadFile = File(...),
    name: str | None = Form(None),
    transcribe: bool = Form(True),
    session_id: str | None = Form(None),
    for_team: bool = Form(False),
    ctx: AppContext = Depends(get_ctx),
):
    """Create a session from an uploaded audio/video file and (by default) transcribe it. With
    `session_id`, the file is added to that meeting as its next part instead. `for_team`: the
    meeting moves to the team this computer is in once its work is done."""
    original = Path(file.filename or "import")
    if original.suffix.lower() not in IMPORT_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported file type {original.suffix!r}")
    if for_team:
        _check_for_team(ctx, session_id)
    imported = await _import_new(ctx, file, original, name, transcribe, session_id)
    if for_team:
        _queue_for_team(ctx, imported.session.id)
    return imported


async def _import_new(
    ctx: AppContext, file, original: Path, name: str | None, transcribe: bool, session_id
) -> StopRecordingResponse:
    if session_id:
        return await _import_part(ctx, session_id, file, original, transcribe)

    session = ctx.sessions.create_session(name or original.stem)
    out_dir = ctx.settings.recordings_dir / session.id
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = out_dir / ("import_" + (_SAFE.sub("_", original.name) or "file"))
    await asyncio.to_thread(_save_upload, file, saved)
    if saved.stat().st_size == 0:
        saved.unlink(missing_ok=True)
        ctx.sessions.delete_session(session.id)
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    ctx.sessions.set_status(session.id, SessionStatus.ENCODING)
    try:
        mixed = await asyncio.to_thread(mix_audio_files, [saved], out_dir / "import_mixed.ogg")
    except Exception as e:
        ctx.sessions.set_status(session.id, SessionStatus.ERROR)
        raise HTTPException(status_code=400, detail=f"Could not decode audio: {e}") from e

    ctx.sessions.set_audio(
        session.id,
        str(mixed),
        [Recording(source="import", device_id=-1, device_name=original.name, path=str(saved))],
    )
    seconds = await asyncio.to_thread(history.measure, Path(mixed), None)  # before sealing
    await asyncio.to_thread(seal_session_audio, ctx, session.id)
    ctx.sessions.set_status(session.id, SessionStatus.CREATED)
    history.log(
        ctx,
        session.id,
        "imported",
        0,
        file=original.name,
        offset=0.0,
        seconds=round(seconds, 1) if seconds is not None else None,
    )
    await _note_synthetic(ctx, session.id, saved, 0, original.name)

    job_id = None
    if transcribe:
        job = ctx.jobs.submit("transcribe", transcribe_session(ctx, session.id), session.id)
        job_id = job.id
    return StopRecordingResponse(
        session=ctx.sessions.get_session(session.id),
        job_id=job_id,
        will_transcribe=transcribe,
        message=f"Imported {original.name}",
    )


async def _note_synthetic(ctx: AppContext, session_id: str, saved: Path, part, name: str) -> None:
    """A Mnemosyne narration imported as a meeting (its SYNTHETIC tag): say so in the history,
    which also keeps its speakers' voices out of the voice profiles (services/speaker_service.py
    `has_synthetic`)."""
    from ...services import narration

    if await asyncio.to_thread(narration.is_tagged_synthetic, saved):
        history.log(ctx, session_id, "synthetic_audio", part, file=name)


SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "sample-meeting.ogg"
SAMPLE_CREDIT = (
    "A sample: 70 seconds of meeting ES2004c from the AMI Meeting Corpus "
    "(https://groups.inf.ed.ac.uk/ami/corpus/), licensed CC BY 4.0. Four people designing a "
    "remote control discuss how to power it."
)


@router.post("/sample", response_model=StopRecordingResponse)
async def import_sample(ctx: AppContext = Depends(get_ctx)):
    """A short real meeting (AMI corpus) imported like any file, transcribed and then summarized
    when a summary model is set up: what Mnemosyne does, before recording anything."""
    from fastapi import UploadFile

    if not SAMPLE.is_file():
        raise HTTPException(status_code=404, detail="The sample is not part of this install")
    with SAMPLE.open("rb") as f:
        result = await import_audio(
            UploadFile(file=f, filename=SAMPLE.name),
            name="Sample meeting (AMI corpus)",
            transcribe=False,
            session_id=None,
            for_team=False,  # called directly: the Form default would be truthy
            ctx=ctx,
        )
    sid = result.session.id
    ctx.repo.update_fields(sid, notes=SAMPLE_CREDIT)
    try:  # summarized only when a model answers: a sample should not end on an error
        await asyncio.wait_for(
            ctx.summarizer.resolve_model(ctx.settings.default_provider, ctx.settings.default_model),
            timeout=5,
        )
        can_summarize = True
    except Exception:
        can_summarize = False
    job = ctx.jobs.submit("transcribe", transcribe_session(ctx, sid, summarize=can_summarize), sid)
    return result.model_copy(
        update={"session": ctx.sessions.get_session(sid), "job_id": job.id, "will_transcribe": True}
    )


async def _import_part(ctx: AppContext, session_id: str, file, original: Path, transcribe: bool):
    """An audio file added to a meeting as its next part (after what it has)."""
    session = ctx.sessions.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    require_local_audio(ctx, session)
    if session_id in ctx.active_recordings or ctx.jobs.list(
        session_id=session_id, active_only=True
    ):
        raise HTTPException(status_code=409, detail="The meeting is busy; try again soon")
    part = next_part(session)
    out_dir = ctx.settings.recordings_dir / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = out_dir / (f"import{part}_" + (_SAFE.sub("_", original.name) or "file"))
    await asyncio.to_thread(_save_upload, file, saved)
    if saved.stat().st_size == 0:
        saved.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    try:
        mixed = await asyncio.to_thread(
            mix_audio_files, [saved], out_dir / f"import{part}_mixed.ogg"
        )
    except Exception as e:
        saved.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Could not decode audio: {e}") from e
    had_transcript = bool(session.transcript)
    recording = Recording(source="import", device_id=-1, device_name=original.name, path=str(saved))
    seconds = await asyncio.to_thread(history.measure, Path(mixed), None)
    offset = await add_part(ctx, session_id, part, [recording], mixed)
    history.log(
        ctx,
        session_id,
        "imported",
        recording.part,
        file=original.name,
        offset=round(offset, 1),
        seconds=round(seconds, 1) if seconds is not None else None,
    )
    await _note_synthetic(ctx, session_id, saved, recording.part, original.name)
    await asyncio.to_thread(seal_session_audio, ctx, session_id)

    job_id = None
    if transcribe:
        parts = [part] if part and had_transcript else None  # only the new part
        job_id = ctx.jobs.submit(
            "transcribe", transcribe_session(ctx, session_id, parts), session_id
        ).id
    return StopRecordingResponse(
        session=ctx.sessions.get_session(session_id),
        job_id=job_id,
        will_transcribe=transcribe,
        message=f"Added {original.name} to the meeting",
    )


# ---- echo cancellation ---------------------------------------------------------


class NoiseSuppressionStatus(ApiModel):
    supported: bool
    reason: str | None  # why it cannot run here, or why it did not start
    enabled: bool  # the persisted setting
    active: bool  # running behind the echo canceller now
    db: int  # how far noise is turned down (the setting)
    # Our recordings take the denoised audio too (off: the echo-cancelled audio before it).
    record: bool
    downloaded: bool
    download_mb: int  # the plugin's size
    # Changed while recording: used from the next recording on.
    pending: bool


class DefaultMicStatus(ApiModel):
    supported: bool  # wpctl is there (never on a Mac: there is no virtual source)
    enabled: bool  # the persisted setting (virtual_mic_default)
    active: bool  # the virtual source is PipeWire's default source now
    previous: str | None  # node.name of the default from before, given back at stop
    previous_description: str | None
    reason: str | None  # why it could not be made the default
    # Changed while recording: used from the next recording on.
    pending: bool


class EchoCancelResponse(ApiModel):
    supported: bool
    reason: str | None
    active: bool
    enabled: bool  # the persisted setting
    source_node_id: int | None
    mic: str | None  # node.name the running canceller captures from; None = default source
    mic_description: str | None  # its display name, None when not connected or default
    # A different mic was chosen while recording: used from the next recording on.
    pending_mic: str | None
    # A Mac: the recorded microphone itself goes through Apple's voice processing (no separate
    # echo-cancelled source, no microphone to pick; from the next recording on).
    voice_processing: bool
    # DeepFilterNet behind the canceller (audio/noise_suppression.py).
    noise_suppression: NoiseSuppressionStatus
    # The virtual source other apps pick (node.name and display name; None when not running).
    source_name: str | None
    source_description: str | None
    # The real microphone the canceller hears (the chosen one, or the default source).
    listening_to: str | None
    listening_to_description: str | None
    # "Make it the default microphone".
    default_mic: DefaultMicStatus


class EchoCancelRequest(ApiModel):
    enabled: bool
    # Microphone node.name to capture from; "" = the default source; omitted = keep the saved one.
    mic: str | None = None
    # Noise suppression on or off (turning it on downloads the plugin); omitted = keep.
    noise_suppression: bool | None = None
    noise_suppression_db: int | None = Field(default=None, ge=1, le=100)
    noise_suppression_record: bool | None = None
    # Make the virtual source PipeWire's default source while it runs; omitted = keep.
    make_default: bool | None = None


def _wanted_mic(ctx: AppContext) -> str | None:
    return ctx.settings.echo_cancel_mic or None


async def _echo_response(ctx: AppContext) -> EchoCancelResponse:
    from ...audio import noise_suppression as ns
    from ...audio.echo_cancel import SOURCE_NODE

    st = await ctx.echo.status()
    names: dict[str, str] = {}
    if st.active:
        try:
            devices = await asyncio.to_thread(list_devices)
            names = {d.name: d.description for d in devices}
        except Exception:
            logger.debug("Could not list devices for the echo canceller's mic", exc_info=True)
    description = names.get(st.mic) if st.mic else None
    mac = sys.platform == "darwin"
    pending = _wanted_mic(ctx) if st.active and _wanted_mic(ctx) != st.mic else None
    ns_ok, ns_reason = ns.supported()
    return EchoCancelResponse(
        supported=st.supported,
        reason=st.reason,
        active=st.active,
        enabled=ctx.settings.echo_cancel,
        source_node_id=st.source_node_id,
        mic=st.mic,
        mic_description=description,
        pending_mic=pending,
        voice_processing=mac,
        noise_suppression=NoiseSuppressionStatus(
            supported=ns_ok,
            reason=ns_reason or st.denoise_error,
            enabled=ctx.settings.noise_suppression,
            active=st.denoise is not None,
            db=ctx.settings.noise_suppression_db,
            record=ctx.settings.noise_suppression_record,
            downloaded=ns.plugin_path(ctx.settings.models_dir) is not None,
            download_mb=round(ns.PLUGIN.size / 1_000_000),
            pending=st.active and ctx.echo.denoise != ctx.echo_denoise(),
        ),
        source_name=SOURCE_NODE if st.active and not mac else None,
        source_description=names.get(SOURCE_NODE) if st.active and not mac else None,
        listening_to=st.listening_to,
        listening_to_description=names.get(st.listening_to) if st.listening_to else None,
        default_mic=DefaultMicStatus(
            supported=not mac and shutil.which("wpctl") is not None,
            enabled=ctx.settings.virtual_mic_default,
            active=st.is_default,
            previous=st.previous_default,
            previous_description=names.get(st.previous_default) if st.previous_default else None,
            reason=st.default_error,
            pending=st.active and ctx.echo.make_default != ctx.settings.virtual_mic_default,
        ),
    )


async def _apply_echo_config(ctx: AppContext, device_ids: list[int]) -> list[int]:
    """Before a recording starts: restart the echo canceller on a mic or noise suppression
    chosen since it last started (never mid-recording). The echo-cancelled source gets a new
    node id when it restarts, so the requested device ids are updated to match."""
    from ...audio.echo_cancel import find_source_node

    if not (ctx.echo.active and ctx.settings.echo_cancel):
        return device_ids
    denoise = ctx.echo_denoise()
    make_default = ctx.settings.virtual_mic_default
    if (
        ctx.echo.mic == _wanted_mic(ctx)
        and ctx.echo.denoise == denoise
        and ctx.echo.make_default == make_default
    ):
        return device_ids
    old_id = find_source_node()
    try:
        st = await ctx.echo.start(_wanted_mic(ctx), denoise, make_default=make_default)
    except ValueError as e:
        logger.warning("%s", e)
        return device_ids
    if old_id is None or st.source_node_id is None:
        return device_ids
    return [st.source_node_id if d == old_id else d for d in device_ids]


@router.get("/echo-cancel", response_model=EchoCancelResponse)
async def echo_cancel_status(ctx: AppContext = Depends(get_ctx)):
    return await _echo_response(ctx)


@router.post("/echo-cancel", response_model=EchoCancelResponse)
async def echo_cancel_set(request: EchoCancelRequest, ctx: AppContext = Depends(get_ctx)):
    """Load or unload the PipeWire echo-cancel module (with DeepFilterNet behind it when noise
    suppression is on; on a Mac: record microphones through voice processing) and remember the
    choices. Turning noise suppression on downloads the
    plugin first if it is not there."""
    from ...audio import noise_suppression as ns
    from ...audio.echo_cancel import valid_mic
    from ...config import save_settings
    from ...services.downloads import DownloadError

    if request.mic is not None:
        try:
            valid_mic(request.mic)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    if request.noise_suppression:
        ok, reason = ns.supported()
        if not ok:
            raise HTTPException(status_code=400, detail=reason)
        try:
            await asyncio.to_thread(ns.fetch_plugin, ctx.settings.models_dir)
        except DownloadError as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
    changed = False
    wanted = {
        "echo_cancel_mic": request.mic,
        "noise_suppression": request.noise_suppression,
        "noise_suppression_db": request.noise_suppression_db,
        "noise_suppression_record": request.noise_suppression_record,
        "virtual_mic_default": request.make_default,
    }
    for key, value in wanted.items():
        if value is not None and value != getattr(ctx.settings, key):
            setattr(ctx.settings, key, value)
            changed = True
    if request.enabled:
        # A change while recording waits for the next recording (see _apply_echo_config), except
        # the default microphone alone when no restart is needed for it (the capture is pinned).
        only_default = (
            ctx.echo.mic == _wanted_mic(ctx)
            and ctx.echo.denoise == ctx.echo_denoise()
            and (not ctx.settings.virtual_mic_default or ctx.echo.capture_mic is not None)
        )
        if not (ctx.echo.active and ctx.active_recordings) or only_default:
            st = await ctx.echo.start(
                _wanted_mic(ctx), ctx.echo_denoise(), make_default=ctx.settings.virtual_mic_default
            )
            if not st.active:
                raise HTTPException(
                    status_code=400, detail=st.reason or "Could not start echo cancellation"
                )
    else:
        await ctx.echo.stop()
    if ctx.settings.echo_cancel != request.enabled:
        ctx.settings.echo_cancel = request.enabled
        changed = True
    if changed:
        save_settings(ctx.settings)
    return await _echo_response(ctx)


class VirtualMicState(ApiModel):
    supported: bool  # a virtual source can run here (never on a Mac)
    on: bool  # it runs now
    source_description: str | None  # the name to pick in other apps


class VirtualMicRequest(ApiModel):
    on: bool


def _virtual_mic_state(st: EchoCancelResponse) -> VirtualMicState:
    return VirtualMicState(
        supported=st.supported and not st.voice_processing,
        on=st.active,
        source_description=st.source_description,
    )


@router.get("/virtual-mic", response_model=VirtualMicState)
async def virtual_mic_state(ctx: AppContext = Depends(get_ctx)):
    """The virtual microphone, for the desktop shell's tray item (token-free from this machine:
    auth.py LOCAL_PATHS)."""
    return _virtual_mic_state(await _echo_response(ctx))


@router.post("/virtual-mic", response_model=VirtualMicState)
async def virtual_mic_set(request: VirtualMicRequest, ctx: AppContext = Depends(get_ctx)):
    """Turn the virtual microphone on or off with its saved choices (tray, `mnemosyne --mic`):
    the echo canceller as POST /echo-cancel with only `enabled`."""
    if sys.platform == "darwin":
        raise HTTPException(status_code=400, detail="There is no virtual microphone on a Mac")
    return _virtual_mic_state(await echo_cancel_set(EchoCancelRequest(enabled=request.on), ctx))


# ---- levels and the capture self-test ------------------------------------------


async def _device_or_404(device_id: int):
    try:
        devices = await asyncio.to_thread(list_devices)
    except (RuntimeError, FileNotFoundError) as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    device = next((d for d in devices if d.id == device_id), None)
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


@router.get("/level/{device_id}", response_model=Level)
async def device_level(device_id: int, seconds: float = 1.0, ctx: AppContext = Depends(get_ctx)):
    """Record briefly from a device and report its level (for checking a mic)."""
    seconds = min(max(seconds, 0.2), 5.0)
    return await sample_level(await _device_or_404(device_id), seconds)


class SelfTestRequest(ApiModel):
    device_id: int


@router.post("/self-test", response_model=SelfTestResult)
async def capture_self_test(request: SelfTestRequest, ctx: AppContext = Depends(get_ctx)):
    """Check system-audio capture from an output: record it as a real recording would,
    play a short quiet tone through it, and report what was captured and from where."""
    device = await _device_or_404(request.device_id)
    if not device.is_output:
        raise HTTPException(status_code=400, detail="Choose an output device to test")
    if ctx.active_recordings:
        raise HTTPException(status_code=409, detail="Stop the current recording first")
    return await self_test(device)


@router.get("/apps", response_model=list[CaptureApp])
async def get_capture_apps(ctx: AppContext = Depends(get_ctx)):
    """Other apps recording audio right now (meeting apps, browsers in a call), as of the
    last poll. Empty while auto_record is off."""
    return ctx.capture_apps_now
