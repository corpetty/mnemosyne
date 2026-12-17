"""Meeting type playbooks (docs/plans/2026-12-07-meeting-type-playbooks.md): recognition by
series, people and organization; agenda and resources before; sections, series memory and the
follow-up style after; presets; the suggestion made during a recording."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

from mnemosyne.config import MeetingType, TypeResource, TypeSection
from mnemosyne.export.templates import render_meeting_note
from mnemosyne.models.session import (
    ActionItem,
    AgendaItem,
    Asset,
    SectionEntry,
    Session,
    SummaryData,
    SummarySection,
)
from mnemosyne.models.transcript import TranscriptSegment
from mnemosyne.services import meeting_types
from mnemosyne.services.followup import prompt_for
from mnemosyne.services.meeting_type_presets import presets
from mnemosyne.services.meeting_types import clean_sections, match_type, series_of
from mnemosyne.services.summarization_service import merge_parts
from mnemosyne.services.type_suggest import suggest, suggest_runner
from mnemosyne.storage.records import summary_data_payload
from mnemosyne.summarization.prompts import (
    STYLES,
    get_system_prompt,
    parse_summary_response,
    part_payload,
)
from tests.conftest import run_summarize

SECTIONS = [
    TypeSection(key="wins", title="Wins", kind="list", prompt="What went well."),
    TypeSection(key="updates", title="Updates", kind="per_person"),
    TypeSection(key="score", title="Scorecard", kind="scorecard"),
    TypeSection(key="next", title="Next", kind="text"),
]


# ---- recognition ---------------------------------------------------------------------------


def test_series_then_people_then_organization_then_title():
    types = [
        MeetingType(name="Title", match="sync"),
        MeetingType(name="Org", match_organizations="Northwind, Acme"),
        MeetingType(name="People", match_people="dana@example.com, @customer.io, Ana Ruiz"),
        MeetingType(name="Series", match_series=["abc123"]),
    ]
    assert match_type("Weekly sync", types, series="abc123").name == "Series"
    assert match_type("Weekly sync", types, emails=["DANA@example.com"]).name == "People"
    assert match_type("Weekly sync", types, emails=["bo@customer.io"]).name == "People"
    assert match_type("Weekly sync", types, people=["ana ruiz"]).name == "People"
    assert match_type("Weekly sync", types, people=["Ana"]).name == "Title"  # whole names only
    assert match_type("Weekly sync", types, organization="acme").name == "Org"
    assert match_type("Weekly sync", types, series="other").name == "Title"
    assert match_type("Roadmap", types) is None
    assert series_of("4f1e@google.com@2026-12-07T10:00:00+01:00") == "4f1e@google.com"
    assert series_of("plain") == "plain"


def test_a_meeting_is_recognized_by_its_series_and_attendees(client, ctx):
    ctx.settings.meeting_types = [
        MeetingType(name="Board", match_series=["series-1"]),
        MeetingType(name="Customer", match_people="@northwind.com"),
    ]
    a = client.post("/api/sessions", json={}).json()
    ctx.repo.update_fields(a["id"], series="series-1")
    renamed = client.patch(f"/api/sessions/{a['id']}", json={"name": "Q4 review"}).json()
    assert renamed["meeting_type"] == "Board" and renamed["series"] == "series-1"
    b = client.post("/api/sessions", json={}).json()
    ctx.repo.set_attendee_emails(b["id"], {"Dana": "dana@northwind.com"})
    renamed = client.patch(f"/api/sessions/{b['id']}", json={"name": "Check-in"}).json()
    assert renamed["meeting_type"] == "Customer"


def test_use_for_this_series(client, ctx):
    ctx.settings.meeting_types = [
        MeetingType(name="Board", match_series=["s-9"]),
        MeetingType(name="1:1"),
    ]
    sid = client.post("/api/sessions", json={"name": "x"}).json()["id"]
    r = client.post(f"/api/sessions/{sid}/meeting-type/series", json={"name": "1:1"})
    assert r.status_code == 409  # no series
    ctx.repo.update_fields(sid, series="s-9")
    r = client.post(f"/api/sessions/{sid}/meeting-type/series", json={"name": "1:1"})
    assert r.status_code == 200, r.text
    assert r.json()["meeting_type"] == "1:1"
    kinds = {t.name: t.match_series for t in ctx.settings.meeting_types}
    assert kinds == {"Board": [], "1:1": ["s-9"]}  # a series belongs to one type
    bad = client.post(f"/api/sessions/{sid}/meeting-type/series", json={"name": "Nope"})
    assert bad.status_code == 400


# ---- before the meeting --------------------------------------------------------------------


def _previous(ctx, series="weekly", **kw):
    prev = ctx.repo.save(
        Session(
            name="Infra weekly",
            created_at=datetime(2026, 11, 30, 10),
            summary="Reviewed the infra.",
            summary_data=SummaryData(
                decisions=["Move to the new cluster"],
                action_items=[
                    ActionItem(text="Write the runbook", owner="Ana"),
                    ActionItem(text="Close the old ticket", done=True),
                ],
                open_questions=["Who pays for egress?"],
            ),
            **kw,
        )
    )
    ctx.repo.update_fields(prev.id, series=series, meeting_type="Weekly")
    return prev


def test_agenda_and_resources_when_a_meeting_gets_its_type(client, ctx):
    asset = ctx.repo.add_asset(Asset(kind="link", title="Runbook", url="https://x.test/rb"))
    ctx.settings.meeting_types = [
        MeetingType(
            name="Weekly",
            agenda_template="Wins\n- Metrics\n\n",
            resources=[
                TypeResource(asset_id=asset.id, context="The runbook we follow"),
                TypeResource(asset_id="gone"),
            ],
        )
    ]
    _previous(ctx)
    sid = client.post("/api/sessions", json={}).json()["id"]
    ctx.repo.update_fields(sid, series="weekly")
    s = client.put(f"/api/sessions/{sid}/meeting-type", json={"name": "Weekly"}).json()
    assert [a["text"] for a in s["agenda"]] == ["Wins", "Metrics", "Open: Write the runbook (Ana)"]
    assert [a["title"] for a in s["assets"]] == ["Runbook"]
    # An agenda already there is kept.
    other = client.post("/api/sessions", json={}).json()["id"]
    ctx.repo.update_fields(other, agenda=[AgendaItem(text="Mine")])
    s = client.put(f"/api/sessions/{other}/meeting-type", json={"name": "Weekly"}).json()
    assert [a["text"] for a in s["agenda"]] == ["Mine"]


def test_previous_meeting_of_the_series(ctx):
    ctx.settings.meeting_types = [MeetingType(name="Weekly")]
    prev = _previous(ctx)
    ctx.repo.update_fields(_previous(ctx, series="other").id, name="Infra weekly")
    now = ctx.repo.save(Session(name="Infra weekly", created_at=datetime(2026, 12, 7, 10)))
    ctx.repo.update_fields(now.id, series="weekly", meeting_type="Weekly")
    assert meeting_types.previous_in_series(ctx, ctx.repo.get(now.id)).id == prev.id
    # Without a series: the same type and a matching title.
    loose = ctx.repo.save(Session(name="Infra Weekly 12/07", created_at=datetime(2026, 12, 7, 11)))
    ctx.repo.update_fields(loose.id, meeting_type="Weekly")
    assert meeting_types.previous_in_series(ctx, ctx.repo.get(loose.id)) is not None
    untyped = ctx.repo.save(Session(name="Infra weekly", created_at=datetime(2026, 12, 8)))
    assert meeting_types.previous_in_series(ctx, untyped) is None


# ---- sections ------------------------------------------------------------------------------


def _reply(**extra):
    return json.dumps({"summary": "We met.", "decisions": [], "action_items": [], **extra})


def test_sections_are_asked_for_and_parsed():
    prompt = get_system_prompt(20, sections=SECTIONS)
    assert (
        '"sections": {' in prompt and '"wins": ["<item>", ...],  // Wins: What went well.' in prompt
    )
    assert '"next": "<markdown, a few short lines>"  // Next' in prompt
    assert '"sections"' not in get_system_prompt(20)
    raw = _reply(
        sections={
            "wins": ["Shipped", {"text": "Fewer pages"}, ""],
            "updates": {"Ana": ["Did X", "Will do Y"], "Bo": "Blocked"},
            "score": [{"criterion": "Clarity", "score": 4, "note": "clear"}, "junk"],
            "next": ["Plan Q1", "Hire"],
        }
    )
    _, data = parse_summary_response(raw, sections=SECTIONS)
    wins, updates, score, nxt = data.sections
    assert [e.text for e in wins.entries] == ["Shipped", "Fewer pages"]
    assert [(e.label, e.items) for e in updates.entries] == [
        ("Ana", ["Did X", "Will do Y"]),
        ("Bo", ["Blocked"]),
    ]
    assert (score.entries[0].label, score.entries[0].score, score.entries[0].text) == (
        "Clarity",
        "4",
        "clear",
    )
    assert nxt.text == "- Plan Q1\n- Hire" and nxt.title == "Next"
    # Left out or no JSON: every section is there, empty.
    _, empty = parse_summary_response(_reply(), sections=SECTIONS)
    assert [s.id for s in empty.sections] == ["wins", "updates", "score", "next"]
    assert not any(s.entries or s.text for s in empty.sections)
    assert len(parse_summary_response("plain text", sections=SECTIONS)[1].sections) == 4
    assert parse_summary_response(_reply(sections={"wins": ["x"]}))[1].sections == []


def test_sections_through_map_reduce():
    parts = []
    for n, (win, person, score) in enumerate(
        [("Shipped", ("Ana", ["X"]), "3"), ("shipped", ("ana", ["Y"]), "4")], start=1
    ):
        raw = _reply(
            sections={
                "wins": [win],
                "updates": [{"person": person[0], "items": person[1]}],
                "score": [{"criterion": "Clarity", "score": score, "note": ""}],
                "next": f"Part {n}",
            }
        )
        summary, data = parse_summary_response(raw, sections=SECTIONS)
        payload = part_payload(n, "00:00", "10:00", summary, data)
        assert set(payload["sections"]) == {"wins", "updates", "score", "next"}
        parts.append(payload)
    _, merged = merge_parts(parts, "meeting", SECTIONS)
    wins, updates, score, nxt = merged.sections
    assert [e.text for e in wins.entries] == ["Shipped"]
    assert updates.entries[0].items == ["X", "Y"]
    assert score.entries[0].score == "4"
    assert nxt.text == "Part 1\nPart 2"


def test_sections_leave_old_record_digests_alone():
    assert "sections" not in summary_data_payload(SummaryData(decisions=["x"]))


def _with_sections():
    return SummaryData(
        sections=[
            SummarySection(id="wins", title="Wins", entries=[SectionEntry(text="Shipped")]),
            SummarySection(
                id="u",
                title="Updates",
                kind="per_person",
                entries=[SectionEntry(label="Ana", items=["Did X"])],
            ),
            SummarySection(
                id="s",
                title="Decisions",  # a heading the vault read-back owns
                kind="scorecard",
                entries=[SectionEntry(label="Clarity", score="4", text="a|b")],
            ),
            SummarySection(id="t", title="Since last time", kind="text", text="- Runbook done"),
            SummarySection(id="e", title="Empty"),
        ]
    )


def test_sections_in_the_obsidian_note_and_followup():
    s = Session(name="Weekly", summary="We met.", summary_data=_with_sections())
    note = render_meeting_note(
        "Weekly", datetime(2026, 12, 7), [], [], s.summary, "", summary_data=s.summary_data
    )
    assert "## Wins\n\n- Shipped" in note
    assert "## Updates\n\n### Ana\n\n- Did X" in note
    assert "## Decisions (section)\n\n| Criterion | Score | Note |" in note
    assert "| Clarity | 4 | a\\|b |" in note
    assert "## Since last time\n\n- Runbook done" in note
    assert "## Empty" not in note
    p = prompt_for(s)
    assert "Wins:\n- Shipped" in p and "Updates:\n- Ana: Did X" in p


def test_clean_sections_makes_unique_keys():
    got = clean_sections(
        [
            TypeSection(title="Wins"),
            TypeSection(title="wins!"),
            TypeSection(key="since_last", title="Mine"),
            TypeSection(title="  "),
        ]
    )
    assert [s.key for s in got] == ["wins", "wins_2", "since_last_2"]


def test_summary_with_sections_and_series_memory(client, ctx, fake_provider, transcribed_session):
    ctx.settings.meeting_types = [MeetingType(name="Weekly", sections=SECTIONS[:1])]
    _previous(ctx)
    sid = transcribed_session["id"]
    ctx.repo.update_fields(sid, series="weekly", meeting_type="Weekly")
    fake_provider.summary = _reply(
        sections={"wins": ["Runbook written"], "since_last": "- The runbook is done"}
    )
    job = run_summarize(client, sid, {"provider": "fake"})
    assert job["status"] == "completed", job["error"]
    system = fake_provider.calls[-1]["system_prompt"]
    assert 'Previous meeting of this series: "Infra weekly"' in system
    assert "- Move to the new cluster" in system and "- Write the runbook (owner: Ana)" in system
    assert "Close the old ticket" not in system  # done
    assert '"since_last": "<markdown' in system
    data = client.get(f"/api/sessions/{sid}").json()["summary_data"]
    assert [(s["id"], s["title"]) for s in data["sections"]] == [
        ("wins", "Wins"),
        ("since_last", "Since last time"),
    ]
    assert data["sections"][1]["text"] == "- The runbook is done"
    # Summarized again: the sections are replaced, not merged.
    fake_provider.summary = _reply(sections={"wins": ["Other"]})
    run_summarize(client, sid, {"provider": "fake"})
    data = client.get(f"/api/sessions/{sid}").json()["summary_data"]
    assert [e["text"] for e in data["sections"][0]["entries"]] == ["Other"]


def test_no_series_memory_when_the_type_says_so(client, ctx, fake_provider, transcribed_session):
    ctx.settings.meeting_types = [MeetingType(name="Weekly", series_memory=False)]
    _previous(ctx)
    sid = transcribed_session["id"]
    ctx.repo.update_fields(sid, series="weekly", meeting_type="Weekly")
    run_summarize(client, sid, {"provider": "fake"})
    assert "Previous meeting" not in fake_provider.calls[-1]["system_prompt"]


def test_followup_style_of_the_type(client, ctx, fake_provider):
    from tests.test_followup import _draft, _session

    ctx.settings.meeting_types = [MeetingType(name="1:1", followup_style="Warm, no headings.")]
    s = ctx.repo.save(_session())
    ctx.repo.update_fields(s.id, meeting_type="1:1")
    fake_provider.reply = "Thanks!"
    assert _draft(client, s.id, provider="fake")["status"] == "completed"
    assert (
        "For this kind of meeting:\nWarm, no headings." in fake_provider.calls[-1]["system_prompt"]
    )


# ---- presets -------------------------------------------------------------------------------


def test_presets(client):
    got = client.get("/api/meeting-types/presets").json()
    names = [p["name"] for p in got]
    assert names == [
        "1:1",
        "Standup",
        "Customer call",
        "Interview",
        "Retro",
        "Planning",
        "Lecture",
        "Podcast episode",
        "Video",
    ]
    for p in presets():
        assert p.summary_style in STYLES and p.preset and p.sections
        assert [s.key for s in clean_sections(p.sections)] == [s.key for s in p.sections]
    assert next(p for p in got if p["name"] == "Customer call")["summary_style"] == "client"
    presets()[0].sections.clear()
    assert presets()[0].sections  # copies


# ---- the suggestion ------------------------------------------------------------------------

TYPES = [MeetingType(name="1:1", match="1:1"), MeetingType(name="Standup", summary_style="standup")]
SEGMENTS = [
    TranscriptSegment(start=i * 10.0, end=i * 10.0 + 9, speaker="A", text="x" * 60)
    for i in range(10)
]


def test_suggest_asks_once_without_thinking(fake_provider):
    calls = []

    async def complete(system, user):
        calls.append((system, user))
        return 'Sure: {"type": "standup", "reason": "  Everyone gave   an update "}'

    got = asyncio.run(suggest(complete, "s1", TYPES, SEGMENTS))
    assert (got.name, got.reason) == ("Standup", "Everyone gave an update")
    assert "- Standup: style standup" in calls[0][1] and "[00:10]" in calls[0][1]

    async def none(system, user):
        return '{"type": "none"}'

    assert asyncio.run(suggest(none, "s1", TYPES, SEGMENTS)) is None
    assert asyncio.run(suggest(none, "s1", [], SEGMENTS)) is None


def test_suggestion_during_a_recording(client, ctx, fake_provider):
    ctx.settings.meeting_types = TYPES
    ctx.settings.default_provider = "fake"
    sid = client.post("/api/sessions", json={}).json()["id"]
    assert client.get(f"/api/sessions/{sid}/type-suggestion").json() is None
    ctx.active_recordings[sid] = SimpleNamespace()
    ctx.live[sid] = SimpleNamespace(committed=SEGMENTS)
    fake_provider.reply = '{"type": "1:1", "reason": "Two people"}'
    emitted = []
    job = SimpleNamespace(update=lambda *a, **k: None, emit=emitted.append)
    try:
        out = asyncio.run(suggest_runner(ctx, sid, tick=0.01, after=0)(job))
    finally:
        ctx.active_recordings.pop(sid, None)
        ctx.live.pop(sid, None)
    assert out == {"suggested": "1:1"}
    assert emitted[0]["type"] == "meeting_type_suggestion" and emitted[0]["session_id"] == sid
    assert fake_provider.calls[-1]["think"] is False
    got = client.get(f"/api/sessions/{sid}/type-suggestion").json()
    assert (got["name"], got["reason"]) == ("1:1", "Two people")
    assert client.post(f"/api/sessions/{sid}/type-suggestion/dismiss").status_code == 200
    assert client.get(f"/api/sessions/{sid}/type-suggestion").json() is None
    # Once the meeting has a type it is no longer offered.
    ctx.type_suggestions[sid] = SimpleNamespace(name="1:1")
    client.put(f"/api/sessions/{sid}/meeting-type", json={"name": "Standup"})
    assert client.get(f"/api/sessions/{sid}/type-suggestion").json() is None


def test_no_suggestion_for_a_local_only_meeting_with_a_cloud_model(ctx):
    ctx.settings.meeting_types = TYPES
    ctx.settings.default_provider = "anthropic"
    s = ctx.repo.save(Session(name="x", local_only=True))
    ctx.active_recordings[s.id] = SimpleNamespace()
    try:
        job = SimpleNamespace(update=lambda *a, **k: None, emit=lambda e: None)
        out = asyncio.run(suggest_runner(ctx, s.id, tick=0.01, after=0)(job))
    finally:
        ctx.active_recordings.pop(s.id, None)
    assert out == {"skipped": "local-only"}
