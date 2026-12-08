# Meeting type playbooks (2026-12-07)

Approved by Corey on 2026-12-07 with the topic copilot board and the virtual microphone card; all
three go out in one release. A meeting type today only changes the summary's style and
instructions (and its Obsidian folder, local-only and auto-record). This turns a type into a
playbook that shapes the meeting before, during and after, so the final summary is more useful.

Types stay settings (`settings.meeting_types`); per-person types on a team host can come later.
Every new field is optional with an empty or neutral default, so saved types keep working and
nothing changes for a meeting until its type uses a new field.

## The model

`MeetingType` (config.py) gains:

| field | default | what it does |
| --- | --- | --- |
| `match_people` | `""` | comma-separated names, emails or `@domain`s; a meeting with such an attendee gets the type |
| `match_series` | `[]` | calendar series ids ("Use for this series" in the picker) |
| `match_organizations` | `""` | comma-separated organization names (services/organizations.py) |
| `agenda_template` | `""` | one agenda point per line, put in when the meeting gets the type and has no agenda |
| `carry_open_items` | `true` | also put the previous series meeting's open action items on that agenda |
| `resources` | `[]` | `[{asset_id, context}]`, attached when the meeting gets the type |
| `sections` | `[]` | `[{key, title, kind, prompt}]`, extra parts of the summary |
| `followup_style` | `""` | instructions for the follow-up draft |
| `series_memory` | `true` | the summary gets the previous series meeting's decisions and open items, and says what changed |
| `watch_for` | `[]` | for the live copilot board; stored, NOT wired yet |
| `board_sections` | `[]` | for the live copilot board; stored, NOT wired yet |
| `preset` | `""` | the preset it was copied from (display only) |

`kind` is `list | per_person | scorecard | text`. `key` is a slug (`[a-z0-9_]`, made from the
title when blank).

`Session.series` (new column `sessions.series`, "" = none): the calendar series of the event the
meeting was recorded during. The calendar gives event uids `UID@start`; the part before the last
`@` is the series. It is set by `_apply_calendar` (recording start) next to the attendees. It does
not travel in library sync or sharing in this version, and is not in the record's sealed meta.

## Recognition

`match_type` checks, in this order, and the first type that matches wins:

1. series: the meeting's `series` is in the type's `match_series`;
2. people: an attendee's name (any case), email, or the email's `@domain` is in `match_people`;
3. organizations: the meeting's organization (`organizations.for_meeting`, by attendees and title)
   is named in `match_organizations`;
4. title: as today, a word or phrase of `match`.

It runs where it runs today (`SessionService._typed`: create and rename; the calendar sets
attendees, emails and series before it renames), only for a meeting without a type. A chosen type
(or "none") is never replaced.

**Suggestion.** A recording of a meeting with no type (`meeting_type == ""`) and at least one
type, with live transcription on, runs a `type_suggest` job (services/type_suggest.py). Once
the recording has run 3 minutes and the live transcript has at least 400 characters, it asks the
default model once, `complete(..., think=False)`, which type it is (or none). Not for a local-only
meeting when the default provider is a cloud one. The answer is kept in memory
(`AppContext.type_suggestions`), published as a `meeting_type_suggestion` event and read with
`GET /api/sessions/{id}/type-suggestion`. The picker shows "This looks like a 1:1. Use that
type?"; it never picks by itself. `POST .../type-suggestion/dismiss` forgets it. The job ends when
the recording does or the meeting gets a type. Setting: `meeting_type_suggest` (default on).

## Before

When a meeting gets a type (recognized or chosen), `meeting_types.apply_playbook`:

- with no agenda yet: the type's `agenda_template` lines, then (with `carry_open_items`) the open
  action items of the previous meeting of the same series ("Open: <text> (<owner>)"), at most 12
  points in all;
- attaches the type's `resources` that still exist, with their context. Per-meeting context comes
  from PR #33 (`session_assets.context`); until that is merged the resource is attached without it.

"The previous meeting of the series" (`previous_in_series`): the newest earlier meeting, visible to
the caller, with the same `series`; for a meeting without a series, the newest earlier one of the
same type whose title matches (brief.py `title_match`). The open items come from brief.py
(`build_brief(..., only={id})`), so a linked task done later is not carried.

## After

**Sections.** The summary JSON gets a `"sections"` key with one entry per section of the type:

```
"sections": {
  "<key>": ["<item>", ...]                                      // list
  "<key>": [{"person": "<name>", "items": ["..."]}]             // per_person
  "<key>": [{"criterion": "...", "score": "...", "note": "..."}] // scorecard
  "<key>": "<markdown>"                                         // text
}
```

parsed into `SummaryData.sections: list[SummarySection]` (`key, title, kind, text, entries[{label,
text, score, items}]`) in the type's order; a section the model left out is kept empty. Map-reduce:
`part_payload` carries each part's sections, the reduce prompt merges them per key, and the
deterministic fallback (`merge_parts`) joins lists, merges people by name, keeps the last part's
score per criterion and joins texts. Shown generically in SummaryView ("Replaced when the summary
is made again") and in the Obsidian note (`## <title>` per section).

First version: sections are not merged by summary_doc.py: a re-summarize replaces them
(`_project` copies `sections` from the new summary). Hand edits of sections are not offered.

Records: `sections` defaults to `[]` and summary_data is sealed with `exclude_defaults`, so the
digest of every existing meeting is unchanged.

**Series memory.** With `series_memory` and a previous series meeting that has a summary, the
summary instructions list that meeting's decisions, open action items and open questions, and the
model is asked for one extra text section, `since_last` ("Since last time"): what was done,
what changed, what is still open.

**Follow-up.** `followup_style` is added to the follow-up draft's system prompt as the type's
instructions.

## Presets

services/meeting_type_presets.py: 1:1, Standup, Customer call, Interview, Retro, Planning, Lecture,
each a full `MeetingType` built on today's summary styles (`client` for the customer call, so its
client facts keep working). `GET /api/meeting-types/presets`. "Add from a preset" in Settings
copies one into the user's types, where it is edited like any other; presets are never applied
directly.

## UI

- Settings → Meeting types: one card per type, collapsed to its name and a "what this type does"
  line; open it for Recognize (title words, people, organizations, series), Before (agenda
  template, carry open items, resources), Summary (style, instructions, sections editor, series
  memory, follow-up style), Elsewhere (Obsidian folder, local only, auto-record). "Add from a
  preset" next to "Add a meeting type".
- The picker in the meeting header: the type, a popover with what the type does, "Use for this
  series" when the meeting has a series, and the suggestion banner.

## Left for later

- `watch_for` / `board_sections` in the live copilot board (after the board lands).
- Section merge with hand edits (summary_doc blocks per entry), section editing.
- `series` in library sync, sharing and records meta.
- Per-person types on a team host.
