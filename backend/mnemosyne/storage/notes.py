"""Live shared notes: the op log and folds, images in the notes and the action items typed
in them.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
from datetime import datetime

from ..models.session import (
    NotesItem,
)
from .rows import (
    _notes_items,
    _ranges_json,
    _refs_json,
)


class NotesRows:
    # ---- live shared notes (services/shared_notes.py; no access checks: the caller checks) --

    def notes_doc(self, session_id: str) -> dict | None:
        """The folded document: {snapshot (bytes or None), folded_seq, updated_at, last_by,
        last_at, markdown}, or None when the meeting has none yet."""
        with self._lock:
            row = self._conn.execute(
                "SELECT snapshot, folded_seq, updated_at, last_by, last_at, markdown"
                " FROM shared_notes"
                " WHERE session_id=?",
                (session_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def notes_source(self, session_id: str) -> tuple[str, str] | None:
        """(Session.notes, where the meeting is from) without loading the meeting, or None for an
        unknown one. The second is its `origin`, or for a meeting shared with us the sharer's key
        (`shared_from`): either way not here, so its notes document comes from there and is never
        seeded here (services/shared_notes.py `seed_blocking`, `needs_doc_from_sync`)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT notes, origin, shared_from FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        return (row["notes"] or "", row["origin"] or row["shared_from"] or "")

    def has_notes_doc(self, session_id: str) -> bool:
        """A document exists: a stored snapshot or any frame."""
        with self._lock:
            row = self._conn.execute(
                "SELECT EXISTS(SELECT 1 FROM shared_notes WHERE session_id=?"
                " AND snapshot IS NOT NULL)"
                " OR EXISTS(SELECT 1 FROM shared_notes_ops WHERE session_id=?) AS has",
                (session_id, session_id),
            ).fetchone()
        return bool(row["has"])

    def notes_catchup(self, session_id: str) -> tuple[dict | None, list[tuple[int, bytes]]]:
        """The folded document and the frames after it, read together: a fold committing between
        two separate reads would hand out the old snapshot without the frames it just folded."""
        with self._lock:
            row = self._conn.execute(
                "SELECT snapshot, folded_seq, updated_at, last_by, last_at, markdown"
                " FROM shared_notes WHERE session_id=?",
                (session_id,),
            ).fetchone()
            doc = None if row is None else dict(row)
            rows = self._conn.execute(
                "SELECT seq, frame FROM shared_notes_ops WHERE session_id=? AND seq>? ORDER BY seq",
                (session_id, doc["folded_seq"] if doc else 0),
            ).fetchall()
        return doc, [(r["seq"], bytes(r["frame"])) for r in rows]

    def has_unfolded_notes(self, session_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM shared_notes_ops WHERE session_id=? AND folded=0 LIMIT 1",
                (session_id,),
            ).fetchone()
        return row is not None

    def notes_ops(self, session_id: str) -> list[dict]:
        """Every frame with its author, in log order (folded ones too)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, frame, author_id, author, at, folded FROM shared_notes_ops"
                " WHERE session_id=? ORDER BY seq",
                (session_id,),
            ).fetchall()
        return [{**dict(r), "frame": bytes(r["frame"])} for r in rows]

    def append_notes_ops(
        self, session_id: str, frames: list[bytes], author_id: str, author: str, last_edit: bool
    ) -> list[int]:
        """Append frames to the log; their sequence numbers. `last_edit`: show `author` as the
        last to edit."""
        if not frames:
            return []
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS top FROM shared_notes_ops WHERE session_id=?",
                (session_id,),
            ).fetchone()
            seqs = list(range(row["top"] + 1, row["top"] + 1 + len(frames)))
            self._conn.executemany(
                "INSERT INTO shared_notes_ops (session_id, seq, frame, author_id, author, at)"
                " VALUES (?,?,?,?,?,?)",
                [
                    (session_id, s, f, author_id, author, now)
                    for s, f in zip(seqs, frames, strict=True)
                ],
            )
            self._conn.execute(
                "INSERT INTO shared_notes (session_id, updated_at, last_by, last_at)"
                " VALUES (?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET"
                " last_by=CASE WHEN ? THEN excluded.last_by ELSE last_by END,"
                " last_at=CASE WHEN ? THEN excluded.last_at ELSE last_at END",
                (
                    session_id,
                    now,
                    author if last_edit else "",
                    now if last_edit else None,
                    int(last_edit),
                    int(last_edit),
                ),
            )
        return seqs

    def store_notes_fold(
        self,
        session_id: str,
        snapshot: bytes,
        upto_seq: int,
        markdown: str | None,
        plain: str | None = None,
        comments: dict | None = None,
        *,
        refs: list | None = None,
    ) -> None:
        """The snapshot now holds every frame up to `upto_seq` and renders as `markdown` (None:
        not known, e.g. a snapshot merged in by sync before its fold; no catching up then).
        `plain` and `comments` are the fold's plain text and each comment mark's range in it
        (the sidecar's answer; None = not known, then notes comments show as detached). `refs`
        are its line refs (shared_notes.refs_of; None = not known, `notes_refs` gives None).

        A snapshot that differs from the stored one (the document's first, or formatting, comment
        marks and artifacts that leave the markdown alone) is a new version of the meeting for
        library sync (`_touch`), or it would never travel. Not when `Session.notes` is about to
        change anyway: the caller's write of it counts, once. Unchanged: no new version."""
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            before = self._conn.execute(
                "SELECT snapshot FROM shared_notes WHERE session_id=?", (session_id,)
            ).fetchone()
            self._conn.execute(
                "INSERT INTO shared_notes (session_id, snapshot, folded_seq, updated_at, markdown,"
                " plain, comment_ranges, refs) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(session_id)"
                " DO UPDATE SET snapshot=excluded.snapshot, folded_seq=excluded.folded_seq,"
                " updated_at=excluded.updated_at, markdown=excluded.markdown,"
                " plain=excluded.plain, comment_ranges=excluded.comment_ranges,"
                " refs=excluded.refs",
                (
                    session_id,
                    snapshot,
                    upto_seq,
                    now,
                    markdown,
                    plain,
                    _ranges_json(comments),
                    _refs_json(refs),
                ),
            )
            self._conn.execute(
                "UPDATE shared_notes_ops SET folded=1 WHERE session_id=? AND seq<=? AND folded=0",
                (session_id, upto_seq),
            )
            old = (
                None if before is None or before["snapshot"] is None else bytes(before["snapshot"])
            )
            if old != bytes(snapshot):
                row = self._conn.execute(
                    "SELECT notes FROM sessions WHERE id=?", (session_id,)
                ).fetchone()
                if row is not None and (markdown is None or (row["notes"] or "") == markdown):
                    self._touch(session_id)

    def store_synced_notes_doc(
        self,
        session_id: str,
        snapshot: bytes,
        markdown: str | None,
        frames: list[bytes],
        author: str,
        notes: str | None = None,
        plain: str | None = None,
        comments: dict | None = None,
        refs: list | None = None,
    ) -> list[int]:
        """A notes document that came by library sync (services/sync_notes.py), one transaction:
        `frames` (what the local snapshot lacked of it, for the connected editors) are appended
        to the log as `author`, already folded; `snapshot` (the union, or the peer's document
        adopted where there was none) becomes the stored one with its `markdown`; `notes`, when
        given, becomes `Session.notes` in the same breath; `plain`, `comments` and `refs` as in
        `store_notes_fold`. No new version (`_touch`): the sync
        apply path counts it. Frames that arrived from editors meanwhile (unfolded, so not in
        `snapshot`) stay unfolded. Returns the appended frames' sequence numbers."""
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            top = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS top FROM shared_notes_ops WHERE session_id=?",
                (session_id,),
            ).fetchone()["top"]
            seqs = list(range(top + 1, top + 1 + len(frames)))
            self._conn.executemany(
                "INSERT INTO shared_notes_ops (session_id, seq, frame, author_id, author, at,"
                " folded) VALUES (?,?,?,?,?,?,1)",
                [(session_id, q, f, "", author, now) for q, f in zip(seqs, frames, strict=True)],
            )
            self._conn.execute(
                "INSERT INTO shared_notes (session_id, snapshot, folded_seq, updated_at, markdown,"
                " plain, comment_ranges, refs) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(session_id)"
                " DO UPDATE SET snapshot=excluded.snapshot, updated_at=excluded.updated_at,"
                " markdown=excluded.markdown, plain=excluded.plain,"
                " comment_ranges=excluded.comment_ranges, refs=excluded.refs,"
                " folded_seq=MAX(folded_seq, excluded.folded_seq)",
                (
                    session_id,
                    snapshot,
                    seqs[-1] if seqs else 0,
                    now,
                    markdown,
                    plain,
                    _ranges_json(comments),
                    _refs_json(refs),
                ),
            )
            if notes is not None:
                self._conn.execute("UPDATE sessions SET notes=? WHERE id=?", (notes, session_id))
        return seqs

    def notes_marks(self, session_id: str) -> tuple[str, dict[str, list[int] | None]] | None:
        """(plain text, {comment id: [start, end) | None}) of the document as last folded, for
        placing notes comments; None when nothing was stored (no document, or folded before the
        ranges were kept, or by a sidecar that did not report them)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT plain, comment_ranges FROM shared_notes WHERE session_id=?", (session_id,)
            ).fetchone()
        if row is None or row["plain"] is None or row["comment_ranges"] is None:
            return None
        try:
            ranges = json.loads(row["comment_ranges"])
        except ValueError:
            return None
        return row["plain"], ranges if isinstance(ranges, dict) else {}

    def notes_refs(self, session_id: str, markdown: str | None = None) -> list[dict] | None:
        """The line refs of the document as last folded (the sidecar's `refs` list: {line, ref,
        index, md_line}, md_line a line of that fold's markdown); None when none were stored
        (no document, or a sidecar that did not report them). With `markdown`: None too when
        the stored markdown is not that text (the notes were written around the document, so
        the md_lines do not describe it)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT markdown, refs FROM shared_notes WHERE session_id=?", (session_id,)
            ).fetchone()
        if row is None or row["refs"] is None:
            return None
        if markdown is not None and row["markdown"] != markdown:
            return None
        try:
            refs = json.loads(row["refs"])
        except ValueError:
            return None
        return refs if isinstance(refs, list) else None

    def set_notes_markdown(self, session_id: str, markdown: str, refs: list | None = None) -> None:
        """The document's markdown as last folded, and its line refs (None: not known)."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE shared_notes SET markdown=?, refs=? WHERE session_id=?",
                (markdown, _refs_json(refs), session_id),
            )

    def notes_drift(self, session_id: str) -> str | None:
        """Session.notes when it differs from the document's last folded markdown (it was
        written around the document), else None. None too without a folded document."""
        with self._lock:
            row = self._conn.execute(
                "SELECT s.notes FROM sessions s JOIN shared_notes n ON n.session_id = s.id"
                " WHERE s.id=? AND n.markdown IS NOT NULL AND s.notes IS NOT n.markdown",
                (session_id,),
            ).fetchone()
        return None if row is None else (row["notes"] or "")

    def notes_op_authors(self, session_id: str, seqs: list[int]) -> list[str]:
        """The author (name) of each of these frames of the notes log, in the order given; ""
        for one that is not there."""
        if not seqs:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, author FROM shared_notes_ops"
                " WHERE session_id=? AND seq BETWEEN ? AND ?",
                (session_id, min(seqs), max(seqs)),
            ).fetchall()
        by_seq = {r["seq"]: r["author"] or "" for r in rows}
        return [by_seq.get(s, "") for s in seqs]

    # ---- images in the notes (services/notes_media.py; no access checks: the caller checks) --

    def put_media_row(
        self,
        session_id: str,
        sha256: str,
        ext: str,
        width: int,
        height: int,
        size: int,
        by: str = "",
        at: str | None = None,
    ) -> bool:
        """A blob stored for the meeting: a new version of the meeting (`_touch`) when the row is
        new; the file of a row that had none (it came with library sync, whose version already
        counts it) changes nothing but the row. False for an unknown meeting."""
        at = at or datetime.now().isoformat()
        with self._lock, self._conn:
            if self._conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
                known = self._conn.execute(
                    "SELECT 1 FROM notes_media WHERE session_id=? AND sha256=?",
                    (session_id, sha256),
                ).fetchone()
                self._conn.execute(
                    "INSERT INTO notes_media (session_id, sha256, ext, width, height, size,"
                    " created_at, last_seen_at, by) VALUES (?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(session_id, sha256) DO UPDATE SET ext=excluded.ext,"
                    " width=excluded.width, height=excluded.height, size=excluded.size,"
                    " last_seen_at=excluded.last_seen_at",
                    (session_id, sha256, ext, width, height, size, at, at, by),
                )
                if known is None:
                    self._touch(session_id)
                return True
        return False

    def media_rows(self, session_id: str) -> list[dict]:
        """The meeting's blobs, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notes_media WHERE session_id=? ORDER BY created_at, sha256",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def touch_media(self, session_id: str, shas: list[str], at: str) -> int:
        """The document references these blobs (a fold's `media`): `last_seen_at` = `at`. No new
        version: each machine sees its own. Returns the rows changed."""
        if not shas:
            return 0
        with self._lock, self._conn:
            cur = self._conn.executemany(
                "UPDATE notes_media SET last_seen_at=? WHERE session_id=? AND sha256=?"
                " AND last_seen_at < ?",
                [(at, session_id, sha, at) for sha in dict.fromkeys(shas)],
            )
        return cur.rowcount

    def stale_media(self, before: str) -> list[dict]:
        """Rows of every meeting not seen since `before` (an ISO time), for the sweep."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notes_media WHERE last_seen_at < ? ORDER BY session_id, sha256",
                (before,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_media_rows(self, session_id: str, shas: list[str]) -> int:
        """Forget blobs (the sweep): no new version, like `touch_media`."""
        if not shas:
            return 0
        with self._lock, self._conn:
            cur = self._conn.executemany(
                "DELETE FROM notes_media WHERE session_id=? AND sha256=?",
                [(session_id, sha) for sha in dict.fromkeys(shas)],
            )
        return cur.rowcount

    def media_total(self, session_id: str) -> int:
        """The bytes of the meeting's stored blobs (for the per-meeting cap)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(size), 0) AS total FROM notes_media WHERE session_id=?",
                (session_id,),
            ).fetchone()
        return int(row["total"])

    # ---- action items from the notes (services/notes_items.py; internal, no access checks) --

    def notes_items(self, session_id: str) -> list[NotesItem] | None:
        """The meeting's stored notes items, None for an unknown meeting."""
        with self._lock:
            row = self._conn.execute(
                "SELECT notes_items FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        return None if row is None else _notes_items(row["notes_items"])

    def set_notes_items(self, session_id: str, items: list[NotesItem]) -> bool:
        """Store the derived notes items. No new version (`_touch`): the notes write beside a
        derivation counts it. False for an unknown meeting."""
        raw = json.dumps([i.model_dump(mode="json") for i in items])
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE sessions SET notes_items=? WHERE id=?", (raw, session_id)
            )
        return cur.rowcount > 0
