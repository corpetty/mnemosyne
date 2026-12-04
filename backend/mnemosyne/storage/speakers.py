"""Speaker profiles, their voices per space, and speakers per meeting.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
from datetime import datetime

from ..models.session import (
    Session,
    SummaryData,
)
from ..models.speaker import PYANNOTE_SPACE, SpeakerProfile
from .rows import _dt


class SpeakerRows:
    # ---- speakers ------------------------------------------------------

    def set_session_voices(
        self, session_id: str, space: str, voices: dict[str, list[float]]
    ) -> None:
        """Store the voices of a meeting's speakers, made by the embedder of `space` (label ->
        vector). Labels already stored in the space are replaced; others are kept."""
        self._check_write(session_id)
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO session_voices(session_id, label, space, embedding)"
                " VALUES (?,?,?,?)",
                [(session_id, label, space, json.dumps(vec)) for label, vec in voices.items()],
            )
            if voices:
                self._touch(session_id)

    def get_session_voices(self, session_id: str) -> dict[str, dict[str, list[float]]]:
        """A meeting's stored voices: {space: {label: vector}}."""
        if not self._readable(session_id):
            return {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT space, label, embedding FROM session_voices WHERE session_id=?"
                " ORDER BY space, label",
                (session_id,),
            ).fetchall()
        out: dict[str, dict[str, list[float]]] = {}
        for r in rows:
            out.setdefault(r["space"], {})[r["label"]] = json.loads(r["embedding"])
        return out

    def set_session_embeddings(
        self, session_id: str, embeddings: dict[str, list[float]], space: str = PYANNOTE_SPACE
    ) -> None:
        """`set_session_voices` for one space (pyannote unless said otherwise)."""
        self.set_session_voices(session_id, space, embeddings)

    def get_session_embeddings(
        self, session_id: str, space: str = PYANNOTE_SPACE
    ) -> dict[str, list[float]]:
        """A meeting's voices in one space (pyannote unless said otherwise)."""
        return self.get_session_voices(session_id).get(space, {})

    def relabel_session_speaker(self, session_id: str, old: str, new: str) -> Session | None:
        """Rename a speaker label everywhere in one session (segments, words,
        participants, stored voices in every space)."""
        self._check_write(session_id)
        session = self.get(session_id)
        if session is None:
            return None
        if old != new and any(s.speaker == old for s in session.transcript):
            self.keep_version(session, f"speaker {old} renamed")
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE segments SET speaker=? WHERE session_id=? AND speaker=?",
                (new, session_id, old),
            )
            self._conn.execute(
                "UPDATE OR REPLACE session_voices SET label=? WHERE session_id=? AND label=?",
                (new, session_id, old),
            )
            participants = [new if p == old else p for p in session.participants]
            participants = list(dict.fromkeys(participants))
            self._conn.execute(
                "UPDATE sessions SET participants=?, updated_at=? WHERE id=?",
                (json.dumps(participants), datetime.now().isoformat(), session_id),
            )
            owners_changed = self._rename_item_owners(session_id, old, new)
            self._touch(session_id)
        if owners_changed:
            self._after_summary(session_id)
        return self.get(session_id)

    def _rename_item_owners(self, session_id: str, old: str, new: str) -> bool:
        """Action items owned by the speaker label `old` now belong to `new`. True when any
        did."""
        from ..services.tasks import rename_owner

        row = self._conn.execute(
            "SELECT summary_data FROM sessions WHERE id=?", (session_id,)
        ).fetchone()
        if row is None or not row["summary_data"]:
            return False
        data = SummaryData.model_validate_json(row["summary_data"])
        changed = False
        for item in data.action_items:
            renamed = rename_owner(item.owner, old, new)
            if renamed != item.owner:
                item.owner, changed = renamed, True
        if changed:
            self._conn.execute(
                "UPDATE sessions SET summary_data=? WHERE id=?",
                (data.model_dump_json(), session_id),
            )
        return changed

    def list_speakers(self) -> list[SpeakerProfile]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM speakers ORDER BY name").fetchall()
            voices = self._conn.execute(
                "SELECT speaker_id, space, embedding, sample_count FROM speaker_voices"
                " ORDER BY space"
            ).fetchall()
        by_speaker: dict[str, list] = {}
        for v in voices:
            by_speaker.setdefault(v["speaker_id"], []).append(v)
        return [self._speaker(r, by_speaker.get(r["id"], [])) for r in rows]

    def get_speaker(self, speaker_id: str) -> SpeakerProfile | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM speakers WHERE id=?", (speaker_id,)).fetchone()
            return self._speaker_with_voices(row)

    def get_speaker_by_name(self, name: str) -> SpeakerProfile | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM speakers WHERE name=?", (name,)).fetchone()
            return self._speaker_with_voices(row)

    def _speaker_with_voices(self, row) -> SpeakerProfile | None:
        if row is None:
            return None
        voices = self._conn.execute(
            "SELECT speaker_id, space, embedding, sample_count FROM speaker_voices"
            " WHERE speaker_id=? ORDER BY space",
            (row["id"],),
        ).fetchall()
        return self._speaker(row, voices)

    def upsert_speaker_sample(
        self, name: str, embedding: list[float], space: str = PYANNOTE_SPACE
    ) -> SpeakerProfile:
        """Add one voice sample (made by the embedder of `space`) to `name`, keeping a running
        mean per space."""
        existing = self.get_speaker_by_name(name)
        now = datetime.now().isoformat()
        with self._lock, self._conn:
            if existing is None:
                profile = SpeakerProfile(
                    name=name, voices={space: embedding}, sample_counts={space: 1}
                )
                # speakers.embedding stays for old builds: '[]' never matches there.
                self._conn.execute(
                    "INSERT INTO speakers"
                    "(id, name, embedding, sample_count, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (profile.id, name, "[]", 1, now, now),
                )
                self._conn.execute(
                    "INSERT INTO speaker_voices(speaker_id, space, embedding, sample_count,"
                    " updated_at) VALUES (?,?,?,?,?)",
                    (profile.id, space, json.dumps(embedding), 1, now),
                )
                return profile
            old = existing.voices.get(space)
            n = existing.sample_counts.get(space, 0)
            if old is not None and len(old) == len(embedding):
                mean = [(o * n + v) / (n + 1) for o, v in zip(old, embedding, strict=True)]
            else:
                mean = embedding  # no voice in this space yet, or its model changed: start over
                n = 0
            self._conn.execute(
                "INSERT OR REPLACE INTO speaker_voices(speaker_id, space, embedding, sample_count,"
                " updated_at) VALUES (?,?,?,?,?)",
                (existing.id, space, json.dumps(mean), n + 1, now),
            )
            self._conn.execute("UPDATE speakers SET updated_at=? WHERE id=?", (now, existing.id))
        return self.get_speaker(existing.id)

    def rename_speaker(self, speaker_id: str, name: str) -> SpeakerProfile | None:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE speakers SET name=?, updated_at=? WHERE id=?",
                (name, datetime.now().isoformat(), speaker_id),
            )
        return self.get_speaker(speaker_id) if cur.rowcount else None

    def delete_speaker(self, speaker_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM speakers WHERE id=?", (speaker_id,))
        return cur.rowcount > 0

    @staticmethod
    def _speaker(row, voices=()) -> SpeakerProfile:
        return SpeakerProfile(
            id=row["id"],
            name=row["name"],
            voices={v["space"]: json.loads(v["embedding"]) for v in voices},
            sample_counts={v["space"]: v["sample_count"] for v in voices},
            created_at=_dt(row["created_at"]),
            updated_at=_dt(row["updated_at"]),
        )
