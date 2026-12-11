"""Notion: a meeting as a Notion page (docs/plans/2026-12-11-export-templates-and-destinations.md,
part 2).

Auth is an internal integration's token (Notion > Settings > Connections > Develop or build),
which the person pastes in Settings (`notion_token`, a secret). They share ONE parent with the
integration, a page or a database (`notion_parent`, its URL or id); we never ask for more.
Under a page each meeting is a child page, in a database a row (its title property, and its first
date property when it has one).

The content is the markdown export (the parts in `notion_parts`, or the template `notion_template`)
sent as is: `POST /v1/pages` takes `markdown`, and `PATCH /v1/pages/{id}/markdown` with
`replace_content` replaces a page's content, so sending a meeting again keeps its page and link
(sessions.crm under "notion", like HubSpot's state). Notion-Version 2026-12-01 (markdown v2 is its
default). Checked against developers.notion.com "Working with markdown content" on 2026-12-11.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING

import httpx

from ..models.base import ApiModel

if TYPE_CHECKING:
    from ..api.context import AppContext

logger = logging.getLogger(__name__)

API = "https://api.notion.com"
VERSION = "2026-12-01"
_UUID = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
_ID = re.compile(r"([0-9a-f]{32})$")


class NotionError(Exception):
    """Something Notion refused or that could not reach it, in words for the person; `status` is
    Notion's HTTP status (0 when it was not reached)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class NotionState(ApiModel):
    """What a meeting became in Notion (sessions.crm under "notion")."""

    page_id: str = ""
    url: str = ""
    pushed_at: str = ""


class NotionResult(ApiModel):
    url: str
    created: bool  # a new page (else the same page's content was replaced)


def parse_id(text: str) -> str | None:
    """The page or database id in a Notion URL or a bare id, dashed. A URL's id ends the last
    segment of its path (`…/Title-<32 hex>`); the query (`?v=<view id>`) is never it."""
    path = (text or "").strip().split("?", 1)[0].split("#", 1)[0].rstrip("/")
    segment = path.rsplit("/", 1)[-1].lower()
    m = _UUID.search(segment) or _ID.search(segment)
    if m is None:
        return None
    raw = m.group(1).replace("-", "")
    return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"


class NotionClient:
    def __init__(self, token: str, transport=None, base_url: str = API):
        self.token = token.strip()
        self._transport = transport
        self._base = base_url

    def validate(self) -> str | None:
        return None if self.token else "Set a Notion integration token in Settings"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Notion-Version": VERSION,
                "Content-Type": "application/json",
            },
            timeout=60.0,
            transport=self._transport,
        )

    @staticmethod
    async def _call(c: httpx.AsyncClient, method: str, path: str, **kw) -> dict:
        try:
            r = await c.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise NotionError(f"Could not reach Notion: {e}") from e
        if r.status_code == 401:
            raise NotionError("Notion refused the token: check it in Settings", 401)
        if r.status_code >= 400:
            try:
                message = r.json().get("message") or r.text
            except ValueError:
                message = r.text
            raise NotionError(f"Notion: {message}"[:500], r.status_code)
        return r.json()

    async def _parent(self, c: httpx.AsyncClient, parent: str) -> tuple[dict, str, str]:
        """({"page_id"|"data_source_id": id}, title property, date property) for the configured
        parent. A page has "title" and no date; a database's first data source gives its own."""
        pid = parse_id(parent)
        if pid is None:
            raise NotionError("Set the Notion page or database to put meetings in (Settings)")
        try:
            await self._call(c, "GET", f"/v1/pages/{pid}")
            return {"page_id": pid}, "title", ""
        except NotionError as page_error:
            if page_error.status != 404 and page_error.status != 400:
                raise  # a refused token, Notion unreachable: not "share it"
            try:
                db = await self._call(c, "GET", f"/v1/databases/{pid}")
            except NotionError as db_error:
                if db_error.status not in (400, 404):
                    raise
                raise NotionError(
                    "Notion cannot find that page or database: share it with the integration "
                    "(⋯ > Connections) and check the link"
                ) from page_error
        sources = db.get("data_sources") or []
        if not sources:
            raise NotionError("That Notion database has no data source to add pages to")
        ds = sources[0]["id"]
        schema = (await self._call(c, "GET", f"/v1/data_sources/{ds}")).get("properties") or {}
        title = next((n for n, p in schema.items() if p.get("type") == "title"), "Name")
        date = next((n for n, p in schema.items() if p.get("type") == "date"), "")
        return {"data_source_id": ds}, title, date

    async def check(self, parent: str) -> str:
        """The parent's kind ("page" or "database") when the token can reach it."""
        if self.validate():
            raise NotionError(self.validate())
        async with self._client() as c:
            where, _, _ = await self._parent(c, parent)
        return "page" if "page_id" in where else "database"

    async def push(
        self, parent: str, title: str, when: datetime, markdown: str, state: NotionState
    ) -> tuple[NotionResult, NotionState]:
        """Replace the content of the meeting's page when it still exists, else make one."""
        if self.validate():
            raise NotionError(self.validate())
        async with self._client() as c:
            if state.page_id:
                try:
                    page = await self._call(c, "GET", f"/v1/pages/{state.page_id}")
                    gone = page.get("in_trash") or page.get("archived")
                except NotionError as e:
                    if e.status not in (400, 404):
                        raise  # only a page that is gone is made again
                    gone = True
                if not gone:
                    await self._call(
                        c,
                        "PATCH",
                        f"/v1/pages/{state.page_id}/markdown",
                        json={
                            "type": "replace_content",
                            "replace_content": {"new_str": markdown},
                        },
                    )
                    url = page.get("url") or state.url
                    return NotionResult(url=url, created=False), _now(state.page_id, url)
            where, title_prop, date_prop = await self._parent(c, parent)
            properties: dict = {title_prop: {"title": [{"text": {"content": title[:2000]}}]}}
            if date_prop:
                properties[date_prop] = {"date": {"start": when.isoformat(timespec="minutes")}}
            page = await self._call(
                c,
                "POST",
                "/v1/pages",
                json={"parent": where, "properties": properties, "markdown": markdown},
            )
        url = page.get("url") or ""
        return NotionResult(url=url, created=True), _now(page["id"], url)


def _now(page_id: str, url: str) -> NotionState:
    return NotionState(page_id=page_id, url=url, pushed_at=datetime.now().isoformat())


def client_for(app: AppContext) -> NotionClient:
    return NotionClient(app.settings.notion_token, app.http_transport)


def load_state(app: AppContext, session_id: str) -> NotionState:
    return NotionState.model_validate(app.repo.crm_state(session_id, "notion") or {})


def save_state(app: AppContext, session_id: str, state: NotionState) -> None:
    app.repo.set_crm_state(session_id, "notion", state.model_dump())
