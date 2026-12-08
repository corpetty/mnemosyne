"""Pipeline stages, expressed as job runners.

Each stage takes a JobContext and the AppContext, reports progress through the
context, and updates session state through the session service. Routes only
submit these; they never run ML work inline.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..jobs import JobContext
from ..models.session import DEFAULT_SESSION_NAME, Session, SessionStatus, transcript_hash
from ..models.speaker import PYANNOTE_SPACE
from ..models.transcript import TranscriptSegment
from ..storage.crypto import plaintext_async
from ..summarization.privacy import LOCAL_ONLY_ERROR, is_cloud, redact_transcript
from ..summarization.prompts import (
    meeting_date_instructions,
    notes_items_hint,
    open_tasks_hint,
    recorder_instructions,
)
from ..transcription.engine import AudioSource
from ..transcription.glossary import (
    apply_corrections,
    glossary_instructions,
    llm_correct,
    parse_glossary,
)
from ..transcription.speaker_embedders import thresholds
from . import history, live_flags
from .copilot import agenda_hint, bookmark_hint, copilot_hint
from .prefs import for_meeting
from .tasks import add_live_todos, carry_over, same_item

if TYPE_CHECKING:
    from ..api.context import AppContext

logger = logging.getLogger(__name__)


def sources_for_session(
    session: Session, per_source: bool, local_speaker_name: str
) -> list[AudioSource]:
    """Decide what to feed the engine.

    With separate mic and system recordings present, transcribe each: the mic
    file is the local user (labelled, not diarized) and the system file holds
    everyone else (diarized). A lone mic recording may contain a whole room,
    so it is diarized. Otherwise fall back to the mixed file.
    """
    recordings = [r for r in session.recordings if Path(r.path).is_file()]
    kinds = {r.source for r in recordings}
    if per_source and recordings and (len(recordings) > 1 or "system" in kinds):
        label_mic = "system" in kinds
        return [
            AudioSource(
                path=r.path,
                kind=r.source,
                speaker_label=local_speaker_name if (r.source == "mic" and label_mic) else None,
            )
            for r in recordings
        ]
    if session.audio_file:
        return [AudioSource(path=session.audio_file, kind="mixed")]
    return []


def _part_sources(session, part: int, starts: dict[int, float], settings, stack) -> list:
    """What to transcribe for one part of a meeting. A single-part meeting is transcribed as
    before; for a part of a longer one, its own per-source files, else its stretch of the
    meeting's audio cut to a private temporary file."""
    from ..storage.crypto import _scratch_dir
    from .parts import cut

    if len(starts) == 1:
        return sources_for_session(
            session, settings.per_source_transcription, settings.local_speaker_name
        )
    own = session.model_copy(
        update={"recordings": [r for r in session.recordings if r.part == part], "audio_file": None}
    )
    sources = sources_for_session(
        own, settings.per_source_transcription, settings.local_speaker_name
    )
    if sources or not session.audio_file:
        return sources
    later = sorted(o for o in starts.values() if o > starts[part])
    out = _scratch_dir() / f"{session.id}-part{part}.ogg"
    stack.callback(out.unlink, missing_ok=True)
    cut(Path(session.audio_file), starts[part], later[0] if later else None, out, None)
    return [AudioSource(path=str(out), kind="mixed")]


def transcribe_session(
    app: AppContext,
    session_id: str,
    parts: list[int] | None = None,
    summarize: bool | None = None,
):
    """Build the transcription job runner for a session: every part of it, or only `parts`
    (a part recorded after the rest was transcribed), keeping the other parts' lines.
    `summarize`: queue a summary afterwards (None: when `auto_summarize` is on).
    A meeting recorded on another computer has its audio there: 409 naming it."""
    from .origin import require_local_audio

    known = app.sessions.get_session(session_id)
    if known is not None:
        require_local_audio(app, known)

    async def run(ctx: JobContext) -> dict:
        from .parts import match_speakers, offsets, part_of, shift

        session = app.sessions.get_session(session_id)
        if session is None:
            raise ValueError(f"Session {session_id} not found")
        settings = for_meeting(app, session)  # the owner's name on the mic on a team server
        starts = offsets(session)
        todo = sorted(starts) if parts is None else [p for p in sorted(starts) if p in parts]
        kept = [s for s in session.transcript if part_of(s.start, starts) not in todo]
        if not kept:
            todo = sorted(starts)  # nothing to keep: do the whole meeting
        if not session.audio_file and not session.recordings:
            raise ValueError(f"Session {session_id} has no audio to transcribe")

        before = session.status
        transcribed: list[TranscriptSegment] | None = None  # done, before the glossary LLM

        def save(segments: list[TranscriptSegment]) -> None:
            """Keep the transcript (seal it afterwards: records.seal hashes the audio)."""
            from . import supervision

            app.sessions.set_transcript(session_id, segments)
            supervision.scan(app, session_id, replace=True)  # a new transcript: its own flags
            app.repo.update_fields(session_id, speakers_reviewed=False)  # new labels to name

        app.sessions.set_status(session_id, SessionStatus.TRANSCRIBING)
        try:
            ctx.update("Loading models...")
            ctx.emit({"type": "status", "session_id": session_id, "message": "Loading models..."})

            def downloading(done: int, total: int) -> None:
                message = (
                    "Downloading the speech models (first time only): "
                    f"{done} of about {total} MB..."
                )
                ctx.update(message)
                ctx.emit({"type": "status", "session_id": session_id, "message": message})

            # Ours, or a paired computer's (`transcribe_on`, services/peer_compute.py).
            engine = await app.models.job_engine(on_download=downloading, session_id=session_id)

            ctx.update("Transcribing...")
            ctx.emit({"type": "status", "session_id": session_id, "message": "Transcribing..."})
            for seg in kept:  # the parts not transcribed again, so the view shows the meeting
                ctx.emit(
                    {"type": "transcription", "session_id": session_id, "segment": seg.model_dump()}
                )

            last = {"stage": "", "frac": -1.0, "t": 0.0}

            def on_progress(stage: str, frac: float) -> None:
                # Throttle: stage changes, every 1 %, or at least once a second.
                now = time.monotonic()
                if stage == last["stage"] and frac - last["frac"] < 0.01 and now - last["t"] < 1:
                    return
                last.update(stage=stage, frac=frac, t=now)
                ctx.update(stage + "...", progress=round(min(max(frac, 0.0), 0.99), 3))

            segments = list(kept)
            flagged_removed = 0
            corrected = 0
            # The voices of the parts kept, by voice space: {space: {label: vector}}.
            voices = app.repo.get_session_voices(session_id) if kept else {}
            n_sources = 0
            for part in todo:
                async with contextlib.AsyncExitStack() as stack:
                    if len(starts) > 1 and session.audio_file:
                        # A multi-part meeting's audio may be encrypted; cut from a plain copy.
                        # Decrypting and cutting hours of audio: in a thread, not on the loop.
                        plain_meeting = await stack.enter_async_context(
                            plaintext_async(session.audio_file, app.file_key)
                        )
                        view = session.model_copy(update={"audio_file": str(plain_meeting)})
                    else:
                        view = session
                    sources = await asyncio.to_thread(
                        _part_sources, view, part, starts, settings, stack
                    )
                    if not sources:
                        continue
                    n_sources += len(sources)
                    logger.info(
                        "Transcribing session %s part %d from %d source(s): %s",
                        session_id,
                        part,
                        len(sources),
                        [(s.kind, s.speaker_label) for s in sources],
                    )
                    # Encrypted audio: the engine reads private plaintext copies, removed after.
                    plain = [
                        dataclasses.replace(
                            s,
                            path=str(
                                await stack.enter_async_context(
                                    plaintext_async(s.path, app.file_key)
                                )
                            ),
                        )
                        for s in sources
                    ]
                    new: list[TranscriptSegment] = []
                    async for segment in engine.transcribe_sources(plain, on_progress=on_progress):
                        new.append(segment)
                # Lines marked "Not said" while recording (keyboard noise heard as "yeah").
                new, gone = live_flags.apply(app, session_id, part, new, engine)
                flagged_removed += gone
                # Lines corrected while recording: the same corrections where it heard the same.
                new, fixed = live_flags.apply_edits(app, session_id, part, new, engine)
                corrected += fixed
                part_embeddings = dict(getattr(engine, "last_speaker_embeddings", {}) or {})
                # Voices made by an engine that names no space are pyannote's, as they always were.
                space = getattr(engine, "last_speaker_space", "") or PYANNOTE_SPACE
                known = voices.get(space, {})  # only voices of the same space can be compared
                if known or segments:  # a later part: same voices, same labels
                    taken = {s.speaker for s in segments} | {
                        label for by_label in voices.values() for label in by_label
                    }
                    relabel = match_speakers(
                        part_embeddings,
                        known,
                        taken,
                        thresholds(space, settings).match,
                    )
                    new = [
                        s.model_copy(update={"speaker": relabel.get(s.speaker, s.speaker)})
                        for s in new
                    ]
                    part_embeddings = {relabel[k]: v for k, v in part_embeddings.items()}
                for k, v in part_embeddings.items():
                    voices.setdefault(space, {}).setdefault(k, v)
                new = shift(new, starts.get(part, 0.0))
                if settings.redact_stored_transcripts:  # before anything shows or keeps them
                    new = redact_transcript(new)
                for segment in new:
                    ctx.emit(
                        {
                            "type": "transcription",
                            "session_id": session_id,
                            "segment": segment.model_dump(),
                        }
                    )
                segments += new
            if not n_sources:
                raise ValueError(f"Session {session_id} has no audio to transcribe")
            segments.sort(key=lambda s: (s.start, s.end))
            if settings.redact_stored_transcripts:
                # Again over the whole meeting: parts kept from before the setting was on, and
                # a cue at the end of one part ("your social?") for a number in the next.
                segments = redact_transcript(segments)

            mapping: dict[str, str] = {}
            if settings.auto_label_speakers:
                for space, by_label in voices.items():  # profiles are matched within a space
                    found = app.speakers.match(
                        {k: v for k, v in by_label.items() if k not in mapping},
                        space,
                        thresholds(space, settings).match,
                    )
                    mapping.update({k: n for k, n in found.items() if n not in mapping.values()})
            # Store under the final labels so a later rename can still enroll.
            for space, by_label in voices.items():
                if by_label:
                    app.repo.set_session_voices(
                        session_id, space, {mapping.get(k, k): v for k, v in by_label.items()}
                    )
            if mapping:
                segments = [
                    s.model_copy(update={"speaker": mapping.get(s.speaker, s.speaker)})
                    for s in segments
                ]
                ctx.emit(
                    {
                        "type": "status",
                        "session_id": session_id,
                        "message": "Recognized " + ", ".join(sorted(mapping.values())),
                    }
                )
            dropped = getattr(engine, "last_dropped_echo", 0)

            glossary = parse_glossary(settings.glossary)
            segments, fixed = apply_corrections(segments, glossary)
            transcribed = segments
            local_only = session is not None and session.local_only
            if (
                settings.glossary_llm_correct
                and glossary.terms
                and segments
                and not (local_only and is_cloud(settings.default_provider))
            ):
                ctx.update("Checking names and terms...", progress=0.99)

                async def complete(system: str, user: str) -> str:
                    # No reasoning first: a reasoning model took 20-150 s a batch instead of
                    # 1-3 s, and a 16-minute meeting sat at 99 % for many minutes (2026-10-05).
                    return await app.summarizer.complete(
                        system, user, settings.default_provider, settings.default_model, think=False
                    )

                def on_batch(done: int, total: int) -> None:
                    ctx.update(f"Checking names and terms ({done} of {total})...", progress=0.99)

                segments, llm_fixed = await llm_correct(
                    segments, glossary, complete, on_batch=on_batch
                )
                fixed += llm_fixed

            save(segments)
            if flagged_removed:
                history.log(app, session_id, "flagged_lines_removed", count=flagged_removed)
            if corrected:
                history.log(app, session_id, "live_corrections_kept", count=corrected)
            from . import records

            await asyncio.to_thread(records.seal, app, session_id, "transcribed")
            if (settings.auto_summarize if summarize is None else summarize) and segments:
                app.jobs.submit(
                    "summarize", summarize_session(app, session_id), session_id=session_id
                )
            ctx.update("Transcription complete")
            ctx.emit(
                {"type": "status", "session_id": session_id, "message": "Transcription complete"}
            )
            history.log(
                app,
                session_id,
                "transcribed",
                parts=todo,
                segments=len(segments),
                engine=getattr(engine, "name", ""),
            )
            return {
                "segments": len(segments),
                "sources": n_sources,
                "parts": todo,
                "echo_dropped": dropped,
                "glossary_fixes": fixed,
            }
        except asyncio.CancelledError:  # cancelled, or the backend shutting down
            if transcribed is None:
                app.sessions.set_status(session_id, before)
                raise
            # Stopped while the LLM checked names: the transcription itself is done, keep it.
            logger.warning("Transcription of %s stopped in the glossary check; saved", session_id)
            from . import records

            save(transcribed)
            if flagged_removed:
                history.log(app, session_id, "flagged_lines_removed", count=flagged_removed)
            if corrected:
                history.log(app, session_id, "live_corrections_kept", count=corrected)
            records.seal(app, session_id, "transcribed")  # the loop may be closing: not in a thread
            history.log(
                app, session_id, "transcribed", parts=todo, segments=len(transcribed), names=False
            )
            raise
        except Exception as e:
            app.sessions.set_status(session_id, SessionStatus.ERROR)
            ctx.emit({"type": "error", "session_id": session_id, "message": str(e)})
            history.log(app, session_id, "transcribe_failed", error=str(e))
            raise

    return run


def drop_noted_items(data, noted) -> int:
    """Remove from a new summary the action items that repeat one typed in the meeting's notes
    (`noted`, Session.notes_items): the same wording (tasks.same_item) and the same owner, or
    either without one. Those items already are the meeting's; listing them again would
    double them in the task list. Returns how many were dropped."""
    if not noted:
        return 0

    def same_owner(a: str | None, b: str | None) -> bool:
        a, b = (a or "").strip().casefold(), (b or "").strip().casefold()
        return not a or not b or a == b

    kept = [
        item
        for item in data.action_items
        if not any(same_item(item.text, n.text) and same_owner(item.owner, n.owner) for n in noted)
    ]
    dropped = len(data.action_items) - len(kept)
    if dropped:
        data.action_items = kept
    return dropped


def revise_hint(session: Session, instruction: str) -> str:
    """The current summary, hand edits and all, and what to change in it."""
    d = session.summary_data
    lines = [session.summary.strip()]
    if d:
        if d.topics:
            lines.append("Topics: " + ", ".join(d.topics))
        for title, items in (
            ("Decisions", d.decisions),
            ("Action items", [_item_line(a) for a in d.action_items]),
            ("Open questions", d.open_questions),
        ):
            if items:
                lines.append(f"{title}:\n" + "\n".join(f"- {x}" for x in items))
    current = "\n\n".join(lines)
    return (
        f"Revise the existing summary below as asked: {instruction.strip()}\n"
        "Keep what it says (people may have corrected it by hand) unless the request changes "
        "it; use the transcript to check facts and to add what is asked for.\n"
        f"Existing summary:\n{current}"
    )


def _item_line(a) -> str:
    extra = ", ".join(x for x in (a.owner or "", f"due {a.due}" if a.due else "") if x)
    return f"{a.text} ({extra})" if extra else a.text


def _auto_export(app: AppContext, session_id: str) -> str | None:
    """Export to Obsidian after a summary; failures are logged, never raised."""
    from ..api.routes.export import export_session
    from . import host_scope
    from .origin import skip_foreign

    try:
        session = app.sessions.get_session(session_id)
        if session is not None and skip_foreign(session, "Auto-export"):
            return None  # the computer that recorded it exports it
        if session is not None and not host_scope.vault_allows(app, session):
            return None  # a team member's meeting never reaches the owner's vault
        path = export_session(app, session, app.settings.obsidian_vault_path)
        logger.info("Auto-exported session %s to %s", session_id, path)
        return str(path)
    except Exception:
        logger.warning("Auto-export failed for session %s", session_id, exc_info=True)
        return None


def summarize_session(
    app: AppContext,
    session_id: str,
    provider: str = "",
    model: str = "",
    style: str = "",
    instructions: str | None = None,
    revise: str = "",
):
    """Build the summarize job runner. Blank arguments fall back to settings. `revise`: an
    instruction for changing the current summary (revise_hint) instead of starting afresh."""

    async def run(ctx: JobContext) -> dict:
        from .shared_notes import fold_now

        await fold_now(app, session_id)  # live notes typed so far are in Session.notes
        session = app.sessions.get_session(session_id)
        if session is None:
            raise ValueError(f"Session {session_id} not found")
        from .external_notes import NOTES_ONLY, notes_as_transcript, notes_hint, shared_notes_hint

        notes_only = not session.transcript and bool(session.external_notes)
        if not session.transcript and not notes_only:
            raise ValueError("Session has no transcript")
        segments = notes_as_transcript(session.external_notes) if notes_only else session.transcript
        st = for_meeting(app, session)  # the owner's summary style and instructions
        prov = provider or st.default_provider
        mdl = model or st.default_model
        from .meeting_types import summary_instructions, summary_style

        sty = style or summary_style(st, session)
        if session.local_only and is_cloud(prov):
            raise ValueError(LOCAL_ONLY_ERROR.format(provider=prov))
        instr = summary_instructions(st, session) if instructions is None else instructions
        spelling = glossary_instructions(parse_glossary(st.glossary))
        if spelling:
            instr = f"{instr}\n{spelling}".strip()
        if session.attendees:
            instr = (
                f'{instr}\nScheduled attendees of "{session.name}": '
                f"{', '.join(session.attendees)}. Speaker labels are not necessarily these "
                "people; only attribute to a name when the transcript makes it clear."
            ).strip()
        instr = f"{instr}\n{meeting_date_instructions(session.created_at)}".strip()
        from .tasks import mine_matcher, recorder_names

        me_names, not_me = recorder_names(app, session)
        if me_names:
            instr = f"{instr}\n{recorder_instructions(me_names[0])}".strip()
        live_notes = copilot_hint(session.copilot_notes)
        if live_notes:
            instr = f"{instr}\n{live_notes}".strip()
        planned = agenda_hint(session.agenda)
        if planned:
            instr = f"{instr}\n{planned}".strip()
        others = NOTES_ONLY if notes_only else notes_hint(session.external_notes)
        if others:
            instr = f"{instr}\n{others}".strip()
        from . import notes_sections
        from .notes_chips import plain_notes

        own_notes = shared_notes_hint(
            plain_notes(notes_sections.own_notes(app.repo, session_id, session.notes or ""))
        )  # chips as their text
        if own_notes:
            instr = f"{instr}\n{own_notes}".strip()
        # Action items typed in the notes are the meeting's already (services/notes_items.py).
        typed = notes_items_hint([(n.text, n.owner) for n in session.notes_items])
        if typed:
            instr = f"{instr}\n{typed}".strip()
        from .assets import resources_hint

        shared = resources_hint(app, session_id)
        if shared:
            instr = f"{instr}\n{shared}".strip()
        marked = bookmark_hint(session.bookmarks, session.transcript)
        if marked:
            instr = f"{instr}\n{marked}".strip()
        # The meeting type's sections, and what changed since the previous meeting of its
        # series (services/meeting_types.py).
        from .meeting_types import SINCE_LAST_SECTION, series_memory_hint, type_sections

        sections = type_sections(app.settings, session)
        before = await asyncio.to_thread(series_memory_hint, app, session)
        if before:
            instr = f"{instr}\n{before}".strip()
            sections.append(SINCE_LAST_SECTION)
        if revise.strip() and session.summary:
            instr = f"{instr}\n{revise_hint(session, revise)}".strip()
        # The model may say which open task of an earlier related meeting an item continues
        # (task_linking_llm; not the built-in model, which is too small to judge it).
        offers: list = []
        if st.task_linking_llm and st.task_linking != "off" and prov != "local":
            from .task_links import open_task_offers

            offers = await asyncio.to_thread(
                open_task_offers, app, session_id, skip_local_only=is_cloud(prov)
            )
            known = open_tasks_hint([(o.label, o.text, o.owner, o.meeting) for o in offers])
            if known:
                instr = f"{instr}\n{known}".strip()

        ctx.update(f"Summarizing with {prov}/{mdl or 'default model'}")
        ctx.emit({"type": "status", "session_id": session_id, "message": "Summarizing..."})
        try:
            result = await app.summarizer.summarize(
                segments=[s.model_dump() for s in segments],
                provider_name=prov,
                model=mdl,
                style=sty,
                instructions=instr,
                on_progress=ctx.update,
                sections=sections or None,
            )
        except Exception as e:
            ctx.emit({"type": "error", "session_id": session_id, "message": str(e)})
            history.log(app, session_id, "summarize_failed", provider=prov, error=str(e))
            raise
        result["data"].source_hash = transcript_hash(session.transcript)
        # The model cites resources as [R1]: links in the body, mentions by asset id.
        from .assets import link_citations, resolve_mentions

        result["summary"] = link_citations(result["summary"], session.assets)
        mentions = resolve_mentions(result["data"].resource_mentions, session.assets)
        result["data"].resource_mentions = mentions
        hints = None
        if offers:  # before the merge below replaces the items; matched by text afterwards
            from .task_links import hints_from_items

            hints = hints_from_items(result["data"].action_items, offers)
        if notes_only:  # no timeline to point at
            data = result["data"]
            data.decision_at = [None] * len(data.decisions)
            data.question_at = [None] * len(data.open_questions)
            data.chapters = []
            for item in data.action_items:
                item.at = None
            for fact in data.client_facts:
                fact.at = None
            for m in data.resource_mentions:
                m.at = None
        # To-dos the copilot heard that the summary missed; then keep done flags and issue
        # links of items that survive a re-summarize.
        add_live_todos(
            session.copilot_notes,
            result["data"],
            mine_matcher(me_names, not_me) if me_names else None,
        )
        drop_noted_items(result["data"], session.notes_items)
        # Topics renamed or merged by hand keep their new name (services/topics.py).
        from .topics import apply_aliases

        result["data"].topics = apply_aliases(result["data"].topics, app.settings.topic_aliases)
        # Merge into the current summary so hand edits survive (services/summary_doc.py); without
        # a working sidecar replace it, keeping done flags and issue links.
        from .summary_doc import SummaryDocUnavailable, apply_llm
        from .summary_ids import ensure_ids

        merge_report: dict | None = None
        try:
            merged, merged_body, merge_report = await asyncio.to_thread(
                apply_llm,
                app,
                session_id,
                result["data"],
                result["summary"],
                rebase=bool(revise.strip() and session.summary),
            )
            # edited_at stays only while hand edits remain in the merged summary.
            if not (merge_report["kept"] or merge_report["both"] or merge_report["dropped_kept"]):
                merged.edited_at, merged.edited_by = None, ""
            result["data"] = merged
            result["summary"] = merged_body
        except SummaryDocUnavailable:
            current = app.sessions.get_session(session_id)
            carry_over(current.summary_data if current else None, result["data"])
            ensure_ids(result["data"])
        # Not a block of the summary document: the newest summary's mentions, as they are.
        result["data"].resource_mentions = mentions
        app.sessions.set_summary(session_id, result["summary"], result["data"])
        # Items that repeat an open task of an earlier meeting join it (services/task_links.py).
        from .summary_edit import link_quietly

        await asyncio.to_thread(
            link_quietly, app, session_id, app.settings.task_linking, hints or None
        )
        # The notes' Summary section, in place of the copilot's lines (services/notes_summary.py),
        # before the record and the export see the meeting.
        from . import notes_summary

        await notes_summary.after_summarize(app, session_id)
        from . import records

        await asyncio.to_thread(records.seal, app, session_id, "summarized")
        title = result["data"].title
        # Re-read: the user may have renamed the session while the LLM was running.
        current = app.sessions.get_session(session_id)
        if (
            st.auto_name_sessions
            and title
            and current is not None
            and not current.origin  # the computer that recorded it names it
            and current.name == DEFAULT_SESSION_NAME
        ):
            app.sessions.rename_session(session_id, title)
        exported = None
        if st.obsidian_auto_export and st.obsidian_vault_path:
            exported = await asyncio.to_thread(_auto_export, app, session_id)
        ctx.update("Summary ready")
        revised = {"revised": revise.strip()} if revise.strip() else {}
        kept_edits = bool(
            merge_report
            and (merge_report["kept"] or merge_report["both"] or merge_report["dropped_kept"])
        )
        if kept_edits:
            history.log(
                app,
                session_id,
                "summary_merged",
                provider=result["provider"],
                model=result["model"],
                **revised,
                kept=merge_report["kept"],
                both=merge_report["both"],
                both_texts=merge_report["both_texts"],
                dropped_kept=merge_report["dropped_kept"],
            )
        else:
            history.log(
                app,
                session_id,
                "summarized",
                provider=result["provider"],
                model=result["model"],
                **revised,
            )
        from .hubspot import auto_push

        crm = await auto_push(app, session_id)  # never raises
        job_result = {
            "provider": result["provider"],
            "model": result["model"],
            "title": title,
            "exported": exported,
            "hubspot": crm,
        }
        if kept_edits:
            job_result["merged"] = {
                "kept": merge_report["kept"],
                "both": merge_report["both"],
                "dropped_kept": merge_report["dropped_kept"],
            }
        return job_result

    return run


def ask_question(
    app: AppContext,
    question: str,
    provider: str = "",
    model: str = "",
    exclude_local_only: bool = False,
):
    """Build the ask job runner; the saved Ask is the job result."""

    async def run(ctx: JobContext) -> dict:
        from . import host_scope, shared_with_me
        from .ask_service import answer_question

        st = app.settings
        prov = provider or st.default_provider
        ctx.update("Searching your meetings...")
        # The owner of a computer with a team asks over his own meetings and those granted to
        # him, not every member's; a member asks over what a member reads (the repository's rule).
        with host_scope.owner_view(app):
            ask = await answer_question(
                app.repo,
                app.summarizer,
                question,
                prov,
                model or st.default_model,
                extra_instructions=glossary_instructions(parse_glossary(st.glossary)),
                index=app.index,
                exclude_local_only=exclude_local_only,
                exclude_ids=await asyncio.to_thread(shared_with_me.excluded, app, "shared_in_ask"),
            )
        app.repo.save_ask(ask)
        ctx.update("Answer ready")
        return ask.model_dump(mode="json")

    return run


def draft_followup(app: AppContext, session_id: str, style: str = "email", provider="", model=""):
    """Build the follow-up job runner; the draft is saved on summary_data.followup."""

    async def run(ctx: JobContext) -> dict:
        from .followup import SYSTEM, clean, prompt_for

        session = app.sessions.get_session(session_id)
        if session is None or session.summary_data is None:
            raise ValueError("Summarize the meeting first")
        st = app.settings
        prov = provider or st.default_provider
        if session.local_only and is_cloud(prov):
            raise ValueError(LOCAL_ONLY_ERROR.format(provider=prov))
        mdl = await app.summarizer.resolve_model(prov, model or st.default_model)
        extra = glossary_instructions(parse_glossary(st.glossary))
        system = f"{SYSTEM[style]}\n{extra}".strip() if extra else SYSTEM[style]
        from .meeting_types import followup_instructions

        if kind_style := followup_instructions(st, session):  # the meeting type's
            system = f"{system}\nFor this kind of meeting:\n{kind_style}"
        ctx.update(f"Drafting with {prov}/{mdl}")
        text = clean(await app.summarizer.complete(system, prompt_for(session), prov, mdl))
        # Re-read so a concurrent edit (e.g. ticking an item) is not overwritten.
        current = app.sessions.get_session(session_id)
        if current is not None and current.summary_data is not None:
            current.summary_data.followup = text
            app.sessions.set_summary(session_id, current.summary, current.summary_data)
        return {"followup": text, "style": style, "provider": prov, "model": mdl}

    return run


def make_digest(app: AppContext, start, end, provider: str = "", model: str = ""):
    """Build the digest job runner; the saved Digest is the job result."""

    async def run(ctx: JobContext) -> dict:
        from . import host_scope
        from .digest_service import build_digest, write_to_vault

        st = app.settings
        prov = provider or st.default_provider
        mdl = model or st.default_model
        extra = glossary_instructions(parse_glossary(st.glossary))
        ctx.update("Gathering meetings...")
        # The owner's digest goes to his vault: his meetings and those shared with him only.
        with host_scope.owner_digest(app):
            sessions = await asyncio.to_thread(app.repo.sessions_between, start, end)
        if is_cloud(prov):
            sessions = [s for s in sessions if not s.local_only]
        if not st.shared_in_digest:  # meetings shared with you: only when asked for
            sessions = [s for s in sessions if not s.shared_from]
        if any(s.summary.strip() for s in sessions):
            mdl = await app.summarizer.resolve_model(prov, mdl)

        async def complete(system: str, user: str) -> str:
            system = f"{system}\n{extra}".strip() if extra else system
            return await app.summarizer.complete(system, user, prov, mdl)

        ctx.update(f"Writing the digest with {prov}/{mdl or 'default model'}")
        digest = await build_digest(sessions, start, end, complete, prov, mdl)
        if st.obsidian_vault_path and host_scope.digest_to_vault(app):
            try:
                digest.path = str(
                    write_to_vault(digest, st.obsidian_vault_path, st.obsidian_subfolder)
                )
            except Exception:
                logger.warning(
                    "Could not write digest %s to the vault", digest.label, exc_info=True
                )
        app.repo.save_digest(digest)
        ctx.update("Digest ready")
        return digest.model_dump(mode="json")

    return run


def live_transcribe(app: AppContext, session_id: str, recording):
    """Build the live-transcription job runner for an active RecordingSession.

    Runs until cancelled (the stop-recording route cancels it before queuing
    the final transcription job).
    """
    from ..audio.capture import list_devices
    from ..transcription.live import LiveSource, LiveTranscriber
    from ..transcription.mentions import MentionSpotter, parse_keywords

    settings = for_meeting(app, app.repo.get(session_id))  # the owner's name, mention keywords
    multi = len(recording.processes) > 1

    def prepare():
        """Everything that blocks (pw-dump, importing torch, building models), in a thread:
        on the event loop it held up every request at the start of a recording."""
        from ..audio.capture import is_browser, source_of

        try:  # a browser's sources say what they are; a team server may have no PipeWire
            devices = {} if is_browser(recording) else {d.id: d for d in list_devices()}
        except Exception:
            devices = {}
        sources = []
        for proc in recording.processes:
            is_system = source_of(proc, devices) == "system"
            if multi:
                speaker = settings.remote_speaker_name if is_system else settings.local_speaker_name
            else:
                speaker = "Speaker"
            # With separate channels the mic is the local user; everything else may hold
            # several voices.
            diarize = settings.live_diarization and (is_system or not multi)
            sources.append(
                LiveSource(
                    path=proc.output_path,
                    speaker=speaker,
                    kind="system" if is_system else "mic",
                    diarize=diarize,
                )
            )

        embedder = clusterer = diarizer = stream_model = None
        if any(src.diarize for src in sources):
            from ..transcription.live_speakers import OnlineClusterer

            embedder = app.models.live_embedder
            if embedder is not None:
                # Profiles are offered in the embedder's own voice space only.
                space = getattr(embedder, "space", PYANNOTE_SPACE)
                cut = thresholds(space, settings)
                clusterer = OnlineClusterer(
                    threshold=cut.cluster,
                    known_threshold=cut.match,
                    known={
                        p.name: p.voices[space]
                        for p in app.repo.list_speakers()
                        if space in p.voices
                    },
                )
                # Never hand the local user's name to a remote voice.
                if multi:
                    clusterer.known.pop(settings.local_speaker_name, None)
            diarizer = app.models.live_rediarizer
            stream_model = app.models.live_stream_model
        return app.models.live_transcriber, sources, embedder, clusterer, diarizer, stream_model

    def match_names(embeddings: dict[str, list[float]], space: str = "") -> dict[str, str]:
        # `space` is the voice space of `embeddings`: the namer's and the live re-diarizer's say
        # their own; else the live embedder's. Only profiles of that space are compared.
        space = space or getattr(app.models.live_embedder, "space", PYANNOTE_SPACE)
        names = app.speakers.match(embeddings, space, thresholds(space, settings).match)
        if multi:  # the local user is on the mic channel, never a remote voice
            names = {k: v for k, v in names.items() if v != settings.local_speaker_name}
        return names

    async def run(ctx: JobContext) -> dict:
        ctx.update("Live transcription")
        stream_model = None
        try:
            prepared = await asyncio.to_thread(prepare)
            transcriber, sources, embedder, clusterer, diarizer, stream_model = prepared
            if stream_model is not None:
                await _attach_streams(stream_model, sources)
        except asyncio.CancelledError:  # stopped before it got going
            return {"segments": 0, "speakers": []}
        namer = None
        voice_space = getattr(embedder, "space", PYANNOTE_SPACE)
        if any(src.stream is not None for src in sources):
            from ..transcription.live_streaming import VoiceNamer

            namer = VoiceNamer(
                embedder,
                match_names=match_names,
                voices=_session_voices(app, session_id, voice_space),
                threshold=thresholds(voice_space, settings).match,
            )
        live = LiveTranscriber(
            transcriber=transcriber,
            sources=sources,
            emit=ctx.emit,
            session_id=session_id,
            interval=settings.live_interval_seconds,
            language=settings.language or None,
            embedder=embedder,
            clusterer=clusterer,
            mentions=MentionSpotter(parse_keywords(settings.mention_keywords)),
            silence_db=settings.live_silence_db,
            adaptive=settings.live_adaptive,
            namer=namer,
            mic_speech_gate=settings.mic_speech_gate,
        )
        app.live[session_id] = live  # read by the copilot
        rediarize = None
        if diarizer is not None:
            from ..transcription.live_rediarize import LiveRediarizer

            rediarizer = LiveRediarizer(
                diarizer,
                live,
                ctx.emit,
                session_id,
                interval=settings.live_rediarize_seconds,
                match_names=match_names,
            )
            rediarize = asyncio.create_task(rediarizer.run())
        try:
            await live.run()
        except asyncio.CancelledError:
            return _live_result(live)
        finally:
            if rediarize is not None:
                rediarize.cancel()
            app.live.pop(session_id, None)
            if namer is not None:
                # Touch the voices again: the next part may start within the hour.
                _session_voices(app, session_id, voice_space)
            for kind, stats in live.stream_stats().items():
                logger.info("Nemotron streaming (%s): %s", kind, stats)
        return _live_result(live)

    return run


async def _attach_streams(stream_model, sources) -> None:
    """Give every diarized source a Nemotron stream. When the model cannot load, the
    sources keep voice clustering (logged; the live status says which one is in use)."""
    try:
        await stream_model.load()
    except Exception:
        logger.warning("Nemotron streaming unavailable; live speakers by voice", exc_info=True)
        return
    from ..transcription.live_streaming import SpeakerTimeline

    for src in sources:
        if src.diarize:
            src.stream = stream_model.stream()
            src.timeline = SpeakerTimeline()


LIVE_VOICES_TTL = 3600.0  # seconds a finished meeting's live voices are kept for its next part


def _session_voices(app: AppContext, session_id: str, space: str = PYANNOTE_SPACE) -> dict:
    """This meeting's streamed speakers' voices (label -> embedding in voice space `space`),
    shared by its parts; other meetings' are dropped an hour after their last live transcript.
    Voices kept in another space (the embedder changed between parts) are dropped: vectors of
    different spaces are never compared."""
    now = time.monotonic()
    for sid, (at, _, _) in list(app.live_voices.items()):
        if sid != session_id and sid not in app.live and now - at > LIVE_VOICES_TTL:
            del app.live_voices[sid]
    _, kept_space, voices = app.live_voices.get(session_id, (now, space, {}))
    if kept_space != space:
        voices = {}
    app.live_voices[session_id] = (now, space, voices)
    return voices


def _live_result(live) -> dict:
    speakers = [c.label for c in live.clusterer.clusters] if live.clusterer else []
    speakers += [s for s in dict.fromkeys(live.names.labels.values()) if s not in speakers]
    return {"segments": len(live.committed), "speakers": speakers}
