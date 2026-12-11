"""Export templates: a person's own layout for a meeting, written with Jinja2 in its sandbox
(docs/plans/2026-12-11-export-templates-and-destinations.md, part 1).

A template sees plain values only: `meeting` (the fields, see `context`) and `parts` (each part of
the built-in note already rendered as markdown, with its `##` heading). Templates are settings
(`Settings.export_templates`), so only the owner writes them; the sandbox still refuses attribute
games and caps `range`."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from jinja2 import ChainableUndefined, TemplateSyntaxError
from jinja2.sandbox import SandboxedEnvironment

from ..config import ExportTemplate
from ..export.templates import PARTS, TranscriptStyle, pick_transcript

logger = logging.getLogger(__name__)

# Starters offered in Settings (copied, then the person's own).
STARTERS: list[ExportTemplate] = [
    ExportTemplate(
        id="starter-client-recap",
        name="Client recap",
        extension="md",
        body="""Hi all,

Thanks for the time on {{ meeting.date }}. A short recap of "{{ meeting.title }}":

{{ meeting.summary }}
{% if meeting.decisions %}

**What we decided**

{% for d in meeting.decisions %}
- {{ d }}
{% endfor %}
{% endif %}
{% if meeting.action_items %}

**Next steps**

{% for a in meeting.action_items %}
- {{ a.text }}{{ " (" ~ a.owner ~ ")" if a.owner }}{{ ", by " ~ a.due if a.due }}
{% endfor %}
{% endif %}
{% if meeting.open_questions %}

**Still open**

{% for q in meeting.open_questions %}
- {{ q }}
{% endfor %}
{% endif %}
""",
    ),
    ExportTemplate(
        id="starter-standup",
        name="Standup",
        extension="md",
        body="""## Standup {{ meeting.date }}

{% for a in meeting.action_items %}
- [{{ "x" if a.done else " " }}] {{ a.owner or "Someone" }}: {{ a.text }}
{% else %}
- No action items.
{% endfor %}
{% if meeting.open_questions %}

Blockers and questions:

{% for q in meeting.open_questions %}
- {{ q }}
{% endfor %}
{% endif %}
""",
    ),
]


class TemplateError(ValueError):
    """A template that does not compile or fails while rendering; `line` when known."""

    def __init__(self, message: str, line: int | None = None):
        super().__init__(message)
        self.line = line


def _mmss(seconds) -> str:
    try:
        s = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    return (
        f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
    )


def _environment() -> SandboxedEnvironment:
    env = SandboxedEnvironment(
        autoescape=False,  # markdown or text, never HTML
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        undefined=ChainableUndefined,  # a missing field is empty, not an error
    )
    env.filters["mmss"] = _mmss
    return env


def check(body: str) -> TemplateError | None:
    """None when `body` compiles, else the error (with its line)."""
    try:
        _environment().from_string(body)
    except TemplateSyntaxError as e:
        return TemplateError(e.message or "Not a valid template", e.lineno)
    return None


def render(body: str, context: dict) -> str:
    """The template with `context`; TemplateError when it does not compile or fails."""
    try:
        template = _environment().from_string(body)
    except TemplateSyntaxError as e:
        raise TemplateError(e.message or "Not a valid template", e.lineno) from e
    try:
        return template.render(**context)
    except Exception as e:  # a failing filter, the sandbox refusing something
        raise TemplateError(str(e) or type(e).__name__) from e


@dataclass
class ContextInputs:
    """What `context` needs besides the session: the rendered parts and the transcript options."""

    parts: dict[str, str]
    style: TranscriptStyle
    resources: list[tuple[str, str]]  # (title, url or "")


def context(session, inputs: ContextInputs, redact: bool) -> dict:
    """The values a template sees, all plain (str, int, bool, lists and dicts of them)."""
    from ..services.notes_chips import plain_notes

    data = session.summary_data
    transcript = session.transcript
    if redact:
        from ..summarization.privacy import redact_transcript

        transcript = redact_transcript(transcript)
    segments = [seg.model_dump() for seg in transcript]
    duration = max((s.end for s in transcript), default=0)
    items = [*(data.action_items if data else []), *session.notes_items]
    notes = session.notes if session.own_notes is None else session.own_notes
    meeting = {
        "id": session.id,
        "title": session.name,
        "date": session.created_at.strftime("%Y-%m-%d"),
        "time": session.created_at.strftime("%H:%M"),
        "duration_minutes": round(duration / 60) if duration else 0,
        "participants": list(session.participants),
        "attendees": list(session.attendees),
        "topics": list(data.topics) if data else [],
        "summary": session.summary or "",
        "decisions": list(data.decisions) if data else [],
        "action_items": [
            {
                "text": a.text,
                "owner": a.owner or "",
                "due": a.due.isoformat() if a.due else "",
                "done": a.done,
            }
            for a in items
        ],
        "open_questions": list(data.open_questions) if data else [],
        "chapters": [
            {"start": c.start, "time": _mmss(c.start), "title": c.title}
            for c in (data.chapters if data else [])
        ],
        "sections": [
            {"title": sec.title, "entries": [e.text for e in sec.entries]}
            for sec in (data.sections if data else [])
        ],
        "agenda": [{"text": a.text, "covered": a.covered} for a in session.agenda],
        "bookmarks": [_bookmark(session, b) for b in session.bookmarks],
        "notes": plain_notes(notes or "").strip(),
        "transcript": [
            {"time": _mmss(start), "start": start, "speaker": speaker, "text": text}
            for speaker, start, text in pick_transcript(segments, inputs.style)
        ],
        "resources": [{"title": t, "url": u} for t, u in inputs.resources],
    }
    return {"meeting": meeting, "parts": {k: inputs.parts.get(k, "") for k in PARTS}}


def _bookmark(session, bookmark) -> dict:
    from ..models.transcript import line_at

    line = line_at(session.transcript, bookmark.at)
    said = f"{line.speaker}: {line.text}" if line is not None else ""
    return {"time": _mmss(bookmark.at), "start": bookmark.at, "note": bookmark.note, "said": said}
