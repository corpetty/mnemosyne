"""Google Docs: a meeting as a Google Doc
(docs/plans/2026-12-11-export-templates-and-destinations.md, part 3).

Auth is OAuth 2.0 for installed apps: PKCE, a one-shot listener on a random loopback port as the
redirect, scope `drive.file` (the app sees only files it made) plus `openid email` (the account's
address, shown in Settings). It needs an OAuth client of type "Desktop app" (`google_client_id`,
`google_client_secret`: Google gives desktop clients a secret that is not secret, but it is kept
with the secrets anyway). The refresh token is a secret setting, like every other integration's
token.

With `drive.file` the app may only write where it created things, so it makes one folder
(`google_docs_folder_name`, default "Mnemosyne meetings") and keeps its id; the person may move or
rename it in Drive. The content is the markdown export rendered as HTML (markdown-it-py) and
uploaded with the Google Docs type, which Drive converts; sending again uploads into the same file,
so the Doc keeps its link (sessions.crm under "google_docs").
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import re
import secrets
import time
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..models.base import ApiModel

if TYPE_CHECKING:
    from ..api.context import AppContext

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
SCOPES = "https://www.googleapis.com/auth/drive.file openid email"
DOC_TYPE = "application/vnd.google-apps.document"
FOLDER_TYPE = "application/vnd.google-apps.folder"
FLOW_SECONDS = 600  # a sign-in not finished in 10 minutes is dropped


class GoogleError(Exception):
    """Something Google refused or that could not reach it, in words for the person; `status`
    is Google's HTTP status (0 when it was not reached)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class GoogleDocState(ApiModel):
    """What a meeting became in Google Docs (sessions.crm under "google_docs")."""

    file_id: str = ""
    url: str = ""
    pushed_at: str = ""


class GoogleDocResult(ApiModel):
    url: str
    created: bool


class GoogleStatus(ApiModel):
    configured: bool  # an OAuth client is set
    connected: bool  # signed in (a refresh token is kept)
    account: str = ""  # the signed-in address
    signing_in: bool = False  # a sign-in was started and is waiting for the browser


# --- markdown to HTML -------------------------------------------------------------------------

_TASK = re.compile(r"^(\s*[-*+]\s+)\[([ xX])\]\s+", re.M)


def to_html(markdown: str, title: str) -> str:
    """The markdown as an HTML document Drive turns into a Doc: CommonMark plus tables; task
    boxes become ☐ / ☑ (Docs has no checkbox in an import)."""
    from markdown_it import MarkdownIt

    text = _TASK.sub(lambda m: m.group(1) + ("☑ " if m.group(2) in "xX" else "☐ "), markdown)
    body = MarkdownIt("commonmark", {"html": False}).enable("table").render(text)
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title></head><body>{body}</body></html>"
    )


# --- sign-in ---------------------------------------------------------------------------------


class SignIn:
    """One sign-in in progress: its PKCE verifier, state and loopback listener."""

    def __init__(self, port: int, server: asyncio.AbstractServer | None):
        self.verifier = secrets.token_urlsafe(48)
        self.state = secrets.token_urlsafe(24)
        self.port = port
        self.server = server
        self.started = time.monotonic()
        self.done = asyncio.Event()
        self.error = ""

    @property
    def redirect(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def challenge(self) -> str:
        digest = hashlib.sha256(self.verifier.encode()).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()

    def close(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None


_PAGE = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Mnemosyne</title></head>"
    "<body style='font-family:sans-serif;padding:3em'><h2>{}</h2><p>{}</p></body></html>"
)


def auth_url(client_id: str, flow: SignIn) -> str:
    return (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "redirect_uri": flow.redirect,
                "response_type": "code",
                "scope": SCOPES,
                "code_challenge": flow.challenge(),
                "code_challenge_method": "S256",
                "state": flow.state,
                "access_type": "offline",
                "prompt": "consent",  # a refresh token every time, also after a disconnect
            }
        )
    )


def _email(id_token: str) -> str:
    """The address in an ID token that came straight from Google's token endpoint over TLS
    (only shown in Settings, never used to decide anything)."""
    try:
        payload = id_token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(data.get("email") or "")
    except Exception:
        return ""


class GoogleClient:
    def __init__(self, app: AppContext, transport=None):
        self.app = app
        self._transport = transport

    @property
    def st(self):
        return self.app.settings

    def configured(self) -> bool:
        return bool(self.st.google_client_id.strip())

    def connected(self) -> bool:
        return bool(self.st.google_refresh_token)

    def _client(self, **kw) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=60.0, transport=self._transport, **kw)

    @staticmethod
    async def _call(c: httpx.AsyncClient, method: str, url: str, **kw) -> dict:
        try:
            r = await c.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise GoogleError(f"Could not reach Google: {e}") from e
        if r.status_code >= 400:
            try:
                data = r.json()
                err = data.get("error")
                message = (
                    (err.get("message") if isinstance(err, dict) else None)
                    or data.get("error_description")
                    or str(err or r.text)
                )
            except ValueError:
                message = r.text
            raise GoogleError(f"Google: {message}"[:500], r.status_code)
        return r.json() if r.content else {}

    # The token exchange and refresh.

    async def finish(self, flow: SignIn, code: str) -> str:
        """Trade the code for tokens, keep the refresh token and the address. The address."""
        from ..config import save_settings

        async with self._client() as c:
            tokens = await self._call(
                c,
                "POST",
                TOKEN_URL,
                data={
                    "client_id": self.st.google_client_id.strip(),
                    "client_secret": self.st.google_client_secret,
                    "code": code,
                    "code_verifier": flow.verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": flow.redirect,
                },
            )
        refresh = tokens.get("refresh_token")
        if not refresh:
            raise GoogleError("Google gave no lasting sign-in: try Connect again")
        self.st.google_refresh_token = refresh
        self.st.google_account = _email(tokens.get("id_token", ""))
        save_settings(self.st)
        return self.st.google_account

    async def _access(self, c: httpx.AsyncClient) -> str:
        if not self.connected():
            raise GoogleError("Connect a Google account in Settings first")
        try:
            tokens = await self._call(
                c,
                "POST",
                TOKEN_URL,
                data={
                    "client_id": self.st.google_client_id.strip(),
                    "client_secret": self.st.google_client_secret,
                    "refresh_token": self.st.google_refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        except GoogleError as e:
            if e.status in (400, 401):  # invalid_grant: revoked or expired
                raise GoogleError(
                    "Google no longer accepts this sign-in: connect the account again", e.status
                ) from e
            raise
        return tokens["access_token"]

    async def disconnect(self) -> None:
        """Forget the account (and tell Google, best effort)."""
        from ..config import save_settings

        token = self.st.google_refresh_token
        self.st.google_refresh_token = ""
        self.st.google_account = ""
        self.st.google_docs_folder_id = ""
        save_settings(self.st)
        if token:
            try:
                async with self._client() as c:
                    await c.post(REVOKE_URL, data={"token": token})
            except httpx.HTTPError:
                logger.info("Could not revoke the Google token", exc_info=True)

    # Drive.

    async def _folder(self, c: httpx.AsyncClient, auth: dict) -> str:
        """The app's folder: the kept one while it exists and is not in the trash, else a new
        one (the person may have moved or renamed it: both are fine)."""
        from ..config import save_settings

        fid = self.st.google_docs_folder_id
        if fid:
            try:
                f = await self._call(
                    c, "GET", f"{DRIVE}/files/{fid}", headers=auth, params={"fields": "trashed"}
                )
                if not f.get("trashed"):
                    return fid
            except GoogleError as e:
                if e.status != 404:
                    raise
        name = self.st.google_docs_folder_name.strip() or "Mnemosyne meetings"
        made = await self._call(
            c,
            "POST",
            f"{DRIVE}/files",
            headers=auth,
            params={"fields": "id"},
            json={"name": name, "mimeType": FOLDER_TYPE},
        )
        self.st.google_docs_folder_id = made["id"]
        save_settings(self.st)
        return made["id"]

    @staticmethod
    def _multipart(metadata: dict, body: str) -> tuple[bytes, str]:
        boundary = "mnemosyne" + secrets.token_hex(12)
        data = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(metadata)}\r\n"
            f"--{boundary}\r\nContent-Type: text/html; charset=UTF-8\r\n\r\n"
            f"{body}\r\n--{boundary}--\r\n"
        ).encode()
        return data, f"multipart/related; boundary={boundary}"

    async def push(
        self, title: str, markdown: str, state: GoogleDocState
    ) -> tuple[GoogleDocResult, GoogleDocState]:
        """Upload into the meeting's Doc while it exists, else make one in the app's folder."""
        page = to_html(markdown, title)
        fields = {"fields": "id,webViewLink"}
        async with self._client() as c:
            auth = {"Authorization": f"Bearer {await self._access(c)}"}
            if state.file_id:
                gone = False
                try:
                    f = await self._call(
                        c,
                        "GET",
                        f"{DRIVE}/files/{state.file_id}",
                        headers=auth,
                        params={"fields": "trashed"},
                    )
                    gone = bool(f.get("trashed"))
                except GoogleError as e:
                    if e.status != 404:
                        raise
                    gone = True
                if not gone:
                    data, kind = self._multipart({"name": title}, page)
                    f = await self._call(
                        c,
                        "PATCH",
                        f"{UPLOAD}/files/{state.file_id}",
                        headers={**auth, "Content-Type": kind},
                        params={"uploadType": "multipart", **fields},
                        content=data,
                    )
                    url = f.get("webViewLink") or state.url
                    return GoogleDocResult(url=url, created=False), _now(state.file_id, url)
            folder = await self._folder(c, auth)
            data, kind = self._multipart(
                {"name": title, "mimeType": DOC_TYPE, "parents": [folder]}, page
            )
            f = await self._call(
                c,
                "POST",
                f"{UPLOAD}/files",
                headers={**auth, "Content-Type": kind},
                params={"uploadType": "multipart", **fields},
                content=data,
            )
        url = f.get("webViewLink") or f"https://docs.google.com/document/d/{f['id']}/edit"
        return GoogleDocResult(url=url, created=True), _now(f["id"], url)


def _now(file_id: str, url: str) -> GoogleDocState:
    return GoogleDocState(file_id=file_id, url=url, pushed_at=datetime.now().isoformat())


# --- the one sign-in at a time ---------------------------------------------------------------

_flow: SignIn | None = None


def pending() -> SignIn | None:
    global _flow
    if _flow is not None and time.monotonic() - _flow.started > FLOW_SECONDS:
        _flow.close()
        _flow = None
    return _flow


async def start(app: AppContext) -> str:
    """Start a sign-in: listen on a loopback port for Google's redirect; the URL to open."""
    global _flow
    old = pending()
    if old is not None:
        old.close()
    flow = SignIn(0, None)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
            while (await asyncio.wait_for(reader.readline(), 10)) not in (b"\r\n", b"\n", b""):
                pass
            target = line.split(" ")[1] if line.count(" ") >= 2 else "/"
            title, text = await receive(app, flow, target)
        except Exception as e:  # a bad request: say so, keep listening
            title, text = "Not signed in", str(e) or "Something went wrong"
        page = _PAGE.format(html.escape(title), html.escape(text)).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
            + f"Content-Length: {len(page)}\r\nConnection: close\r\n\r\n".encode()
            + page
        )
        try:
            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    flow.server = server
    flow.port = server.sockets[0].getsockname()[1]
    _flow = flow
    return auth_url(app.settings.google_client_id.strip(), flow)


async def receive(app: AppContext, flow: SignIn, target: str) -> tuple[str, str]:
    """Google's redirect to the loopback listener: (title, text) for the browser tab."""
    global _flow
    query = parse_qs(urlparse(target).query)
    if query.get("state", [""])[0] != flow.state:
        return "Not signed in", "This answer is not for the sign-in Mnemosyne started."
    if "error" in query:
        flow.error = query["error"][0]
        flow.close()
        _flow = None
        flow.done.set()
        return "Not signed in", f"Google said: {flow.error}. You can close this tab."
    code = query.get("code", [""])[0]
    if not code:
        return "Not signed in", "Google sent no code."
    try:
        account = await GoogleClient(app, app.http_transport).finish(flow, code)
    except GoogleError as e:
        flow.error = str(e)
        return "Not signed in", str(e)
    finally:
        flow.close()
        if _flow is flow:
            _flow = None
        flow.done.set()
    return "Signed in", f"Mnemosyne can now make Google Docs as {account or 'you'}. Close this tab."


def status(app: AppContext) -> GoogleStatus:
    client = GoogleClient(app)
    return GoogleStatus(
        configured=client.configured(),
        connected=client.connected(),
        account=app.settings.google_account,
        signing_in=pending() is not None,
    )


def load_state(app: AppContext, session_id: str) -> GoogleDocState:
    return GoogleDocState.model_validate(app.repo.crm_state(session_id, "google_docs") or {})


def save_state(app: AppContext, session_id: str, state: GoogleDocState) -> None:
    app.repo.set_crm_state(session_id, "google_docs", state.model_dump())
