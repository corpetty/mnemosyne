"""Keyword search, retrieval and saved answers for Ask, and the semantic index.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json

from .. import access
from ..models.ask import Ask, Citation, Passage, PassageLine
from ..models.comment import TARGET_LABELS
from ..models.search import CommentHit, SearchHit, SegmentHit
from .rows import (
    _dt,
    fts_any_query,
    fts_query,
)


class SearchRows:
    # ---- search --------------------------------------------------------

    def search(self, query: str, limit: int = 50, per_session: int = 5) -> list[SearchHit]:
        """Full-text search over transcript segments and session name/summary/notes."""
        fts = fts_query(query)
        if not fts:
            return []
        with self._lock:
            seg_rows = self._conn.execute(
                """SELECT session_id, idx, snippet(segments_fts, 0, '[[', ']]', '…', 12) AS snip,
                          bm25(segments_fts) AS score
                   FROM segments_fts WHERE segments_fts MATCH ?
                   ORDER BY score LIMIT ?""",
                (fts, limit * 4),
            ).fetchall()
            sess_rows = self._conn.execute(
                """SELECT session_id, snippet(sessions_fts, -1, '[[', ']]', '…', 12) AS snip,
                          bm25(sessions_fts) AS score
                   FROM sessions_fts WHERE sessions_fts MATCH ?
                   ORDER BY score LIMIT ?""",
                (fts, limit),
            ).fetchall()
            com_rows = self._conn.execute(
                """SELECT c.session_id, c.id, c.target, c.target_id, c.author, c.quote,
                          snippet(comments_fts, -1, '[[', ']]', '…', 12) AS snip,
                          bm25(comments_fts) AS score
                   FROM comments_fts JOIN comments c ON c.rowid = comments_fts.rowid
                   WHERE comments_fts MATCH ?
                   ORDER BY score LIMIT ?""",
                (fts, limit * 2),
            ).fetchall()
            # speaker/start for segment hits
            details = {}
            for r in seg_rows:
                d = self._conn.execute(
                    "SELECT speaker, start FROM segments WHERE session_id=? AND idx=?",
                    (r["session_id"], r["idx"]),
                ).fetchone()
                if d:
                    details[(r["session_id"], r["idx"])] = d

        summaries = {x.id: x for x in self.list_summaries()}
        hits: dict[str, SearchHit] = {}
        order: list[str] = []

        def hit(session_id: str) -> SearchHit | None:
            if session_id not in summaries:
                return None
            if session_id not in hits:
                sm = summaries[session_id]
                hits[session_id] = SearchHit(
                    session_id=session_id,
                    session_name=sm.name,
                    created_at=sm.created_at,
                    score=0.0,
                )
                order.append(session_id)
            return hits[session_id]

        for r in sess_rows:
            h = hit(r["session_id"])
            if h is not None:
                h.session_snippet = r["snip"]
                h.score += -float(r["score"])
        for r in seg_rows:
            h = hit(r["session_id"])
            if h is None or len(h.segments) >= per_session:
                continue
            d = details.get((r["session_id"], r["idx"]))
            h.segments.append(
                SegmentHit(
                    idx=r["idx"],
                    speaker=d["speaker"] if d else "",
                    start=float(d["start"]) if d else 0.0,
                    snippet=r["snip"],
                )
            )
            h.score += -float(r["score"])
        for r in com_rows:
            h = hit(r["session_id"])
            if h is None or len(h.comments) >= per_session:
                continue
            h.comments.append(
                CommentHit(
                    id=r["id"],
                    author=r["author"],
                    target=r["target"],
                    label=TARGET_LABELS.get(r["target"], ""),
                    quote=r["quote"],
                    target_id=r["target_id"],
                    snippet=r["snip"],
                )
            )
            h.score += -float(r["score"])
        results = [hits[i] for i in order]
        results.sort(key=lambda h: h.score, reverse=True)
        return results[:limit]

    # ---- retrieval for ask ---------------------------------------------

    def retrieve(
        self, question: str, limit: int = 20, context: int = 2, per_session: int = 6
    ) -> list[Passage]:
        """Best-matching transcript windows (each hit plus `context` lines either side,
        overlapping windows merged) and session summaries, most relevant first."""
        fts = fts_any_query(question)
        if not fts:
            return []
        with self._lock:
            seg_hits = self._conn.execute(
                """SELECT session_id, idx, bm25(segments_fts) AS score FROM segments_fts
                   WHERE segments_fts MATCH ? ORDER BY score LIMIT ?""",
                (fts, limit * 4),
            ).fetchall()
            sess_hits = self._conn.execute(
                """SELECT session_id, bm25(sessions_fts) AS score FROM sessions_fts
                   WHERE sessions_fts MATCH ? ORDER BY score LIMIT ?""",
                (fts, max(3, limit // 4)),
            ).fetchall()
            visible = self.visible_ids()
            meta = {
                r["id"]: r
                for r in self._conn.execute(
                    "SELECT id, name, created_at, summary FROM sessions"
                ).fetchall()
                if visible is None or r["id"] in visible
            }

            # Merge hit windows per session, keeping each window's best score.
            windows: dict[str, list[list]] = {}
            counts: dict[str, int] = {}
            for h in seg_hits:
                sid, idx, score = h["session_id"], h["idx"], -float(h["score"])
                if sid not in meta:
                    continue
                lo, hi = idx - context, idx + context
                spans = windows.setdefault(sid, [])
                for span in spans:
                    if lo <= span[1] + 1 and hi >= span[0] - 1:
                        span[0], span[1] = min(span[0], lo), max(span[1], hi)
                        if score > span[2]:
                            span[2], span[3] = score, idx
                        break
                else:
                    if counts.get(sid, 0) >= per_session:
                        continue
                    counts[sid] = counts.get(sid, 0) + 1
                    spans.append([lo, hi, score, idx])

            passages: list[Passage] = []
            for sid, spans in windows.items():
                m = meta[sid]
                for lo, hi, score, focus in spans:
                    rows = self._conn.execute(
                        """SELECT idx, speaker, start, text FROM segments
                           WHERE session_id=? AND idx BETWEEN ? AND ? ORDER BY idx""",
                        (sid, max(lo, 0), hi),
                    ).fetchall()
                    passages.append(
                        Passage(
                            session_id=sid,
                            session_name=m["name"],
                            created_at=_dt(m["created_at"]),
                            lines=[
                                PassageLine(
                                    idx=r["idx"],
                                    speaker=r["speaker"],
                                    start=r["start"],
                                    text=r["text"],
                                )
                                for r in rows
                            ],
                            score=score,
                            focus_idx=focus,
                        )
                    )
            for h in sess_hits:
                m = meta.get(h["session_id"])
                if m is not None and m["summary"].strip():
                    passages.append(
                        Passage(
                            session_id=m["id"],
                            session_name=m["name"],
                            created_at=_dt(m["created_at"]),
                            kind="summary",
                            text=m["summary"].strip(),
                            score=-float(h["score"]),
                        )
                    )
        passages.sort(key=lambda p: p.score, reverse=True)
        return passages[:limit]

    # ---- asks ------------------------------------------------------------

    def save_ask(self, ask: Ask) -> Ask:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT OR REPLACE INTO asks(id, question, answer, citations, provider, model,
                                               created_at, owner_id) VALUES (?,?,?,?,?,?,?,?)""",
                (
                    ask.id,
                    ask.question,
                    ask.answer,
                    json.dumps([c.model_dump(mode="json") for c in ask.citations]),
                    ask.provider,
                    ask.model,
                    ask.created_at.isoformat(),
                    access.user_id(),
                ),
            )
        return ask

    @staticmethod
    def _ask_from_row(r) -> Ask:
        return Ask(
            id=r["id"],
            question=r["question"],
            answer=r["answer"],
            citations=[Citation.model_validate(c) for c in json.loads(r["citations"])],
            provider=r["provider"],
            model=r["model"],
            created_at=_dt(r["created_at"]),
        )

    def list_asks(self, limit: int = 50) -> list[Ask]:
        """Saved questions: a signed-in user's own (access.py), else all."""
        user = access.user_id()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM asks WHERE ? = '' OR owner_id = ? ORDER BY created_at DESC LIMIT ?",
                (user, user, limit),
            ).fetchall()
        return [self._ask_from_row(r) for r in rows]

    def get_ask(self, ask_id: str) -> Ask | None:
        """One saved question, under the same access rule as `list_asks`."""
        user = access.user_id()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM asks WHERE id = ? AND (? = '' OR owner_id = ?)",
                (ask_id, user, user),
            ).fetchone()
        return self._ask_from_row(row) if row else None

    def delete_ask(self, ask_id: str) -> bool:
        user = access.user_id()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM asks WHERE id=? AND (? = '' OR owner_id = ?)", (ask_id, user, user)
            )
        return cur.rowcount > 0

    def vector_hashes(self, session_id: str) -> dict[tuple[str, int], str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT kind, first_idx, text_hash FROM chunk_vectors WHERE session_id=?",
                (session_id,),
            ).fetchall()
        return {(r["kind"], r["first_idx"]): r["text_hash"] for r in rows}

    def replace_vectors(self, session_id: str, rows: list[tuple]) -> None:
        """rows: (kind, first_idx, last_idx, text_hash, vec_bytes)."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM chunk_vectors WHERE session_id=?", (session_id,))
            self._conn.executemany(
                "INSERT INTO chunk_vectors(session_id, kind, first_idx, last_idx, text_hash, vec)"
                " VALUES (?,?,?,?,?,?)",
                [(session_id, *r) for r in rows],
            )

    def clear_vectors(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM chunk_vectors")
            self._conn.execute("DELETE FROM meta WHERE key LIKE 'vecstamp:%'")

    def session_stamp(self, session_id: str) -> str | None:
        """Changes whenever the session or its transcript is written (updated_at)."""
        with self._lock:
            r = self._conn.execute(
                "SELECT updated_at FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        return r["updated_at"] if r else None

    def all_vectors(self) -> list:
        """Every chunk's vector, whoever asks: the index keeps one copy for all callers and
        filters by the caller's scope at query time (search/index.py `query`)."""
        with self._lock:
            return self._conn.execute(
                "SELECT session_id, kind, first_idx, last_idx, vec FROM chunk_vectors"
            ).fetchall()

    def indexed_session_count(self) -> int:
        with self._lock:
            r = self._conn.execute(
                "SELECT COUNT(DISTINCT session_id) AS n FROM chunk_vectors"
            ).fetchone()
        return int(r["n"])

    def passage_window(self, session_id: str, lo: int, hi: int, focus: int, score: float):
        """A transcript Passage for lines lo..hi of a session, or None."""
        if not self._readable(session_id):
            return None
        with self._lock:
            m = self._conn.execute(
                "SELECT id, name, created_at FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if m is None:
                return None
            rows = self._conn.execute(
                """SELECT idx, speaker, start, text FROM segments
                   WHERE session_id=? AND idx BETWEEN ? AND ? ORDER BY idx""",
                (session_id, max(lo, 0), hi),
            ).fetchall()
        if not rows:
            return None
        return Passage(
            session_id=session_id,
            session_name=m["name"],
            created_at=_dt(m["created_at"]),
            lines=[
                PassageLine(idx=r["idx"], speaker=r["speaker"], start=r["start"], text=r["text"])
                for r in rows
            ],
            score=score,
            focus_idx=focus,
        )

    def summary_passage(self, session_id: str, score: float):
        if not self._readable(session_id):
            return None
        with self._lock:
            m = self._conn.execute(
                "SELECT id, name, created_at, summary FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        if m is None or not (m["summary"] or "").strip():
            return None
        return Passage(
            session_id=session_id,
            session_name=m["name"],
            created_at=_dt(m["created_at"]),
            kind="summary",
            text=m["summary"].strip(),
            score=score,
        )
