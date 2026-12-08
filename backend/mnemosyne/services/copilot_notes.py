"""The copilot's points in the meeting's live notes (docs/plans/2026-11-04-summaries-in-notes.md).

While recording, each new summary point, decision, action item or open question of the live
copilot (services/copilot.py) is added ONCE as a line under a "Copilot" heading at the end of
the notes, written as the copilot (shared_notes.COPILOT_AUTHOR) and never rewritten. A line
starts with the Copilot chip and has the shapes of src/lib/notes/copilotLines.ts: a bullet, a
`Decided: ` bullet, a task `text (owner)` (the owner as text: a person chip would make it a
notes item) and a `Question: ` bullet. Its ref is `cp:<n>` (services/notes_sections.py).
With the copilot board (services/copilot_board.py) each topic is a `### <title>` line (also a
`cp:` line, without the chip) with its items after it, and an answered question adds an
`Answered: ` bullet; a later item of a topic goes after that topic's last line.

What was added is server state, `CopilotNotes.added`, not the document: an item is new when no
added entry of its kind is the same (services/tasks.py `same_item`), so a line someone reworded
or deleted is never added again. The heading is put back (at the end) when it is gone and there
is something new to add.

Only the meeting's origin writes these lines (library sync's union would double them), never a
meeting someone shared with this person; nothing without the sidecar or with
`copilot_to_notes` off.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING

from ..models.session import CopilotAdded, CopilotNotes
from . import history, notes_sections, shared_notes
from .origin import is_foreign
from .tasks import same_item

if TYPE_CHECKING:
    from ..api.context import AppContext

logger = logging.getLogger(__name__)

HEADING = "## Copilot"
CHIP = "[Copilot](mnemosyne:by/copilot)"  # src/lib/notes/chips.ts byUrl("copilot")
# Characters notes-core's parser would read as inline markup; escaped so the line says them.
_INLINE = re.compile(r"([\\`*_~\[\]<&|])")


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _escape(text: str) -> str:
    return _INLINE.sub(r"\\\1", text)


def _items(notes: CopilotNotes) -> list[tuple[str, str, str | None, str]]:
    """(kind, text, owner, thread) of every item of the notes, in the panel's order: topic by
    topic for a board (copilot_board.note_items), else the flat lists (thread "")."""
    if notes.board is not None:
        from .copilot_board import note_items

        out = [(k, _clean(t), _clean(o) or None, th) for k, t, o, th in note_items(notes.board)]
        return [x for x in out if x[1]]
    out: list[tuple[str, str, str | None, str]] = []
    out += [("summary", _clean(x), None, "") for x in notes.summary]
    out += [("decision", _clean(x), None, "") for x in notes.decisions]
    out += [("action", _clean(a.text), _clean(a.owner) or None, "") for a in notes.action_items]
    out += [("question", _clean(x), None, "") for x in notes.open_questions]
    return [x for x in out if x[1]]


def new_items(notes: CopilotNotes | None, added: list[CopilotAdded]) -> list[CopilotAdded]:
    """The items of `notes` that nothing in `added` (nor an earlier item of the same notes) of
    the same kind is `same_item` to, numbered on after the highest `n` of `added`."""
    if notes is None:
        return []
    seen = list(added)
    n = max((a.n for a in added), default=-1) + 1
    out = []
    for kind, text, owner, thread in _items(notes):
        # A topic heading is the same one only in the same topic ("Parked" comes back).
        if any(
            a.kind == kind and same_item(a.text, text) and (kind != "topic" or a.thread == thread)
            for a in seen
        ):
            continue
        item = CopilotAdded(kind=kind, text=text, owner=owner, n=n, thread=thread)  # type: ignore[arg-type]
        n += 1
        out.append(item)
        seen.append(item)
    return out


def line_md(item: CopilotAdded) -> str:
    """The item's line of markdown: the chip, then copilotLines.ts `copilotLine`'s shape."""
    text = _escape(_clean(item.text))
    if item.kind == "topic":  # a board topic: a heading inside the Copilot section
        return f"### {text}"
    if item.kind == "action":
        owner = _escape(_clean(item.owner))
        return f"- [ ] {CHIP} " + (f"{text} ({owner})" if owner else text)
    lead = {"decision": "Decided: ", "question": "Question: ", "answer": "Answered: "}.get(
        item.kind, ""
    )
    return f"- {CHIP} {lead}{text}"


def _compose(items: list[CopilotAdded], earlier: list[CopilotAdded] = ()) -> shared_notes.Compose:
    """After the Copilot section's last copilot line, else right after its heading; with no
    such heading, a new one and the lines at the end of the document. A board's items go after
    the last line of their own topic (`earlier`: what was added before, to know which line is
    whose); a new topic's heading and items after the section's last copilot line."""

    def new(group: list[CopilotAdded]) -> list[notes_sections.New]:
        return [notes_sections.New(line_md(i), notes_sections.cp_ref(i.n)) for i in group]

    topic_of = {a.n: a.thread for a in earlier if a.thread}

    def compose(markdown: str, refs: list[dict], tasks: list[dict]):
        s = notes_sections.split(markdown, refs)
        section = s.section(notes_sections.COPILOT)
        if section is None:
            heading = notes_sections.New(HEADING, notes_sections.sec_ref(notes_sections.COPILOT))
            return notes_sections.compose(s.lines, [notes_sections.append(heading, *new(items))])
        mine = [x for x in section.lines if notes_sections.cp_n(x.ref) is not None]
        end = mine[-1] if mine else section.heading
        last_of: dict[str, int] = {}  # topic -> the md_line of its last line in the section
        for x in mine:
            thread = topic_of.get(notes_sections.cp_n(x.ref))
            if thread:
                last_of[thread] = x.md_line
        edits = []
        tail: list[CopilotAdded] = []
        for thread, group in _groups(items):
            if thread and thread in last_of:
                edits.append(notes_sections.insert_after(last_of[thread], *new(group)))
            else:
                tail += group
        if tail:
            edits.append(notes_sections.insert_after(end.md_line, *new(tail)))
        return notes_sections.compose(s.lines, edits)

    return compose


def _groups(items: list[CopilotAdded]) -> list[tuple[str, list[CopilotAdded]]]:
    """Consecutive items of the same topic, in order."""
    out: list[tuple[str, list[CopilotAdded]]] = []
    for i in items:
        if out and out[-1][0] == i.thread:
            out[-1][1].append(i)
        else:
            out.append((i.thread, [i]))
    return out


def append(
    app: AppContext,
    session_id: str,
    items: list[CopilotAdded],
    earlier: list[CopilotAdded] = (),
) -> list[CopilotAdded]:
    """Write `items` into the meeting's notes as the copilot; returns those written ([] when
    nothing was: the setting is off, the meeting is foreign or shared with us, no sidecar, the
    document waits for library sync, or the write failed). From a thread, never the loop."""
    if not items or not app.settings.copilot_to_notes:
        return []
    session = app.sessions.get_session(session_id)
    if session is None or is_foreign(session):  # origin or shared_from: not ours to write
        return []
    if not shared_notes.available():
        return []
    try:
        out = shared_notes.edit_blocking(
            app, session_id, _compose(items, earlier), shared_notes.COPILOT_AUTHOR
        )
    except Exception as e:  # the notes must not stop the copilot
        logger.warning("Could not add the copilot's points to the notes of %s: %s", session_id, e)
        return []
    if not out:
        return []
    history.log(app, session_id, "copilot_notes_added", count=len(items))
    return list(items)


async def add_new(app: AppContext, session_id: str, notes: CopilotNotes) -> list[CopilotAdded]:
    """The items of `notes` not added yet, written (in a thread) and appended to
    `notes.added`; returns them."""
    items = new_items(notes, notes.added)
    if not items:
        return []
    shared_notes._remember_loop(app)
    written = await asyncio.to_thread(append, app, session_id, items, notes.added)
    notes.added = [*notes.added, *written]
    return written
