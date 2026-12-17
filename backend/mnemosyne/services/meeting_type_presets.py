"""Starter meeting types (docs/plans/2026-12-07-meeting-type-playbooks.md). "Add from a preset"
copies one into the user's types, where it is edited like any other; a preset is never applied to a
meeting directly. Each is built on a summary style of summarization/prompts.py `STYLES` (the
customer call on `client`, so its client facts keep working)."""

from __future__ import annotations

from ..config import MeetingType, TypeSection


def _s(key: str, title: str, kind: str, prompt: str) -> TypeSection:
    return TypeSection(key=key, title=title, kind=kind, prompt=prompt)  # type: ignore[arg-type]


PRESETS: list[MeetingType] = [
    MeetingType(
        name="1:1",
        preset="one_on_one",
        match="1:1, 1-1, one on one, 1on1",
        summary_style="meeting",
        instructions="A one-to-one conversation between two people. Keep the tone personal and "
        "short; note how the other person is doing only as they said it.",
        agenda_template="How are things going?\nPriorities since last time\nBlockers and help "
        "needed\nGrowth and feedback",
        sections=[
            _s("wins", "Wins", "list", "Things that went well, as said."),
            _s("concerns", "Concerns", "list", "Worries, frustrations or risks either raised."),
            _s("feedback", "Feedback", "per_person", "Feedback given, by who gave it."),
        ],
        followup_style="A short private note to the other person: what we agreed and what each "
        "of us does next. Warm, no headings.",
        watch_for=["blockers", "feedback", "career growth"],
    ),
    MeetingType(
        name="Standup",
        preset="standup",
        match="standup, stand-up, daily sync, daily scrum",
        summary_style="standup",
        instructions="Terse. One line per point.",
        sections=[
            _s("updates", "Updates", "per_person", "What each person did and will do next."),
            _s("blockers", "Blockers", "list", "Anything blocking someone, with who is blocked."),
        ],
        followup_style="Chat style: one line per person, then blockers.",
        watch_for=["blockers"],
    ),
    MeetingType(
        name="Customer call",
        preset="customer_call",
        match="customer, client, demo, discovery",
        summary_style="client",
        instructions="Attribute what the customer said to them; keep amounts, dates and names "
        "exactly as said.",
        agenda_template="Their goals and what changed\nOpen questions from last time\nNext steps",
        sections=[
            _s("requests", "Requests", "list", "What the customer asked for or wants changed."),
            _s("objections", "Objections", "list", "Concerns or objections they raised."),
            _s("next_steps", "Next steps", "text", "What happens next on both sides, and when."),
        ],
        followup_style="A clear, friendly email to the customer: thanks, what we heard, what we "
        "agreed, next steps with dates. No internal notes.",
        watch_for=["pricing", "competitors", "deadlines"],
    ),
    MeetingType(
        name="Interview",
        preset="interview",
        match="interview, screen, candidate",
        summary_style="interview",
        instructions="Stay faithful to the interviewee's words; do not judge beyond what was said.",
        local_only=True,
        series_memory=False,
        sections=[
            _s(
                "scorecard",
                "Scorecard",
                "scorecard",
                "Rate what the conversation showed (communication, depth, fit) with a short "
                "reason; leave a criterion out when it did not come up.",
            ),
            _s("quotes", "Key statements", "list", "The interviewee's most telling statements."),
            _s("follow_ups", "Follow-ups", "list", "What to check or ask next time."),
        ],
        followup_style="A short internal note for the hiring team: impressions, open questions, "
        "recommended next step.",
    ),
    MeetingType(
        name="Retro",
        preset="retro",
        match="retro, retrospective, post-mortem, postmortem",
        summary_style="brainstorm",
        agenda_template="What went well\nWhat did not go well\nWhat we change",
        sections=[
            _s("went_well", "Went well", "list", "What people said went well."),
            _s("to_improve", "To improve", "list", "What did not go well or should change."),
            _s("experiments", "We will try", "list", "Changes the team agreed to try."),
        ],
        followup_style="Chat style: the changes we will try, with owners.",
    ),
    MeetingType(
        name="Planning",
        preset="planning",
        match="planning, roadmap, sprint planning, kickoff",
        summary_style="meeting",
        instructions="Focus on scope, priorities, owners and dates.",
        sections=[
            _s("priorities", "Priorities", "list", "What was prioritized, in order."),
            _s("risks", "Risks", "list", "Risks and dependencies raised."),
            _s("out_of_scope", "Out of scope", "list", "What was explicitly left out."),
        ],
        followup_style="An email to everyone involved: the plan, owners and dates, risks.",
        watch_for=["scope changes", "deadlines", "dependencies"],
    ),
    MeetingType(
        name="Lecture",
        preset="lecture",
        match="lecture, talk, seminar, class, webinar",
        summary_style="lecture",
        series_memory=False,
        carry_open_items=False,
        sections=[
            _s("concepts", "Key concepts", "list", "Main concepts, each with a one-line gloss."),
            _s("references", "References", "list", "Books, papers, links and names mentioned."),
            _s("questions", "Questions to explore", "list", "Questions it leaves open."),
        ],
        followup_style="Study notes for myself: the argument in three lines, then what to read.",
    ),
    # For links imported as meetings (services/media_link.py): published media, not a meeting.
    MeetingType(
        name="Podcast episode",
        preset="podcast",
        match="podcast, episode, ep., interview with",
        summary_style="interview",
        instructions="A published podcast episode, not a meeting: nobody here owes anyone an "
        "action item. Say who the host and guests are (from the page when the transcript does "
        "not name them) and what each argued. Action items only for things the listener is "
        "told to do.",
        series_memory=False,
        carry_open_items=False,
        sections=[
            _s("guests", "Who is talking", "list", "Host and guests, with what each brings."),
            _s("takeaways", "Takeaways", "list", "The main points worth remembering."),
            _s("quotes", "Notable quotes", "list", "A few lines worth quoting, as said."),
            _s("references", "Mentioned", "list", "Books, people, products and links mentioned."),
        ],
        followup_style="Notes for myself: what the episode argued in three lines, then what to "
        "look up.",
    ),
    MeetingType(
        name="Video",
        preset="video",
        match="video, explainer, tutorial, walkthrough, review",
        summary_style="lecture",
        instructions="A published video, not a meeting. Summarize what it shows and argues; "
        "action items only for steps the viewer is told to take.",
        series_memory=False,
        carry_open_items=False,
        sections=[
            _s("points", "Main points", "list", "What the video covers, in order."),
            _s("how_to", "Steps shown", "list", "Steps or instructions it walks through, if any."),
            _s("references", "Mentioned", "list", "Tools, papers, people and links mentioned."),
        ],
        followup_style="Notes for myself: what it covered and what to try or read next.",
    ),
]


def presets() -> list[MeetingType]:
    """Fresh copies, so an edit never changes the module's."""
    return [p.model_copy(deep=True) for p in PRESETS]
