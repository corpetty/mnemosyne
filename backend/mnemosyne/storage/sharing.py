"""Contacts, team sharing, meetings shared with contacts (phase 8), meetings shared with
this person and the outbox of what I did on them.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta

from ..models.session import (
    SessionStatus,
)
from ..models.shared_meeting import SharedMeeting
from ..models.transcript import TranscriptSegment
from .rows import (
    PUSHED_SEQ_PREFIX,
    REFUSED_NOTES_PREFIX,
    _local_naive,
)


class SharingRows:
    # ---- contacts (services/contacts.py); no meeting is touched ---------------------------

    @staticmethod
    def _contact(row) -> dict:
        d = dict(row)
        d["card"] = json.loads(d["card"])
        d["machines"] = json.loads(d["machines"])
        d["cursors"] = json.loads(d["cursors"])
        return d

    def contacts(self, include_removed: bool = False) -> list[dict]:
        sql = "SELECT * FROM contacts"
        if not include_removed:
            sql += " WHERE removed_at=''"
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY created_at, person").fetchall()
        return [self._contact(r) for r in rows]

    def contact(self, person: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM contacts WHERE person=?", (person,)).fetchone()
        return self._contact(row) if row else None

    def put_contact(self, row: dict) -> None:
        """Insert or replace a contact row (a dict as `contact()` returns it)."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO contacts (person, name, my_name, card, secret, machines,"
                " cursors, created_at, updated_at, removed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    row["person"],
                    row["name"],
                    row.get("my_name", ""),
                    json.dumps(row["card"], sort_keys=True),
                    row["secret"],
                    json.dumps(row.get("machines") or {}, sort_keys=True),
                    json.dumps(row.get("cursors") or {}, sort_keys=True),
                    row["created_at"],
                    row["updated_at"],
                    row.get("removed_at", ""),
                ),
            )

    def remove_contact(self, person: str, at: str) -> bool:
        """Mark a contact removed (the row stays, so the removal can travel)."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE contacts SET removed_at=?, updated_at=? WHERE person=?", (at, at, person)
            )
        return cur.rowcount > 0

    def set_contact_runtime(
        self, person: str, machines: dict | None = None, cursors: dict | None = None
    ) -> None:
        """Replace a contact's per-machine runtime state and/or pull cursors (not a change that
        travels: updated_at stays)."""
        with self._lock, self._conn:
            if machines is not None:
                self._conn.execute(
                    "UPDATE contacts SET machines=? WHERE person=?",
                    (json.dumps(machines, sort_keys=True), person),
                )
            if cursors is not None:
                self._conn.execute(
                    "UPDATE contacts SET cursors=? WHERE person=?",
                    (json.dumps(cursors, sort_keys=True), person),
                )

    # ---- sharing (services/sharing.py) -------------------------------------

    def shares(self, session_id: str) -> list[dict]:
        """Who a meeting is shared with: user ids, "*" for everyone; with who shared and when."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, by, at FROM session_shares WHERE session_id=? ORDER BY at",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_shares(self, session_id: str, user_ids: set[str], by: str) -> tuple[set, set]:
        """Share with exactly these (user ids, "*"); returns (added, removed)."""
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            have = {
                r["user_id"]
                for r in self._conn.execute(
                    "SELECT user_id FROM session_shares WHERE session_id=?", (session_id,)
                )
            }
            added, removed = user_ids - have, have - user_ids
            self._conn.executemany(
                "DELETE FROM session_shares WHERE session_id=? AND user_id=?",
                [(session_id, u) for u in removed],
            )
            self._conn.executemany(
                "INSERT INTO session_shares (session_id, user_id, by, at) VALUES (?,?,?,?)",
                [(session_id, u, by, now) for u in added],
            )
        return added, removed

    # ---- sharing with contacts (phase 8; services/shares.py) -----------------------------
    # No access checks here: the caller (a route, the hub) has applied the rules.

    @staticmethod
    def _peer_share(row) -> dict:
        d = dict(row)
        d["parts"] = json.loads(d["parts"] or "{}")
        return d

    def peer_shares(self, session_id: str, include_revoked: bool = False) -> list[dict]:
        """Who a meeting is shared with (contacts' person keys), oldest first; revoked rows
        only when asked for."""
        sql = "SELECT * FROM peer_shares WHERE session_id=?"
        if not include_revoked:
            sql += " AND revoked_at=''"
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY at, person", (session_id,)).fetchall()
        return [self._peer_share(r) for r in rows]

    def peer_share(self, session_id: str, person: str) -> dict | None:
        """The share row for one contact, revoked or not; None when there never was one."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM peer_shares WHERE session_id=? AND person=?", (session_id, person)
            ).fetchone()
        return self._peer_share(row) if row else None

    def put_peer_share(self, session_id: str, person: str, parts: dict, by: str) -> dict:
        """Share (or change what is shared of) a meeting with a contact. Clears a revocation.
        The meeting moves in the change feed and its version vector (`_touch`, without moving
        `updated_at`), so the change reaches library sync and the contact's next pull.
        Raises KeyError for an unknown meeting."""
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            if (
                self._conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone()
                is None
            ):
                raise KeyError(session_id)
            # `at` is when it was first shared; sharing again after a revocation starts anew.
            self._conn.execute(
                "INSERT INTO peer_shares (session_id, person, parts, by, at, updated_at)"
                " VALUES (?,?,?,?,?,?) ON CONFLICT(session_id, person) DO UPDATE SET"
                " parts=excluded.parts, by=excluded.by, updated_at=excluded.updated_at,"
                " at=CASE WHEN revoked_at != '' THEN excluded.at ELSE at END, revoked_at=''",
                (session_id, person, json.dumps(parts, sort_keys=True), by, now, now),
            )
            self._touch(session_id, keep_updated=True)
        return self.peer_share(session_id, person) or {}

    def revoke_peer_share(self, session_id: str, person: str) -> bool:
        """Stop sharing a meeting with a contact (the row stays, marked revoked); False when
        there was no live share."""
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE peer_shares SET revoked_at=?, updated_at=?"
                " WHERE session_id=? AND person=? AND revoked_at=''",
                (now, now, session_id, person),
            )
            if cur.rowcount:
                self._touch(session_id, keep_updated=True)
        return cur.rowcount > 0

    def shares_for_person(self, person: str) -> list[dict]:
        """The live shares a contact has, newest first (each with its `session_id`)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM peer_shares WHERE person=? AND revoked_at='' ORDER BY at DESC",
                (person,),
            ).fetchall()
        return [self._peer_share(r) for r in rows]

    def shared_changes_since(
        self, person: str, since_seq: int, limit: int = 200
    ) -> tuple[list[tuple[str, int]], int, bool]:
        """The meetings live-shared with `person` that changed after `since_seq`, oldest change
        first: ([(id, sync_seq)], the seq to ask from next time, whether there are more)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.id, s.sync_seq FROM sessions s JOIN peer_shares p ON p.session_id = s.id"
                " WHERE p.person=? AND p.revoked_at='' AND s.shared_from='' AND s.sync_seq > ?"
                " ORDER BY s.sync_seq LIMIT ?",
                (person, since_seq, limit + 1),
            ).fetchall()
        more = len(rows) > limit
        changes = [(r["id"], r["sync_seq"]) for r in rows[:limit]]
        return changes, (changes[-1][1] if changes else since_seq), more

    def shared_tombstones_since(self, person: str, since_at: str = "") -> list[dict]:
        """What `person` must forget after the ISO time `since_at` ("" = ever), oldest first:
        [{session_id, at, reason}] with reason "unshared" (the share was revoked) or "deleted"
        (the meeting was deleted)."""
        with self._lock:
            unshared = self._conn.execute(
                "SELECT session_id, revoked_at AS at FROM peer_shares"
                " WHERE person=? AND revoked_at != '' AND revoked_at > ?",
                (person, since_at),
            ).fetchall()
            deleted = self._conn.execute(
                "SELECT session_id, at FROM peer_share_tombstones WHERE person=? AND at > ?",
                (person, since_at),
            ).fetchall()
        out = [
            {"session_id": r["session_id"], "at": r["at"], "reason": "unshared"} for r in unshared
        ]
        out += [
            {"session_id": r["session_id"], "at": r["at"], "reason": "deleted"} for r in deleted
        ]
        return sorted(out, key=lambda t: (t["at"], t["session_id"]))

    def add_signature(self, subject: str, signer: str, sig: str) -> bool:
        """Remember who signed `subject`; True when it is new, False when `subject` was already
        signed (the first signature stands: a record arriving twice is stored once)."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO signatures (subject, signer, sig, at) VALUES (?,?,?,?)",
                (subject, signer, sig, datetime.now().isoformat()),
            )
        return cur.rowcount > 0

    def has_signature(self, subject: str) -> bool:
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM signatures WHERE subject=?", (subject,)
                ).fetchone()
                is not None
            )

    def signature_of(self, subject: str) -> dict | None:
        """The kept signature of `subject` ({subject, signer, sig, at}), or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT subject, signer, sig, at FROM signatures WHERE subject=?", (subject,)
            ).fetchone()
        return dict(row) if row else None

    # ---- meetings shared WITH this person (services/share_pull.py) -------------------------
    # The owner's computer is the truth: a SharedMeeting replaces the copy whole. No `_touch`:
    # these rows never enter the change feed (changes_since skips shared_from rows anyway) and
    # never travel in library sync; each of this person's computers pulls them itself.

    def shared_meeting(self, session_id: str) -> dict | None:
        """{session_id, person, parts (dict), digest, shared_with (list), received_at} of a
        meeting shared with us, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM shared_meetings WHERE session_id=?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["parts"] = json.loads(d["parts"] or "{}")
        d["shared_with"] = json.loads(d["shared_with"] or "[]")
        return d

    def shared_from_ids(self, person: str) -> list[str]:
        """The meetings `person` shares with us that we hold a copy of."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM sessions WHERE shared_from=? ORDER BY created_at", (person,)
            ).fetchall()
        return [r["id"] for r in rows]

    def apply_shared(self, sm: SharedMeeting, person: str) -> str:
        """Write a meeting `person` shares with us (a verified SharedMeeting) as its copy here,
        one transaction, no access checks (the caller verified the signature). Returns "new"
        (first arrival), "parts" (the chosen parts changed), "updated" (anything else) or
        "clash" (a meeting of our own, or someone else's copy, has this id: nothing written).

        The sessions row gets the meeting's name, times, summary, attendees, participants and
        notes, status completed, no audio, no owner or origin, `shared_from` = person; the
        transcript, comments and (when notes are not shared) the notes document are replaced
        whole: what is not in `sm` is not shared any more. Search indexes follow by triggers."""
        sid = sm.id
        parts = sm.parts.model_dump()
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT shared_from FROM sessions WHERE id=?", (sid,)
            ).fetchone()
            if row is not None and row["shared_from"] != person:
                return "clash"
            held = self._conn.execute(
                "SELECT parts FROM shared_meetings WHERE session_id=?", (sid,)
            ).fetchone()
            common = (
                sm.name,
                _local_naive(sm.created_at).isoformat(),
                _local_naive(sm.updated_at).isoformat(),
                sm.summary,
                sm.summary_data.model_dump_json() if sm.summary_data else None,
                sm.notes,
                json.dumps(sm.participants),
                json.dumps(sm.attendees),
            )
            if row is None:
                self._conn.execute(
                    "INSERT INTO sessions(name, created_at, updated_at, summary, summary_data,"
                    " notes, participants, attendees, id, status, audio_file, owner_id, origin,"
                    " shared_from) VALUES (?,?,?,?,?,?,?,?,?,?,NULL,'','',?)",
                    (*common, sid, SessionStatus.COMPLETED.value, person),
                )
            else:
                self._conn.execute(
                    "UPDATE sessions SET name=?, created_at=?, updated_at=?, summary=?,"
                    " summary_data=?, notes=?, participants=?, attendees=?, status=?,"
                    " audio_file=NULL, owner_id='', origin='' WHERE id=?",
                    (*common, SessionStatus.COMPLETED.value, sid),
                )
            self._write_segments(
                sid,
                [
                    TranscriptSegment(text=t.text, speaker=t.speaker, start=t.start, end=t.end)
                    for t in sm.transcript
                ],
            )
            self._conn.execute("DELETE FROM comments WHERE session_id=?", (sid,))
            self._conn.executemany(
                "INSERT OR REPLACE INTO comments (id, session_id, parent_id, target, target_id,"
                " anchor, quote, text, author_id, author, mentions, created_at, updated_at,"
                " resolved_at, resolved_by, deleted) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        c.id,
                        sid,
                        c.parent_id,
                        c.target,
                        c.target_id,
                        json.dumps(c.anchor),
                        c.quote,
                        c.text,
                        c.author_id,
                        c.author,
                        json.dumps(c.mentions),
                        c.created_at,
                        c.updated_at,
                        c.resolved_at,
                        c.resolved_by,
                        int(c.deleted),
                    )
                    for c in sm.comments
                ],
            )
            if not sm.parts.notes:
                self._conn.execute("DELETE FROM shared_notes_ops WHERE session_id=?", (sid,))
                self._conn.execute("DELETE FROM shared_notes WHERE session_id=?", (sid,))
                # The log starts over: what was sent of it counts for nothing now.
                self._conn.execute(
                    "DELETE FROM meta WHERE key IN (?, ?)",
                    (f"{PUSHED_SEQ_PREFIX}{sid}", f"{REFUSED_NOTES_PREFIX}{sid}"),
                )
            self._conn.execute(
                "INSERT OR REPLACE INTO shared_meetings (session_id, person, parts, digest,"
                " shared_with, received_at) VALUES (?,?,?,?,?,?)",
                (
                    sid,
                    person,
                    json.dumps(parts, sort_keys=True),
                    sm.digest,
                    json.dumps(sm.shared_with),
                    now,
                ),
            )
        self._after_summary(sid)
        if row is None:
            return "new"
        if held is None or json.loads(held["parts"] or "{}") != parts:
            return "parts"
        return "updated"

    # ---- the outbox: what I did on meetings shared with me (services/share_push.py) --------

    OUTBOX_KEEP = timedelta(days=30)  # accepted and rejected rows are kept this long

    def outbox_add(
        self,
        record_id: str,
        session_id: str,
        person: str,
        kind: str,
        payload: dict,
        created_at: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO share_outbox (id, session_id, person, kind, payload,"
                " created_at) VALUES (?,?,?,?,?,?)",
                (record_id, session_id, person, kind, json.dumps(payload), created_at),
            )

    @staticmethod
    def _outbox_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["payload"] = json.loads(d["payload"] or "{}")
        d["frame_hashes"] = json.loads(d["frame_hashes"] or "[]")
        return d

    def outbox_pending(self, person: str = "", session_id: str = "") -> list[dict]:
        """Pending rows, first made first (then in the order they were added), of one owner
        and/or one meeting (blank: any)."""
        sql, args = "SELECT * FROM share_outbox WHERE status='pending'", []
        if person:
            sql, args = sql + " AND person=?", [*args, person]
        if session_id:
            sql, args = sql + " AND session_id=?", [*args, session_id]
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY created_at, rowid", args).fetchall()
        return [self._outbox_row(r) for r in rows]

    def outbox_drop_person(self, person: str) -> int:
        """Forget everything in the outbox for one owner (a removed contact): returns the rows."""
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM share_outbox WHERE person=?", (person,))
        return cur.rowcount

    def outbox_people(self) -> list[str]:
        """The owners something is waiting for."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT person FROM share_outbox WHERE status='pending'"
            ).fetchall()
        return [r["person"] for r in rows]

    def outbox_counts(self, session_id: str) -> dict[str, int]:
        """Pending rows of a meeting by kind."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT kind, COUNT(*) AS n FROM share_outbox WHERE session_id=?"
                " AND status='pending' GROUP BY kind",
                (session_id,),
            ).fetchall()
        return {r["kind"]: r["n"] for r in rows}

    def outbox_mark(self, results: list[tuple[str, bool, str]]) -> None:
        """Settle rows: (id, accepted, reason). A row not pending any more is left as it is."""
        now = datetime.now(UTC).isoformat()
        with self._lock, self._conn:
            for record_id, ok, reason in results:
                self._conn.execute(
                    "UPDATE share_outbox SET status=?, reason=?, pushed_at=?"
                    " WHERE id=? AND status='pending'",
                    ("accepted" if ok else "rejected", "" if ok else reason, now, record_id),
                )
            old = (datetime.now(UTC) - self.OUTBOX_KEEP).isoformat()
            self._conn.execute(
                "DELETE FROM share_outbox WHERE status!='pending' AND pushed_at!=''"
                " AND pushed_at<?",
                (old,),
            )

    def outbox_rejected(self, session_id: str, limit: int = 20) -> list[dict]:
        """The rows the owner refused, newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM share_outbox WHERE session_id=? AND status='rejected'"
                " ORDER BY pushed_at DESC, rowid DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [self._outbox_row(r) for r in rows]

    def notes_ops_after(
        self, session_id: str, after_seq: int, author_id: str
    ) -> list[tuple[int, bytes]]:
        """(seq, frame) of the frames `author_id` typed here after `after_seq`, in log order."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, frame FROM shared_notes_ops WHERE session_id=? AND seq>?"
                " AND author_id=? ORDER BY seq",
                (session_id, after_seq, author_id),
            ).fetchall()
        return [(r["seq"], bytes(r["frame"])) for r in rows]

    def pushed_seq(self, session_id: str) -> int:
        """The last of my notes frames the owner accepted (0: none)."""
        value = self.get_meta(f"{PUSHED_SEQ_PREFIX}{session_id}")
        try:
            return int(value) if value else 0
        except ValueError:
            return 0

    def set_pushed_seq(self, session_id: str, seq: int) -> None:
        if self._shared_from(session_id):  # a meeting deleted meanwhile leaves no key behind
            self.set_meta(f"{PUSHED_SEQ_PREFIX}{session_id}", str(seq))

    def notes_rejection(self, session_id: str) -> str:
        """Why the owner refused my typed notes last ('' = not refused)."""
        return self.get_meta(f"{REFUSED_NOTES_PREFIX}{session_id}") or ""

    def set_notes_rejection(self, session_id: str, reason: str) -> None:
        if reason or self.get_meta(f"{REFUSED_NOTES_PREFIX}{session_id}"):
            self.set_meta(f"{REFUSED_NOTES_PREFIX}{session_id}", reason)
