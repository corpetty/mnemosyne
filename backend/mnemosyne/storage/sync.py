"""Library sync: change counters, tombstones, served snapshots and applying a peer's meeting.
(`_touch`, which every travelling write calls, stays in sqlite.py.)

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
from datetime import datetime
from uuid import uuid4

from ..models.session import (
    SessionStatus,
)
from ..models.speaker import PYANNOTE_SPACE
from ..models.sync_session import (
    SyncMedia,
    SyncPeerShare,
    SyncSession,
    event_travels,
    peer_share_rank,
)
from .rows import _MEDIA_SHA


class SyncRows:
    @staticmethod
    def _synced(own: str) -> tuple[str, tuple]:
        """(condition, params) for the meetings library sync carries: never a meeting a contact
        shared with us (`shared_from`), and with a team owner `own` (`team_owner_id`) only that
        person's own meetings (owner '' or `own`), never a team member's."""
        if own:
            return "shared_from = '' AND owner_id IN ('', ?)", (own,)
        return "shared_from = ''", ()

    def is_synced(self, session_id: str, own: str = "") -> bool | None:
        """Whether library sync carries this meeting (`_synced`); None when there is none."""
        cond, params = self._synced(own)
        with self._lock:
            row = self._conn.execute(
                f"SELECT {cond} AS ok FROM sessions WHERE id=?", (*params, session_id)
            ).fetchone()
        return None if row is None else bool(row["ok"])

    def changes_since(
        self, seq: int, limit: int = 200, own: str = ""
    ) -> tuple[list[tuple[str, int, dict[str, int]]], int, bool]:
        """Meetings changed after `seq`, oldest change first: ([(id, sync_seq, sync_vv)],
        the seq to ask from next time, whether there are more than `limit`). Only what sync
        carries (`_synced`, `own`: the team owner, "" for none)."""
        cond, params = self._synced(own)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id, sync_seq, sync_vv FROM sessions WHERE sync_seq > ? AND {cond}"
                " ORDER BY sync_seq LIMIT ?",
                (seq, *params, limit + 1),
            ).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        changes = [(r["id"], r["sync_seq"], json.loads(r["sync_vv"] or "{}")) for r in rows]
        return changes, (changes[-1][1] if changes else seq), more

    def sync_seq_of(self, session_id: str) -> int | None:
        """The meeting's position in the change log (its `rev`); None without such a meeting."""
        with self._lock:
            row = self._conn.execute(
                "SELECT sync_seq FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        return None if row is None else int(row["sync_seq"])

    def seal_candidates(self, after_seq: int, limit: int = 200) -> list[tuple[str, int]]:
        """Meetings changed after `after_seq`, oldest change first, as [(id, sync_seq)]: what the
        record sealer looks at. Same rule as `changes_since`: not other people's shared meetings."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, sync_seq FROM sessions WHERE sync_seq > ? AND shared_from = ''"
                " ORDER BY sync_seq LIMIT ?",
                (after_seq, limit),
            ).fetchall()
        return [(r["id"], r["sync_seq"]) for r in rows]

    def current_sync_seq(self) -> int:
        """The newest change number handed out (0 for none)."""
        value = self.get_meta("sync_seq")
        return int(value) if value else 0

    def tombstones_since(self, at: str = "", own: str = "") -> list[dict]:
        """Meetings deleted after the ISO time `at` ("" = all), oldest first. With a team owner
        `own`, only that person's own (owner '' or `own`): never a member's, nor one of unknown
        owner ('?', from before tombstones kept it)."""
        mine, params = ("", ()) if not own else (" AND owner_id IN ('', ?)", (own,))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT session_id, at, device, name FROM sync_tombstones WHERE at > ?{mine}"
                " ORDER BY at, session_id",
                (at, *params),
            ).fetchall()
        return [dict(r) for r in rows]

    def has_tombstone(self, session_id: str) -> bool:
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM sync_tombstones WHERE session_id=?", (session_id,)
                ).fetchone()
                is not None
            )

    def add_tombstone(self, session_id: str, at: str, device: str, name: str) -> None:
        """A deletion learned from a peer (kept so it is passed on and the meeting stays gone)."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO sync_tombstones(session_id, at, device, name)"
                " VALUES (?,?,?,?)",
                (session_id, at, device, name),
            )

    def sync_state(self, session_id: str) -> tuple[str, dict[str, int]] | None:
        """(origin, version vector) of a meeting; None when there is no such meeting."""
        with self._lock:
            row = self._conn.execute(
                "SELECT origin, sync_vv FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        return (row["origin"], json.loads(row["sync_vv"] or "{}")) if row else None

    def set_sync_state(self, session_id: str, vv: dict[str, int], origin: str) -> None:
        """Set a meeting's version vector and origin as they are (no new version)."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE sessions SET sync_vv=?, origin=? WHERE id=?",
                (json.dumps(vv, sort_keys=True), origin, session_id),
            )

    SERVED_KEPT = 3

    def serve_snapshot(self, session_id: str, peer_id: str, rev: int, state_json: str) -> None:
        """Remember the state served to a peer at our revision `rev`; only the last
        `SERVED_KEPT` revisions per (meeting, peer) are kept: the base of a later merge."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO sync_served(session_id, peer_id, rev, state, at)"
                " VALUES (?,?,?,?,?)",
                (session_id, peer_id, rev, state_json, datetime.now().isoformat()),
            )
            self._conn.execute(
                "DELETE FROM sync_served WHERE session_id=? AND peer_id=? AND rev NOT IN"
                " (SELECT rev FROM sync_served WHERE session_id=? AND peer_id=?"
                "  ORDER BY rev DESC LIMIT ?)",
                (session_id, peer_id, session_id, peer_id, self.SERVED_KEPT),
            )

    def rename_sync_peer(self, old: str, new: str, cursor_key: str) -> None:
        """A sync peer's id changed: its served states and tombstone cursor follow."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM sync_served WHERE peer_id=?", (new,))
            self._conn.execute("UPDATE sync_served SET peer_id=? WHERE peer_id=?", (new, old))
            self._conn.execute("DELETE FROM meta WHERE key=?", (cursor_key + new,))
            self._conn.execute(
                "UPDATE meta SET key=? WHERE key=?", (cursor_key + new, cursor_key + old)
            )

    def served_snapshot(self, session_id: str, peer_id: str, rev: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT state FROM sync_served WHERE session_id=? AND peer_id=? AND rev=?",
                (session_id, peer_id, rev),
            ).fetchone()
        return row["state"] if row else None

    def sync_rows(self, session_id: str) -> dict | None:
        """Everything of a meeting that library sync reads, as raw rows from one consistent
        snapshot, without access checks (the sync service is the machine itself, not a
        request): None when there is no such meeting. Keys: session, segments, recordings,
        bookmarks, live_flags, external_notes, comments (`comment_rows`), publications,
        peer_shares, embeddings (`session_voices` rows, each with its `space`), assets (with
        `linked_at`), events (with `uid`, oldest first)."""

        def rows(sql: str) -> list[dict]:
            return [dict(r) for r in self._conn.execute(sql, (session_id,)).fetchall()]

        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
            if row is None:
                return None
            return {
                "session": dict(row),
                "segments": rows("SELECT * FROM segments WHERE session_id=? ORDER BY idx"),
                "recordings": rows(
                    "SELECT * FROM recordings WHERE session_id=? ORDER BY created_at, id"
                ),
                "bookmarks": rows("SELECT * FROM bookmarks WHERE session_id=? ORDER BY id"),
                "live_flags": rows(
                    "SELECT * FROM live_flags WHERE session_id=? ORDER BY part, start, id"
                ),
                "external_notes": rows(
                    "SELECT * FROM external_notes WHERE session_id=? ORDER BY added_at, id"
                ),
                "comments": self.comment_rows(session_id),
                "publications": [
                    dict(r)
                    for r in self._conn.execute(
                        f"SELECT {self._PUB_COLS} FROM publications WHERE session_id=?"
                        " ORDER BY created_at, id",
                        (session_id,),
                    ).fetchall()
                ],
                "peer_shares": rows("SELECT * FROM peer_shares WHERE session_id=? ORDER BY person"),
                "embeddings": rows(
                    "SELECT * FROM session_voices WHERE session_id=? ORDER BY space, label"
                ),
                "assets": rows(
                    "SELECT a.*, sa.added_at AS linked_at FROM assets a"
                    " JOIN session_assets sa ON sa.asset_id = a.id WHERE sa.session_id=?"
                    " ORDER BY sa.added_at, a.id"
                ),
                "events": rows(
                    "SELECT uid, at, kind, part, detail FROM session_events"
                    " WHERE session_id=? ORDER BY id"
                ),
            }

    def apply_synced(
        self, s: SyncSession, *, origin: str, vv: dict[str, int], bump: bool, owner: str = ""
    ) -> str:
        """Write a meeting that arrived from a peer (or a merge of it with ours): the apply
        path of library sync, apart from `save` (which stamps `updated_at` and fires
        `on_new_session`) and from every access check. One transaction. `origin` is
        the meeting's origin as THIS machine stores it ('' = recorded here).

        Sets the session row (not `status` or `audio_file` of a meeting recorded here; for any
        other: `completed` when it has a transcript, else `created`, and no audio file), replaces
        the transcript, bookmarks, external notes, live flags, comments and speaker embeddings, the
        recordings rows (not for a meeting recorded here: the paths are ours and encryption
        rewrites them quietly), the asset links (assets we lack are added, without file bytes;
        a link we already have under another id is reused), and adds the history events whose
        uid we lack. Search indexes follow by their triggers; nothing else is touched.

        `sync_vv` becomes `vv` as given. `bump`: this is a merge, a new version made here: our
        revision in the vector counts one more (`_touch`, which also sets `updated_at` to now).
        Without it (a fast-forward) the vector stays as given and `updated_at` is the document's,
        so the meeting is identical on both machines; either way `sync_seq` advances, so a third
        machine asking us for changes hears of the meeting. Returns the meeting id.

        Ownership is this computer's, never the document's: a new meeting belongs to `owner`
        (the team owner, else ''), an existing one keeps its owner, so a sync round never
        resets it."""
        sid = s.id
        here = origin == ""
        vv_json = json.dumps(dict(sorted(vv.items())))
        with self._lock, self._conn:
            existing = self._conn.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone()
            common = (
                s.name,
                s.updated_at.isoformat(),
                s.summary,
                s.summary_data.model_dump_json() if s.summary_data else None,
                s.notes,
                json.dumps(s.participants),
                json.dumps(s.attendees),
                int(s.local_only),
                s.copilot_notes.model_dump_json() if s.copilot_notes else None,
                int(s.speakers_reviewed),
                json.dumps([a.model_dump() for a in s.agenda]),
                s.meeting_type,
                origin,
                vv_json,
            )
            status = SessionStatus.COMPLETED if s.transcript else SessionStatus.CREATED
            if existing is None:
                self._conn.execute(
                    "INSERT INTO sessions(name, updated_at, summary, summary_data, notes,"
                    " participants, attendees, local_only, copilot_notes, speakers_reviewed,"
                    " agenda, meeting_type, origin, sync_vv, owner_id, id, created_at, status,"
                    " audio_file) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                    (*common, owner, sid, s.created_at.isoformat(), status.value),
                )
            else:
                sets = (
                    "name=?, updated_at=?, summary=?, summary_data=?, notes=?, participants=?,"
                    " attendees=?, local_only=?, copilot_notes=?, speakers_reviewed=?, agenda=?,"
                    " meeting_type=?, origin=?, sync_vv=?, created_at=?"
                )
                if here:
                    self._conn.execute(
                        f"UPDATE sessions SET {sets} WHERE id=?",
                        (*common, s.created_at.isoformat(), sid),
                    )
                else:
                    self._conn.execute(
                        f"UPDATE sessions SET {sets}, status=?, audio_file=NULL WHERE id=?",
                        (*common, s.created_at.isoformat(), status.value, sid),
                    )
            self._write_segments(sid, s.transcript)
            if not here:
                self._write_recordings(sid, s.recordings)
            self._conn.execute("DELETE FROM bookmarks WHERE session_id=?", (sid,))
            self._conn.executemany(
                "INSERT OR REPLACE INTO bookmarks (id, session_id, part, seconds, note,"
                " created_at) VALUES (?,?,?,?,?,?)",
                [
                    (b.id, sid, b.part, b.seconds, b.note, b.created_at.isoformat())
                    for b in s.bookmarks
                ],
            )
            self._conn.execute("DELETE FROM external_notes WHERE session_id=?", (sid,))
            self._conn.executemany(
                "INSERT OR REPLACE INTO external_notes (id, session_id, source, text, filename,"
                " added_at) VALUES (?,?,?,?,?,?)",
                [
                    (n.id, sid, n.source, n.text, n.filename, n.added_at.isoformat())
                    for n in s.external_notes
                ],
            )
            self._conn.execute("DELETE FROM live_flags WHERE session_id=?", (sid,))
            self._conn.executemany(
                'INSERT OR REPLACE INTO live_flags (id, session_id, source, start, "end", text,'
                " created_at, part) VALUES (?,?,?,?,?,?,?,?)",
                [
                    (f.id, sid, f.source, f.start, f.end, f.text, f.created_at.isoformat(), f.part)
                    for f in s.live_flags
                ],
            )
            self._conn.execute("DELETE FROM comments WHERE session_id=?", (sid,))
            self._conn.executemany(
                "INSERT OR REPLACE INTO comments (id, session_id, parent_id, target, target_id,"
                " anchor, quote, text, author_id, author, mentions, created_at, updated_at,"
                " resolved_at, resolved_by, deleted, approved_at, hidden_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                        c.approved_at,
                        c.hidden_at,
                    )
                    for c in s.comments
                ],
            )
            # Voices per space. A document without `speaker_voices` (an older peer) carries the
            # pyannote space only: the spaces we hold beyond it stay as they are.
            if s.speaker_voices is None:
                voices = {PYANNOTE_SPACE: s.speaker_embeddings}
                self._conn.execute(
                    "DELETE FROM session_voices WHERE session_id=? AND space=?",
                    (sid, PYANNOTE_SPACE),
                )
            else:
                voices = {sp: by for sp, by in s.speaker_voices.items()}
                if s.speaker_embeddings and PYANNOTE_SPACE not in voices:
                    voices[PYANNOTE_SPACE] = s.speaker_embeddings
                self._conn.execute("DELETE FROM session_voices WHERE session_id=?", (sid,))
            self._conn.executemany(
                "INSERT INTO session_voices(session_id, label, space, embedding) VALUES (?,?,?,?)",
                [
                    (sid, label, space, json.dumps(vec))
                    for space, by_label in voices.items()
                    for label, vec in by_label.items()
                ],
            )
            self._link_synced_assets(sid, s)
            self.store_synced_publications(sid, s.publications)
            self._store_synced_peer_shares(sid, s.peer_shares)
            self._store_synced_media(sid, s.media)
            have = {
                r["uid"]
                for r in self._conn.execute(
                    "SELECT uid FROM session_events WHERE session_id=?", (sid,)
                )
            }
            for e in s.events:
                if e.uid in have or not event_travels(e.kind):
                    continue
                have.add(e.uid)
                self._conn.execute(
                    "INSERT INTO session_events (session_id, at, kind, part, detail, uid)"
                    " VALUES (?,?,?,?,?,?)",
                    (sid, e.at, e.kind, e.part, json.dumps(e.detail), e.uid),
                )
            if bump:
                self._touch(sid)
            else:
                self._advance_seq(sid)
        self._after_summary(sid)
        return sid

    def _store_synced_peer_shares(self, session_id: str, shares: list[SyncPeerShare]) -> None:
        """Library sync's write of a meeting's shares: by person, the later row wins (as in
        `merge_peer_shares`), and none is ever removed, so an older peer that does not send the
        field wipes nothing. Inside the caller's transaction."""
        for p in shares:
            have = self._conn.execute(
                "SELECT * FROM peer_shares WHERE session_id=? AND person=?",
                (session_id, p.person),
            ).fetchone()
            if have is not None:
                mine = SyncPeerShare(
                    **{k: have[k] for k in SyncPeerShare.model_fields if k != "parts"},
                    parts=json.loads(have["parts"] or "{}"),
                )
                if peer_share_rank(p) <= peer_share_rank(mine):
                    continue
            self._conn.execute(
                "INSERT OR REPLACE INTO peer_shares (session_id, person, parts, by, at,"
                " updated_at, revoked_at) VALUES (?,?,?,?,?,?,?)",
                (
                    session_id,
                    p.person,
                    json.dumps(p.parts, sort_keys=True),
                    p.by,
                    p.at,
                    p.updated_at,
                    p.revoked_at,
                ),
            )

    def _store_synced_media(self, session_id: str, media: list[SyncMedia] | None) -> None:
        """Library sync's write of a meeting's image rows: the ones we lack are added without
        their bytes (they are fetched afterwards, services/sync_service.py), `last_seen_at` now
        so the sweep does not take them before the document is looked at; a row we have stays as
        it is and none is removed, so an older peer that sends no `media` (None) wipes nothing.
        No new version: the arrival is the sender's version. Inside the caller's transaction."""
        now = datetime.now().isoformat()
        for m in media or []:
            if not _MEDIA_SHA.match(m.sha256) or m.ext not in ("webp", "jpeg") or m.size < 0:
                continue
            self._conn.execute(
                "INSERT OR IGNORE INTO notes_media (session_id, sha256, ext, width, height, size,"
                " created_at, last_seen_at, by) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    session_id,
                    m.sha256,
                    m.ext,
                    max(0, m.width),
                    max(0, m.height),
                    m.size,
                    m.created_at or now,
                    now,
                    m.by,
                ),
            )

    def _link_synced_assets(self, session_id: str, s: SyncSession) -> None:
        """The meeting's asset links become the incoming ones. A link asset is found by its
        URL first (as `find_link`), then by id; one we lack is added with no file path."""
        self._conn.execute("DELETE FROM session_assets WHERE session_id=?", (session_id,))
        for a in s.assets:
            row = None
            if a.kind == "link" and a.url:
                row = self._conn.execute(
                    "SELECT id FROM assets WHERE kind='link' AND url=?", (a.url,)
                ).fetchone()
            if row is None:
                row = self._conn.execute(
                    "SELECT id, kind, url, filename FROM assets WHERE id=?", (a.id,)
                ).fetchone()
                if row is not None and (row["kind"], row["url"], row["filename"]) != (
                    a.kind,
                    a.url,
                    a.filename,
                ):
                    row = None  # the id is another asset's here
                    a = a.model_copy(update={"id": uuid4().hex[:8]})
            if row is None:
                self._conn.execute(
                    "INSERT INTO assets (id, kind, title, url, filename, size, path, text,"
                    " source, created_at) VALUES (?,?,?,?,?,?,NULL,?,?,?)",
                    (
                        a.id,
                        a.kind,
                        a.title,
                        a.url,
                        a.filename,
                        a.size,
                        a.text,
                        a.source,
                        a.created_at.isoformat(),
                    ),
                )
                asset_id = a.id
            else:
                asset_id = row["id"]
            self._conn.execute(
                "INSERT OR IGNORE INTO session_assets (session_id, asset_id, added_at)"
                " VALUES (?,?,?)",
                (session_id, asset_id, a.added_at.isoformat()),
            )

    def _advance_seq(self, session_id: str) -> None:
        """Move a meeting to the head of the change log without a new version (its vector and
        `updated_at` stay): a fast-forward is news to a third machine."""
        counter = self._conn.execute("SELECT value FROM meta WHERE key='sync_seq'").fetchone()
        seq = (int(counter["value"]) if counter else 0) + 1
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('sync_seq', ?)", (str(seq),)
        )
        self._conn.execute("UPDATE sessions SET sync_seq=? WHERE id=?", (seq, session_id))
