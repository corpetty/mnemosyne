"""Things beside the transcript: other assistants' notes, resources (assets), per-person
preferences, organizations, digests, attendee e-mails and CRM state.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta

from .. import access
from ..models.digest import Digest
from ..models.session import (
    Asset,
    ExternalNotes,
    Session,
)
from .rows import (
    _asset,
    _dt,
)


class LibraryRows:
    # ---- other assistants' notes ---------------------------------------

    def add_external_notes(self, session_id: str, notes: ExternalNotes) -> None:
        self._check_write(session_id)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO external_notes (id, session_id, source, text, filename, added_at)"
                " VALUES (?,?,?,?,?,?)",
                (
                    notes.id,
                    session_id,
                    notes.source,
                    notes.text,
                    notes.filename,
                    notes.added_at.isoformat(),
                ),
            )
            self._touch(session_id)

    def delete_external_notes(self, session_id: str, notes_id: str) -> bool:
        self._check_write(session_id)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM external_notes WHERE id=? AND session_id=?", (notes_id, session_id)
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    # ---- assets (resources) --------------------------------------------

    def add_asset(self, asset: Asset, path: str | None = None, text: str | None = None) -> Asset:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO assets (id, kind, title, url, filename, size, path, text, source,"
                " created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    asset.id,
                    asset.kind,
                    asset.title,
                    asset.url,
                    asset.filename,
                    asset.size,
                    path,
                    text,
                    asset.source,
                    asset.created_at.isoformat(),
                ),
            )
        return self.get_asset(asset.id)

    def get_asset(self, asset_id: str) -> Asset | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        return _asset(row) if row else None

    def asset_file(self, asset_id: str) -> tuple[str | None, str | None]:
        """A file asset's stored path (relative to the assets folder) and its text."""
        with self._lock:
            row = self._conn.execute(
                "SELECT path, text FROM assets WHERE id=?", (asset_id,)
            ).fetchone()
        return (row["path"], row["text"]) if row else (None, None)

    def find_link(self, url: str) -> Asset | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM assets WHERE kind='link' AND url=?", (url,)
            ).fetchone()
        return _asset(row) if row else None

    def list_assets(self, query: str = "", limit: int = 100) -> list[tuple[Asset, int]]:
        """The library, newest first, with how many meetings use each asset."""
        like = f"%{query.strip()}%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.*, (SELECT count(*) FROM session_assets sa WHERE sa.asset_id = a.id)"
                " AS used FROM assets a WHERE a.title LIKE ? OR ifnull(a.url, '') LIKE ?"
                " OR ifnull(a.filename, '') LIKE ? ORDER BY a.created_at DESC LIMIT ?",
                (like, like, like, limit),
            ).fetchall()
        return [(_asset(r), r["used"]) for r in rows]

    def asset_texts(self, session_id: str) -> list[tuple[Asset, str]]:
        if not self._readable(session_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT a.* FROM assets a JOIN session_assets sa ON sa.asset_id = a.id"
                " WHERE sa.session_id=? AND a.text IS NOT NULL ORDER BY sa.added_at",
                (session_id,),
            ).fetchall()
        return [(_asset(r), r["text"]) for r in rows]

    def attach_asset(self, session_id: str, asset_id: str) -> None:
        self._check_write(session_id)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO session_assets (session_id, asset_id, added_at)"
                " VALUES (?,?,?)",
                (session_id, asset_id, datetime.now().isoformat()),
            )
            if cur.rowcount:
                self._touch(session_id)

    def detach_asset(self, session_id: str, asset_id: str) -> bool:
        self._check_write(session_id)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM session_assets WHERE session_id=? AND asset_id=?",
                (session_id, asset_id),
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    def update_asset(self, asset_id: str, **fields) -> Asset | None:
        allowed = {"title", "path"}
        if set(fields) - allowed:
            raise ValueError(f"Cannot update: {sorted(set(fields) - allowed)}")
        with self._lock, self._conn:
            for key, value in fields.items():
                self._conn.execute(f"UPDATE assets SET {key}=? WHERE id=?", (value, asset_id))
            if fields:
                self._touch_asset_users(asset_id)
        return self.get_asset(asset_id)

    def delete_asset(self, asset_id: str) -> str | None:
        """Remove an asset from the library (and every meeting). Returns its file's path."""
        path, _ = self.asset_file(asset_id)
        with self._lock, self._conn:
            users = self._asset_users(asset_id)  # the cascade removes the links
            cur = self._conn.execute("DELETE FROM assets WHERE id=?", (asset_id,))
            if cur.rowcount:
                for sid in users:
                    self._touch(sid)
        return path if cur.rowcount else None

    def _asset_users(self, asset_id: str) -> list[str]:
        return [
            r["session_id"]
            for r in self._conn.execute(
                "SELECT session_id FROM session_assets WHERE asset_id=?", (asset_id,)
            )
        ]

    def _touch_asset_users(self, asset_id: str) -> None:
        for sid in self._asset_users(asset_id):
            self._touch(sid)

    def asset_paths(self) -> list[tuple[str, str]]:
        """(id, path) of every file asset: for encryption on and off."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, path FROM assets WHERE path IS NOT NULL"
            ).fetchall()
        return [(r["id"], r["path"]) for r in rows]

    # ---- per-person preferences (services/prefs.py) ------------------------

    def user_prefs(self, user_id: str) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM user_prefs WHERE user_id=?", (user_id,)
            ).fetchone()
        return json.loads(row["data"]) if row else {}

    def set_user_prefs(self, user_id: str, data: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO user_prefs (user_id, data) VALUES (?,?)"
                " ON CONFLICT(user_id) DO UPDATE SET data=excluded.data",
                (user_id, json.dumps(data)),
            )

    # ---- organizations (services/organizations.py) ---------------------------

    def organizations(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, hubspot_company_id, created_at FROM organizations ORDER BY name"
            ).fetchall()
            members = self._conn.execute(
                "SELECT organization_id, name, email, source FROM organization_members"
                " ORDER BY rowid"
            ).fetchall()
        out = {r["id"]: {**dict(r), "members": []} for r in rows}
        for m in members:
            if m["organization_id"] in out:
                out[m["organization_id"]]["members"].append(
                    {"name": m["name"], "email": m["email"], "source": m["source"]}
                )
        return list(out.values())

    def save_organization(
        self, organization_id: str, name: str, members: list[dict], hubspot_company_id: str = ""
    ) -> None:
        """Create or replace an organization. A person belongs to one organization: adding them here
        takes them out of any other."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO organizations (id, name, hubspot_company_id, created_at)"
                " VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,"
                " hubspot_company_id=excluded.hubspot_company_id",
                (organization_id, name, hubspot_company_id, datetime.now().isoformat()),
            )
            self._conn.execute(
                "DELETE FROM organization_members WHERE organization_id=?", (organization_id,)
            )
            for m in members:
                self._conn.execute(
                    "DELETE FROM organization_members WHERE lower(name)=lower(?)", (m["name"],)
                )
                self._conn.execute(
                    "INSERT INTO organization_members (organization_id, name, email, source)"
                    " VALUES (?,?,?,?)",
                    (organization_id, m["name"], m.get("email", ""), m.get("source", "manual")),
                )

    def delete_organization(self, organization_id: str) -> bool:
        with self._lock, self._conn:
            return (
                self._conn.execute(
                    "DELETE FROM organizations WHERE id=?", (organization_id,)
                ).rowcount
                > 0
            )

    def attendee_emails(self, session_id: str) -> dict[str, str]:
        if not self._readable(session_id):
            return {}
        with self._lock:
            row = self._conn.execute(
                "SELECT attendee_emails FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        return json.loads(row["attendee_emails"] or "{}") if row else {}

    def set_attendee_emails(self, session_id: str, emails: dict[str, str]) -> None:
        self._check_write(session_id)
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE sessions SET attendee_emails=? WHERE id=?", (json.dumps(emails), session_id)
            )

    def crm_state(self, session_id: str, crm: str) -> dict | None:
        if not self._readable(session_id):
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT crm FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        return json.loads(row["crm"] or "{}").get(crm) if row else None

    def set_crm_state(self, session_id: str, crm: str, state: dict) -> None:
        self._check_write(session_id)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT crm FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row is None:
                return
            data = json.loads(row["crm"] or "{}")
            data[crm] = state
            self._conn.execute(
                "UPDATE sessions SET crm=? WHERE id=?", (json.dumps(data), session_id)
            )

    def local_only_ids(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM sessions WHERE local_only=1").fetchall()
        return {r["id"] for r in rows}

    def people_rows(self) -> list:
        """id, name, created_at, participants, attendees, summary_data, attendee_emails and crm
        of every session."""
        visible = self.visible_ids()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, created_at, participants, attendees, summary_data,"
                " attendee_emails, crm FROM sessions ORDER BY created_at DESC"
            ).fetchall()
        return rows if visible is None else [r for r in rows if r["id"] in visible]

    # ---- digests ---------------------------------------------------------

    def sessions_between(self, start: date, end: date) -> list[Session]:
        """Full sessions created on start..end (inclusive), oldest first."""
        lo = datetime.combine(start, time.min).isoformat()
        hi = datetime.combine(end + timedelta(days=1), time.min).isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM sessions WHERE created_at >= ? AND created_at < ?"
                " ORDER BY created_at",
                (lo, hi),
            ).fetchall()
        return [s for s in (self.get(r["id"]) for r in rows) if s is not None]

    def save_digest(self, digest: Digest) -> Digest:
        """Save, replacing any earlier digest of the same range (label) and owner: on a team
        server each person has their own (access.py)."""
        owner = access.user_id()
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM digests WHERE label=? AND id<>? AND owner_id=?",
                (digest.label, digest.id, owner),
            )
            self._conn.execute(
                """INSERT OR REPLACE INTO digests(id, label, start, end, markdown, session_ids,
                                                  provider, model, path, created_at, owner_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    digest.id,
                    digest.label,
                    digest.start.isoformat(),
                    digest.end.isoformat(),
                    digest.markdown,
                    json.dumps(digest.session_ids),
                    digest.provider,
                    digest.model,
                    digest.path,
                    digest.created_at.isoformat(),
                    owner,
                ),
            )
        return digest

    @staticmethod
    def _digest(r) -> Digest:
        return Digest(
            id=r["id"],
            label=r["label"],
            start=date.fromisoformat(r["start"]),
            end=date.fromisoformat(r["end"]),
            markdown=r["markdown"],
            session_ids=json.loads(r["session_ids"]),
            provider=r["provider"],
            model=r["model"],
            path=r["path"],
            created_at=_dt(r["created_at"]),
        )

    # A signed-in user's own digests; everyone's for the desktop app and the admin token.
    _MINE = "(? = '' OR owner_id = ?)"

    def list_digests(self, limit: int = 50) -> list[Digest]:
        u = access.user_id()
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM digests WHERE {self._MINE}"
                " ORDER BY start DESC, created_at DESC LIMIT ?",
                (u, u, limit),
            ).fetchall()
        return [self._digest(r) for r in rows]

    def get_digest(self, digest_id: str) -> Digest | None:
        u = access.user_id()
        with self._lock:
            r = self._conn.execute(
                f"SELECT * FROM digests WHERE id=? AND {self._MINE}", (digest_id, u, u)
            ).fetchone()
        return self._digest(r) if r else None

    def has_digest(self, label: str) -> bool:
        with self._lock:
            r = self._conn.execute(
                "SELECT 1 FROM digests WHERE label=? AND owner_id=?", (label, access.user_id())
            ).fetchone()
        return r is not None

    def delete_digest(self, digest_id: str) -> bool:
        u = access.user_id()
        with self._lock, self._conn:
            cur = self._conn.execute(
                f"DELETE FROM digests WHERE id=? AND {self._MINE}", (digest_id, u, u)
            )
        return cur.rowcount > 0
