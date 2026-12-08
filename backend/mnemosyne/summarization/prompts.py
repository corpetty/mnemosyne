"""Prompt templates for transcript summarization.

The model is asked for a JSON object with a markdown summary plus structured
fields. `parse_summary_response` is tolerant: if the model ignores the format,
its whole reply becomes the summary and the structured fields stay empty.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import get_args

from ..config import TypeSection
from ..models.session import (
    ActionItem,
    Chapter,
    ClientFact,
    ClientFactKind,
    ResourceMention,
    SectionEntry,
    SummaryData,
    SummarySection,
)

STYLES: dict[str, str] = {
    "meeting": (
        "You are a meeting summarizer for a small engineering team. Focus on what was "
        "discussed, what was decided, and who committed to what."
    ),
    "standup": (
        "You are summarizing a daily standup. For each person capture what they did, what "
        "they will do next, and any blockers. Keep it terse."
    ),
    "interview": (
        "You are summarizing an interview or user conversation. Capture the interviewee's "
        "key statements, insights, pain points and any follow-ups, staying faithful to their words."
    ),
    "lecture": (
        "You are summarizing a talk or lecture. Capture the main argument, key concepts with "
        "brief explanations, and any references or resources mentioned."
    ),
    "brainstorm": (
        "You are summarizing a brainstorming session. List every distinct idea raised, group "
        "related ones, and note which got traction or objections."
    ),
    "client": (
        "You are summarizing a meeting with a client or customer. Capture what the client said "
        "about their goals, concerns, preferences and situation, what each side agreed to do, "
        "and when they meet next."
    ),
}

FORMAT_INSTRUCTIONS = """\
Respond with ONLY a JSON object, no prose before or after, with exactly these keys:
{
  "title": "<3 to 7 word title for this conversation, no quotes or trailing punctuation>",
  "summary": "<markdown: 1-3 short paragraphs or bullet points covering the key discussion>",
  "topics": ["<3-8 short topic labels>"],
  "decisions": [{"text": "<a decision or agreement reached>", "at": "<MM:SS>"}],
  "action_items": [{"text": "<task>", "owner": "<speaker label, name or null>", "at": "<MM:SS>",
                    "due": "<YYYY-MM-DD when a deadline is said, else null>"}],
  "open_questions": [{"text": "<an unresolved question or thing to follow up>", "at": "<MM:SS>"}],
  "chapters": [{"start": "<MM:SS of the line where it begins>", "title": "<2 to 6 words>"}]
}
Rules:
- Use the speaker labels exactly as they appear in the transcript; do not invent names.
- Do not put action items or decisions inside the summary text; use the fields.
- If the transcript is short or trivial, keep everything proportionally brief.
- Decisions, action items and open questions may be empty lists. Each "at" is the timestamp
  of the transcript line where the item comes up, exactly as it appears in brackets.
- Chapters split the conversation by topic in time order, 3 to 8 of them (1 or 2 for a short
  one); the first starts at the first line. Use timestamps exactly as they appear in brackets.
- Action items are explicit commitments only: something a person said they will do, or was
  clearly asked to do and accepted. One item per commitment; merge repeats. Do not restate a
  decision or a point of discussion as a task, and no vague "follow up on X" or "look into X"
  unless someone committed to it. When in doubt, leave it out: few sharp items beat many.
- Plain, short sentences in the words the people used; do not rephrase into formal language.
  Never add a detail that was not said: no deadlines, weekdays, documents, steps or reasons of
  your own. An action item is what someone promised to do, with the deadline exactly as said
  ("by the end of the month", "this week") or none.
- When the instructions list open tasks from earlier meetings with labels, an action item may
  carry the optional key "continues": "<label>" if it is the same commitment as one of them.
  Only labels from that list; leave the key out otherwise.
- Output must be valid JSON (escape quotes and newlines inside strings).
"""


CLIENT_FACT_KINDS: tuple[str, ...] = get_args(ClientFactKind)

CLIENT_FORMAT = """\
Also include the key "client_facts" in the JSON object:
  "client_facts": [{"kind": "<one of: KINDS>",
                    "text": "<the fact, attributed: Client said ... / Name said ...>",
                    "at": "<MM:SS>"}]
Rules for the client facts:
- Only what was actually said, attributed to who said it; keep amounts, dates and names as
  they were said, do not estimate, calculate or fill in anything, and add no advice or
  opinions of your own.
- One fact per item. goal: what the client wants to achieve; concern: a problem, worry or
  objection they raised; preference: how they want things done, what they will or will not
  accept; context: their situation (team, budget, timeline, tools, what changed since last
  time); next_meeting: when the next meeting or check-in is; other.
- client_facts may be an empty list; each "at" is the timestamp of the line where it was
  said. When merging parts, keep every distinct fact with its earliest "at".
""".replace("KINDS", ", ".join(CLIENT_FACT_KINDS))


# The JSON shape of each kind of section (meeting type playbooks).
SECTION_SHAPES = {
    "list": '["<item>", ...]',
    "per_person": '[{"person": "<name or speaker label>", "items": ["<point>", ...]}]',
    "scorecard": '[{"criterion": "<what is rated>", "score": "<short rating>", "note": "<why>"}]',
    "text": '"<markdown, a few short lines>"',
}


def sections_instructions(sections: list[TypeSection] | None) -> str:
    """Asks for the meeting type's sections as the key "sections" of the JSON object."""
    if not sections:
        return ""
    lines = [
        f'  "{s.key}": {SECTION_SHAPES[s.kind]}'
        + ("," if i < len(sections) - 1 else "")
        + f"  // {s.title}"
        + (f": {' '.join(s.prompt.split())}" if s.prompt.strip() else "")
        for i, s in enumerate(sections)
    ]
    return (
        'Also include the key "sections" in the JSON object, with exactly these keys:\n'
        '"sections": {\n' + "\n".join(lines) + "\n}\n"
        "Rules for the sections: fill each from what was said, in the shape shown (the // "
        'comment says what goes in it and is not part of the JSON); an empty list or "" when '
        "the meeting gave nothing for it. Use speaker labels or names as in the transcript. When "
        "merging parts, merge each section by its key: keep every distinct item, one entry per "
        "person or criterion.\n"
    )


def format_instructions(style: str, sections: list[TypeSection] | None = None) -> str:
    return (
        FORMAT_INSTRUCTIONS
        + (CLIENT_FORMAT if style == "client" else "")
        + sections_instructions(sections)
    )


def get_system_prompt(
    segment_count: int,
    style: str = "meeting",
    extra: str = "",
    sections: list[TypeSection] | None = None,
) -> str:
    base = STYLES.get(style, STYLES["meeting"])
    brevity = " The transcript is short; be very brief." if segment_count < 10 else ""
    extra_block = (
        f"\nAdditional instructions from the user:\n{extra.strip()}\n" if extra.strip() else ""
    )
    return f"{base}{brevity}\n{extra_block}\n{format_instructions(style, sections)}"


def transcript_lines(segments: list[dict]) -> list[str]:
    lines = []
    for seg in segments:
        speaker = seg.get("speaker", "UNKNOWN")
        text = seg.get("text", "").strip()
        lines.append(f"[{mmss(seg.get('start', 0))}] {speaker}: {text}")
    return lines


def mmss(seconds: float) -> str:
    return f"{int(seconds // 60):02d}:{int(seconds % 60):02d}"


def format_transcript_for_llm(segments: list[dict]) -> str:
    return "\n".join(transcript_lines(segments))


def split_lines(lines: list[str], max_chars: int) -> list[tuple[int, int]]:
    """[start, end) line ranges whose joined text stays under max_chars (a single longer
    line gets a range of its own)."""
    ranges: list[tuple[int, int]] = []
    start, size = 0, 0
    for i, line in enumerate(lines):
        cost = len(line) + 1
        if i > start and size + cost > max_chars:
            ranges.append((start, i))
            start, size = i, 0
        size += cost
    if start < len(lines):
        ranges.append((start, len(lines)))
    return ranges


def partial_instructions(part: int, total: int, start: str, end: str) -> str:
    return (
        f"\nThis transcript is part {part} of {total} of a longer conversation "
        f"({start} to {end}). Summarize only this part; the parts are merged afterwards. "
        "Chapters must use timestamps from this part.\n"
    )


REDUCE_PROMPT = """\
You merge partial notes of one long conversation into a single summary. The input is a JSON
list of parts in time order, each with its own summary, topics, decisions, action items, open
questions and chapters (timestamps in MM:SS or H:MM:SS are from the full conversation).
Write one coherent summary of the whole conversation, remove duplicates across parts, keep
every distinct decision and action item (one item per commitment: merge repeats, and do not
turn decisions or discussion into tasks), drop open questions that a later part resolved,
and merge chapters into 3 to 12 for the whole conversation, keeping their original timestamps.
Keep each item's "at" timestamp (the earliest one when you merge duplicates).
"""


def reduce_system_prompt(
    style: str = "meeting", extra: str = "", sections: list[TypeSection] | None = None
) -> str:
    base = STYLES.get(style, STYLES["meeting"])
    extra_block = (
        f"\nAdditional instructions from the user:\n{extra.strip()}\n" if extra.strip() else ""
    )
    return f"{base}\n{REDUCE_PROMPT}{extra_block}\n{format_instructions(style, sections)}"


def part_payload(part: int, start: str, end: str, summary: str, data: SummaryData) -> dict:
    payload = {
        "part": part,
        "from": start,
        "to": end,
        "summary": summary,
        "topics": data.topics,
        "decisions": _with_at(data.decisions, data.decision_at),
        "action_items": [_item_payload(a) for a in data.action_items],
        "open_questions": _with_at(data.open_questions, data.question_at),
        "chapters": [{"start": mmss(c.start), "title": c.title} for c in data.chapters],
    }
    if data.resource_mentions:  # still labels (R1...) at this point
        payload["resources"] = [
            {"ref": m.asset_id, "at": _mmss_or_none(m.at), "note": m.note}
            for m in data.resource_mentions
        ]
    if data.client_facts:
        payload["client_facts"] = [
            {"kind": f.kind, "text": f.text, "at": _mmss_or_none(f.at)} for f in data.client_facts
        ]
    if data.sections:
        payload["sections"] = {sec.id: section_value(sec) for sec in data.sections}
    return payload


def section_value(sec: SummarySection):
    """A section in the JSON shape the model writes (SECTION_SHAPES)."""
    if sec.kind == "text":
        return sec.text
    if sec.kind == "per_person":
        return [{"person": e.label, "items": list(e.items)} for e in sec.entries]
    if sec.kind == "scorecard":
        return [{"criterion": e.label, "score": e.score, "note": e.text} for e in sec.entries]
    return [e.text for e in sec.entries]


def _one_line(value) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def parse_section(spec: TypeSection, value) -> SummarySection:
    """A section from the model's JSON; anything not in the expected shape is dropped."""
    out = SummarySection(id=spec.key, title=spec.title, kind=spec.kind)
    if spec.kind == "text":
        if isinstance(value, list):
            value = "\n".join(f"- {v}" for v in _str_list(value))
        out.text = value.strip() if isinstance(value, str) else ""
        if "\\n" in out.text and "\n" not in out.text:
            out.text = out.text.replace("\\n", "\n")
        return out
    if spec.kind == "per_person":
        rows = value
        if isinstance(value, dict):  # {"Ana": [...], ...}
            rows = [{"person": k, "items": v} for k, v in value.items()]
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            person = _one_line(row.get("person") or row.get("name") or row.get("owner"))
            items = row.get("items") or row.get("points") or []
            items = _str_list(items if isinstance(items, list) else [items])
            if not person and not items:
                continue
            twin = next((e for e in out.entries if e.label.casefold() == person.casefold()), None)
            if twin is not None:
                twin.items += [i for i in items if i not in twin.items]
            else:
                out.entries.append(SectionEntry(label=person, items=items))
        return out
    if spec.kind == "scorecard":
        for row in value if isinstance(value, list) else []:
            if not isinstance(row, dict):
                continue
            label = _one_line(row.get("criterion") or row.get("label") or row.get("name"))
            score = row.get("score", row.get("rating", ""))
            score = _one_line(str(score)) if isinstance(score, (str, int, float)) else ""
            note = _one_line(row.get("note") or row.get("text") or row.get("comment"))
            if label or note:
                out.entries.append(SectionEntry(label=label, score=score[:40], text=note))
        return out
    out.entries = [SectionEntry(text=t) for t in _str_list(value)]
    return out


def parse_sections(value, specs: list[TypeSection] | None) -> list[SummarySection]:
    """Every asked-for section in order (empty when the model left it out)."""
    if not specs:
        return []
    got = value if isinstance(value, dict) else {}
    return [parse_section(spec, got.get(spec.key)) for spec in specs]


def _item_payload(a: ActionItem) -> dict:
    item = {"text": a.text, "owner": a.owner, "at": _mmss_or_none(a.at)}
    if a._continues:  # the label of an open task of an earlier meeting (see TASK_HINT_RULE)
        item["continues"] = a._continues
    return item


def open_tasks_hint(offers: list[tuple[str, str, str | None, str]]) -> str:
    """The block listing open tasks of earlier related meetings for the summary model, one per
    line: (label, text, owner, meeting name). Empty for no offers."""
    if not offers:
        return ""
    lines = [
        f"- {label}: {text}"
        + (f" (owner: {owner})" if owner else "")
        + (f' (from "{meeting}")' if meeting else "")
        for label, text, owner, meeting in offers
    ]
    return (
        "Open tasks from earlier related meetings:\n"
        + "\n".join(lines)
        + '\nIf an action item is the same commitment as one of these, add "continues": '
        '"<label>" to it. Only use these labels, and only when it is clearly the same task.'
    )


def notes_items_hint(items: list[tuple[str, str | None]]) -> str:
    """The action items already typed in the meeting's notes (services/notes_items.py), as
    (text, owner), for the summary model so it does not list them again. Empty for none."""
    lines = [f"- {text}" + (f" (owner: {owner})" if owner else "") for text, owner in items if text]
    if not lines:
        return ""
    return (
        "Already recorded as action items in the meeting notes (do not list them again):\n"
        + "\n".join(lines)
    )


def _mmss_or_none(seconds: float | None) -> str | None:
    return mmss(seconds) if seconds is not None else None


def _with_at(texts: list[str], ats: list[float | None]) -> list[dict]:
    return [
        {"text": t, "at": _mmss_or_none(ats[i] if i < len(ats) else None)}
        for i, t in enumerate(texts)
    ]


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def extract_json(text: str) -> dict | None:
    return extract_object(text, "summary")


def extract_object(text: str, key: str = "") -> dict | None:
    """The first JSON object in a model's reply (fenced or bare), with `key` when given."""
    candidates = [m.group(1) for m in _FENCE.finditer(text)]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and (not key or key in obj):
            return obj
    return None


def _str_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for v in value:
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
        elif isinstance(v, dict):
            text = v.get("text") or v.get("item") or v.get("question") or v.get("decision")
            if isinstance(text, str) and text.strip():
                out.append(text.strip())
    return out


def _texts_and_times(value) -> tuple[list[str], list[float | None]]:
    """Items given as strings or {"text", "at"} objects: their texts and times (seconds)."""
    texts: list[str] = []
    times: list[float | None] = []
    if not isinstance(value, list):
        return texts, times
    for v in value:
        text = _str_list([v])
        if text:
            texts.append(text[0])
            times.append(parse_seconds(v.get("at", v.get("time"))) if isinstance(v, dict) else None)
    return texts, times


def _action_items(value) -> list[ActionItem]:
    out = []
    if not isinstance(value, list):
        return out
    for v in value:
        if isinstance(v, str) and v.strip():
            out.append(ActionItem(text=v.strip()))
        elif isinstance(v, dict):
            text = v.get("text") or v.get("task") or v.get("item")
            if isinstance(text, str) and text.strip():
                owner = v.get("owner") or v.get("assignee")
                owner = owner.strip() if isinstance(owner, str) and owner.strip() else None
                if owner and owner.lower() in ("null", "none", "n/a", "unknown", "unassigned"):
                    owner = None
                at = parse_seconds(v.get("at", v.get("time")))
                due = _date(v.get("due", v.get("deadline")))
                item = ActionItem(text=text.strip(), owner=owner, at=at, due=due)
                cont = v.get("continues")
                if isinstance(cont, str) and cont.strip():
                    item._continues = cont.strip()
                out.append(item)
    return out


# What models write instead of the kinds they were given.
_KIND_ALIASES = {
    "goals": "goal",
    "objective": "goal",
    "concerns": "concern",
    "problem": "concern",
    "pain_point": "concern",
    "worry": "concern",
    "objection": "concern",
    "risk": "concern",
    "preferences": "preference",
    "requirement": "preference",
    "situation": "context",
    "background": "context",
    "budget": "context",
    "timeline": "context",
    "next_review": "next_meeting",
    "next_call": "next_meeting",
    "follow_up_meeting": "next_meeting",
    "review": "next_meeting",
}


def _fact_kind(value) -> str:
    if not isinstance(value, str):
        return "other"
    kind = re.sub(r"[\s-]+", "_", value.strip().lower())
    kind = _KIND_ALIASES.get(kind, kind)
    return kind if kind in CLIENT_FACT_KINDS else "other"


def _client_facts(value) -> list[ClientFact]:
    out: list[ClientFact] = []
    if not isinstance(value, list):
        return out
    for v in value:
        if isinstance(v, str) and v.strip():
            out.append(ClientFact(text=v.strip()))
        elif isinstance(v, dict):
            text = v.get("text") or v.get("fact") or v.get("item")
            if isinstance(text, str) and text.strip():
                at = parse_seconds(v.get("at", v.get("time")))
                out.append(ClientFact(kind=_fact_kind(v.get("kind")), text=text.strip(), at=at))
    return out


_TS = re.compile(r"^\s*(?:(\d+):)?(\d{1,3}):(\d{2})(?:\.\d+)?\s*$")


def _date(value) -> date | None:
    """An ISO date (YYYY-MM-DD); anything else, "Friday" included, is no date."""
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def recorder_instructions(name: str) -> str:
    """Tells the model who "I"/"me" is: the person whose microphone recorded the meeting."""
    return (
        f'The person who recorded this meeting is {name}; when they say "I" or "me", write '
        f"{name} as the owner."
    )


def meeting_date_instructions(when: datetime) -> str:
    """Lets the model turn "by Friday" into a date."""
    return (
        f"The meeting took place on {when:%A %Y-%m-%d}. For an action item with a deadline "
        '("by Friday", "end of the month"), give "due" as the date it means, YYYY-MM-DD.'
    )


def parse_seconds(value) -> float | None:
    """Seconds from a number or an [H:]MM:SS string (None when neither)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)
    if isinstance(value, str):
        m = _TS.match(value.strip("[] "))
        if m:
            h, mnt, sec = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
            return float(h * 3600 + mnt * 60 + sec)
    return None


def _chapters(value) -> list[Chapter]:
    out: dict[float, Chapter] = {}
    if not isinstance(value, list):
        return []
    for v in value:
        if not isinstance(v, dict):
            continue
        start = parse_seconds(v.get("start", v.get("time")))
        title = v.get("title") or v.get("name")
        if start is None or not isinstance(title, str) or not title.strip():
            continue
        out.setdefault(start, Chapter(start=start, title=" ".join(title.split())[:80]))
    return sorted(out.values(), key=lambda c: c.start)


def _resource_mentions(value) -> list[ResourceMention]:
    """The model's "resources": labels (R1...) kept in `asset_id`; the pipeline resolves them
    to the meeting's assets (services/assets.py `resolve_mentions`)."""
    out: list[ResourceMention] = []
    if not isinstance(value, list):
        return out
    for v in value:
        if isinstance(v, str):
            v = {"ref": v}
        if not isinstance(v, dict):
            continue
        ref = v.get("ref") or v.get("label") or v.get("id")
        if not isinstance(ref, str) or not re.fullmatch(r"\[?R\d{1,3}\]?", ref.strip(), re.I):
            continue
        note = v.get("note") or v.get("why") or ""
        out.append(
            ResourceMention(
                asset_id=ref.strip().strip("[]").upper(),
                at=parse_seconds(v.get("at")),
                note=" ".join(note.split())[:160] if isinstance(note, str) else "",
            )
        )
    return out


def snap_chapters(chapters: list[Chapter], starts: list[float]) -> list[Chapter]:
    """Move each chapter to the nearest line start; drop chapters past the end and
    duplicates that land on the same line."""
    if not starts:
        return []
    out: dict[float, Chapter] = {}
    last = max(starts)
    for c in chapters:
        if c.start > last + 30:
            continue
        nearest = min(starts, key=lambda s: abs(s - c.start))
        out.setdefault(nearest, Chapter(start=nearest, title=c.title))
    return sorted(out.values(), key=lambda c: c.start)


def snap_item_times(data: SummaryData, starts: list[float], tolerance: float = 20.0) -> None:
    """Snap the "at" of decisions, action items, open questions and client facts to the nearest
    line start; drop times that are not within `tolerance` seconds of any line (in place)."""

    def snap(t: float | None) -> float | None:
        if t is None or not starts:
            return None
        nearest = min(starts, key=lambda s: abs(s - t))
        return nearest if abs(nearest - t) <= tolerance else None

    data.decision_at = [snap(t) for t in data.decision_at]
    data.question_at = [snap(t) for t in data.question_at]
    for m in data.resource_mentions:
        m.at = snap(m.at)
    for item in data.action_items:
        item.at = snap(item.at)
    for fact in data.client_facts:
        fact.at = snap(fact.at)


def parse_summary_response(
    text: str, style: str = "meeting", sections: list[TypeSection] | None = None
) -> tuple[str, SummaryData]:
    """Return (summary_markdown, structured). Never raises. `sections`: the meeting type's
    (and series memory's), parsed from the key "sections"."""
    obj = extract_json(text)
    if obj is None:
        return text.strip(), SummaryData(style=style, sections=parse_sections(None, sections))
    summary = obj.get("summary")
    if isinstance(summary, list):
        summary = "\n".join(f"- {s}" for s in _str_list(summary))
    if not isinstance(summary, str):
        summary = ""
    if "\\n" in summary and "\n" not in summary:
        # Some models double-escape newlines inside the JSON string.
        summary = summary.replace("\\n", "\n")
    title = obj.get("title")
    title = " ".join(title.split()).strip(" \"'.")[:80] if isinstance(title, str) else ""
    decisions, decision_at = _texts_and_times(obj.get("decisions"))
    questions, question_at = _texts_and_times(obj.get("open_questions"))
    data = SummaryData(
        title=title,
        style=style,
        topics=_str_list(obj.get("topics")),
        decisions=decisions,
        decision_at=decision_at,
        action_items=_action_items(obj.get("action_items")),
        open_questions=questions,
        question_at=question_at,
        chapters=_chapters(obj.get("chapters")),
        client_facts=_client_facts(obj.get("client_facts")),
        resource_mentions=_resource_mentions(obj.get("resources")),
        sections=parse_sections(obj.get("sections"), sections),
    )
    return summary.strip(), data
