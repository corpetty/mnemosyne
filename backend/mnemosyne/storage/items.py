"""Action items and decisions: ticks, follows and fields written by id or fanned out to
every mention, and the cross-meeting listings.

Mixed into SessionRepository (sqlite.py), which holds the connection, the lock and `_touch`.
"""

from __future__ import annotations

import json
from datetime import datetime

from .. import access
from ..models.session import (
    SummaryData,
)
from .rows import (
    _dt,
    _notes_items,
)


class ItemRows:
    def set_action_item_done(self, session_id: str, idx: int, done: bool) -> bool:
        """Tick an action item done (or not). Anyone who can read the meeting may: someone it
        is shared with ticks off what they were asked to do. False: no such meeting or item."""
        return self._set_action_item_flag(session_id, idx, "done", done)

    def set_action_item_follow(self, session_id: str, idx: int, follow: bool) -> bool:
        """Star an action item (or not), i.e. follow what somebody else was given. Readers may,
        like ticking; the flag is kept with the meeting, not per person."""
        return self._set_action_item_flag(session_id, idx, "follow", follow)

    def _set_action_item_flag(self, session_id: str, idx: int, flag: str, value: bool) -> bool:
        if not self._readable(session_id):
            return False
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT summary_data FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row is None or not row["summary_data"]:
                return False
            data = SummaryData.model_validate_json(row["summary_data"])
            if not 0 <= idx < len(data.action_items):
                return False
            setattr(data.action_items[idx], flag, value)
            self._conn.execute(
                "UPDATE sessions SET summary_data=?, updated_at=? WHERE id=?",
                (data.model_dump_json(), datetime.now().isoformat(), session_id),
            )
            self._touch(session_id)
        self._after_summary(session_id)
        return True

    # By item id (ActionItem.id) rather than list position, for writes that reach several
    # meetings at once (services/task_links.py): positions shift under re-summaries, ids do not.
    _BY_ID_FIELDS = frozenset({"done", "follow", "task_id", "issue_url"})

    _FAN_OUT_FIELDS = frozenset({"done", "follow", "issue_url"})

    def set_action_item_flag_by_id(
        self, session_id: str, item_id: str, flag: str, value: bool
    ) -> bool:
        """`set_action_item_done` / `_follow` by item id: `flag` is "done" or "follow". Read
        access suffices, as for the index-based ones."""
        if flag not in ("done", "follow"):
            raise ValueError(f"Not an action item flag: {flag}")
        return self.set_action_item_fields_by_id(session_id, item_id, **{flag: value})

    def set_action_item_fields_by_id(self, session_id: str, item_id: str, **fields) -> bool:
        """Set `done`, `follow`, `task_id` and/or `issue_url` on the action item with this id.
        `issue_url` needs write access (as creating an issue does, Forbidden/Hidden otherwise);
        the others read access, like ticking: a reader links a task they were given. True
        when the item exists (the meeting is only bumped when a value changed), False for no
        such (visible) meeting or item."""
        bad = set(fields) - self._BY_ID_FIELDS
        if bad:
            raise ValueError(f"Cannot set action item fields: {sorted(bad)}")
        if "issue_url" in fields:
            self._check_write(session_id)
        if not self._readable(session_id):
            return False
        return self._write_item_by_id(session_id, item_id, fields)

    def fan_out_action_item_fields(self, session_id: str, item_id: str, **fields) -> bool:
        """INTERNAL, for services/task_links.py only: the same write WITHOUT any access check,
        so a task's done/follow/issue_url reaches every meeting that mentions it, also on a
        team server where the caller cannot see some of them (it is the same task; the history
        line names who changed it). Only `done`, `follow` and `issue_url`: never text, owner or
        the link itself. Callers must have checked that the caller may change the task."""
        bad = set(fields) - self._FAN_OUT_FIELDS
        if bad:
            raise ValueError(f"Cannot fan out action item fields: {sorted(bad)}")
        return self._write_item_by_id(session_id, item_id, fields)

    def _write_item_by_id(self, session_id: str, item_id: str, fields: dict) -> bool:
        """The summary's action item with this id, else the notes item with it (C14 of
        docs/plans/2026-10-25-phase-11-tasks.md: summary ids are 8 hex, notes ids 16)."""
        if not item_id:
            return False
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT summary_data FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row is None:
                return False
            item = None
            if row["summary_data"]:
                data = SummaryData.model_validate_json(row["summary_data"])
                item = next((a for a in data.action_items if a.id == item_id), None)
            if item is None:
                return self._write_notes_item_locked(session_id, item_id, fields)
            if all(getattr(item, k) == v for k, v in fields.items()):
                return True  # already so: no new version
            for k, v in fields.items():
                setattr(item, k, v)
            self._conn.execute(
                "UPDATE sessions SET summary_data=?, updated_at=? WHERE id=?",
                (data.model_dump_json(), datetime.now().isoformat(), session_id),
            )
            self._touch(session_id)
        self._after_summary(session_id)
        return True

    _NOTES_ITEM_FIELDS = frozenset({"done", "follow", "due", "task_id", "issue_url"})

    def set_notes_item_fields(self, session_id: str, item_id: str, **fields) -> bool:
        """INTERNAL, for services/notes_items.py `write_fields` (which holds the meeting's notes
        lock, so a fold cannot write over it, and puts `done` into the document too): the
        STATE of one notes item, a new version of the meeting (`_touch`, unlike the derived
        `set_notes_items`). No access check. True when the item exists."""
        bad = set(fields) - self._NOTES_ITEM_FIELDS
        if bad:
            raise ValueError(f"Cannot set notes item fields: {sorted(bad)}")
        if not item_id:
            return False
        with self._lock, self._conn:
            return self._write_notes_item_locked(session_id, item_id, fields)

    def _write_notes_item_locked(self, session_id: str, item_id: str, fields: dict) -> bool:
        row = self._conn.execute(
            "SELECT notes_items FROM sessions WHERE id=?", (session_id,)
        ).fetchone()
        if row is None:
            return False
        items = _notes_items(row["notes_items"])
        item = next((a for a in items if a.id == item_id), None)
        if item is None:
            return False
        if all(getattr(item, k) == v for k, v in fields.items()):
            return True  # already so: no new version
        for k, v in fields.items():
            setattr(item, k, v)
        raw = json.dumps([i.model_dump(mode="json") for i in items])
        self._conn.execute(
            "UPDATE sessions SET notes_items=?, updated_at=? WHERE id=?",
            (raw, datetime.now().isoformat(), session_id),
        )
        self._touch(session_id)
        return True

    def set_decision_links(self, session_id: str, changes: dict[str, str]) -> bool:
        """Set (`{decision id: object id}`) or remove (object id "") links in the meeting's
        `summary_data.decision_links`, for services/decision_links.py; the decision texts are
        never touched. Read access suffices (a reader links a decision they were given, as
        with `task_id`). Only decisions the meeting has (by `decision_ids`) get a link. True
        when the meeting exists and is visible (it is only bumped when something changed)."""
        if not self._readable(session_id):
            return False
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT summary_data FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if row is None or not row["summary_data"]:
                return False
            data = SummaryData.model_validate_json(row["summary_data"])
            links = dict(data.decision_links)
            live = set(data.decision_ids)
            for decision_id, object_id in changes.items():
                if object_id and decision_id in live:
                    links[decision_id] = object_id
                else:
                    links.pop(decision_id, None)
            if links == data.decision_links:
                return True
            data.decision_links = links
            self._conn.execute(
                "UPDATE sessions SET summary_data=?, updated_at=? WHERE id=?",
                (data.model_dump_json(), datetime.now().isoformat(), session_id),
            )
            self._touch(session_id)
        self._after_summary(session_id)
        return True

    # ---- action items ----------------------------------------------------

    def list_action_items(self):
        """Every action item of every summarized session, newest meeting first: the summary's
        (idx = position, source "summary"), then those typed in the notes (idx = -(j+1),
        source "notes"; services/notes_items.py), also of meetings without a summary."""
        from ..services.tasks import TaskItem

        visible = self.visible_ids()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, created_at, summary_data, notes_items, owner_id FROM sessions"
                " WHERE summary_data IS NOT NULL OR notes_items NOT IN ('', '[]')"
                " ORDER BY created_at DESC"
            ).fetchall()
        out = []
        for r in rows:
            if visible is not None and r["id"] not in visible:
                continue
            data = (
                SummaryData.model_validate_json(r["summary_data"])
                if r["summary_data"]
                else SummaryData()
            )
            writable = access.can_write(r["owner_id"])
            entries = [(i, a, "summary") for i, a in enumerate(data.action_items)] + [
                (-(j + 1), a, "notes") for j, a in enumerate(_notes_items(r["notes_items"]))
            ]
            for i, a, source in entries:
                out.append(
                    TaskItem(
                        session_id=r["id"],
                        session_name=r["name"],
                        created_at=_dt(r["created_at"]),
                        idx=i,
                        item_id=a.id,
                        source=source,
                        text=a.text,
                        owner=a.owner,
                        done=a.done,
                        issue_url=a.issue_url,
                        due=a.due,
                        follow=a.follow,
                        can_edit=writable,
                    )
                )
        return out

    def action_item_sources(self) -> list[dict]:
        """Every meeting with action items (summarized, or with items typed in its notes),
        newest first, as {id, name, created_at, owner_id, attendees, shared_from, summary_data
        (SummaryData, an empty one for a meeting without a summary), notes_items
        (list[NotesItem])}, NOT filtered by access: for services/task_links.py, which needs
        every mention of a task and filters by `visible_ids()` itself. Same cost as
        `list_action_items`."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, created_at, owner_id, attendees, summary_data, notes_items,"
                " shared_from FROM sessions"
                " WHERE summary_data IS NOT NULL OR notes_items NOT IN ('', '[]')"
                " ORDER BY created_at DESC"
            ).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "created_at": _dt(r["created_at"]),
                "owner_id": r["owner_id"],
                "attendees": json.loads(r["attendees"] or "[]"),
                "shared_from": r["shared_from"],
                "summary_data": (
                    SummaryData.model_validate_json(r["summary_data"])
                    if r["summary_data"]
                    else SummaryData()
                ),
                "notes_items": _notes_items(r["notes_items"]),
            }
            for r in rows
        ]

    def meeting_meta(self):
        """Name, date, attendees, summary and notes items of every session, without transcripts."""
        from ..services.brief import MeetingMeta

        visible = self.visible_ids()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, created_at, attendees, summary, summary_data, notes_items"
                " FROM sessions"
            ).fetchall()
        rows = [r for r in rows if visible is None or r["id"] in visible]
        return [
            MeetingMeta(
                id=r["id"],
                name=r["name"],
                created_at=_dt(r["created_at"]),
                attendees=json.loads(r["attendees"] or "[]"),
                summary=r["summary"] or "",
                summary_data=(
                    SummaryData.model_validate_json(r["summary_data"])
                    if r["summary_data"]
                    else None
                ),
                notes_items=_notes_items(r["notes_items"]),
            )
            for r in rows
        ]
