"""Records (versions, seals, legal hold, deletions log) and supervision flags and reviews.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
from datetime import datetime

from .. import access
from ..models.session import (
    Session,
)


class RecordRows:
    # ---- records (services/records.py) -------------------------------

    def keep_version(self, before: Session | None, reason: str) -> None:
        """Keep a meeting's transcript and summary as they were `before` a change (the caller
        knows the content does change); nothing when that is already the last version."""
        from .records import canonical, content_hash, content_of

        if before is None or not (before.transcript or before.summary):
            return
        session_id = before.id
        self._check_write(session_id)  # callers may keep a version before their own write
        content = content_of(before)
        digest = content_hash(content)
        data = before.summary_data.model_dump_json() if before.summary_data else None
        who = access.principal()
        with self._lock, self._conn:
            last = self._conn.execute(
                "SELECT content_hash, summary_data FROM session_versions WHERE session_id=?"
                " ORDER BY id DESC",
                (session_id,),
            ).fetchone()
            if last is not None and last["content_hash"] == digest and last["summary_data"] == data:
                return
            self._conn.execute(
                "INSERT INTO session_versions (session_id, at, reason, by, content, content_hash,"
                " summary_data) VALUES (?,?,?,?,?,?,?)",
                (
                    session_id,
                    datetime.now().isoformat(),
                    reason,
                    who.name if who else "",
                    canonical(content).decode(),
                    digest,
                    data,
                ),
            )

    def versions(self, session_id: str, with_content: bool = False) -> list[dict]:
        if not self._readable(session_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, at, reason, by, content_hash, content, summary_data"
                " FROM session_versions WHERE session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
        out = []
        for r in rows:
            v = {k: r[k] for k in ("id", "at", "reason", "by", "content_hash")}
            content = json.loads(r["content"])
            v["has_summary"] = bool(content.get("summary") or r["summary_data"])
            if with_content:
                v["content"] = content
                v["summary_data"] = json.loads(r["summary_data"]) if r["summary_data"] else None
            out.append(v)
        return out

    def add_seal(
        self,
        session_id: str,
        reason: str,
        content: str = "",
        audio: dict | None = None,
        *,
        force: bool = False,
        manifest: dict | None = None,
        audio_stat: dict | None = None,
    ) -> dict | None:
        """Chain a new seal to the meeting's last one; None when nothing changed since (unless
        `force`: a seal that records an event, services/records.py EVENT_SEALS).

        Without `manifest` this is a format 1 seal (`content` hash and `audio` hashes). With one
        it is format 2: `content_hash` is the manifest's hash, `audio` stays empty, the chain
        link is `chain_hash_v2`, and `audio_stat` (local file stats, not chained) is kept for
        reusing digests. A v2 seal is skipped when the last row is v2 with the same manifest
        hash; after a v1 row it is always written (that is the upgrade)."""
        from .records import chain_hash, chain_hash_v2, manifest_hash

        at = datetime.now().isoformat()
        with self._lock, self._conn:
            last = self._conn.execute(
                "SELECT content_hash, audio, chain, format FROM session_seals WHERE session_id=?"
                " ORDER BY id DESC",
                (session_id,),
            ).fetchone()
            prev = last["chain"] if last is not None else ""
            if manifest is not None:
                digest = manifest_hash(manifest)
                if (
                    not force
                    and last is not None
                    and last["format"] == 2
                    and last["content_hash"] == digest
                ):
                    return None
                chain = chain_hash_v2(prev, digest, at, reason)
                self._conn.execute(
                    "INSERT INTO session_seals (session_id, at, reason, content_hash, audio,"
                    " prev, chain, format, manifest, audio_stat) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        session_id,
                        at,
                        reason,
                        digest,
                        "{}",
                        prev,
                        chain,
                        2,
                        json.dumps(manifest, sort_keys=True, separators=(",", ":")),
                        json.dumps(audio_stat, sort_keys=True) if audio_stat is not None else None,
                    ),
                )
                return {
                    "at": at,
                    "reason": reason,
                    "content_hash": digest,
                    "chain": chain,
                    "format": 2,
                }
            audio = audio or {}
            if (
                not force
                and last is not None
                and last["format"] == 1
                and last["content_hash"] == content
                and json.loads(last["audio"]) == audio
            ):
                return None
            chain = chain_hash(prev, content, audio, at, reason)
            self._conn.execute(
                "INSERT INTO session_seals (session_id, at, reason, content_hash, audio, prev,"
                " chain) VALUES (?,?,?,?,?,?,?)",
                (session_id, at, reason, content, json.dumps(audio, sort_keys=True), prev, chain),
            )
        return {"at": at, "reason": reason, "content_hash": content, "chain": chain, "format": 1}

    def seals(self, session_id: str) -> list[dict]:
        """The meeting's seals, oldest first: at, reason, content_hash, audio (v1 hashes; {} for
        v2), prev, chain, format (1 or 2), manifest (parsed; None for v1), audio_stat (parsed;
        None when not kept)."""
        if not self._readable(session_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, reason, content_hash, audio, prev, chain, format, manifest,"
                " audio_stat FROM session_seals WHERE session_id=? ORDER BY id",
                (session_id,),
            ).fetchall()
        return [
            {
                **dict(r),
                "audio": json.loads(r["audio"]),
                "manifest": json.loads(r["manifest"]) if r["manifest"] else None,
                "audio_stat": json.loads(r["audio_stat"]) if r["audio_stat"] else None,
            }
            for r in rows
        ]

    def outside_team(self, owner_id: str, shared_from: str = "") -> bool:
        """On a computer that hosts a team (`host_owner`): is a meeting with this owner and
        `shared_from` outside the team, i.e. the owner's own (owner '' or the host) or a
        contact's? Records rules and phrase review are for the members' meetings only
        (docs/plans/2026-11-09-team-hosting.md D5). False on any other computer."""
        return bool(self.host_owner) and (bool(shared_from) or owner_id in ("", self.host_owner))

    def meeting_outside_team(self, session_id: str) -> bool:
        """`outside_team` for a stored meeting (False for an unknown one)."""
        owner = self._owner(session_id)
        return owner is not None and self.outside_team(owner, self._shared_from(session_id))

    def protected_ids(self, since: str) -> set[str]:
        """Meetings on legal hold, and (with `since`, an ISO date) created since then. On a
        computer that hosts a team the records period reaches the members' meetings only; a
        legal hold is the owner's explicit choice and holds any meeting."""
        team, params = "", ()
        if self.host_owner:
            team, params = " AND shared_from='' AND owner_id NOT IN ('', ?)", (self.host_owner,)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id FROM sessions WHERE legal_hold<>'' OR (?<>'' AND created_at>=?{team})",
                (since, since, *params),
            ).fetchall()
        return {r["id"] for r in rows}

    def set_legal_hold(self, session_id: str, reason: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE sessions SET legal_hold=? WHERE id=?", (reason.strip(), session_id)
            )

    def log_deletion(self, session: Session, what: str, by: str, role: str, reason: str) -> int:
        """Log a deletion, naming the meeting's last seal (`chain_head`, and `manifest_hash` when
        that seal is format 2) so the record stays named after its seals cascade away. Returns
        the log entry's id (an erasure seal names it)."""
        with self._lock, self._conn:
            head = self._conn.execute(
                "SELECT chain, content_hash, format FROM session_seals WHERE session_id=?"
                " ORDER BY id DESC",
                (session.id,),
            ).fetchone()
            cur = self._conn.execute(
                "INSERT INTO deletions (at, session_id, name, created_at, what, by, role, reason,"
                " chain_head, manifest_hash, owner_id, shared_from)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    datetime.now().isoformat(),
                    session.id,
                    session.name,
                    session.created_at.isoformat(),
                    what,
                    by,
                    role,
                    reason,
                    head["chain"] if head is not None else "",
                    head["content_hash"] if head is not None and head["format"] == 2 else "",
                    session.owner_id or "",
                    session.shared_from or "",
                ),
            )
            return int(cur.lastrowid)

    def deletion_ids(self, session_id: str) -> set[int]:
        """The ids of the deletion log's entries about this meeting (an erasure names one)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM deletions WHERE session_id=?", (session_id,)
            ).fetchall()
        return {r["id"] for r in rows}

    def deletions(self, start: str = "", end: str = "") -> list[dict]:
        """Deleted meetings and audio (at within [start, end), ISO dates; blank = open), as far
        as the caller may read them: a meeting still here (its audio deleted) by the read rule,
        a deleted one by whose it was (`owner_id`, `shared_from` stored with the entry; a
        caller with a narrower scope than everything never sees entries of unknown owner)."""
        scope = self.read_scope()
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, session_id, name, created_at, what, by, role, reason, chain_head,"
                " manifest_hash, owner_id, shared_from FROM deletions"
                " WHERE (?='' OR at>=?) AND (?='' OR at<?) ORDER BY at",
                (start, start, end, end),
            ).fetchall()
        visible = self.ids_seen_by(scope)
        out = []
        for r in rows:
            row = dict(r)
            owner, shared_from = row.pop("owner_id"), row.pop("shared_from")
            if visible is not None and r["session_id"] not in visible:
                if self._owner(r["session_id"]) is not None or not self._was_seen(
                    scope, owner, shared_from
                ):
                    continue
            out.append(row)
        return out

    @staticmethod
    def _was_seen(scope: access.ReadScope, owner: str, shared_from: str) -> bool:
        """Whether `scope` could read a deleted meeting of this owner (grants are gone with it:
        only ownership counts)."""
        if any(not RecordRows._was_seen(x, owner, shared_from) for x in scope.also):
            return False
        if scope.kind == access.ALL:
            return True
        if scope.kind == access.OWN_AND_GRANTED:
            return bool(owner) and owner == scope.user_id
        if scope.kind == access.TEAM_WIDE:
            return not shared_from and owner not in ("", scope.host)
        if scope.kind == access.OWN:
            return not shared_from and owner in ("", scope.host)
        if scope.kind in (access.PERSONAL, access.VIEW):
            return bool(shared_from) or owner in ("", scope.host)
        return False

    # ---- supervision (services/supervision.py) --------------------------

    def set_flags(self, session_id: str, flags: list[dict], replace: bool) -> int:
        """Store flagged lines ({idx, start, speaker, phrase, text}). A flag already there
        keeps when it was found, so a meeting reviewed stays reviewed. `replace` drops the
        ones no longer found (a new transcript from the audio); otherwise they stay, so an
        edit never hides what was said. Returns how many flags are new."""
        # By what was said and when, not the line's number: deleting or merging other lines
        # renumbers it without making it a new flag.
        key = lambda f: (f["phrase"], f["text"], round(f["start"], 2))  # noqa: E731
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT id, start, phrase, text FROM supervision_flags WHERE session_id=?",
                (session_id,),
            ).fetchall()
            have = {key(r): r["id"] for r in rows}
            wanted = {key(f): f for f in flags}
            if replace:
                gone = [i for k, i in have.items() if k not in wanted]
                self._conn.executemany(
                    "DELETE FROM supervision_flags WHERE id=?", [(i,) for i in gone]
                )
            self._conn.executemany(
                "UPDATE supervision_flags SET idx=?, speaker=? WHERE id=?",
                [(f["idx"], f["speaker"], have[k]) for k, f in wanted.items() if k in have],
            )
            new = [f for k, f in wanted.items() if k not in have]
            self._conn.executemany(
                "INSERT INTO supervision_flags (session_id, idx, start, speaker, phrase, text,"
                " found_at) VALUES (?,?,?,?,?,?,?)",
                [
                    (session_id, f["idx"], f["start"], f["speaker"], f["phrase"], f["text"], now)
                    for f in new
                ],
            )
        return len(new)

    def flags(self, session_id: str) -> list[dict]:
        if not self._readable(session_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT idx, start, speaker, phrase, text, found_at FROM supervision_flags"
                " WHERE session_id=? ORDER BY start, idx, id",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_review(self, session_id: str, note: str) -> None:
        who = access.principal()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO supervision_reviews (session_id, at, by_id, by, note)"
                " VALUES (?,?,?,?,?)",
                (
                    session_id,
                    datetime.now().isoformat(),
                    who.user_id if who else "",
                    who.name if who else "",
                    note,
                ),
            )

    def reviews(self, session_id: str) -> list[dict]:
        if not self._readable(session_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT at, by_id, by, note FROM supervision_reviews WHERE session_id=?"
                " ORDER BY id",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def supervision_queue(self) -> list[dict]:
        """Every visible meeting with flags: its flags' phrases, when the newest was found,
        and its last review."""
        sql = """
        SELECT s.id, s.name, s.created_at, s.owner_id,
               count(f.id) AS flags, group_concat(DISTINCT f.phrase) AS phrases,
               max(f.found_at) AS last_found_at,
               (SELECT r.at FROM supervision_reviews r WHERE r.session_id = s.id
                ORDER BY r.id DESC LIMIT 1) AS reviewed_at,
               (SELECT r.by FROM supervision_reviews r WHERE r.session_id = s.id
                ORDER BY r.id DESC LIMIT 1) AS reviewed_by,
               (SELECT r.note FROM supervision_reviews r WHERE r.session_id = s.id
                ORDER BY r.id DESC LIMIT 1) AS note
        FROM sessions s JOIN supervision_flags f ON f.session_id = s.id
        {where}
        GROUP BY s.id ORDER BY s.created_at DESC
        """
        # On a computer that hosts a team only the members' meetings are reviewed. Flags the
        # owner's own meetings got before hosting started stay in the table (a review is
        # part of a record) and come back if hosting is turned off; they are just not listed.
        where, params = "", ()
        if self.host_owner:
            where = "WHERE s.shared_from='' AND s.owner_id NOT IN ('', ?)"
            params = (self.host_owner,)
        visible = self.visible_ids()
        with self._lock:
            rows = self._conn.execute(sql.format(where=where), params).fetchall()
        return [dict(r) for r in rows if visible is None or r["id"] in visible]
