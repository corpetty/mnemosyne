"""Export templates (services/export_templates.py) and their use by the markdown export."""

from datetime import date, datetime

from mnemosyne.config import ExportTemplate
from mnemosyne.models.session import ActionItem, Session, SummaryData
from mnemosyne.models.transcript import TranscriptSegment
from mnemosyne.services import export_templates as et


def _meeting(ctx) -> str:
    s = ctx.repo.save(
        Session(
            name="Roadmap",
            created_at=datetime(2026, 12, 10, 9, 0),
            participants=["Ada"],
            transcript=[
                TranscriptSegment(text="We ship Friday.", speaker="Ada", start=5, end=7),
                TranscriptSegment(text="Card 4111 1111 1111 1111.", speaker="Bo", start=70, end=72),
            ],
        )
    )
    data = SummaryData(
        decisions=["Ship Friday"],
        action_items=[ActionItem(text="Write notes", owner="Ada", due=date(2026, 12, 12))],
        open_questions=["Who tests?"],
    )
    ctx.sessions.set_summary(s.id, "We planned the release.", data)
    ctx.sessions.update_notes(s.id, "Remember the changelog\n")
    return s.id


def _post(client, sid, **body):
    return client.post(f"/api/sessions/{sid}/export/markdown", json={"parts": [], **body})


def test_a_template_sees_fields_and_parts(client, ctx):
    sid = _meeting(ctx)
    body = (
        "{{ meeting.title }} on {{ meeting.date }}\n"
        "{% for a in meeting.action_items %}"
        "* {{ a.text }} / {{ a.owner }} / {{ a.due }}\n{% endfor %}"
        "{{ parts.decisions }}"
        "{% for l in meeting.transcript %}{{ l.time }} {{ l.speaker }}\n{% endfor %}"
        "{{ meeting.nothing.here }}|{{ meeting.notes }}"
    )
    resp = _post(client, sid, template_body=body)
    assert resp.status_code == 200, resp.text
    md = resp.json()["markdown"]
    assert md.startswith("Roadmap on 2026-12-10\n* Write notes / Ada / 2026-12-12\n")
    assert "## Decisions\n\n- Ship Friday" in md and "# Roadmap" not in md
    assert "0:05 Ada\n1:10 Bo\n" in md
    assert md.endswith("|Remember the changelog")  # a missing field is empty


def test_a_saved_template_and_its_extension(client, ctx):
    sid = _meeting(ctx)
    ctx.settings.export_templates = [
        ExportTemplate(id="t1", name="Plain", body="{{ meeting.summary }}", extension="txt")
    ]
    body = _post(client, sid, template="t1").json()
    assert body == {"markdown": "We planned the release.", "filename": "2026-12-10-Roadmap.txt"}
    assert _post(client, sid, template="gone").status_code == 404
    starter = _post(client, sid, template="starter-client-recap").json()["markdown"]
    assert "Write notes (Ada), by 2026-12-12" in starter


def test_transcript_options_and_redaction_apply(client, ctx):
    sid = _meeting(ctx)
    ctx.settings.redact_exports = True
    md = _post(
        client,
        sid,
        template_body=(
            "{% for l in meeting.transcript %}{{ l.text }}\n{% endfor %}{{ parts.transcript }}"
        ),
        transcript={"start": 60},
    ).json()["markdown"]
    assert "We ship Friday" not in md  # outside the range
    assert "4111" not in md


def test_errors_say_the_line(client, ctx):
    sid = _meeting(ctx)
    resp = _post(client, sid, template_body="ok\n{% for x in %}")
    assert resp.status_code == 400 and resp.json()["detail"].startswith("Template line 2:")
    sandboxed = _post(client, sid, template_body="{{ meeting.__class__.__mro__ }}")
    assert sandboxed.status_code in (200, 400)
    assert "object" not in sandboxed.text
    check = client.post("/api/export/templates/check", json={"body": "{% if %}"}).json()
    assert check["ok"] is False and check["line"] == 1
    assert client.post("/api/export/templates/check", json={"body": "{{ x }}"}).json()["ok"]


def test_many_meetings_with_a_template(client, ctx):
    import io
    import zipfile

    sid = _meeting(ctx)
    ctx.settings.export_templates = [
        ExportTemplate(id="t", name="T", body="{{ meeting.title }}", extension="txt")
    ]
    z = client.post(
        "/api/export/markdown",
        json={"session_ids": [sid], "parts": [], "template": "t", "format": "zip"},
    )
    assert zipfile.ZipFile(io.BytesIO(z.content)).namelist() == ["2026-12-10-Roadmap.txt"]
    one = client.post(
        "/api/export/markdown", json={"session_ids": [sid], "parts": [], "template": "t"}
    )
    assert one.headers["x-filename"].endswith(".txt") and one.text.strip() == "Roadmap"


def test_starters_compile_and_mmss():
    assert all(et.check(t.body) is None for t in et.STARTERS)
    assert et._mmss(75) == "1:15" and et._mmss(3725) == "1:02:05" and et._mmss("x") == ""


def test_templates_are_personal_on_a_team_host():
    from mnemosyne.api.routes.settings import PERSONAL_SETTINGS

    assert "export_templates" in PERSONAL_SETTINGS


def test_the_starters_read_well(client, ctx):
    sid = _meeting(ctx)
    recap = _post(client, sid, template="starter-client-recap").json()["markdown"]
    assert recap == (
        'Hi all,\n\nThanks for the time on 2026-12-10. A short recap of "Roadmap":\n\n'
        "We planned the release.\n\n**What we decided**\n\n- Ship Friday\n\n"
        "**Next steps**\n\n- Write notes (Ada), by 2026-12-12\n\n"
        "**Still open**\n\n- Who tests?\n"
    )
    standup = _post(client, sid, template="starter-standup").json()["markdown"]
    assert standup == (
        "## Standup 2026-12-10\n\n- [ ] Ada: Write notes\n\n"
        "Blockers and questions:\n\n- Who tests?\n"
    )
