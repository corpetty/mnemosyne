# Copilot board, meeting playbooks, virtual mic settings (proposal, 2026-12-07)

Three quality-of-life changes to weigh before the next release. Nothing here is built. Each part
says what is there today, what it would become, the data and code it touches, and what is open.

## 1. The copilot as a board, not a stream

### Today

`services/copilot.py` asks the default LLM every `copilot_interval_seconds` (180) to rewrite four
flat lists (`summary`, `decisions`, `action_items`, `open_questions`) from the previous JSON and
the new lines. The panel shows the four lists; `services/copilot_notes.py` appends each new item
once under `## Copilot` in the notes. So:

- The summary bullets are rewritten wholesale each round: they churn, and nothing says when
  something was said.
- Nothing groups points by subject. A 60-minute meeting gives a long undifferentiated list.
- A question that gets answered just disappears; the answer is not kept.
- The notes' Copilot section is an append-only stream in arrival order.

### Proposal: threads, updated by operations

The copilot keeps a **board**: the meeting as a list of topics (threads) in time order, each
with its own points, decisions, action items and questions, plus what is being discussed now.

```
CopilotBoard
  now: thread id | null          what is being discussed right now
  threads: [Thread]
    id "t3", title, started_at, ended_at, status active|done|parked, agenda: [n]
    points:    [{id, text, at}]
    decisions: [{id, text, at}]
    actions:   [{id, text, owner, at}]
    questions: [{id, text, at, answer?, answered_at?}]
  parked: [{id, text, at}]       raised and set aside ("take it offline")
```

The model no longer rewrites the notes. It answers with **operations** on ids it was shown:

```json
{"ops": [
  {"op": "thread", "title": "Q1 budget", "at": "12:40"},
  {"op": "point", "thread": "t3", "text": "Ads spend is 20% over", "at": "13:05"},
  {"op": "answer", "question": "q2", "text": "Sam will check with finance", "at": "14:10"},
  {"op": "decide", "thread": "t3", "text": "Freeze new campaigns until March", "at": "15:30"},
  {"op": "park", "text": "Hiring plan", "at": "16:02"},
  {"op": "edit", "id": "p7", "text": "..."}
]}
```

The server applies them, gives ids, and drops ops naming unknown ids. Why ops:

- The output is small whatever the meeting length, so updates stay fast. The prompt carries the
  board compactly (titles plus the last few points of the active threads, not everything).
- Nothing churns. Each item has a time (the `at` of the lines it came from), so the panel and
  notes link to the transcript.
- An answered question keeps its answer.
- Small models (built-in Qwen, provider `local`) may not manage ops reliably. Fallback: the
  current full-rewrite prompt, mapped onto a single thread and matched to earlier items with
  `same_item`. Choose per provider, or after one unreadable reply.

`CopilotNotes` keeps its current fields as a *projection* of the board (every decision, action
and question flattened). Then `copilot_hint`, `add_live_todos`, the copilot Ask and older peers
keep working, and the board is a new optional field (`CopilotNotes.board`).

### Panel

- **Now**: the current topic and how long it has run, in one line ("Q1 budget, 6 min").
- **Timeline**: topics as collapsible cards with their start times and agenda ticks; the active
  one is open. Points sit inside their topic.
- **Rail**: Decisions, To do, Open questions, Parked, gathered across topics; each item has a
  time chip. Answered questions move to the topic with their answer.
- Agenda: a topic linked to agenda point n ticks it (replaces `agenda_covered` guessing).
  Optional nudge near the planned end: "10 min left, 2 agenda points not touched".
- "Catch me up": a button that shows what was added since the panel was last looked at (no LLM
  call, just the board's items after a time).

### In the notes

Under `## Copilot`, each topic gets a `### <title>` line with its items below it, instead of
one stream. Lines are still added once and never rewritten (refs `cp:<n>`; topic headings get
`cpt:<id>`). A topic's late item goes under its heading, not at the end. That needs an insert
after the topic's last `cp:` line, which `notes_sections` can place (no new notes-core op). The
Copilot chip stays.

### Final summary

The board is a better hint than four lists: topics with times become chapter candidates, and
decisions and actions arrive with their `at`. `copilot_hint` sends the board compactly. The
final summary still decides; the transcript wins.

### Cost and risk

- One prompt and parser, panel rework, notes placement. Tests on the board's op application
  (pure), the fallback, and the notes placement; e2e with demo mode replying ops.
- Risk: models invent ids or open a new thread for every remark. Mitigations: show ids in the
  prompt; cap new threads per update (2); merge a new thread into the active one when its title
  is `same_item`-close.
- Needs a test on Corey's vLLM Qwen and on the built-in model before it becomes the default.

## 2. Meeting types become playbooks

### Today

`MeetingType` (config.py): name, title words (`match`), summary style, extra instructions,
Obsidian folder, local only, auto record. A type is matched from title words only and shapes
only the summary's style and instructions. The brief (`services/brief.py`) finds "meetings like
this one" by title and attendees, not by type.

### Proposal: a type covers before, during and after

A type says what the meeting is for, and every stage uses that.

**Recognized better.** Match on title words *or* attendees (a person, an email domain like
`@client.com`) *or* the calendar series (a recurring event's UID: calendar_service.py gives `UID@start`, the part before `@` names the series) *or* an organization. When
nothing matches, optionally the copilot suggests a type after about 3 minutes of transcript
("This looks like a 1:1. Use that type?"). It only suggests and never picks; local model only
when the meeting is local only.

**Before.**
- An agenda template filled in when the meeting is created from the calendar, plus the open
  items from the last meeting of the same series (the brief already finds them).
- Standing resources attached automatically (a team's roadmap doc, the client's account page),
  each with its context (this builds on PR #33's per-meeting context).
- Consent, auto record and local only as today.

**During.**
- **Board sections** for the copilot (part 1): a standup's board is per person (yesterday /
  today / blockers); an interview's is per competency; a customer call adds Risks and Next steps.
- **Watch for**: things the copilot flags when they come up or when they have not by a point in
  the meeting (sales: budget, timeline, decision maker; interview: each competency asked about).

**After.**
- **Summary sections** defined by the type, on top of the standard fields: e.g. retro "Went
  well / Didn't / Try next"; interview "Scorecard: competency, rating, evidence with times";
  customer "Next steps, Risks, What they care about" (today's `client_facts` becomes one such
  section).
- Follow-up template (an email to the client, a Slack recap), and destinations: Obsidian folder
  (today), tracker project for its action items, chat channel.
- **Series memory**: the summary of meeting N gets the decisions and open items of meeting N-1
  of the same series, and says what changed ("Last week's blocker on login is resolved").

### Data

```
MeetingType (added fields, all optional so today's types keep working)
  match_people: list[str]        names or emails; "@domain" for a domain
  match_series: list[str]        calendar series UIDs (set from "Use for this series")
  agenda_template: list[str]
  resources: list[{asset_id, context}]
  sections: list[{key, title, kind: list|per_person|scorecard|text, prompt}]
  watch_for: list[str]
  followup_style: str
  series_memory: bool = True
```

`SummaryData.sections: dict[key, SectionValue]`, rendered generically in SummaryView and the
Obsidian note. Records: a new field is left out of the seal while empty (`exclude_defaults`),
so existing digests do not move. The summary document merge (`summary_doc.py`) treats each
section as a block: list items get ids like decisions; a text section merges like the body.
That merge is the biggest cost in this part. A first version could keep sections out of the
merge (replace on re-summarize) and say so in the UI.

### Presets

Ship editable starters, not fixed types: 1:1, Standup, Customer call, Interview, Retro,
Planning, Lecture. "Add from a preset" copies one into the user's types. Today's summary styles
(`standup`, `interview`, `client`, ...) become the presets' defaults, so nothing that exists is
lost.

### Where types live

Types are settings today. They do not travel with library sync, and on a team server they are
the host's. Options: (a) keep them as settings and sync them between Corey's own computers like
other personal settings; (b) make them per person (`user_prefs`) on a team host. Recommendation:
(a) now, (b) when a team asks.

### UI

A "Meeting types" page (in Settings or its own view) with an editor per type and a preview
("what this type does": board sections, summary sections, watch for). The per-meeting picker
shows the type's effect in one line and offers "Use for this series".

## 3. Virtual microphone settings

### Today

The echo-cancelled (and optionally denoised) microphone that other apps use, "Mnemosyne: mic
(echo cancelled)" or "(clean)", is managed only in `DeviceSelector.svelte` on the Recording tab:
the echo-cancellation toggle, the mic it listens to and the noise level. The backend already
remembers `echo_cancel`, `echo_cancel_mic` and `noise_suppression*` and starts it again at
startup (`AppContext`), and `GET/POST /api/audio/echo-cancel` exists. So this is mostly UI.

### Proposal

A **Virtual microphone** card in Settings > Recording (also reachable from the tray):

- On/off and status: running, the source name to pick in Zoom/Meet ("Mnemosyne: mic (clean)"),
  which real mic it listens to, and whether noise suppression is on (or failed and fell back to
  the plain copy, which `EchoCancelManager._watch` already knows).
- Mic picker (the same list `aecMics` builds), noise level (Remove / Turn down / Off).
- A live level meter of the virtual source, so you can check it before a call without
  recording (audio/levels.py `sample_level` meters any device; no playback, per the no-test-audio rule).
- "Make it the default microphone": `wpctl set-default` on the virtual source while it runs,
  and the previous default restored when it stops. This changes a system setting, so it is off
  unless the person turns it on.
- Keep it running with the window closed (close to tray already keeps the backend). If the app
  quits, the source goes away; say so on the card.
- Tray: "Virtual mic: on/off". CLI `mnemosyne --mic on|off` like `--toggle`.
- Mac: no virtual source (voice processing applies only to our own recordings). The card says
  that and shows the voice-processing switch only.

The device selector keeps a one-line status with a link to the card instead of the full
controls. Small: one component, a tray item, a `--mic` flag, and the default-source option
(backend: a `default_source` setting and the `wpctl` calls in echo_cancel.py).

## Suggested order

1. Virtual microphone card: small, self-contained, could go into the coming release.
2. Copilot board with the fallback, behind a setting (`copilot_board`), default on after testing
   on vLLM Qwen and the built-in model.
3. Meeting types: recognition by people and series, presets, summary sections (no merge first).
4. Type-driven board sections, watch for, series memory.

## Decisions (Corey, 2026-12-07)

- All three go into the next release (with PR #33's resource context).
- The copilot board is still written into the notes, as topic headings under `## Copilot`.
- Type suggestion from the transcript: yes, cloud models allowed (never for local-only meetings).
- "Make it the default microphone": yes, off by default.
