"""Obsidian markdown export templates."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from datetime import datetime

from ..models.session import ActionItem, ClientFact, NotesItem, SummaryData, SummarySection
from ..services.notes_chips import obsidian_notes, task_line_parts
from ..services.tasks import _norm
from .links import link_known_notes, link_topic

CONTINUED_MARK = "\u21a9 continued in"  # "↩ continued in [[later note]]"


def _yaml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _block(ids: list[str], n: int) -> str:
    """` ^m-<id>`: an Obsidian block id, last on its line; nothing for an item without one."""
    return f" ^m-{ids[n]}" if n < len(ids) and ids[n] else ""


def _id(ids: list[str], n: int) -> str:
    return ids[n] if n < len(ids) else ""


_TASK_LINE = re.compile(r"^(?P<lead>\s*(?:[-*+]|\d+[.)]))\s+\[(?P<box>[ xX])\]\s+(?P<rest>.*)$")


def _task_line_key(rest: str) -> tuple[str, str] | None:
    """(owner, normalized text) of a task line of the notes if it is an action item (it has a
    person chip, services/notes_items.py): the owner is the first person chip's name, the text
    what is left without person and time chips (a meeting chip's title stays). None: a
    checklist line."""
    owner, text = task_line_parts(rest)
    return (owner.strip().casefold(), _norm(text)) if owner and _norm(text) else None


def _plain_task_lines(notes: str, items: list[NotesItem]) -> str:
    """The notes with each task line that IS one of `items` (same owner, same words) as a plain
    bullet, so a vault-wide task query lists the action item once, from the Action Items
    section. Other task lines (checklists) keep their box. Each item matches one line."""
    left: list[tuple[str, str]] = [
        ((i.owner or "").strip().casefold(), _norm(i.text)) for i in items
    ]
    out: list[str] = []
    for line in notes.split("\n"):
        m = _TASK_LINE.match(line)
        key = _task_line_key(m["rest"]) if m else None
        if m and key in left:
            left.remove(key)
            line = f"{m['lead']} {m['rest']}"
        out.append(line)
    return "\n".join(out)


def _is_label(name: str) -> bool:
    return name.startswith("SPEAKER_") or name.upper() == "UNKNOWN"


FACT_HEADINGS = {
    "goal": "Goals",
    "concern": "Concerns",
    "preference": "Preferences",
    "context": "Context",
    "next_meeting": "Next meeting",
    "other": "Other",
}


def _client_facts(facts: list[ClientFact]) -> list[str]:
    """Grouped by kind, in FACT_HEADINGS order, each with the time it was said."""
    lines: list[str] = []
    for kind, heading in FACT_HEADINGS.items():
        group = [f for f in facts if f.kind == kind]
        if not group:
            continue
        if lines:
            lines.append("")
        lines.append(f"### {heading}\n")
        for f in group:
            at = f" ({int(f.at // 60):02d}:{int(f.at % 60):02d})" if f.at is not None else ""
            lines.append(f"- {f.text}{at}")
    return lines


# Headings the vault read-back takes for the summary's own parts (export/note_parse.py): a
# section with such a title gets another heading so its lines never flow back as those.
_TAKEN_HEADINGS = {"summary", "decisions", "action items", "open questions", "others", "agenda"}


def _section_heading(title: str) -> str:
    return f"{title} (section)" if title.strip().lower() in _TAKEN_HEADINGS else title


def _section_lines(sec: SummarySection) -> list[str]:
    """A summary section as markdown lines ([] when it is empty)."""
    if sec.kind == "text":
        return [sec.text.strip()] if sec.text.strip() else []
    if sec.kind == "per_person":
        lines: list[str] = []
        for e in sec.entries:
            lines.append(f"### {e.label or 'Everyone'}\n")
            lines.extend(f"- {i}" for i in e.items)
            lines.append("")
        return lines[:-1]
    if sec.kind == "scorecard":
        if not sec.entries:
            return []
        rows = ["| Criterion | Score | Note |", "| --- | --- | --- |"]
        cell = lambda v: v.replace("|", "\\|")  # noqa: E731
        rows += [f"| {cell(e.label)} | {cell(e.score)} | {cell(e.text)} |" for e in sec.entries]
        return rows
    return [f"- {e.text}" for e in sec.entries]


def render_meeting_note(
    title: str,
    date: datetime,
    participants: list[str],
    transcript_segments: list[dict],
    summary: str,
    notes: str,
    summary_data: SummaryData | None = None,
    tags: list[str] | None = None,
    link_people: bool = True,
    include_transcript: bool = True,
    duration_seconds: float | None = None,
    attendees: list[str] | None = None,
    bookmarks: list[tuple[float, str, str]] | None = None,  # (seconds, line said, note)
    agenda: list[tuple[str, bool]] | None = None,  # (point, covered)
    resources: list[str] | None = None,  # markdown links, one per resource
    external_notes: list[tuple[str, str]] | None = None,  # (source, text) of other assistants
    is_mine: Callable[[ActionItem], bool] | None = None,
    known_notes: Collection[str] | None = None,  # names of vault notes words may link to
    annex: Mapping[str, list[str]] | None = None,  # lines the user added in Obsidian, see below
    continued: Mapping[str, str] | None = None,  # action item id -> note of its later mention
    meeting_note: Callable[[str], tuple[str, str] | None] | None = None,  # id -> (stem, title)
    notes_items: list[NotesItem] | None = None,  # action items typed in the notes
    image_file: Callable[[str, str], str | None] | None = None,  # (sha, ext) -> file in the vault
) -> str:
    """Render a complete Obsidian-compatible note with YAML frontmatter.

    Named participants become [[wikilinks]] (never raw SPEAKER_xx labels);
    action items become tasks so Obsidian's Tasks/Dataview plugins pick them up. With `is_mine`
    only the items it accepts are tasks; the others are plain bullets under "Others", so a
    vault-wide task query lists only the reader's work (None: every item is a task).
    With `known_notes`, words of the summary, decisions, action items, open questions, chapter
    titles and the topics that are the name of one of those notes become [[links]], once per
    section (links.py); the transcript is never linked.
    `annex` holds lines the user wrote under items in the vault (export/note_parse.py), by item
    id, or "@decisions" / "@action_items" / "@others" / "@open_questions" for those right under
    a heading: they are rendered back in their place (services/vault_sync.py).
    `continued` holds, by item id, the note (file name without .md) of the later meeting that
    mentions the same task (services/task_links.py): such an item is not a checkbox, so a
    vault-wide task query lists the task once, but a plain bullet
    `- text (owner) ↩ continued in [[note]] ^m-<id>`.
    The notes' chips (services/notes_chips.py) become text: time chips as `12:34`, person chips as
    [[Name]] with `link_people`, meeting chips as [[stem|title]] when `meeting_note(id)` gives
    that meeting's exported note, else its title.
    `notes_items` (Session.notes_items, services/notes_items.py) are listed in Action Items after
    the summary's, rendered the same way with their ids as block ids; in the Notes section the
    task line of each is a plain bullet (no box), so a vault task query lists it once.
    An image line of the notes is `![[file|caption]]` when `image_file(sha, ext)` gives the file
    the export wrote to attachments/, else `[image: caption]`.
    """
    tags = tags if tags is not None else ["meeting", "mnemosyne"]

    def person(name: str) -> str:
        return f"[[{name}]]" if link_people and not _is_label(name) else name

    annex = annex or {}

    def after(key: str) -> list[str]:
        return list(annex.get(key) or []) if key else []

    def head(key: str) -> list[str]:
        lines = after(f"@{key}")
        return [*lines, ""] if lines else []

    def linker():
        """A function that links the text of one section: each name once across its calls."""
        seen: set[str] = set()
        if not known_notes:
            return lambda text: text
        return lambda text: link_known_notes(text, known_notes, seen)

    fm = [
        "---",
        f"title: {_yaml_str(title)}",
        f"date: {date.strftime('%Y-%m-%d')}",
        f"time: {date.strftime('%H:%M')}",
        "type: meeting-note",
        "source: mnemosyne",
    ]
    if duration_seconds:
        fm.append(f"duration_minutes: {round(duration_seconds / 60)}")
    fm.append("participants: [" + ", ".join(_yaml_str(p) for p in participants) + "]")
    if link_people:
        people = [p for p in participants if not _is_label(p)]
        if people:
            fm.append("people: [" + ", ".join(_yaml_str(f"[[{p}]]") for p in people) + "]")
    if attendees:
        fm.append("attendees: [" + ", ".join(_yaml_str(person(a)) for a in attendees) + "]")
    if summary_data and summary_data.topics:
        topics = [link_topic(t, known_notes or ()) for t in summary_data.topics]
        fm.append("topics: [" + ", ".join(_yaml_str(t) for t in topics) + "]")
    fm.append("tags: [" + ", ".join(tags) + "]")
    fm.append("---")

    sections: list[str] = ["\n".join(fm), f"\n# {title}\n"]

    if participants:
        sections.append("**Participants:** " + ", ".join(person(p) for p in participants) + "\n")

    if summary:
        sections.append("## Summary\n")
        sections.append(linker()(summary))
        sections.append("")

    if summary_data and summary_data.decisions:
        sections.append("## Decisions\n")
        sections.extend(head("decisions"))
        link = linker()
        for n, d in enumerate(summary_data.decisions):
            sections.append(f"- {link(d)}{_block(summary_data.decision_ids, n)}")
            sections.extend(after(_id(summary_data.decision_ids, n)))
        sections.append("")
    action_items = [
        *(summary_data.action_items if summary_data else []),
        *(notes_items or []),
    ]
    if action_items:
        sections.append("## Action Items\n")
        sections.extend(head("action_items"))
        flags = [is_mine is None or is_mine(i) for i in action_items]
        mine = [i for i, f in zip(action_items, flags, strict=True) if f]
        others = [i for i, f in zip(action_items, flags, strict=True) if not f]
        link = linker()  # one section: Others included
        for item in mine:
            owner = f" ({person(item.owner)})" if item.owner else ""
            later = (continued or {}).get(item.id) if item.id else None
            if later:
                sections.append(
                    f"- {link(item.text)}{owner} {CONTINUED_MARK} [[{later}]]{_block([item.id], 0)}"
                )
                sections.extend(after(item.id))
                continue
            issue = f" [issue]({item.issue_url})" if item.issue_url else ""
            box = "x" if item.done else " "
            due = f" 📅 {item.due.isoformat()}" if item.due else ""  # Obsidian Tasks format
            sections.append(f"- [{box}] {link(item.text)}{owner}{issue}{due}{_block([item.id], 0)}")
            sections.extend(after(item.id))
        if others:
            if mine:
                sections.append("")
            sections.append("### Others\n")
            sections.extend(head("others"))
            for item in others:
                who = f"{person(item.owner)}: " if item.owner else ""
                done = " (done)" if item.done else ""
                sections.append(f"- {who}{link(item.text)}{done}{_block([item.id], 0)}")
                sections.extend(after(item.id))
        sections.append("")
    if summary_data:
        if summary_data.open_questions:
            sections.append("## Open Questions\n")
            sections.extend(head("open_questions"))
            link = linker()
            for n, q in enumerate(summary_data.open_questions):
                sections.append(f"- {link(q)}{_block(summary_data.question_ids, n)}")
                sections.extend(after(_id(summary_data.question_ids, n)))
            sections.append("")
        if summary_data.client_facts:
            sections.append("## Client Facts\n")
            sections.extend(_client_facts(summary_data.client_facts))
            sections.append("")
        for sec in summary_data.sections:  # the meeting type's (services/meeting_types.py)
            body = _section_lines(sec)
            if body:
                sections.append(f"## {_section_heading(sec.title)}\n")
                sections.extend(body)
                sections.append("")
        if summary_data.chapters:
            sections.append("## Chapters\n")
            link = linker()
            sections.extend(
                f"- {int(c.start // 60):02d}:{int(c.start % 60):02d} {link(c.title)}"
                for c in summary_data.chapters
            )
            sections.append("")

    if agenda:
        sections.append("## Agenda\n")
        sections.extend(f"- [{'x' if covered else ' '}] {text}" for text, covered in agenda)
        sections.append("")

    if resources:
        sections.append("## Resources\n")
        sections.extend(f"- {r}" for r in resources)
        sections.append("")

    if bookmarks:
        sections.append("## Bookmarks\n")
        for at, said, note in bookmarks:
            line = f"- {int(at // 60):02d}:{int(at % 60):02d}"
            if note:
                line += f" **{note}**"
            if said:
                line += f" {said}"
            sections.append(line)
        sections.append("")

    if notes:
        sections.append("## Notes\n")
        sections.append(
            obsidian_notes(
                _plain_task_lines(notes, notes_items or []), link_people, meeting_note, image_file
            )
        )
        sections.append("")

    for source, text in external_notes or []:
        # A folded callout: there when wanted, out of the way otherwise.
        sections.append(f"> [!note]- Notes by {source}")
        sections.extend(f"> {line}" if line else ">" for line in text.splitlines())
        sections.append("")

    if include_transcript and transcript_segments:
        sections.append("## Transcript\n")
        for seg in transcript_segments:
            speaker = seg.get("speaker", "UNKNOWN")
            start = seg.get("start", 0)
            text = seg.get("text", "").strip()
            minutes = int(start // 60)
            seconds = int(start % 60)
            sections.append(f"**[{minutes:02d}:{seconds:02d}] {speaker}:** {text}\n")

    return "\n".join(sections)
