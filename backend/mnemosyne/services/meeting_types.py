"""Kinds of meeting (a standup, a 1:1, a customer call) and their playbooks
(docs/plans/2026-12-07-meeting-type-playbooks.md).

A meeting gets its type when it is named or its calendar event is known (the calendar, a rename,
the summary's title), unless one was chosen; "none" means the user chose no type. Recognition, in
order: the calendar series, the attendees (names, emails, @domains), the organization, the title.

A type then shapes the meeting: before (an agenda from its template plus the open items of the
previous meeting of the series, resources attached), after (summary style and instructions, extra
summary sections, the previous series meeting's decisions and open items, the follow-up's style)
and elsewhere (Obsidian folder, local-only, auto-record).
"""

from __future__ import annotations

import inspect
import logging
import re
from typing import TYPE_CHECKING

from ..config import MeetingType, Settings, TypeSection
from ..models.session import AgendaItem, Session

if TYPE_CHECKING:
    from ..api.context import AppContext
    from .brief import MeetingMeta

logger = logging.getLogger(__name__)

NONE = "none"
SINCE_LAST = "since_last"  # the series-memory section's key
AGENDA_LIMIT = 12


def available_types(settings: Settings) -> list[MeetingType]:
    """The types a meeting can be given."""
    return list(settings.meeting_types)


def _words(value: str) -> list[str]:
    return [w.strip().lower() for w in value.split(",") if w.strip()]


def series_of(uid: str) -> str:
    """A calendar event's series: its uid without the "@<start>" the calendar adds."""
    return uid.rsplit("@", 1)[0] if "@" in uid else uid


def _people_match(kind: MeetingType, people: list[str], emails: list[str]) -> bool:
    wanted = _words(kind.match_people)
    if not wanted:
        return False
    names = {p.strip().casefold() for p in people if p.strip()}
    addresses = {e.strip().lower() for e in emails if e.strip()}
    domains = {"@" + e.split("@", 1)[1] for e in addresses if "@" in e}
    return any(w in names or w in addresses or w in domains for w in wanted)


def match_type(
    title: str,
    types: list[MeetingType],
    *,
    people: list[str] | None = None,
    emails: list[str] | None = None,
    series: str = "",
    organization: str = "",
) -> MeetingType | None:
    """The type a meeting is: the first whose series it is in, else whose people it has, else
    whose organization it is with, else whose word or phrase its title contains (any case)."""
    if series:
        for kind in types:
            if series in kind.match_series:
                return kind
    if people or emails:
        for kind in types:
            if _people_match(kind, people or [], emails or []):
                return kind
    if organization:
        org = organization.strip().lower()
        for kind in types:
            if org in _words(kind.match_organizations):
                return kind
    t = title.lower()
    for kind in types:
        if any(w in t for w in _words(kind.match)):
            return kind
    return None


def match_context(app: AppContext, session: Session) -> dict:
    """What match_type needs besides the title, for a meeting."""
    emails = list(app.repo.attendee_emails(session.id).values())
    people = list(dict.fromkeys([*session.attendees, *session.participants]))
    organization = ""
    if any(t.match_organizations for t in available_types(app.settings)):
        from . import organizations

        try:
            found = organizations.for_meeting(app, session.name, [*people, *emails])
        except Exception:
            logger.warning("No organization for %s", session.id, exc_info=True)
            found = None
        organization = found.name if found else ""
    return {
        "people": people,
        "emails": emails,
        "series": session.series,
        "organization": organization,
    }


def session_type(settings: Settings, session: Session) -> MeetingType | None:
    """The type a meeting has (chosen, or recognized when it was named)."""
    if not session.meeting_type or session.meeting_type == NONE:
        return None
    wanted = session.meeting_type.lower()
    return next((t for t in available_types(settings) if t.name.lower() == wanted), None)


def summary_style(settings: Settings, session: Session) -> str:
    kind = session_type(settings, session)
    return (kind.summary_style if kind else "") or settings.summary_style


def summary_instructions(settings: Settings, session: Session) -> str:
    kind = session_type(settings, session)
    extra = kind.instructions if kind else ""
    return f"{settings.summary_instructions}\n{extra}".strip()


def obsidian_folder(settings: Settings, session: Session) -> str:
    kind = session_type(settings, session)
    return (kind.obsidian_folder if kind else "") or settings.obsidian_subfolder


def followup_instructions(settings: Settings, session: Session) -> str:
    """The meeting type's style for the follow-up draft ("" = none)."""
    kind = session_type(settings, session)
    return kind.followup_style.strip() if kind else ""


# ---- sections ------------------------------------------------------------------------------


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:40] or "section"


def clean_sections(sections: list[TypeSection]) -> list[TypeSection]:
    """Sections with a title, each with a unique key (made from the title when blank)."""
    out: list[TypeSection] = []
    seen: set[str] = {SINCE_LAST}
    for s in sections:
        if not s.title.strip():
            continue
        key = slug(s.key or s.title)
        base, n = key, 2
        while key in seen:
            key, n = f"{base}_{n}", n + 1
        seen.add(key)
        out.append(s.model_copy(update={"key": key, "title": s.title.strip()}))
    return out


def type_sections(settings: Settings, session: Session) -> list[TypeSection]:
    kind = session_type(settings, session)
    return clean_sections(kind.sections) if kind else []


SINCE_LAST_SECTION = TypeSection(
    key=SINCE_LAST,
    title="Since last time",
    kind="text",
    prompt=(
        "Compared with the previous meeting of this series (listed in the instructions): which "
        "of its open items were done or discussed, what changed, and what is still open. Two to "
        "five short bullet points; only what this meeting's transcript supports."
    ),
)


# ---- the series ----------------------------------------------------------------------------


def previous_in_series(app: AppContext, session: Session) -> MeetingMeta | None:
    """The newest earlier meeting of the same calendar series; for a meeting without a series,
    the newest earlier one of the same type whose title matches. Only meetings the caller sees."""
    from .brief import title_match

    kinds = app.repo.meeting_kinds()
    typed = session.meeting_type and session.meeting_type != NONE
    if not session.series and not typed:
        return None
    best = None
    for m in app.repo.meeting_meta():
        if m.id == session.id or m.created_at >= session.created_at or m.id not in kinds:
            continue
        series, mtype = kinds[m.id]
        if session.series:
            same = series == session.series
        else:
            same = mtype == session.meeting_type and title_match(session.name, m.name)
        if same and (best is None or m.created_at > best.created_at):
            best = m
    return best


def open_items_of(app: AppContext, previous: MeetingMeta) -> list[tuple[str, str | None]]:
    """(text, owner) of the action items still open from that meeting (brief.py: a linked task
    done in a later meeting is not open)."""
    from .brief import build_brief

    brief = build_brief(app.repo.meeting_meta(), "", [], only={previous.id}, limit=1)
    return [(i.text, i.owner) for i in brief.open_items]


def series_memory_hint(app: AppContext, session: Session) -> str:
    """The previous series meeting's decisions, open items and questions for the summary, or ""
    when the type does not want it or there is none with a summary."""
    kind = session_type(app.settings, session)
    if kind is None or not kind.series_memory:
        return ""
    prev = previous_in_series(app, session)
    if prev is None or prev.summary_data is None or not prev.summary.strip():
        return ""
    d = prev.summary_data
    parts = [
        f'Previous meeting of this series: "{prev.name}" on {prev.created_at:%A %Y-%m-%d}.',
    ]
    if d.decisions:
        parts.append("Its decisions:\n" + "\n".join(f"- {x}" for x in d.decisions[:15]))
    items = open_items_of(app, prev)
    if items:
        parts.append(
            "Its open action items:\n"
            + "\n".join(f"- {t}" + (f" (owner: {o})" if o else "") for t, o in items[:20])
        )
    if d.open_questions:
        parts.append("Its open questions:\n" + "\n".join(f"- {x}" for x in d.open_questions[:10]))
    parts.append(
        'Fill the section "since_last" with what changed since then. Do not repeat these '
        "earlier items as this meeting's own decisions or action items unless they came up again."
    )
    return "\n".join(parts)


# ---- before the meeting --------------------------------------------------------------------


def _attach(app: AppContext, session_id: str, asset_id: str, context: str) -> None:
    """Attach with its per-meeting context where the repository keeps one (PR #33)."""
    attach = app.repo.attach_asset
    if "context" in inspect.signature(attach).parameters:
        attach(session_id, asset_id, context=context)
    else:
        attach(session_id, asset_id)


def apply_playbook(app: AppContext, session_id: str) -> None:
    """When a meeting gets a type: its agenda (when it has none) from the type's template and the
    open items of the previous meeting of the series, and the type's resources. Never raises."""
    try:
        session = app.repo.get(session_id)
        if session is None or session.shared_from:
            return
        kind = session_type(app.settings, session)
        if kind is None:
            return
        if not session.agenda:
            points = [ln.strip(" -*\t") for ln in kind.agenda_template.splitlines()]
            points = [p for p in points if p]
            if kind.carry_open_items:
                prev = previous_in_series(app, session)
                if prev is not None:
                    for text, owner in open_items_of(app, prev):
                        points.append(f"Open: {text}" + (f" ({owner})" if owner else ""))
            if points:
                agenda = [AgendaItem(text=p) for p in points[:AGENDA_LIMIT]]
                app.repo.update_fields(session_id, agenda=agenda)
        have = {a.id for a in session.assets}
        for res in kind.resources:
            if res.asset_id in have or app.repo.get_asset(res.asset_id) is None:
                continue
            _attach(app, session_id, res.asset_id, res.context)
    except Exception:
        logger.warning("Meeting type playbook failed for %s", session_id, exc_info=True)
