"""Bookmarks, comments and live transcript flags and edits.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime
from uuid import uuid4

from .. import access
from ..models.comment import Comment
from ..models.live_flag import LiveEdit, LiveFlag
from .rows import _dt


class AnnotationRows:
    # ---- bookmarks -----------------------------------------------------

    def add_bookmark(self, session_id: str, part: int, seconds: float, note: str = "") -> str:
        from uuid import uuid4

        self._check_write(session_id)
        bookmark_id = str(uuid4())[:8]
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO bookmarks (id, session_id, part, seconds, note, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (
                    bookmark_id,
                    session_id,
                    part,
                    max(0.0, seconds),
                    note,
                    datetime.now().isoformat(),
                ),
            )
            self._touch(session_id)
        return bookmark_id

    def update_bookmark(self, session_id: str, bookmark_id: str, note: str) -> bool:
        self._check_write(session_id)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE bookmarks SET note=? WHERE id=? AND session_id=?",
                (note, bookmark_id, session_id),
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    def delete_bookmark(self, session_id: str, bookmark_id: str) -> bool:
        self._check_write(session_id)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM bookmarks WHERE id=? AND session_id=?", (bookmark_id, session_id)
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    def move_bookmarks(self, moves: list[tuple[str, int, str, int]]) -> None:
        """(session, part) -> (session, part), all at once: meetings combined
        (services/combine.py) renumber their parts."""
        with self._lock, self._conn:
            rows = self._conn.execute("SELECT id, session_id, part FROM bookmarks").fetchall()
            where = {(old_s, old_p): (new_s, new_p) for old_s, old_p, new_s, new_p in moves}
            moved = False
            for r in rows:
                if (dest := where.get((r["session_id"], r["part"]))) is not None:
                    self._conn.execute(
                        "UPDATE bookmarks SET session_id=?, part=? WHERE id=?", (*dest, r["id"])
                    )
                    moved = True
            if moved:
                self._touch_all(moves)

    # ---- comments ------------------------------------------------------

    _COMMENT_FIELDS = frozenset(
        {
            "id", "parent_id", "target", "target_id", "anchor", "quote", "text", "author_id",
            "author", "mentions", "created_at", "updated_at",
        }
    )  # fmt: skip

    @staticmethod
    def _comment(r: sqlite3.Row) -> Comment:
        return Comment(
            id=r["id"],
            session_id=r["session_id"],
            parent_id=r["parent_id"],
            target=r["target"],
            target_id=r["target_id"],
            anchor=json.loads(r["anchor"] or "{}"),
            quote=r["quote"],
            text=r["text"],
            author_id=r["author_id"],
            author=r["author"],
            mentions=json.loads(r["mentions"] or "[]"),
            created_at=_dt(r["created_at"]),
            updated_at=_dt(r["updated_at"]),
            resolved_at=_dt(r["resolved_at"]) if r["resolved_at"] else None,
            resolved_by=r["resolved_by"],
            deleted=bool(r["deleted"]),
            approved_at=_dt(r["approved_at"]) if r["approved_at"] else None,
            hidden_at=_dt(r["hidden_at"]) if r["hidden_at"] else None,
        )

    def _comment_session(self, comment_id: str) -> str | None:
        """The meeting a comment is in, or None; Hidden when the caller may not see it."""
        with self._lock:
            row = self._conn.execute(
                "SELECT session_id FROM comments WHERE id=?", (comment_id,)
            ).fetchone()
        if row is None:
            return None
        if not self._readable(row["session_id"]):
            raise access.Hidden("Session not found")
        return row["session_id"]

    def comment_rows(self, session_id: str) -> list[dict]:
        """A meeting's comments as stored (JSON columns decoded), no access check: for library
        sync, which sends whole meetings."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM comments WHERE session_id=? ORDER BY created_at, id", (session_id,)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["anchor"] = json.loads(d["anchor"] or "{}")
            d["mentions"] = json.loads(d["mentions"] or "[]")
            d["deleted"] = bool(d["deleted"])
            out.append(d)
        return out

    def open_comment_counts(self, visible: set[str] | None = None) -> Counter:
        """Open (not resolved, not deleted) root threads on action items and decisions, by
        (session_id, target, target_id), over the meetings in `visible` (None = all)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id, target, target_id, COUNT(*) AS n FROM comments"
                " WHERE parent_id='' AND deleted=0 AND resolved_at IS NULL"
                " AND target IN ('item','decision') AND target_id!=''"
                " GROUP BY session_id, target, target_id"
            ).fetchall()
        out: Counter = Counter()
        for r in rows:
            if visible is None or r["session_id"] in visible:
                out[(r["session_id"], r["target"], r["target_id"])] += r["n"]
        return out

    def list_comments(self, session_id: str) -> list[Comment]:
        """A meeting's comments, oldest first, deleted ones included (they hold threads
        together). Empty for a meeting that is not there; Hidden when the caller may not
        see it."""
        if self._owner(session_id) is None:
            return []
        if not self._readable(session_id):
            raise access.Hidden("Session not found")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM comments WHERE session_id=? ORDER BY created_at, id", (session_id,)
            ).fetchall()
        return [self._comment(r) for r in rows]

    def get_comment(self, comment_id: str) -> Comment | None:
        if self._comment_session(comment_id) is None:
            return None
        with self._lock:
            row = self._conn.execute("SELECT * FROM comments WHERE id=?", (comment_id,)).fetchone()
        return None if row is None else self._comment(row)

    def add_comment(self, session_id: str, **fields) -> str:
        """Add a comment (any of `_COMMENT_FIELDS`; `text` is required) and return its id (minted
        here, unless `id` is given: a notes comment's mark carries it). Readers may comment: who
        may do what beyond that is the service's rule."""
        unknown = set(fields) - self._COMMENT_FIELDS
        if unknown:
            raise TypeError(f"Unknown comment fields: {', '.join(sorted(unknown))}")
        if "text" not in fields:
            raise TypeError("A comment needs text")
        if not self._readable(session_id):
            raise access.Hidden("Session not found")
        now = datetime.now().isoformat()
        comment_id = fields.get("id") or uuid4().hex[:12]
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO comments (id, session_id, parent_id, target, target_id, anchor,"
                " quote, text, author_id, author, mentions, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    comment_id,
                    session_id,
                    fields.get("parent_id", ""),
                    fields.get("target", ""),
                    fields.get("target_id", ""),
                    json.dumps(fields.get("anchor") or {}, sort_keys=True),
                    fields.get("quote", ""),
                    fields["text"],
                    fields.get("author_id", ""),
                    fields.get("author", ""),
                    json.dumps(fields.get("mentions") or []),
                    fields.get("created_at") or now,
                    fields.get("updated_at") or now,
                ),
            )
            self._touch(session_id)
        return comment_id

    def update_comment_text(
        self, comment_id: str, text: str, mentions: list[str] | None = None
    ) -> bool:
        """Edit a comment (and its @mentions when given). False when it is gone or deleted."""
        session_id = self._comment_session(comment_id)
        if session_id is None:
            return False
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE comments SET text=?, updated_at=?,"
                " mentions=CASE WHEN ? IS NULL THEN mentions ELSE ? END"
                " WHERE id=? AND deleted=0",
                (
                    text,
                    datetime.now().isoformat(),
                    None if mentions is None else json.dumps(mentions),
                    None if mentions is None else json.dumps(mentions),
                    comment_id,
                ),
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    def set_comment_resolved(
        self, comment_id: str, resolved_at: datetime | None, resolved_by: str = ""
    ) -> bool:
        """Resolve a comment (when, by whom) or reopen it (`resolved_at=None`)."""
        session_id = self._comment_session(comment_id)
        if session_id is None:
            return False
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE comments SET resolved_at=?, resolved_by=? WHERE id=?",
                (
                    None if resolved_at is None else resolved_at.isoformat(),
                    "" if resolved_at is None else resolved_by,
                    comment_id,
                ),
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    def set_comment_moderation(
        self,
        comment_id: str,
        approved_at: datetime | None,
        hidden_at: datetime | None,
    ) -> bool:
        """Set when a comment was approved and when it was hidden for readers of a published link
        (None clears one). False when it is gone."""
        session_id = self._comment_session(comment_id)
        if session_id is None:
            return False
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE comments SET approved_at=?, hidden_at=? WHERE id=?",
                (
                    None if approved_at is None else approved_at.isoformat(),
                    None if hidden_at is None else hidden_at.isoformat(),
                    comment_id,
                ),
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    def delete_comment(self, comment_id: str) -> bool:
        """Remove a comment: the row goes when nothing replies to it, else it stays as an empty
        `deleted` one so the replies keep their thread. False when it is gone or already deleted."""
        session_id = self._comment_session(comment_id)
        if session_id is None:
            return False
        with self._lock, self._conn:
            replied = self._conn.execute(
                "SELECT 1 FROM comments WHERE parent_id=? LIMIT 1", (comment_id,)
            ).fetchone()
            if replied is None:
                cur = self._conn.execute("DELETE FROM comments WHERE id=?", (comment_id,))
            else:
                cur = self._conn.execute(
                    "UPDATE comments SET deleted=1, text='', mentions='[]', updated_at=?"
                    " WHERE id=? AND deleted=0",
                    (datetime.now().isoformat(), comment_id),
                )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0

    def move_comments(self, moves: list[tuple[str, int, str, int]]) -> None:
        """(session, part) -> (session, part), all at once, like move_bookmarks: meetings
        combined (services/combine.py) renumber their parts, and a transcript comment's anchor
        carries its `part`. Comments of a meeting that is absorbed and name no part (on the
        summary) come along to the one meeting it joins; one on a part that is not in `moves`
        comes along without its place (it shows as detached, with its quote)."""
        where = {(old_s, old_p): (new_s, new_p) for old_s, old_p, new_s, new_p in moves}
        targets = {new_s for _, _, new_s, _ in moves}
        sources = {old_s for old_s, _, _, _ in moves} - targets
        join = next(iter(targets)) if len(targets) == 1 else None
        with self._lock, self._conn:
            rows = self._conn.execute("SELECT id, session_id, anchor FROM comments").fetchall()
            moved = False
            for r in rows:
                anchor = json.loads(r["anchor"] or "{}")
                part = anchor.get("part")
                if isinstance(part, int):
                    if (dest := where.get((r["session_id"], part))) is not None:
                        anchor["part"] = dest[1]
                        new_session = dest[0]
                    elif r["session_id"] in sources and join is not None:
                        for key in ("part", "start", "end"):
                            anchor.pop(key, None)
                        new_session = join
                    else:
                        continue
                elif r["session_id"] in sources and join is not None:
                    new_session = join
                else:
                    continue
                self._conn.execute(
                    "UPDATE comments SET session_id=?, anchor=? WHERE id=?",
                    (new_session, json.dumps(anchor, sort_keys=True), r["id"]),
                )
                moved = True
            if moved:
                self._touch_all(moves)

    # ---- live flags ----------------------------------------------------

    def add_live_flag(
        self, session_id: str, source: str, start: float, end: float, text: str, part: int = 0
    ) -> LiveFlag:
        from uuid import uuid4

        self._check_write(session_id)
        flag = LiveFlag(
            id=str(uuid4())[:8],
            source=source,
            start=start,
            end=end,
            text=text,
            part=part,
            created_at=datetime.now(),
        )
        with self._lock, self._conn:
            self._conn.execute(
                'INSERT INTO live_flags (id, session_id, source, start, "end", text, created_at,'
                " part) VALUES (?,?,?,?,?,?,?,?)",
                (
                    flag.id,
                    session_id,
                    source,
                    start,
                    end,
                    text,
                    flag.created_at.isoformat(),
                    part,
                ),
            )
            self._touch(session_id)
        return flag

    def list_live_flags(self, session_id: str) -> list[LiveFlag]:
        """The flags of a meeting; empty when there is none or the caller may not see it."""
        if self._owner(session_id) is None or not self._readable(session_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM live_flags WHERE session_id=? ORDER BY part, start, created_at",
                (session_id,),
            ).fetchall()
        return [
            LiveFlag(
                id=r["id"],
                source=r["source"],
                start=r["start"],
                end=r["end"],
                text=r["text"],
                part=r["part"],
                created_at=datetime.fromisoformat(r["created_at"]),
            )
            for r in rows
        ]

    def set_live_edit(
        self,
        session_id: str,
        source: str,
        start: float,
        end: float,
        heard: str,
        text: str,
        part: int = 0,
    ) -> LiveEdit | None:
        """Correct a live line (one edit per line: a second one replaces the text and keeps what
        was first heard). Back to what was heard, the edit goes: None."""
        from uuid import uuid4

        self._check_write(session_id)
        key = (session_id, part, source, start, end)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM live_edits WHERE session_id=? AND part=? AND source=? AND start=?"
                ' AND "end"=?',
                key,
            ).fetchone()
            heard = row["heard"] if row is not None else heard
            if text.strip() == heard.strip():
                if row is not None:
                    self._conn.execute("DELETE FROM live_edits WHERE id=?", (row["id"],))
                    self._touch(session_id)
                return None
            edit = LiveEdit(
                id=row["id"] if row is not None else str(uuid4())[:8],
                source=source,
                start=start,
                end=end,
                part=part,
                heard=heard,
                text=text,
                created_at=datetime.now(),
            )
            self._conn.execute(
                'INSERT OR REPLACE INTO live_edits (id, session_id, part, source, start, "end",'
                " heard, text, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    edit.id,
                    session_id,
                    part,
                    source,
                    start,
                    end,
                    heard,
                    text,
                    edit.created_at.isoformat(),
                ),
            )
            self._touch(session_id)
        return edit

    def list_live_edits(self, session_id: str) -> list[LiveEdit]:
        """The corrected live lines of a meeting; empty when the caller may not see it."""
        if self._owner(session_id) is None or not self._readable(session_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM live_edits WHERE session_id=? ORDER BY part, start, created_at",
                (session_id,),
            ).fetchall()
        return [
            LiveEdit(
                id=r["id"],
                source=r["source"],
                start=r["start"],
                end=r["end"],
                part=r["part"],
                heard=r["heard"],
                text=r["text"],
                created_at=datetime.fromisoformat(r["created_at"]),
            )
            for r in rows
        ]

    def delete_live_edit(self, session_id: str, edit_id: str) -> LiveEdit | None:
        """Take a correction back; the edit that was removed, or None."""
        self._check_write(session_id)
        gone = next((e for e in self.list_live_edits(session_id) if e.id == edit_id), None)
        if gone is None:
            return None
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM live_edits WHERE id=? AND session_id=?", (edit_id, session_id)
            )
            self._touch(session_id)
        return gone

    def delete_live_flag(self, session_id: str, flag_id: str) -> bool:
        self._check_write(session_id)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM live_flags WHERE id=? AND session_id=?", (flag_id, session_id)
            )
            if cur.rowcount:
                self._touch(session_id)
        return cur.rowcount > 0
