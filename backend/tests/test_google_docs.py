"""Sending meetings to Google Docs (services/google_docs.py, api/routes/google_docs.py) against a
fake Google: sign-in through the loopback listener, token refresh, folder, upload, update."""

import base64
import json
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from mnemosyne.models.session import ActionItem, Session, SummaryData
from mnemosyne.services import google_docs


def _id_token(email: str) -> str:
    part = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    return f"h.{part}.s"


class FakeGoogle:
    def __init__(self):
        self.files: dict[str, dict] = {}
        self.uploads: list[tuple[str, dict, str]] = []  # (method, metadata, html)
        self.token_requests: list[dict] = []
        self.refresh_ok = True

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if str(url) == google_docs.TOKEN_URL:
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            if form["grant_type"] == "authorization_code":
                assert form["code"] == "the-code" and form["code_verifier"]
                return httpx.Response(
                    200,
                    json={
                        "access_token": "a1",
                        "refresh_token": "r1",
                        "id_token": _id_token("ada@example.com"),
                    },
                )
            if not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant"})
            assert form["refresh_token"] == "r1"
            return httpx.Response(200, json={"access_token": "a2"})
        if str(url) == google_docs.REVOKE_URL:
            return httpx.Response(200)
        assert request.headers["authorization"] == "Bearer a2"
        path = url.path
        if request.method == "GET" and path.startswith("/drive/v3/files/"):
            f = self.files.get(path.rsplit("/", 1)[-1])
            if f is None:
                return httpx.Response(404, json={"error": {"message": "File not found"}})
            return httpx.Response(200, json={"trashed": f.get("trashed", False)})
        if request.method == "POST" and path == "/drive/v3/files":
            body = json.loads(request.content)
            fid = f"folder{len(self.files)}"
            self.files[fid] = body
            return httpx.Response(200, json={"id": fid})
        if path.startswith("/upload/drive/v3/files"):
            assert parse_qs(url.query.decode())["uploadType"] == ["multipart"]
            boundary = request.headers["content-type"].split("boundary=")[1]
            chunks = request.content.decode().split(f"--{boundary}")
            meta = json.loads(chunks[1].split("\r\n\r\n", 1)[1])
            page = chunks[2].split("\r\n\r\n", 1)[1]
            self.uploads.append((request.method, meta, page))
            fid = path.rsplit("/", 1)[-1] if request.method == "PATCH" else f"doc{len(self.files)}"
            self.files.setdefault(fid, meta)
            link = f"https://docs.google.com/document/d/{fid}/edit"
            return httpx.Response(200, json={"id": fid, "webViewLink": link})
        return httpx.Response(404, json={"error": {"message": f"no {request.method} {path}"}})


def _setup(ctx, connected=True) -> FakeGoogle:
    fake = FakeGoogle()
    ctx.http_transport = httpx.MockTransport(fake)
    ctx.settings.google_client_id = "client.apps.googleusercontent.com"
    ctx.settings.google_client_secret = "not-really-secret"
    if connected:
        ctx.settings.google_refresh_token = "r1"
        ctx.settings.google_account = "ada@example.com"
    return fake


def _meeting(ctx) -> str:
    s = ctx.repo.save(Session(name="Roadmap", created_at=datetime(2026, 12, 10, 9, 0)))
    data = SummaryData(
        decisions=["Ship Friday"],
        action_items=[ActionItem(text="Write notes"), ActionItem(text="Book room", done=True)],
    )
    ctx.sessions.set_summary(s.id, "We planned **the release**.", data)
    return s.id


def test_html_keeps_structure_and_escapes():
    page = google_docs.to_html("## Tasks\n\n- [ ] one\n- [x] two\n\n<script>x</script>", "A<B")
    assert "<title>A&lt;B</title>" in page and "<h2>Tasks</h2>" in page
    assert "☐ one" in page and "☑ two" in page
    assert "<script>" not in page  # raw HTML in the markdown is text, never markup


def test_sign_in_through_the_loopback_listener(client, ctx):
    fake = _setup(ctx, connected=False)
    assert client.get("/api/export/google/status").json()["connected"] is False
    url = client.post("/api/export/google/connect").json()["auth_url"]
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert q["scope"] == google_docs.SCOPES and q["code_challenge_method"] == "S256"
    assert q["redirect_uri"].startswith("http://127.0.0.1:")
    flow = google_docs.pending()
    assert flow is not None and q["state"] == flow.state

    # The browser comes back to the listener on this computer (the app's own event loop).
    wrong = httpx.get(f"{q['redirect_uri']}/?state=wrong&code=the-code", timeout=10)
    assert "Not signed in" in wrong.text
    right = httpx.get(f"{q['redirect_uri']}/?state={flow.state}&code=the-code", timeout=10)
    assert "Signed in" in right.text and "ada@example.com" in right.text
    assert google_docs.pending() is None
    assert ctx.settings.google_refresh_token == "r1"
    assert fake.token_requests[0]["redirect_uri"] == q["redirect_uri"]
    status = client.get("/api/export/google/status").json()
    assert status == {
        "configured": True,
        "connected": True,
        "account": "ada@example.com",
        "signing_in": False,
    }
    settings = client.get("/api/settings").json()
    assert settings["values"]["google_refresh_token"] == ""  # secret: never read back
    assert settings["secrets_set"]["google_refresh_token"] is True
    client.post("/api/export/google/disconnect")
    assert ctx.settings.google_refresh_token == "" and ctx.settings.google_account == ""


def test_connect_needs_a_client(client, ctx):
    r = client.post("/api/export/google/connect")
    assert r.status_code == 409 and "OAuth client" in r.json()["detail"]


def test_send_makes_a_doc_in_the_folder_then_updates_it(client, ctx):
    fake = _setup(ctx)
    sid = _meeting(ctx)
    first = client.post(f"/api/sessions/{sid}/export/google-docs")
    assert first.status_code == 200, first.text
    assert first.json() == {
        "url": "https://docs.google.com/document/d/doc1/edit",
        "created": True,
    }
    folder = ctx.settings.google_docs_folder_id
    assert fake.files[folder]["name"] == "Mnemosyne meetings"
    method, meta, page = fake.uploads[0]
    assert method == "POST" and meta["parents"] == [folder]
    assert meta["mimeType"] == google_docs.DOC_TYPE and meta["name"] == "Roadmap"
    assert "<h2>Summary</h2>" in page and "<strong>the release</strong>" in page
    assert "☐ Write notes" in page and "☑ Book room" in page
    assert "<h1>Roadmap</h1>" not in page  # the Doc's name is the title

    ctx.sessions.set_summary(sid, "Changed.", SummaryData())
    again = client.post(f"/api/sessions/{sid}/export/google-docs").json()
    assert again["created"] is False and again["url"].endswith("/doc1/edit")
    method, meta, page = fake.uploads[1]
    assert method == "PATCH" and "parents" not in meta and "Changed." in page
    state = client.get(f"/api/sessions/{sid}/export/google-docs").json()
    assert state["file_id"] == "doc1"
    kinds = [e["kind"] for e in client.get(f"/api/sessions/{sid}/history").json()["events"]]
    assert kinds.count("google_docs_sent") == 2


def test_a_trashed_doc_or_folder_is_made_again(client, ctx):
    fake = _setup(ctx)
    sid = _meeting(ctx)
    client.post(f"/api/sessions/{sid}/export/google-docs")
    folder = ctx.settings.google_docs_folder_id
    fake.files["doc1"]["trashed"] = True
    fake.files[folder]["trashed"] = True
    again = client.post(f"/api/sessions/{sid}/export/google-docs").json()
    assert again["created"] is True
    assert ctx.settings.google_docs_folder_id != folder


def test_a_revoked_sign_in_says_so(client, ctx):
    fake = _setup(ctx)
    fake.refresh_ok = False
    sid = _meeting(ctx)
    r = client.post(f"/api/sessions/{sid}/export/google-docs")
    assert r.status_code == 502 and "connect the account again" in r.json()["detail"]
    not_connected = _setup(ctx, connected=False)
    ctx.settings.google_refresh_token = ""
    assert not_connected is not None
    r = client.post(f"/api/sessions/{sid}/export/google-docs")
    assert r.status_code == 409


@pytest.mark.parametrize("key", ["google_client_secret", "google_refresh_token"])
def test_google_secrets_and_personal(key):
    from mnemosyne.api.routes.settings import PERSONAL_SETTINGS
    from mnemosyne.config import SECRET_FIELDS

    assert key in SECRET_FIELDS and key in PERSONAL_SETTINGS
    assert "google_docs_folder_id" in PERSONAL_SETTINGS
