"""The live copilot's notes as a board of topics (docs/plans/2026-12-07-copilot-board-meeting-
types-virtual-mic.md, part 1).

The meeting is a list of topics (threads) in time order, each with its points, decisions,
action items and questions; `now` is the topic being discussed and `parked` the subjects set
aside. The model never rewrites the board: it is shown the board with its ids and answers with
operations (`ops`) on them, which `apply_ops` checks and applies. Every item keeps the time it
was said, nothing churns, and an answered question keeps its answer.

`CopilotNotes`' flat lists stay as the board's projection (`project`), so the summary hint, the
to-dos carried into the summary, the copilot's Ask and older peers read them as before.

A meeting type (services/meeting_types.py) shapes the board: its `board_sections` are sections
a point can be sorted into ("Blockers", "Risks"), and its `watch_for` subjects are kept on the
board (`watch`) and marked when they first come up.

Pure functions only: services/copilot.py calls the model and stores the result.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..models.session import BoardItem, BoardThread, CopilotBoard, CopilotItem, WatchItem
from ..summarization.prompts import mmss, parse_seconds
from .tasks import same_item

MAX_NEW_THREADS = 2  # per update: a model that opens a topic for every remark is held back
SHOWN_POINTS = 4  # points of an active topic shown to the model (older ones are summed up)
MAX_TEXT = 300

BOARD_PROMPT = """\
You keep live notes for a meeting that is still in progress, organised by topic. You get the
notes so far (topics with ids in brackets) and the transcript lines spoken since, each with its
time [MM:SS]. Update the notes with operations; never repeat what is there already.
Respond with ONLY a JSON object: {"ops": [ ... ]}, each op one of:
 {"op": "topic", "title": "<2-6 words>", "at": "<MM:SS>"}   a new subject starts (it becomes
     the current topic); only for a real change of subject, not for every remark
 {"op": "now", "topic": "<id>"}            the meeting went back to an earlier topic
 {"op": "point", "topic": "<id>", "text": "<what was said or argued, one short sentence>",
     "at": "<MM:SS>"}
 {"op": "decision", "topic": "<id>", "text": "<what was agreed>", "at": "<MM:SS>"}
 {"op": "action", "topic": "<id>", "text": "<task>", "owner": "<speaker label or name, or
     null>", "at": "<MM:SS>"}                  only commitments someone made or accepted
 {"op": "question", "topic": "<id>", "text": "<question raised>", "at": "<MM:SS>"}
 {"op": "answer", "question": "<id>", "text": "<the answer, short>", "at": "<MM:SS>"}
 {"op": "park", "text": "<subject set aside for later>", "at": "<MM:SS>"}
 {"op": "done", "topic": "<id>"}           a topic was wrapped up
 {"op": "edit", "id": "<item id>", "text": "<corrected text>"}   only to fix a wrong item
A new topic's own items may name it "new" as their topic. Leave "topic" out to mean the current
topic. Times are the bracketed times of the lines. Use speaker labels as they appear; do not
invent names. Keep points few and short: what matters, not every sentence. An empty list when
nothing new was said: {"ops": []}."""

AGENDA_BOARD_PROMPT = """
The meeting has an agenda (numbered below). A "topic" op may carry "agenda": [<numbers>] for the
agenda points it covers, and {"op": "agenda", "topic": "<id>", "points": [<numbers>]} links an
existing topic to agenda points."""

SECTIONS_PROMPT = """
This kind of meeting sorts its points into sections: {names}. Give a "point" op a "section" with
one of these names when the point belongs there; leave it out otherwise."""

WATCH_PROMPT = """
Watch for the subjects listed under "Watch for" (ids in brackets). The first time one comes up,
add {"op": "seen", "watch": "<id>", "topic": "<id>", "text": "<what was said about it, short>",
"at": "<MM:SS>"}. Only when it is really discussed, not for a passing word."""


def _clean(text: Any) -> str:
    return " ".join(text.split())[:MAX_TEXT] if isinstance(text, str) else ""


def _owner(value: Any) -> str | None:
    owner = _clean(value)
    return None if not owner or owner.lower() in ("null", "none", "unknown") else owner


# ---- the board for the model -------------------------------------------------------------


def render(board: CopilotBoard | None, agenda: list[str] | None = None) -> str:
    """The board as the model is shown it: topics with ids and times, the active ones with
    their latest points, every open decision, action and question, the parked subjects and what
    to watch for."""
    lines: list[str] = []
    if agenda:
        lines.append("Agenda:")
        lines += [f"{i}. {t}" for i, t in enumerate(agenda, 1)]
        lines.append("")
    if board is not None and board.watch:
        lines.append("Watch for:")
        lines += [
            f"[{w.id}] {w.text}"
            + (f" (came up at {mmss(w.seen_at)})" if w.seen_at is not None else " (not yet)")
            for w in board.watch
        ]
        lines.append("")
    if board is None or not (board.threads or board.parked):
        lines.append("Notes so far: none yet.")
        return "\n".join(lines)
    lines.append("Notes so far:")
    for t in board.threads:
        state = "current" if t.id == board.now else t.status
        when = f", from {mmss(t.started_at)}" if t.started_at is not None else ""
        agenda_part = f", agenda {', '.join(map(str, t.agenda))}" if t.agenda else ""
        lines.append(f"[{t.id}] {t.title} ({state}{when}{agenda_part})")
        if t.status == "active" or t.id == board.now:
            hidden = len(t.points) - SHOWN_POINTS
            if hidden > 0:
                lines.append(f"  ({hidden} earlier points)")
            lines += [
                f"  point [{p.id}] " + (f"({p.section}) " if p.section else "") + p.text
                for p in t.points[-SHOWN_POINTS:]
            ]
        else:
            lines.append(f"  ({len(t.points)} points)")
        lines += [f"  decided [{d.id}] {d.text}" for d in t.decisions]
        lines += [
            f"  to do [{a.id}] {a.text}" + (f" ({a.owner})" if a.owner else "") for a in t.actions
        ]
        for q in t.questions:
            lines.append(
                f"  answered [{q.id}] {q.text} -> {q.answer}"
                if q.answer
                else f"  open question [{q.id}] {q.text}"
            )
    if board.parked:
        lines.append("Parked: " + "; ".join(f"[{k.id}] {k.text}" for k in board.parked))
    return "\n".join(lines)


def system_prompt(
    agenda: list[str] | None, sections: list[str] | None = None, watch: bool = False
) -> str:
    prompt = BOARD_PROMPT + (AGENDA_BOARD_PROMPT if agenda else "")
    if sections:
        prompt += SECTIONS_PROMPT.format(names=", ".join(f'"{s}"' for s in sections))
    return prompt + (WATCH_PROMPT if watch else "")


def clean_names(names: list[str] | None) -> list[str]:
    """A meeting type's section or watch-for names, stripped, without blanks or repeats."""
    out: list[str] = []
    for name in names or []:
        name = _clean(name)[:80]
        if name and not any(name.casefold() == x.casefold() for x in out):
            out.append(name)
    return out


def seed_watch(board: CopilotBoard | None, watch_for: list[str] | None) -> CopilotBoard | None:
    """`board` with the meeting type's watch-for subjects it does not have yet (a copy; the
    board itself when there are none to add). Subjects already on it stay, seen or not."""
    have = {w.text.casefold() for w in board.watch} if board is not None else set()
    names = [n for n in clean_names(watch_for) if n.casefold() not in have]
    if not names:
        return board
    b = board.model_copy(deep=True) if board else CopilotBoard()
    for name in names:
        b.watch.append(WatchItem(id=f"w{b.next_id}", text=name))
        b.next_id += 1
    return b


def user_prompt(board: CopilotBoard | None, agenda: list[str] | None, new_lines: list[str]) -> str:
    return render(board, agenda) + "\n\nTranscript lines since then:\n" + "\n".join(new_lines)


# ---- the model's answer --------------------------------------------------------------------


def parse_ops(raw: str) -> list[dict] | None:
    """The `ops` list of the model's reply; None when there is no readable one (an empty list
    is a valid answer: nothing new)."""
    for cand in _candidates(raw):
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("ops"), list):
            return [op for op in obj["ops"] if isinstance(op, dict)]
        if isinstance(obj, list) and obj and all(isinstance(op, dict) for op in obj):
            return obj  # the list of ops alone
    return None


def _candidates(raw: str) -> list[str]:
    out = [m.group(1) for m in re.finditer(r"```(?:json)?\s*(.*?)```", raw, re.S)]
    for open_, close in (("{", "}"), ("[", "]")):
        start, end = raw.find(open_), raw.rfind(close)
        if start != -1 and end > start:
            out.append(raw[start : end + 1])
    return out


# ---- applying operations -------------------------------------------------------------------


class _Board:
    """A working copy with lookups by id."""

    def __init__(self, board: CopilotBoard | None):
        self.b = board.model_copy(deep=True) if board else CopilotBoard()
        self.new_threads = 0
        self.last_new: str | None = None  # the topic a "new" reference means

    def next(self, prefix: str) -> str:
        n = self.b.next_id
        self.b.next_id += 1
        return f"{prefix}{n}"

    def thread(self, ref: Any) -> BoardThread | None:
        """A topic by id; "new" = the topic opened last in this update; missing = the current
        topic (or the last one); none at all = an "Opening" topic is started."""
        if isinstance(ref, str) and ref.strip().lower() == "new" and self.last_new:
            ref = self.last_new
        if isinstance(ref, str) and ref.strip():
            found = next((t for t in self.b.threads if t.id == ref.strip()), None)
            if found is not None:
                return found
        current = next((t for t in self.b.threads if t.id == self.b.now), None)
        if current is not None:
            return current
        if self.b.threads:
            return self.b.threads[-1]
        return self.open("Opening", None, force=True)

    def open(self, title: str, at: float | None, force: bool = False) -> BoardThread | None:
        current = next((t for t in self.b.threads if t.id == self.b.now), None)
        same = next((t for t in reversed(self.b.threads) if same_item(t.title, title)), None)
        if same is not None:  # back to a topic of the same name
            same.status = "active"
            self.b.now = same.id
            self.last_new = same.id
            return same
        if not force and self.new_threads >= MAX_NEW_THREADS:
            return current
        thread = BoardThread(id=self.next("t"), title=title, started_at=at)
        self.b.threads.append(thread)
        self.b.now = thread.id
        self.last_new = thread.id
        self.new_threads += 1
        return thread

    def item(self, item_id: Any) -> tuple[BoardThread | None, list[BoardItem], BoardItem] | None:
        if not isinstance(item_id, str):
            return None
        item_id = item_id.strip()
        for t in self.b.threads:
            for items in (t.points, t.decisions, t.actions, t.questions):
                for x in items:
                    if x.id == item_id:
                        return t, items, x
        for x in self.b.parked:
            if x.id == item_id:
                return None, self.b.parked, x
        return None


_KINDS = {"point": ("points", "p"), "decision": ("decisions", "d"), "action": ("actions", "a")}
_KINDS["question"] = ("questions", "q")


def apply_ops(
    board: CopilotBoard | None,
    ops: list[dict],
    agenda_size: int = 0,
    sections: list[str] | None = None,
) -> CopilotBoard:
    """`board` with `ops` applied (a copy). Ops naming unknown ids, with no text, or repeating
    an item the board has (`same_item`, same kind, same topic) are skipped. A point's section
    is kept only when it is one of `sections` (any case)."""
    w = _Board(board)
    allowed = {s.casefold(): s for s in clean_names(sections)}
    for op in ops:
        kind = str(op.get("op") or "").strip().lower()
        at = parse_seconds(op.get("at"))
        text = _clean(op.get("text"))
        if kind in ("topic", "thread"):
            title = _clean(op.get("title") or op.get("text"))[:80]
            if title:
                thread = w.open(title, at)
                if thread is not None:
                    _link_agenda(thread, op.get("agenda"), agenda_size)
        elif kind == "now":
            thread = w.thread(op.get("topic") or op.get("thread"))
            if thread is not None:
                thread.status = "active"
                w.b.now = thread.id
        elif kind in _KINDS and text:
            thread = w.thread(op.get("topic") or op.get("thread"))
            if thread is None:
                continue
            field, prefix = _KINDS[kind]
            items: list[BoardItem] = getattr(thread, field)
            if any(same_item(x.text, text) for x in items):
                continue
            owner = _owner(op.get("owner")) if kind == "action" else None
            section = allowed.get(_clean(op.get("section")).casefold(), "")
            if kind != "point":
                section = ""
            items.append(
                BoardItem(id=w.next(prefix), text=text, at=at, owner=owner, section=section)
            )
        elif kind == "seen":
            ref = _clean(op.get("watch") or op.get("id"))
            item = next((x for x in w.b.watch if x.id == ref), None)
            if item is not None and item.seen_at is None:
                thread = w.thread(op.get("topic") or op.get("thread")) if w.b.threads else None
                started = thread.started_at if thread is not None else None
                item.seen_at = at if at is not None else (started or 0.0)
                item.note = text
                item.thread = thread.id if thread is not None else None
        elif kind == "answer" and text:
            found = w.item(op.get("question") or op.get("id"))
            if found is not None and found[2].id.startswith("q") and not found[2].answer:
                found[2].answer = text
                found[2].answered_at = at
        elif kind == "park" and text:
            if not any(same_item(x.text, text) for x in w.b.parked):
                w.b.parked.append(BoardItem(id=w.next("k"), text=text, at=at))
        elif kind == "done":
            thread = w.thread(op.get("topic") or op.get("thread"))
            if thread is not None:
                thread.status = "done"
                if w.b.now == thread.id:
                    w.b.now = None
        elif kind == "edit" and text:
            found = w.item(op.get("id"))
            if found is not None:
                found[2].text = text
        elif kind == "agenda":
            thread = w.thread(op.get("topic") or op.get("thread"))
            if thread is not None:
                _link_agenda(thread, op.get("points"), agenda_size)
    return w.b


def _link_agenda(thread: BoardThread, points: Any, size: int) -> None:
    if not isinstance(points, list):
        return
    ok = {n for n in points if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= size}
    thread.agenda = sorted(set(thread.agenda) | ok)


# ---- what the rest of the app reads --------------------------------------------------------


def project(board: CopilotBoard) -> dict:
    """The flat lists of `CopilotNotes` from the board: one summary bullet per topic, every
    decision and action item, the questions still open, the agenda points covered."""
    summary = []
    for t in board.threads:
        points = "; ".join(p.text for p in t.points[-2:])
        summary.append(f"{t.title}: {points}" if points else t.title)
    return {
        "summary": summary,
        "decisions": [d.text for t in board.threads for d in t.decisions],
        "action_items": [
            CopilotItem(text=a.text, owner=a.owner) for t in board.threads for a in t.actions
        ],
        "open_questions": [q.text for t in board.threads for q in t.questions if not q.answer],
        "agenda_covered": sorted({n for t in board.threads for n in t.agenda}),
    }


def note_items(board: CopilotBoard) -> list[tuple[str, str, str | None, str]]:
    """(kind, text, owner, thread) of what the notes show, topic by topic: the topic's heading,
    its points, decisions, action items, questions and answers; then the parked subjects."""
    out: list[tuple[str, str, str | None, str]] = []
    for t in board.threads:
        out.append(("topic", t.title, None, t.id))
        out += [("summary", _point(p), None, t.id) for p in t.points]
        out += [("decision", d.text, None, t.id) for d in t.decisions]
        out += [("action", a.text, a.owner, t.id) for a in t.actions]
        for q in t.questions:
            out.append(("question", q.text, None, t.id))
            if q.answer:
                out.append(("answer", f"{q.text}: {q.answer}", None, t.id))
    if board.parked:
        out.append(("topic", "Parked", None, "parked"))
        out += [("summary", k.text, None, "parked") for k in board.parked]
    seen = [x for x in board.watch if x.seen_at is not None]
    if seen:  # only once they came up: a notes line is written once and never changed
        out.append(("topic", "Watch for", None, "watch"))
        out += [("summary", _watched(x), None, "watch") for x in seen]
    return out


def _point(p: BoardItem) -> str:
    return f"{p.section}: {p.text}" if p.section else p.text


def _watched(x: WatchItem) -> str:
    return f"{x.text} (came up at {mmss(x.seen_at)})" + (f": {x.note}" if x.note else "")


def hint(board: CopilotBoard) -> str:
    """The board for the final summary: topics with their times and items. Empty when there
    is nothing on it."""
    lines = []
    for t in board.threads:
        when = f"[{mmss(t.started_at)}] " if t.started_at is not None else ""
        lines.append(f"- {when}{t.title}")
        lines += [f"  - {_point(p)}" for p in t.points]
        lines += [f"  - Decided: {d.text}" for d in t.decisions]
        lines += ["  - To do: " + a.text + (f" ({a.owner})" if a.owner else "") for a in t.actions]
        for q in t.questions:
            lines.append(
                f"  - Question: {q.text}" + (f" Answer: {q.answer}" if q.answer else " (open)")
            )
    if board.parked:
        lines.append("- Parked for later: " + "; ".join(k.text for k in board.parked))
    if board.watch:
        lines.append(
            "- Watched for (this kind of meeting asks for them): "
            + "; ".join(
                _watched(x) if x.seen_at is not None else f"{x.text} (never came up)"
                for x in board.watch
            )
        )
    if not lines:
        return ""
    return (
        "Notes an assistant took live during the meeting, by topic with the time each started "
        "(may be incomplete or wrong; the transcript wins; the topics may help to find the "
        "chapters):\n" + "\n".join(lines)
    )
