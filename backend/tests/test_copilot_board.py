"""The live copilot's board of topics (services/copilot_board.py) and how the copilot keeps it."""

import asyncio
import json
import types

import pytest

from mnemosyne.models.session import CopilotBoard, CopilotNotes, Session
from mnemosyne.models.transcript import TranscriptSegment
from mnemosyne.services import copilot
from mnemosyne.services import copilot_board as cb
from mnemosyne.services.copilot import (
    MIN_NEW_CHARS,
    copilot_hint,
    copilot_runner,
    update_board,
    use_board,
)
from mnemosyne.services.copilot_notes import CHIP
from tests import fake_link

A = f"- {CHIP} "


def _seg(i, text, start=None):
    t = i * 10.0 if start is None else start
    return TranscriptSegment(text=text, speaker="SPEAKER_00", start=t, end=t + 5)


# ---- applying operations -------------------------------------------------------------------


def test_topics_hold_their_items_with_times():
    board = cb.apply_ops(
        None,
        [
            {"op": "topic", "title": "Q1 budget", "at": "12:40"},
            {"op": "point", "text": "Ads spend is 20% over", "at": "13:05"},
            {"op": "decision", "topic": "new", "text": "Freeze new campaigns", "at": "15:30"},
            {"op": "action", "text": "Check with finance", "owner": "Sam", "at": "14:00"},
            {"op": "action", "text": "Draft the memo", "owner": "null"},
            {"op": "question", "text": "Who approves it?", "at": "14:10"},
            {"op": "park", "text": "Hiring plan", "at": "16:02"},
        ],
    )
    [t] = board.threads
    assert (t.id, t.title, t.started_at, board.now) == ("t1", "Q1 budget", 760.0, "t1")
    assert [(p.id, p.text, p.at) for p in t.points] == [("p2", "Ads spend is 20% over", 785.0)]
    assert [d.text for d in t.decisions] == ["Freeze new campaigns"]
    assert [(a.text, a.owner) for a in t.actions] == [
        ("Check with finance", "Sam"),
        ("Draft the memo", None),
    ]
    assert [q.id for q in t.questions] == ["q6"]
    assert [(k.id, k.text) for k in board.parked] == [("k7", "Hiring plan")]


def test_answers_edits_done_and_unknown_ids():
    board = cb.apply_ops(
        None,
        [
            {"op": "topic", "title": "Launch", "at": "00:10"},
            {"op": "question", "text": "Is it Friday?"},
            {"op": "point", "text": "Teh date moved"},
        ],
    )
    board = cb.apply_ops(
        board,
        [
            {"op": "answer", "question": "q2", "text": "Yes, Friday", "at": "01:00"},
            {"op": "answer", "question": "q2", "text": "No"},  # answered already
            {"op": "answer", "question": "p3", "text": "not a question"},
            {"op": "answer", "question": "q99", "text": "nobody asked"},
            {"op": "edit", "id": "p3", "text": "The date moved"},
            {"op": "edit", "id": "x1", "text": "nothing"},
            {"op": "done", "topic": "t1"},
            {"op": "point", "text": ""},  # no text
            {"op": "nonsense", "text": "ignored"},
        ],
    )
    [t] = board.threads
    assert (t.questions[0].answer, t.questions[0].answered_at) == ("Yes, Friday", 60.0)
    assert t.points[0].text == "The date moved"
    assert t.status == "done" and board.now is None


def test_repeats_are_skipped_and_new_topics_are_capped():
    board = cb.apply_ops(None, [{"op": "topic", "title": "Budget"}, {"op": "point", "text": "A"}])
    board = cb.apply_ops(
        board,
        [
            {"op": "point", "text": "a"},  # the same point
            {"op": "topic", "title": "Hiring"},
            {"op": "topic", "title": "Office move"},
            {"op": "topic", "title": "Snacks"},  # a third new topic in one update: not opened
            {"op": "point", "text": "Cheaper chairs"},  # goes to the current topic
            {"op": "topic", "title": "budget"},  # back to an earlier topic: resumed, not new
            {"op": "point", "text": "Spent less"},
        ],
    )
    assert [t.title for t in board.threads] == ["Budget", "Hiring", "Office move"]
    assert [p.text for p in board.threads[0].points] == ["A", "Spent less"]
    assert [p.text for p in board.threads[2].points] == ["Cheaper chairs"]
    assert board.now == "t1"


def test_items_before_any_topic_open_one_and_agenda_links_are_checked():
    board = cb.apply_ops(None, [{"op": "point", "text": "Hello all"}], agenda_size=2)
    assert [t.title for t in board.threads] == ["Opening"]
    board = cb.apply_ops(
        board,
        [
            {"op": "topic", "title": "Roadmap", "agenda": [2, 5, True]},
            {"op": "agenda", "topic": "t1", "points": [1]},
        ],
        agenda_size=2,
    )
    assert [t.agenda for t in board.threads] == [[1], [2]]
    assert cb.project(board)["agenda_covered"] == [1, 2]


def test_parse_ops():
    assert cb.parse_ops('{"ops": [{"op": "point", "text": "x"}, "junk"]}') == [
        {"op": "point", "text": "x"}
    ]
    assert cb.parse_ops('Sure!\n```json\n{"ops": []}\n```') == []
    assert cb.parse_ops('[{"op": "park", "text": "y"}]') == [{"op": "park", "text": "y"}]
    assert cb.parse_ops('{"summary": ["flat notes"]}') is None
    assert cb.parse_ops("no json here") is None


def test_render_shows_ids_and_hides_old_points():
    ops = [{"op": "topic", "title": "Intro", "at": "00:00"}]
    texts = ["Apples are cheap", "Bridge closed", "Candles for dinner", "Dolphins swim"]
    texts += ["Engine repaired", "Forest walk on Sunday"]
    ops += [{"op": "point", "text": t} for t in texts]
    ops += [{"op": "done", "topic": "t1"}, {"op": "topic", "title": "Budget", "at": "05:00"}]
    ops += [{"op": "question", "text": "How much?"}]
    text = cb.render(cb.apply_ops(None, ops), ["Budget review"])
    assert "1. Budget review" in text
    assert "[t1] Intro (done, from 00:00)\n  (6 points)" in text
    assert "[t8] Budget (current, from 05:00)" in text
    assert "open question [q9] How much?" in text
    assert cb.render(None) == "Notes so far: none yet."


def test_the_flat_lists_and_the_summary_hint_come_from_the_board():
    board = cb.apply_ops(
        None,
        [
            {"op": "topic", "title": "Launch", "at": "01:00"},
            {"op": "point", "text": "Date moved"},
            {"op": "decision", "text": "Ship Friday"},
            {"op": "action", "text": "Tell support", "owner": "Ana"},
            {"op": "question", "text": "Press release?"},
            {"op": "question", "text": "Which day?"},
            {"op": "answer", "question": "q6", "text": "Friday"},
        ],
    )
    flat = cb.project(board)
    assert flat["summary"] == ["Launch: Date moved"]
    assert flat["decisions"] == ["Ship Friday"]
    assert [(a.text, a.owner) for a in flat["action_items"]] == [("Tell support", "Ana")]
    assert flat["open_questions"] == ["Press release?"]
    hint = copilot_hint(CopilotNotes(session_id="s", board=board, **flat))
    assert "- [01:00] Launch" in hint
    assert "  - Question: Which day? Answer: Friday" in hint
    assert "  - To do: Tell support (Ana)" in hint


def test_when_the_board_is_used():
    flat = CopilotNotes(session_id="s", lines=12)
    assert use_board(True, "vllm", None)
    assert not use_board(False, "vllm", None)
    assert not use_board(True, "local", None)  # the built-in model is too small
    assert not use_board(True, "vllm", flat)  # a recording's flat notes stay flat
    assert use_board(True, "vllm", CopilotNotes(session_id="s"))  # a new recording
    assert use_board(True, "vllm", CopilotNotes(session_id="s", lines=3, board=CopilotBoard()))


@pytest.mark.anyio
async def test_update_board_sends_the_board_and_only_new_lines():
    calls = []

    async def complete(system, user):
        calls.append((system, user))
        return json.dumps({"ops": [{"op": "point", "text": f"call {len(calls)}"}]})

    segs = [_seg(0, "first line"), _seg(1, "second line")]
    one = await update_board(complete, None, "s", segs[:1])
    assert one.lines == 1 and [p.text for p in one.board.threads[0].points] == ["call 1"]
    two = await update_board(complete, one, "s", segs)
    assert "first line" not in calls[1][1] and "second line" in calls[1][1]
    assert "point [p2] call 1" in calls[1][1]
    assert [p.text for p in two.board.threads[0].points] == ["call 1", "call 2"]

    async def garbled(system, user):
        return "I cannot do that"

    assert await update_board(garbled, two, "s", [*segs, _seg(2, "x")]) is None


# ---- the runner ----------------------------------------------------------------------------


class FakeLive:
    def __init__(self):
        self.committed: list[TranscriptSegment] = []


async def _until(check, rounds: int = 300):
    for _ in range(rounds):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


def _job():
    from mnemosyne.jobs import JobContext

    events = []
    job_ctx = JobContext.__new__(JobContext)
    job_ctx.update = lambda *a, **k: None
    job_ctx.emit = events.append
    return job_ctx, events


@pytest.mark.anyio
async def test_the_board_goes_into_the_notes_topic_by_topic(
    ctx, fake_provider, tmp_path, monkeypatch
):
    fake_link.install(tmp_path, monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(copilot, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    sid = ctx.repo.save(Session(name="live", notes="Mine\n")).id
    ctx.settings.default_provider = "fake"
    fake_provider.reply = json.dumps(
        {
            "ops": [
                {"op": "topic", "title": "Budget", "at": "00:00"},
                {"op": "point", "text": "Ads are over"},
                {"op": "question", "text": "Who approves?"},
            ]
        }
    )
    live = FakeLive()
    ctx.live[sid] = live
    job_ctx, events = _job()
    task = asyncio.create_task(copilot_runner(ctx, sid, tick=0.01)(job_ctx))
    live.committed.append(_seg(0, "y" * MIN_NEW_CHARS))
    await _until(lambda: len(events) == 1)
    assert ctx.repo.get(sid).notes == (
        f"Mine\n## Copilot\n### Budget\n{A}Ads are over\n{A}Question: Who approves?\n"
    )
    assert events[0]["notes"]["board"]["threads"][0]["title"] == "Budget"

    # A second topic, then the first one again: its new lines go under it, not at the end.
    fake_provider.reply = json.dumps(
        {"ops": [{"op": "topic", "title": "Hiring"}, {"op": "point", "text": "Two roles open"}]}
    )
    live.committed.append(_seg(1, "more"))
    clock[0] += 1000
    await _until(lambda: len(events) == 2)
    fake_provider.reply = json.dumps(
        {
            "ops": [
                {"op": "decision", "topic": "t1", "text": "Freeze campaigns"},
                {"op": "answer", "question": "q3", "text": "Dana"},
                {"op": "park", "text": "Office move"},
            ]
        }
    )
    live.committed.append(_seg(2, "more"))
    clock[0] += 1000
    await _until(lambda: len(events) == 3)
    assert ctx.repo.get(sid).notes == (
        "Mine\n## Copilot\n### Budget\n"
        f"{A}Ads are over\n{A}Question: Who approves?\n"
        f"{A}Decided: Freeze campaigns\n{A}Answered: Who approves?: Dana\n"
        f"### Hiring\n{A}Two roles open\n"
        f"### Parked\n{A}Office move\n"
    )
    stored = ctx.repo.get(sid).copilot_notes
    assert stored.board is not None and stored.decisions == ["Freeze campaigns"]
    assert stored.open_questions == []
    task.cancel()
    assert (await task)["updates"] == 3


@pytest.mark.anyio
async def test_unreadable_board_replies_fall_back_to_the_flat_notes(
    ctx, fake_provider, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(copilot, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    sid = ctx.repo.save(Session(name="live")).id
    ctx.settings.default_provider = "fake"
    fake_provider.reply = json.dumps({"summary": ["flat notes"]})  # no "ops"
    live = FakeLive()
    ctx.live[sid] = live
    job_ctx, events = _job()
    task = asyncio.create_task(copilot_runner(ctx, sid, tick=0.01)(job_ctx))
    for i in range(3):
        live.committed.append(_seg(i, "y" * MIN_NEW_CHARS))
        clock[0] += 1000
        await asyncio.sleep(0.05)
    await _until(lambda: len(events) >= 1)
    systems = [c["system_prompt"] for c in fake_provider.calls]
    assert ["organised by topic" in s for s in systems[:3]] == [True, True, False]
    notes = ctx.copilot_notes[sid]
    assert notes.board is None and notes.summary == ["flat notes"]
    task.cancel()
    await task


# ---- the meeting type's board sections and watch-for ----------------------------------------


def test_points_go_into_the_types_sections_only():
    board = cb.apply_ops(
        None,
        [
            {"op": "topic", "title": "Ana", "at": "00:10"},
            {"op": "point", "text": "Login is blocked on review", "section": "blockers"},
            {"op": "point", "text": "Wrote the runbook", "section": "Yesterday"},
            {"op": "point", "text": "Lunch was good", "section": "Gossip"},  # not a section
            {"op": "decision", "text": "Ship Friday", "section": "Blockers"},  # points only
        ],
        sections=["Yesterday", "Today", "Blockers"],
    )
    t = board.threads[0]
    assert [(p.text, p.section) for p in t.points] == [
        ("Login is blocked on review", "Blockers"),
        ("Wrote the runbook", "Yesterday"),
        ("Lunch was good", ""),
    ]
    assert t.decisions[0].section == ""
    assert "point [p2] (Blockers) Login is blocked on review" in cb.render(board)
    assert ("summary", "Blockers: Login is blocked on review", None, "t1") in cb.note_items(board)
    assert "  - Blockers: Login is blocked on review" in cb.hint(board)
    system = cb.system_prompt(None, ["Yesterday", "Today", "Blockers"])
    assert '"Yesterday", "Today", "Blockers"' in system and '"seen"' not in system


def test_watch_for_is_seeded_once_and_marked_when_it_comes_up():
    board = cb.seed_watch(None, ["pricing", " Deadlines ", "pricing", ""])
    assert [(w.id, w.text) for w in board.watch] == [("w1", "pricing"), ("w2", "Deadlines")]
    assert cb.seed_watch(board, ["Pricing", "deadlines"]) is board  # nothing new
    assert "[w1] pricing (not yet)" in cb.render(board)
    assert '"seen"' in cb.system_prompt(None, watch=True)
    board = cb.apply_ops(
        board,
        [
            {"op": "topic", "title": "Renewal", "at": "02:00"},
            {"op": "seen", "watch": "w1", "text": "They want 10% off", "at": "03:15"},
            {"op": "seen", "watch": "w1", "text": "Again", "at": "09:00"},  # first time only
            {"op": "seen", "watch": "w9", "text": "Unknown"},
        ],
    )
    w1, w2 = board.watch
    assert (w1.seen_at, w1.note, w1.thread) == (195.0, "They want 10% off", board.threads[0].id)
    assert w2.seen_at is None
    assert "[w1] pricing (came up at 03:15)" in cb.render(board)
    # Only what came up goes into the notes (a notes line is written once).
    assert cb.note_items(board)[-2:] == [
        ("topic", "Watch for", None, "watch"),
        ("summary", "pricing (came up at 03:15): They want 10% off", None, "watch"),
    ]
    hint = cb.hint(board)
    assert "pricing (came up at 03:15): They want 10% off" in hint
    assert "Deadlines (never came up)" in hint
    # A type changed during the meeting adds its subjects; seen ones stay seen.
    more = cb.seed_watch(board, ["deadlines", "competitors"])
    assert [w.text for w in more.watch] == ["pricing", "Deadlines", "competitors"]
    assert more.watch[0].seen_at == 195.0 and more.watch[2].id != more.watch[1].id


@pytest.mark.anyio
async def test_update_board_takes_the_types_sections_and_watch_for():
    calls = []

    async def complete(system, user):
        calls.append((system, user))
        return json.dumps(
            {
                "ops": [
                    {"op": "point", "text": "Budget is tight", "section": "risks"},
                    {"op": "seen", "watch": "w1", "text": "Budget is tight", "at": "00:00"},
                ]
            }
        )

    got = await update_board(
        complete, None, "s", [_seg(0, "budget is tight")], None, ["Risks"], ["budget"]
    )
    system, user = calls[0]
    assert '"Risks"' in system and '"seen"' in system and "[w1] budget (not yet)" in user
    assert got.board.threads[0].points[0].section == "Risks"
    assert got.board.watch[0].seen_at == 0.0


@pytest.mark.anyio
async def test_the_runner_uses_the_meetings_type(ctx, fake_provider, monkeypatch):
    from mnemosyne.config import MeetingType

    clock = [1000.0]
    monkeypatch.setattr(copilot, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    ctx.settings.meeting_types = [
        MeetingType(name="Standup", board_sections=["Blockers"], watch_for=["release date"])
    ]
    sid = ctx.repo.save(Session(name="live", meeting_type="Standup")).id
    ctx.settings.default_provider = "fake"
    fake_provider.reply = json.dumps({"ops": []})
    live = FakeLive()
    ctx.live[sid] = live
    job_ctx, _ = _job()
    task = asyncio.create_task(copilot_runner(ctx, sid, tick=0.01)(job_ctx))
    live.committed.append(_seg(0, "y" * MIN_NEW_CHARS))
    clock[0] += 1000
    await _until(lambda: fake_provider.calls)
    call = fake_provider.calls[0]
    assert '"Blockers"' in call["system_prompt"] and "[w1] release date (not yet)" in str(call)
    await _until(lambda: sid in ctx.copilot_notes)
    assert [w.text for w in ctx.copilot_notes[sid].board.watch] == ["release date"]
    task.cancel()
    await task
