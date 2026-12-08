"""Resources: a library of links and files attached to meetings (services/assets.py)."""

import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from mnemosyne.api.app import create_app
from mnemosyne.models.session import Asset
from mnemosyne.services.assets import (
    extract_text,
    from_vault_body,
    link_citations,
    link_title,
    links_in,
    resources_hint,
    unlink_resources,
    vault_body,
)
from mnemosyne.summarization.prompts import parse_summary_response
from tests.conftest import run_summarize


def test_links_are_shared_between_meetings(client, ctx):
    a = ctx.sessions.create_session("Kickoff").id
    b = ctx.sessions.create_session("Review").id
    doc = client.post(
        "/api/assets/link", json={"url": "https://docs.example.com/d/plan", "session_id": a}
    ).json()
    assert doc["title"] == "docs.example.com/plan" and doc["kind"] == "link"
    same = client.post("/api/assets/link", json={"url": "https://docs.example.com/d/plan"}).json()
    assert same["id"] == doc["id"]  # one library entry per address
    # A week later: attach it from the library to another meeting.
    lib = client.get("/api/assets", params={"q": "plan"}).json()
    assert [(x["asset"]["id"], x["used"]) for x in lib] == [(doc["id"], 1)]
    assert [
        x["id"]
        for x in client.post(f"/api/sessions/{b}/assets", json={"asset_id": doc["id"]}).json()
    ] == [doc["id"]]
    assert client.get("/api/assets").json()[0]["used"] == 2
    assert client.delete(f"/api/sessions/{a}/assets/{doc['id']}").json() == []
    assert (
        client.patch(f"/api/assets/{doc['id']}", json={"title": "The plan"}).json()["title"]
        == "The plan"
    )
    assert client.delete(f"/api/assets/{doc['id']}").status_code == 200
    assert client.get(f"/api/sessions/{b}").json()["assets"] == []
    assert client.post("/api/assets/link", json={"url": "not a link"}).status_code == 400


def test_a_file_is_kept_read_and_encrypted(settings, keystore, tmp_path):
    app = create_app(settings, keystore=keystore)
    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "Design"}).json()["id"]
        up = client.post(
            "/api/assets/file",
            files={"file": ("notes.md", b"# Launch\nShip on the 20th.", "text/markdown")},
            data={"session_id": sid},
        ).json()
        assert up["kind"] == "file" and up["has_text"] and up["size"] == 26
        assert client.get(f"/api/assets/{up['id']}/file").content == b"# Launch\nShip on the 20th."
        client.post("/api/encryption/enable")  # existing files get encrypted
        stored = list((settings.data_dir / "assets" / up["id"]).iterdir())
        assert [p.suffix for p in stored] == [".enc"]
        assert b"Launch" not in stored[0].read_bytes()
        assert client.get(f"/api/assets/{up['id']}/file").content.startswith(b"# Launch")
        new = client.post(
            "/api/assets/file",
            files={"file": ("deck.bin", b"\x00\x01", "application/octet-stream")},
        ).json()
        assert not new["has_text"]  # not a text file
        assert next((settings.data_dir / "assets" / new["id"]).iterdir()).suffix == ".enc"
        hint = resources_hint(app.state.ctx, sid)
        assert "- [R1] notes.md" in hint and "Ship on the 20th." in hint
        client.post("/api/encryption/disable")
        assert next((settings.data_dir / "assets" / up["id"]).iterdir()).name == "notes.md"


def test_text_from_word_files(tmp_path):
    docx = tmp_path / "a.docx"
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r><w:t>First point</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Second</w:t></w:r></w:p></w:body></w:document>",
        )
    assert extract_text(docx, "a.docx") == "First point\nSecond"
    assert extract_text(tmp_path, "photo.jpg") is None


def test_calendar_links_but_not_the_join_link():
    text = (
        "Join: https://meet.google.com/abc-defg-hij\nDeck: https://docs.google.com/presentation/d/1x.\n"
        "Zoom https://us02web.zoom.us/j/123 and https://github.com/org/repo/issues/7"
    )
    assert links_in(text) == [
        "https://docs.google.com/presentation/d/1x",
        "https://github.com/org/repo/issues/7",
    ]
    assert link_title("https://github.com/org/repo/issues/7") == "github.com/7"


def test_resources_in_the_note_and_the_backup(client, ctx, tmp_path):
    sid = ctx.sessions.create_session("Review").id
    client.post(
        "/api/assets/link",
        json={"url": "https://x.example/spec", "title": "Spec", "session_id": sid},
    )
    f = client.post(
        "/api/assets/file",
        files={"file": ("plan.txt", b"plan", "text/plain")},
        data={"session_id": sid},
    ).json()
    vault = tmp_path / "vault"
    vault.mkdir()
    ctx.settings.obsidian_vault_path = str(vault)
    note = Path(client.post(f"/api/sessions/{sid}/export/obsidian").json()["path"]).read_text()
    assert "## Resources\n\n- [Spec](https://x.example/spec)\n- [[" in note
    copied = vault / ctx.settings.obsidian_subfolder / "attachments" / f"{f['id']}-plan.txt"
    assert copied.read_bytes() == b"plan"

    job = client.post("/api/backup").json()
    import time

    while (done := client.get(f"/api/jobs/{job['id']}").json())["status"] not in (
        "completed",
        "failed",
    ):
        time.sleep(0.05)
    assert done["status"] == "completed", done["error"]
    name = client.get("/api/backup").json()["backups"][0]["name"]
    import tarfile

    with tarfile.open(Path(ctx.settings.backup_dir) / name) as tar:
        assert any(n.startswith(f"assets/{f['id']}/") for n in tar.getnames())


def test_context_on_a_meetings_resource(client, ctx):
    a = ctx.sessions.create_session("Kickoff").id
    b = ctx.sessions.create_session("Review").id
    doc = client.post(
        "/api/assets/link",
        json={"url": "https://docs.example.com/plan", "session_id": a, "context": "The plan"},
    ).json()
    assert client.get(f"/api/sessions/{a}").json()["assets"][0]["context"] == "The plan"
    # The same resource means something else in another meeting.
    client.post(f"/api/sessions/{b}/assets", json={"asset_id": doc["id"]})
    out = client.patch(
        f"/api/sessions/{b}/assets/{doc['id']}", json={"context": "  What we cut  "}
    ).json()
    assert out[0]["context"] == "What we cut"
    assert client.get(f"/api/sessions/{a}").json()["assets"][0]["context"] == "The plan"
    assert client.get("/api/assets").json()[0]["asset"]["context"] == ""  # library: none
    assert client.patch(f"/api/sessions/{b}/assets/nope", json={"context": "x"}).status_code == 404
    long = {"context": "x" * 2001}
    assert client.patch(f"/api/sessions/{b}/assets/{doc['id']}", json=long).status_code == 400
    hint = resources_hint(ctx, b)
    assert "- [R1] docs.example.com/plan (https://docs.example.com/plan): What we cut" in hint
    assert '"resources"' in hint


def _assets() -> list[Asset]:
    return [
        Asset(id="aaaa1111", kind="link", title="Launch [plan]", url="https://ex.com/plan"),
        Asset(id="bbbb2222", kind="file", title="Budget.xlsx", filename="Budget.xlsx"),
    ]


def test_citations_become_links():
    body = "We went through the plan [R1] and the numbers [R2, R1]. Also [R9] and [R2](x)."
    out = link_citations(body, _assets())
    assert out == (
        "We went through the plan ([Launch plan](https://ex.com/plan)) and the numbers "
        "([Budget.xlsx](#resource-bbbb2222), [Launch plan](https://ex.com/plan)). Also and "
        "[R2](x)."
    )
    assert "[R9]" not in out
    # Publications keep the titles only; other links stay.
    plain = unlink_resources(out + " [site](https://other.org)", _assets())
    assert "https://ex.com/plan" not in plain and "#resource-" not in plain
    assert "(Launch plan)" in plain and "[site](https://other.org)" in plain


def test_file_links_in_the_vault_and_back():
    body = link_citations("Numbers [R2].", _assets())
    note = vault_body(body, {"bbbb2222": "bbbb2222-Budget.xlsx"})
    assert note == "Numbers ([[bbbb2222-Budget.xlsx|Budget.xlsx]])."
    assert from_vault_body(note, _assets()) == body
    assert from_vault_body(body, _assets()) == body  # idempotent
    assert vault_body(body, {}) == "Numbers (Budget.xlsx)."


def test_the_model_says_where_resources_came_up():
    reply = json.dumps(
        {
            "summary": "Plan [R1]",
            "resources": [
                {"ref": "R1", "at": "01:05", "note": "Sam walked through it"},
                {"ref": "nonsense"},
                "R2",
            ],
        }
    )
    _, data = parse_summary_response(reply)
    assert [(m.asset_id, m.at, m.note) for m in data.resource_mentions] == [
        ("R1", 65.0, "Sam walked through it"),
        ("R2", None, ""),
    ]


def test_summary_links_resources(client, ctx, fake_provider, transcribed_session):
    sid = transcribed_session["id"]
    doc = client.post(
        "/api/assets/link",
        json={"url": "https://ex.com/plan", "session_id": sid, "context": "the launch plan"},
    ).json()
    fake_provider.summary = json.dumps(
        {
            "title": "Launch",
            "summary": "We reviewed the launch plan [R1].",
            "resources": [{"ref": "R1", "at": "00:00", "note": "reviewed"}],
        }
    )
    assert run_summarize(client, sid, {"provider": "fake"})["status"] == "completed"
    assert (
        "[R1] ex.com/plan (https://ex.com/plan): the launch plan"
        in (fake_provider.calls[-1]["system_prompt"])
    )
    s = client.get(f"/api/sessions/{sid}").json()
    assert s["summary"] == "We reviewed the launch plan ([ex.com/plan](https://ex.com/plan))."
    assert s["summary_data"]["resource_mentions"] == [
        {"asset_id": doc["id"], "at": 0.0, "note": "reviewed"}
    ]
