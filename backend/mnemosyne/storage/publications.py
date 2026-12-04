"""Publications and guest notes rooms.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import base64
import json
import sqlite3


class PublicationRows:
    # ---- publications (services/publishing.py; no access checks: the caller checks) -----

    _PUB_COLS = (
        "id, session_id, key, token, place, host_url, version, selection, created_at,"
        " updated_at, expires_at, unpublished_at, clip_blobs, published_digest, published_by,"
        " origin, sign_key, box_key, blocked_readers"
    )

    @staticmethod
    def _publication(r: sqlite3.Row) -> dict:
        row = dict(r)
        row["key"] = bytes(row["key"])
        for col in ("sign_key", "box_key"):  # the owner keys: bytes, or None before live
            row[col] = bytes(row[col]) if row[col] else None
        row["selection"] = json.loads(row["selection"])
        row["clip_blobs"] = json.loads(row["clip_blobs"] or "{}")
        row["blocked_readers"] = json.loads(row["blocked_readers"] or "{}")
        return row

    def live_publication(self, session_id: str) -> dict | None:
        """The meeting's publication that is not unpublished, as a dict of its columns."""
        with self._lock:
            r = self._conn.execute(
                f"SELECT {self._PUB_COLS} FROM publications"
                " WHERE session_id=? AND unpublished_at IS NULL",
                (session_id,),
            ).fetchone()
        return None if r is None else self._publication(r)

    def get_publication(self, pub_id: str) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                f"SELECT {self._PUB_COLS} FROM publications WHERE id=?", (pub_id,)
            ).fetchone()
        return None if r is None else self._publication(r)

    def publications(self, live_only: bool = True) -> list[dict]:
        where = " WHERE unpublished_at IS NULL" if live_only else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._PUB_COLS} FROM publications{where} ORDER BY updated_at DESC"
            ).fetchall()
        return [self._publication(r) for r in rows]

    def session_publications(self, session_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._PUB_COLS} FROM publications WHERE session_id=?"
                " ORDER BY created_at, id",
                (session_id,),
            ).fetchall()
        return [self._publication(r) for r in rows]

    @staticmethod
    def _publication_values(row: dict) -> tuple:
        return (
            row["id"],
            row["session_id"],
            row["key"],
            row["token"],
            row["place"],
            row.get("host_url", ""),
            row["version"],
            json.dumps(row["selection"]),
            row["created_at"],
            row["updated_at"],
            row.get("expires_at"),
            row.get("unpublished_at"),
            json.dumps(row.get("clip_blobs") or {}),
            row.get("published_digest", ""),
            row.get("published_by", ""),
            row.get("origin", ""),
            row.get("sign_key"),
            row.get("box_key"),
            json.dumps(row.get("blocked_readers") or {}),
        )

    _PUB_UPSERT = (
        f"INSERT INTO publications ({_PUB_COLS}) VALUES ({','.join('?' * 19)})"
        " ON CONFLICT(id) DO UPDATE SET "
        + ", ".join(
            f"{c.strip()}=excluded.{c.strip()}"
            for c in _PUB_COLS.split(",")
            if c.strip() not in ("id", "session_id")
        )
    )

    def put_publication(self, row: dict) -> None:
        """Insert or replace a publication (every column of `_PUB_COLS`). A new version of the
        meeting for library sync (`_touch`): the row travels."""
        with self._lock, self._conn:
            self._conn.execute(self._PUB_UPSERT, self._publication_values(row))
            self._touch(row["session_id"])

    def set_blocked_reader(
        self, pub_id: str, rid: str, on: bool, at: str, name: str = ""
    ) -> dict | None:
        """Block (`on`) or unblock a reader of a publication: `rid` is set to {at, on, name} in
        its `blocked_readers`, whatever it was (the caller decides; `at` is what library sync
        compares). `updated_at` stays: the row's selection must not lose a merge to this. A new
        version of the meeting for library sync. The row as `get_publication` gives it, or None
        for an unknown publication."""
        with self._lock, self._conn:
            r = self._conn.execute(
                "SELECT session_id, blocked_readers FROM publications WHERE id=?", (pub_id,)
            ).fetchone()
            if r is None:
                return None
            blocked = json.loads(r["blocked_readers"] or "{}")
            blocked[rid] = {"at": at, "on": bool(on), "name": name}
            self._conn.execute(
                "UPDATE publications SET blocked_readers=? WHERE id=?",
                (json.dumps(blocked), pub_id),
            )
            self._touch(r["session_id"])
        return self.get_publication(pub_id)

    # ---- guest notes rooms (services/guest_notes.py; no access checks, no `_touch`) -----

    _GUEST_COLS = (
        "session_id, room, key, token, room_token, host_url, created_at, started_by, ended_at,"
        " deleted_at, expires_at, auto_end_at, last_seq, transport, endpoint_id, relay, public_url,"
        " mirror_host_url, mirror_token, mirror_last_seq"
    )

    _GUEST_FIELDS = frozenset(c.strip() for c in _GUEST_COLS.split(",")) - {"session_id"}

    @staticmethod
    def _guest_room(r: sqlite3.Row) -> dict:
        row = dict(r)
        row["key"] = bytes(row["key"])
        return row

    def guest_room(self, session_id: str) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                f"SELECT {self._GUEST_COLS} FROM guest_rooms WHERE session_id=?", (session_id,)
            ).fetchone()
        return None if r is None else self._guest_room(r)

    def put_guest_room(self, row: dict) -> None:
        """Insert or replace the meeting's room (missing optional columns take their defaults)."""
        defaults = {
            "started_by": "",
            "ended_at": "",
            "deleted_at": "",
            "expires_at": "",
            "auto_end_at": "",
            "last_seq": 0,
            "transport": "host",
            "endpoint_id": "",
            "relay": "",
            "public_url": "",
            "mirror_host_url": "",
            "mirror_token": "",
            "mirror_last_seq": 0,
        }
        full = {**defaults, **row}
        cols = [c.strip() for c in self._GUEST_COLS.split(",")]
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT OR REPLACE INTO guest_rooms ({self._GUEST_COLS})"
                f" VALUES ({','.join('?' * len(cols))})",
                tuple(full[c] for c in cols),
            )

    def live_guest_rooms(self) -> list[dict]:
        """Rooms not deleted, ended ones included (they still need expiry handling)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._GUEST_COLS} FROM guest_rooms WHERE deleted_at=''"
                " ORDER BY created_at, session_id"
            ).fetchall()
        return [self._guest_room(r) for r in rows]

    def set_guest_room(self, session_id: str, **fields) -> None:
        if not fields:
            return
        bad = set(fields) - self._GUEST_FIELDS
        if bad:
            raise ValueError(f"unknown guest room fields: {sorted(bad)}")
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE guest_rooms SET {sets} WHERE session_id=?",
                (*fields.values(), session_id),
            )

    def mark_unpublished(self, pub_id: str, at: str, *, touch: bool = True) -> None:
        """`touch=False` for what every machine works out for itself (an expiry)."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE publications SET unpublished_at=?, updated_at=? WHERE id=?",
                (at, at, pub_id),
            )
            if touch:
                r = self._conn.execute(
                    "SELECT session_id FROM publications WHERE id=?", (pub_id,)
                ).fetchone()
                if r is not None:
                    self._touch(r["session_id"])

    def store_synced_publications(self, session_id: str, publications: list) -> None:
        """Library sync's write of a meeting's publications (`SyncPublication`s, already merged
        with ours): written as given, unpublished ones first so a row going dead never meets
        the live one that replaces it (one live row per meeting). The caller's transaction
        counts the new version. Rows we have that are not listed stay. Their `origin` is the
        sender's view: its own sync id means that computer."""
        ordered = sorted(publications, key=lambda p: not p.unpublished_at)
        for p in ordered:
            row = {
                "id": p.id,
                "session_id": session_id,
                "key": base64.b64decode(p.key),
                "token": p.token,
                "place": p.where,
                "host_url": p.host_url,
                "version": p.version,
                "selection": p.selection.model_dump(mode="json"),
                "created_at": p.created_at,
                "updated_at": p.updated_at,
                "expires_at": p.expires_at,
                "unpublished_at": p.unpublished_at,
                "clip_blobs": p.clip_blobs,
                "published_digest": p.published_digest,
                "published_by": p.published_by,
                "origin": "" if p.origin == self.device_id else p.origin,
                "sign_key": base64.b64decode(p.sign_key) if p.sign_key else None,
                "box_key": base64.b64decode(p.box_key) if p.box_key else None,
                "blocked_readers": p.blocked_readers,
            }
            self._conn.execute(self._PUB_UPSERT, self._publication_values(row))
