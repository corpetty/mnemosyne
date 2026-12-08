"""Session data models."""

import hashlib
from datetime import date, datetime
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import Field, PrivateAttr, computed_field

from .base import ApiModel
from .transcript import TranscriptSegment


class SessionStatus(StrEnum):
    CREATED = "created"
    RECORDING = "recording"
    ENCODING = "encoding"
    TRANSCRIBING = "transcribing"
    COMPLETED = "completed"
    ERROR = "error"


RecordingSource = Literal["mic", "system", "import"]

DEFAULT_SESSION_NAME = "Untitled Session"


class Recording(ApiModel):
    """One captured audio source. Sources are kept separate on disk so a later
    stage can attribute the mic channel to the local user and diarize only the rest."""

    id: str = Field(default_factory=lambda: str(uuid4())[:8])
    source: RecordingSource
    device_id: int
    device_name: str
    path: str
    created_at: datetime = Field(default_factory=datetime.now)
    # Recording again into a meeting adds a part (services/parts.py): which one, and where it
    # starts on the meeting's timeline (seconds).
    part: int = 0
    offset: float = 0.0


def transcript_hash(segments: list[TranscriptSegment]) -> str:
    h = hashlib.sha1()
    for seg in segments:
        h.update(f"{seg.speaker}\x1f{seg.text}\x1e".encode())
    return h.hexdigest()[:16]


class ActionItem(ApiModel):
    id: str = ""  # stable id across edits and re-summaries (services/summary_ids.py)
    text: str
    owner: str | None = None
    issue_url: str | None = None  # set once an issue was created for this item
    done: bool = False
    follow: bool = False  # someone else's item that its reader waits on (starred)
    live: bool = False  # noted by the live copilot; the final summary did not list it
    at: float | None = None  # seconds: the transcript line where it came up
    due: date | None = None  # a deadline named in the meeting, resolved to a date
    # The cross-meeting task object this item is a mention of (services/task_links.py): 12 hex,
    # shared by every linked mention; "" = not linked (the item is its own task).
    task_id: str = ""
    # Transient, never saved or sent (a private attribute): the label of an offered open task
    # that the summary model says this item continues (summarization/prompts.py, "continues").
    # It travels with the item from the parse through the map-reduce merge to the pipeline,
    # which turns it into a link (services/task_links.py `apply_hints`).
    _continues: str = PrivateAttr(default="")


class NotesItem(ActionItem):
    """An action item typed in the meeting's live notes (phase 11): a task line with a person
    chip (services/notes_items.py). `text`, `owner`, `at` and `done` are derived from the line
    at each fold; `follow`, `due`, `issue_url` and `task_id` are state kept across folds. `id`
    is 16 hex from the line id (task key `<session>:<id>`)."""

    line: str  # the element id of the line's `\n` in the notes document (64 hex)
    by: str = ""  # who added the line or made it a task (a frame's author), "" = not known
    source: Literal["notes"] = "notes"


class CopilotItem(ApiModel):
    text: str
    owner: str | None = None


# "topic": a board topic's heading line; "answer": a question's answer, under its topic.
CopilotKind = Literal["summary", "decision", "action", "question", "topic", "answer"]


class CopilotAdded(ApiModel):
    """One line the copilot added to the meeting's notes (services/copilot_notes.py). Its
    line in the document has the ref `cp:<n>`."""

    kind: CopilotKind
    text: str
    owner: str | None = None  # an action item's
    n: int
    thread: str = ""  # the board topic it belongs to ("" = none: the flat notes)


class BoardItem(ApiModel):
    """A point, decision, action item, question or parked subject of the copilot board
    (services/copilot_board.py)."""

    id: str  # p3, d1, a2, q4, k1: its kind's letter and a number unique in the board
    text: str
    at: float | None = None  # seconds: where it was said
    owner: str | None = None  # an action item's
    answer: str = ""  # a question's, once answered
    answered_at: float | None = None
    section: str = ""  # a point's board section, one of its meeting type's `board_sections`


class WatchItem(ApiModel):
    """Something the meeting's type asks the copilot to watch for (`MeetingType.watch_for`),
    and whether and when it came up."""

    id: str  # w1, w2...
    text: str  # what to watch for, as the type names it
    seen_at: float | None = None  # seconds: when it first came up; None = not yet
    note: str = ""  # what was said about it then
    thread: str | None = None  # the topic it came up in


class BoardThread(ApiModel):
    """One topic of the meeting, in time order."""

    id: str  # t1, t2...
    title: str
    started_at: float | None = None
    status: Literal["active", "done"] = "active"
    agenda: list[int] = Field(default_factory=list)  # agenda points (1-based) it covers
    points: list[BoardItem] = Field(default_factory=list)
    decisions: list[BoardItem] = Field(default_factory=list)
    actions: list[BoardItem] = Field(default_factory=list)
    questions: list[BoardItem] = Field(default_factory=list)


class CopilotBoard(ApiModel):
    """The live copilot's notes as topics (services/copilot_board.py): what is discussed now,
    the topics so far with their items, and the subjects set aside."""

    now: str | None = None  # the thread being discussed
    threads: list[BoardThread] = Field(default_factory=list)
    parked: list[BoardItem] = Field(default_factory=list)
    watch: list[WatchItem] = Field(default_factory=list)  # from the meeting type's watch_for
    next_id: int = 1  # the next item or thread number


class CopilotNotes(ApiModel):
    """The live copilot's running notes (services/copilot.py), kept with the session."""

    session_id: str
    summary: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    action_items: list[CopilotItem] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    agenda_covered: list[int] = Field(default_factory=list)  # agenda points (1-based) discussed
    # The notes as topics (copilot_board): the lists above are then its projection. None: the
    # flat notes (a small model, the setting off, or an older version).
    board: CopilotBoard | None = None
    lines: int = 0  # transcript lines covered
    updated_at: datetime = Field(default_factory=datetime.now)
    # Everything the copilot ever added to this meeting's notes, over all its recordings: an
    # item is added only when none of these is the same (so a deleted or reworded line is
    # never added again).
    added: list[CopilotAdded] = Field(default_factory=list)


class Chapter(ApiModel):
    start: float  # seconds, snapped to the start of a transcript line
    title: str


ClientFactKind = Literal[
    "goal",
    "concern",
    "preference",
    "context",
    "next_meeting",
    "other",
]


class ClientFact(ApiModel):
    """Something a client or customer said about themselves in a meeting (the `client`
    summary style), recorded as said."""

    kind: ClientFactKind = "other"
    text: str
    at: float | None = None  # seconds: the transcript line where it was said


class ResourceMention(ApiModel):
    """Where a resource attached to the meeting came up (services/assets.py): the summary model
    says so; the summary body links the resource at that point too."""

    asset_id: str
    at: float | None = None  # seconds: the transcript line where it came up
    note: str = ""  # what was said about it, a few words


SectionKind = Literal["list", "per_person", "scorecard", "text"]


class SectionEntry(ApiModel):
    """One entry of a summary section: a list item (`text`), a person and their points
    (`label`, `items`), or a scorecard row (`label` = the criterion, `score`, `text` = a note)."""

    label: str = ""
    text: str = ""
    score: str = ""
    items: list[str] = Field(default_factory=list)


class SummarySection(ApiModel):
    """A part of the summary its meeting type asked for (MeetingType.sections), or "Since last
    time" (series memory, id `since_last`). Replaced, not merged, when the summary is made
    again. `id` is the type's section key (named `id`: a shared meeting carries no field with
    "key" in its name, test_shared_meeting.py)."""

    id: str
    title: str
    kind: SectionKind = "list"
    text: str = ""  # a text section's markdown
    entries: list[SectionEntry] = Field(default_factory=list)


class SummaryData(ApiModel):
    """Structured summary produced by the LLM. `summary` on the session keeps
    the markdown body for compatibility."""

    title: str = ""  # short name suggested by the model; used to name untitled sessions
    # Fingerprint of the transcript (speakers + text) the summary was made from.
    source_hash: str = ""
    style: str = "meeting"
    provider: str = ""
    model: str = ""
    topics: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    action_items: list[ActionItem] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    # Where each decision / open question came up (seconds, a line start, or None), in the
    # same order as the lists above. Separate lists so `decisions` stays plain text.
    decision_at: list[float | None] = Field(default_factory=list)
    question_at: list[float | None] = Field(default_factory=list)
    decision_ids: list[str] = Field(default_factory=list)  # stable ids, parallel to decisions
    question_ids: list[str] = Field(default_factory=list)  # stable ids, parallel to open_questions
    # Decision id -> the cross-meeting decision object it belongs to (services/task_links.py).
    decision_links: dict[str, str] = Field(default_factory=dict)
    chapters: list[Chapter] = Field(default_factory=list)
    client_facts: list[ClientFact] = Field(default_factory=list)  # client style only
    # Resources attached to the meeting that came up in it, in time order (services/assets.py).
    resource_mentions: list[ResourceMention] = Field(default_factory=list)
    followup: str = ""  # last drafted follow-up message (email or chat)
    # The meeting type's sections (services/meeting_types.py); [] for most meetings, so the
    # records digest (exclude_defaults) of a meeting without any stays the same.
    sections: list[SummarySection] = Field(default_factory=list)
    # Changed by hand (services/summary_edit.py); a new summary starts unedited, and the UI
    # asks before one replaces edits.
    edited_at: datetime | None = None
    edited_by: str = ""


class Asset(ApiModel):
    """A resource for meetings: a link, or a file kept by Mnemosyne. Assets live in a library;
    a meeting lists the ones attached to it, and one can be attached to several meetings."""

    id: str = Field(default_factory=lambda: str(uuid4())[:8])
    kind: str  # "link" | "file"
    title: str
    url: str | None = None  # a link's address
    filename: str | None = None  # a file's name
    size: int | None = None  # a file's size in bytes
    created_at: datetime = Field(default_factory=datetime.now)
    source: str = "manual"  # "manual" | "calendar" (a link in the calendar event)
    has_text: bool = False  # text was read from the file (it goes to the summary)
    # What it is for in this meeting, in the person's words (per meeting, not per library entry;
    # "" in the library). The summary is told, so it can point to the resource where it fits.
    context: str = ""


class ExternalNotes(ApiModel):
    """Notes another assistant wrote about the meeting (Gemini in Google Meet, Zoom AI
    Companion, Otter, Teams Copilot...). The summary uses them to fill gaps; the transcript
    wins. A meeting with notes and no recording is summarized from the notes."""

    id: str = Field(default_factory=lambda: str(uuid4())[:8])
    source: str  # "Gemini", "Zoom", "Otter", "Teams Copilot", ... or "Other"
    text: str
    filename: str | None = None
    added_at: datetime = Field(default_factory=datetime.now)


class AgendaItem(ApiModel):
    """A point to get through in a meeting; the copilot marks it covered once it came up."""

    text: str
    covered: bool = False


class Bookmark(ApiModel):
    """A moment marked as important, while recording (a shortcut, the tray, a button) or later
    on a transcript line. The summary gives these moments weight."""

    id: str = Field(default_factory=lambda: str(uuid4())[:8])
    at: float  # seconds on the meeting's timeline
    note: str = ""
    created_at: datetime = Field(default_factory=datetime.now)


class Session(ApiModel):
    # 12 hex characters (older meetings keep their 8); the only place meeting ids are made.
    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    name: str = DEFAULT_SESSION_NAME
    status: SessionStatus = SessionStatus.CREATED
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)
    audio_file: str | None = None  # mixed file used for transcription
    recordings: list[Recording] = Field(default_factory=list)
    transcript: list[TranscriptSegment] = Field(default_factory=list)
    summary: str = ""
    summary_data: SummaryData | None = None
    notes: str = ""
    # `notes` above the backend's sections (copilot lines, the summary; services/
    # notes_sections.py `own_notes`); filled by the single-meeting read only, else None
    # (not worked out: readers fall back to `notes`).
    own_notes: str | None = None
    participants: list[str] = Field(default_factory=list)
    # Invitees from the calendar event this session was recorded during (names).
    attendees: list[str] = Field(default_factory=list)
    local_only: bool = False  # never sent to a cloud LLM provider
    copilot_notes: CopilotNotes | None = None  # last notes taken live while recording
    speakers_reviewed: bool = False  # the "who is who" card was completed or dismissed
    bookmarks: list[Bookmark] = Field(default_factory=list)  # in time order
    agenda: list[AgendaItem] = Field(default_factory=list)
    assets: list[Asset] = Field(default_factory=list)  # resources attached, in order added
    external_notes: list[ExternalNotes] = Field(default_factory=list)  # other assistants' notes
    # Its kind (settings.meeting_types, by name); "" = none yet, "none" = chosen none.
    meeting_type: str = ""
    # The calendar series it was recorded during (the event uid without its "@start"); "" = none.
    # Recognizes meeting types and finds the previous meeting of the series.
    series: str = ""
    # On a team server, the person whose meeting it is (services/users.py); "" = nobody's.
    owner_id: str = ""
    # Why the meeting is on legal hold ("" = not held): it and its audio cannot be deleted.
    legal_hold: str = ""
    # The machine that recorded the meeting (library sync, services/sync): its sync id;
    # "" = this machine. Audio, and the work that needs it, stays with the origin.
    origin: str = ""
    # A meeting someone shared WITH this person (phase 8): the sharer's person key (64 hex);
    # "" for our own meetings. Such a meeting never travels in library sync.
    shared_from: str = ""
    # Action items typed in the live notes (task lines with a person chip), in document order;
    # derived at each fold of the notes document (services/notes_items.py).
    notes_items: list[NotesItem] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def summary_stale(self) -> bool:
        """True when the transcript changed (text or speakers) after it was summarized."""
        if not self.summary or self.summary_data is None or not self.summary_data.source_hash:
            return False
        return self.summary_data.source_hash != transcript_hash(self.transcript)


class SessionSummary(ApiModel):
    """Sidebar view of a session. Never carries the transcript."""

    id: str
    name: str
    status: SessionStatus
    created_at: datetime
    updated_at: datetime
    has_transcript: bool
    has_summary: bool
    has_audio: bool = False
    participant_count: int
    local_only: bool = False
    owner_id: str = ""
    origin: str = ""  # see Session.origin
    shared_from: str = ""  # see Session.shared_from
