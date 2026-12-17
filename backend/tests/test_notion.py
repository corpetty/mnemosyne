"""Sending meetings to Notion (services/notion.py, api/routes/notion.py) against a fake Notion."""

import json
from datetime import datetime

import httpx

from mnemosyne.models.session import ActionItem, Session, SummaryData
from mnemosyne.services.notion import parse_id

PAGE = "1a2b3c4d5e6f708192a3b4c5d6e7f809"
DB = "ffeeddccbbaa99887766554433221100"
DS = "0000aaaa-bbbb-cccc-dddd-eeeeffff0000"


def dashed(raw: str) -> str:
    return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"


class FakeNotion:
    def __init__(self):
        self.pages: dict[str, dict] = {dashed(PAGE): {"url": "https://notion.so/parent"}}
        self.created: list[dict] = []
        self.replaced: list[tuple[str, str]] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(request.headers)
        path = request.url.path
        if request.headers.get("authorization") != "Bearer secret_token":
            return httpx.Response(401, json={"message": "API token is invalid."})
        if request.method == "GET" and path.startswith("/v1/pages/"):
            page = self.pages.get(path.rsplit("/", 1)[-1])
            if page is None:
                return httpx.Response(404, json={"message": "Could not find page"})
            return httpx.Response(200, json={"object": "page", **page})
        if request.method == "GET" and path == f"/v1/databases/{dashed(DB)}":
            return httpx.Response(200, json={"data_sources": [{"id": DS, "name": "Meetings"}]})
        if request.method == "GET" and path == f"/v1/data_sources/{DS}":
            props = {"Meeting": {"type": "title"}, "When": {"type": "date"}}
            return httpx.Response(200, json={"properties": props})
        if request.method == "POST" and path == "/v1/pages":
            body = json.loads(request.content)
            pid = f"0000000{len(self.created)}-0000-0000-0000-000000000000"
            url = f"https://notion.so/page-{len(self.created)}"
            self.pages[pid] = {"url": url}
            self.created.append(body)
            return httpx.Response(200, json={"object": "page", "id": pid, "url": url})
        if request.method == "PATCH" and path.endswith("/markdown"):
            body = json.loads(request.content)
            assert body["type"] == "replace_content"
            self.replaced.append((path.split("/")[3], body["replace_content"]["new_str"]))
            return httpx.Response(200, json={"object": "page_markdown"})
        return httpx.Response(404, json={"message": f"no route {request.method} {path}"})


def _setup(ctx, parent=f"https://www.notion.so/team/Cafe-{PAGE}?v=" + "f" * 32):
    fake = FakeNotion()
    ctx.http_transport = httpx.MockTransport(fake)
    ctx.settings.notion_token = "secret_token"
    ctx.settings.notion_parent = parent
    return fake


def _meeting(ctx) -> str:
    s = ctx.repo.save(Session(name="Roadmap", created_at=datetime(2026, 12, 10, 9, 0)))
    data = SummaryData(decisions=["Ship Friday"], action_items=[ActionItem(text="Write notes")])
    ctx.sessions.set_summary(s.id, "We planned the release.", data)
    return s.id


def test_parse_id():
    assert parse_id(f"https://www.notion.so/w/Cafe-{PAGE}?v={'a' * 32}") == dashed(PAGE)
    assert parse_id(dashed(PAGE)) == dashed(PAGE)
    assert parse_id(PAGE) == dashed(PAGE)
    assert parse_id("https://notion.so/w/Title") is None


def test_send_makes_a_child_page_then_replaces_its_content(client, ctx):
    fake = _setup(ctx)
    sid = _meeting(ctx)
    first = client.post(f"/api/sessions/{sid}/export/notion")
    assert first.status_code == 200, first.text
    assert first.json() == {"url": "https://notion.so/page-0", "created": True}
    body = fake.created[0]
    assert body["parent"] == {"page_id": dashed(PAGE)}
    assert body["properties"] == {"title": {"title": [{"text": {"content": "Roadmap"}}]}}
    md = body["markdown"]
    assert md.startswith("## Summary") and "- [ ] Write notes" in md
    assert "# Roadmap" not in md and "---" not in md  # the title is the page's, no frontmatter
    assert fake.headers[-1]["notion-version"] == "2026-12-01"

    ctx.sessions.set_summary(sid, "Changed.", SummaryData())
    again = client.post(f"/api/sessions/{sid}/export/notion").json()
    assert again == {"url": "https://notion.so/page-0", "created": False}
    assert len(fake.created) == 1 and "Changed." in fake.replaced[0][1]
    state = client.get(f"/api/sessions/{sid}/export/notion").json()
    assert state["page_id"].startswith("00000000") and state["url"] == "https://notion.so/page-0"
    kinds = [e["kind"] for e in client.get(f"/api/sessions/{sid}/history").json()["events"]]
    assert kinds.count("notion_sent") == 2


def test_a_deleted_page_is_made_again(client, ctx):
    fake = _setup(ctx)
    sid = _meeting(ctx)
    client.post(f"/api/sessions/{sid}/export/notion")
    fake.pages.pop("00000000-0000-0000-0000-000000000000")
    again = client.post(f"/api/sessions/{sid}/export/notion").json()
    assert again["created"] is True and len(fake.created) == 2


def test_a_database_gets_a_row_with_title_and_date(client, ctx):
    fake = _setup(ctx, parent=f"https://www.notion.so/w/{DB}?v={'b' * 32}")
    ctx.settings.notion_template = "starter-standup"
    sid = _meeting(ctx)
    assert client.post(f"/api/sessions/{sid}/export/notion").status_code == 200
    body = fake.created[0]
    assert body["parent"] == {"data_source_id": DS}
    assert body["properties"]["Meeting"] == {"title": [{"text": {"content": "Roadmap"}}]}
    assert body["properties"]["When"] == {"date": {"start": "2026-12-10T09:00"}}
    assert body["markdown"].startswith("## Standup 2026-12-10")
    check = client.post("/api/export/notion/check").json()
    assert check == {"ok": True, "kind": "database", "error": ""}


def test_errors_are_plain(client, ctx):
    sid = _meeting(ctx)
    no_token = client.post(f"/api/sessions/{sid}/export/notion")
    assert no_token.status_code == 409 and "token" in no_token.json()["detail"]
    _setup(ctx, parent=f"https://notion.so/w/{'c' * 32}")
    unshared = client.post(f"/api/sessions/{sid}/export/notion")
    assert unshared.status_code == 502 and "share it with the integration" in unshared.text
    ctx.settings.notion_token = "wrong"
    check = client.post("/api/export/notion/check").json()
    assert check["ok"] is False and "refused the token" in check["error"]


def test_many_meetings_as_a_job(client, ctx):
    from tests.conftest import drain_until_job

    fake = _setup(ctx)
    a, b = _meeting(ctx), _meeting(ctx)
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        job = client.post("/api/export/notion", json={"session_ids": [a, b, "missing"]}).json()
        drain_until_job(ws, job["id"])
    done = client.get(f"/api/jobs/{job['id']}").json()
    assert done["result"]["sent"] == 2 and done["result"]["failed"] == 1
    assert len(fake.created) == 2


def test_notion_settings_are_personal_and_the_token_secret():
    from mnemosyne.api.routes.settings import PERSONAL_SETTINGS
    from mnemosyne.config import SECRET_FIELDS, Settings

    assert {"notion_token", "notion_parent"} <= PERSONAL_SETTINGS
    assert "notion_token" in SECRET_FIELDS
    assert Settings(notion_parts=["summary", "bogus"]).notion_parts == ["summary"]
