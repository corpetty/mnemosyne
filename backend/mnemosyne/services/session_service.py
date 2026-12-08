"""Session lifecycle management on top of the repository."""

from __future__ import annotations

import logging
import shutil
from datetime import datetime
from pathlib import Path

from ..events import EventBus
from ..models.session import (
    DEFAULT_SESSION_NAME,
    Recording,
    Session,
    SessionStatus,
    SessionSummary,
    SummaryData,
)
from ..models.transcript import TranscriptSegment
from ..storage.sqlite import SessionRepository
from . import notes_media

logger = logging.getLogger(__name__)


class SessionService:
    def __init__(
        self,
        repo: SessionRepository,
        recordings_dir: Path,
        bus: EventBus | None = None,
        notes_media_dir: Path | None = None,
    ):
        self.repo = repo
        self.recordings_dir = recordings_dir
        self.bus = bus
        # The images of the notes (services/notes_media.py): beside the recordings unless given.
        self.notes_media_dir = notes_media_dir or recordings_dir.parent / "notes_media"

    def _notify(self, session: Session | None) -> Session | None:
        if session is not None and self.bus is not None:
            self.bus.publish(
                {"type": "session", "session_id": session.id, "status": session.status.value}
            )
        return session

    # ---- CRUD ----------------------------------------------------------

    def list_sessions(self) -> list[SessionSummary]:
        return self.repo.list_summaries()

    def get_session(self, session_id: str) -> Session | None:
        return self.repo.get(session_id)

    # The meeting types (settings.meeting_types), set by AppContext; a named meeting without a
    # type takes the first that recognizes it (services/meeting_types.py `match_type`).
    type_source = None
    # Set by AppContext: what match_type needs besides the title (attendees, emails, series,
    # organization), and what a meeting does once it has a type (its playbook).
    type_context = None
    on_typed = None

    def _typed(self, session: Session | None) -> Session | None:
        if session is None or session.meeting_type or self.type_source is None:
            return session
        from .meeting_types import match_type

        extra = self.type_context(session) if self.type_context is not None else {}
        kind = match_type(session.name, self.type_source(), **extra)
        if kind is None:
            return session
        fields: dict = {"meeting_type": kind.name}
        if kind.local_only:
            fields["local_only"] = True
        typed = self.repo.update_fields(session.id, **fields)
        if typed is not None and self.on_typed is not None:
            self.on_typed(typed.id)
            typed = self.repo.get(typed.id) or typed
        return typed

    def recognize(self, session_id: str) -> Session | None:
        """Give a meeting without a type the one its calendar event, people or title say."""
        return self._notify(self._typed(self.repo.get(session_id)))

    def create_session(
        self, name: str = DEFAULT_SESSION_NAME, created_at: datetime | None = None
    ) -> Session:
        """`created_at`: when the meeting happened, if not now (a recording handed over later)."""
        when = {"created_at": created_at} if created_at is not None else {}
        session = self._typed(self.repo.save(Session(name=name, own_notes="", **when)))
        logger.info("Created session %s: %s", session.id, session.name)
        return self._notify(session)

    def rename_session(self, session_id: str, name: str) -> Session | None:
        return self._notify(self._typed(self.repo.update_fields(session_id, name=name)))

    def set_meeting_type(self, session_id: str, name: str) -> Session | None:
        """Choose a meeting's type ("none" for none); a local-only type makes it local-only."""
        from .meeting_types import NONE

        fields: dict = {"meeting_type": name or NONE}
        kind = next(
            (t for t in (self.type_source() if self.type_source else []) if t.name == name), None
        )
        if kind is not None and kind.local_only:
            fields["local_only"] = True
        session = self.repo.update_fields(session_id, **fields)
        if session is not None and kind is not None and self.on_typed is not None:
            self.on_typed(session_id)
            session = self.repo.get(session_id) or session
        return self._notify(session)

    def update_notes(self, session_id: str, notes: str) -> Session | None:
        return self.repo.update_fields(session_id, notes=notes)

    # Set by AppContext: called before a meeting is deleted, returns what to do once it is
    # (its publications' files and hosted copies removed, services/publishing.py).
    before_delete = None

    def delete_session(self, session_id: str) -> bool:
        after = None
        if self.before_delete is not None:
            try:
                after = self.before_delete(session_id)
            except Exception:
                logger.warning("Could not prepare %s for deletion", session_id, exc_info=True)
        if not self.repo.delete(session_id):
            return False
        if after is not None:
            try:
                after()
            except Exception:
                logger.warning("Cleanup after deleting %s failed", session_id, exc_info=True)
        recording_dir = self.recordings_dir / session_id
        if recording_dir.exists():
            shutil.rmtree(recording_dir, ignore_errors=True)
        try:  # the notes' images go with the meeting (their rows went with it)
            notes_media.remove_folder(self.notes_media_dir, session_id)
        except ValueError:  # not a usable folder name: nothing of ours is there
            pass
        logger.info("Deleted session %s", session_id)
        if self.bus is not None:
            self.bus.publish({"type": "session", "session_id": session_id, "status": "deleted"})
        return True

    # ---- pipeline state ------------------------------------------------

    # Whether a meeting is being recorded right now (set by AppContext): its status stays
    # "recording" whatever a job finishing meanwhile (a transcription of earlier parts) sets.
    is_recording = None

    def _keeps_recording(self, session_id: str, status: SessionStatus) -> bool:
        return (
            self.is_recording is not None
            and status not in (SessionStatus.RECORDING, SessionStatus.ENCODING)
            and self.is_recording(session_id)
        )

    def set_status(self, session_id: str, status: SessionStatus) -> Session | None:
        if self._keeps_recording(session_id, status):
            return self.get_session(session_id)
        return self._notify(self.repo.update_fields(session_id, status=status))

    def set_audio(
        self,
        session_id: str,
        audio_file: str,
        recordings: list[Recording],
        *,
        quiet: bool = False,
    ) -> None:
        """`quiet`: only the files' paths changed (encryption): no new version for sync."""
        self.repo.add_recordings(session_id, recordings, quiet=quiet)
        self._notify(self.repo.update_fields(session_id, audio_file=audio_file))

    def set_transcript(self, session_id: str, segments: list[TranscriptSegment]) -> Session | None:
        speakers = list(dict.fromkeys(s.speaker for s in segments if s.speaker != "UNKNOWN"))
        self.repo.replace_segments(session_id, segments)
        fields: dict = {"participants": speakers}
        if not self._keeps_recording(session_id, SessionStatus.COMPLETED):
            fields["status"] = SessionStatus.COMPLETED
        return self._notify(self.repo.update_fields(session_id, **fields))

    def set_summary(
        self, session_id: str, summary: str, data: SummaryData | None = None
    ) -> Session | None:
        return self._notify(self.repo.update_fields(session_id, summary=summary, summary_data=data))
