"""Application settings.

Precedence, highest first:
1. Environment variables (including backend/.env, loaded below).
2. The user config file (TOML) at MNEMOSYNE_CONFIG_FILE or
   $XDG_CONFIG_HOME/mnemosyne/config.toml.
3. Defaults.

The Settings UI writes the config file. Anything also set in the environment
keeps winning until it is removed from the environment; `env_overrides()`
tells the UI which fields are in that state.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import tomli_w
from dotenv import load_dotenv
from pydantic import AliasChoices, BaseModel, Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

logger = logging.getLogger(__name__)


def backend_dir() -> Path:
    """The directory holding pyproject.toml and .env (backend/ in a checkout)."""
    return Path(__file__).resolve().parents[1]


# Load backend/.env so its variables are visible to the env settings source.
load_dotenv(backend_dir() / ".env")

_LANGUAGE_ENV = "MNEMOSYNE_LANGUAGE"


def default_data_dir() -> Path:
    return backend_dir().parent / "data"


def config_file_path() -> Path:
    override = os.environ.get("MNEMOSYNE_CONFIG_FILE")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "mnemosyne" / "config.toml"


SECRET_FIELDS = frozenset(
    {
        "hf_token",
        "openai_api_key",
        "anthropic_api_key",
        "remote_stt_api_key",
        "api_token",
        "calendar_ics_url",
        "github_token",
        "linear_api_key",
        "jira_api_token",
        "hubspot_token",
        "slack_webhook_url",
        "matrix_access_token",
        "publish_host_token",
        "notion_token",
        "google_client_secret",
        "google_refresh_token",
    }
)


class TypeResource(BaseModel):
    """A resource (services/assets.py) a meeting type attaches, with what it is for."""

    asset_id: str
    context: str = ""


class TypeSection(BaseModel):
    """An extra part of the summary a meeting type asks for (summarization/prompts.py)."""

    key: str = ""  # [a-z0-9_]; "" = made from the title
    title: str
    kind: Literal["list", "per_person", "scorecard", "text"] = "list"
    prompt: str = ""  # what goes in it


class ExportTemplate(BaseModel):
    """A person's own layout for exporting a meeting (services/export_templates.py): Jinja2 in its
    sandbox over the meeting's fields and its rendered parts."""

    id: str
    name: str
    body: str = ""
    extension: Literal["md", "txt"] = "md"


class MeetingType(BaseModel):
    """A kind of meeting and its playbook (services/meeting_types.py, docs/plans/
    2026-12-07-meeting-type-playbooks.md): how it is recognized, what it prepares and what its
    summary holds. Every field but the name is optional."""

    name: str
    match: str = ""  # comma-separated words or phrases found in the title, any case
    summary_style: str = ""  # "" = the default style
    instructions: str = ""  # added to the summary instructions
    obsidian_folder: str = ""  # "" = obsidian_subfolder
    local_only: bool = False  # never sent to a cloud model
    auto_record: bool = False  # start recording when such a calendar meeting begins
    # Recognition besides the title: attendees (names, emails, "@domain", comma-separated),
    # calendar series ids (Session.series) and organization names (comma-separated).
    match_people: str = ""
    match_series: list[str] = Field(default_factory=list)
    match_organizations: str = ""
    # Before: agenda points (one per line) for a meeting without an agenda, plus the open action
    # items of the previous meeting of its series; resources attached.
    agenda_template: str = ""
    carry_open_items: bool = True
    resources: list[TypeResource] = Field(default_factory=list)
    # After: extra summary sections, the follow-up draft's style, and the previous series
    # meeting's decisions and open items given to the summary ("Since last time").
    sections: list[TypeSection] = Field(default_factory=list)
    followup_style: str = ""
    series_memory: bool = True
    # For the live copilot board (services/copilot_board.py): sections its points are sorted
    # into, and subjects it marks when they first come up.
    watch_for: list[str] = Field(default_factory=list)
    board_sections: list[str] = Field(default_factory=list)
    preset: str = ""  # the preset it was copied from (services/meeting_type_presets.py)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Paths
    data_dir: Path = Field(
        default_factory=default_data_dir,
        validation_alias=AliasChoices("MNEMOSYNE_DATA_DIR", "data_dir"),
    )

    # Bumped by load_settings() after migrating an older config file (0 = before 0.8.0).
    config_version: int = 0

    # Transcription pipeline
    # The first-run setup wizard has been completed or skipped.
    setup_complete: bool = False
    # The desktop app installs GPU support (the gpu extra, ~7 GB) in the background on NVIDIA
    # machines: "auto", or "off" when setup or Settings said not now.
    gpu_support: str = "auto"

    # auto: WhisperX with a working GPU, else Parakeet (registry.resolve_transcriber).
    transcriber: str = "auto"  # auto | whisperx | parakeet | phonon | remote
    # auto: Nemotron with a GPU, else pyannote (with its token), else ONNX on the CPU.
    diarizer: str = "auto"  # auto | nemotron | pyannote | onnx | none (registry.resolve_diarizer)
    language: str = ""  # blank = auto-detect
    min_speakers: int | None = None
    max_speakers: int | None = 10
    auto_transcribe: bool = True
    # Names and jargon, one per line; "wrong -> right" lines are applied as corrections.
    glossary: str = ""
    # Also let the LLM fix misheard glossary terms after transcription (default provider).
    glossary_llm_correct: bool = False
    # Renamed or merged topics (services/topics.py rename_topic): a topic's words, lowercased,
    # -> the name to use. New summaries go through it, so a rename outlasts a re-summarize.
    topic_aliases: dict[str, str] = Field(default_factory=dict)
    auto_summarize: bool = False  # queue a summary after each transcription
    auto_name_sessions: bool = True  # rename untitled sessions from the summary title
    # When mic and system audio are captured separately, the mic file is
    # labelled with this name instead of being diarized.
    local_speaker_name: str = "Me"
    # PipeWire WebRTC echo cancellation (virtual "echo cancelled" mic source).
    # Encryption at rest (services/encryption.py): the database and audio files, key in the
    # system keyring. encryption_check tells the right key from a wrong one.
    encrypt_at_rest: bool = False
    encryption_check: str = ""
    echo_cancel: bool = False
    # Microphone (PipeWire node.name) the echo canceller captures from; blank = default source.
    echo_cancel_mic: str = ""
    # DeepFilterNet behind the echo canceller (audio/noise_suppression.py), and how far it turns
    # noise down in dB (its attenuation limit; 100 removes it).
    noise_suppression: bool = False
    noise_suppression_db: int = 100
    # Our own recordings of that mic take the echo-cancelled audio from BEFORE DeepFilterNet
    # unless this is on: on AMI it never lowered Phonon's WER and often raised it (quiet speech
    # cut, noise-only frames zeroed). Other apps (calls) get the denoised mic either way.
    noise_suppression_record: bool = False
    # While the echo-cancelled mic runs it is PipeWire's default source ("make it the default
    # microphone"); the default from before comes back when it stops (audio/echo_cancel.py).
    virtual_mic_default: bool = False
    # Drop mic segments that repeat what came out of the speakers (no headphones).
    echo_dedup: bool = True
    echo_similarity: float = 0.8
    # Drop mic lines Silero hears no speech in: keyboard clicks and silence that Phonon-2 (no VAD)
    # turns into "Yeah." (transcription/speech_gate.py).
    mic_speech_gate: bool = True
    # Voice profiles: auto-label diarized speakers whose embedding matches a
    # known speaker with cosine similarity >= this.
    auto_label_speakers: bool = True
    speaker_match_threshold: float = 0.6
    remote_speaker_name: str = "Remote"  # live label for the system channel
    per_source_transcription: bool = True

    # Live transcription while recording (provisional; replaced by the final job)
    live_transcription: bool = True
    # auto (Phonon-2 for English when installed, else Parakeet) | parakeet | whisperx | phonon
    # | remote
    live_transcriber: str = "auto"
    live_interval_seconds: float = 5.0
    # Label live lines by voice (needs a diarizer and the pyannote embedding model).
    live_diarization: bool = True
    # Correct live speaker labels by re-diarizing the recording so far every
    # live_rediarize_seconds with the final diarizer: auto = when that is Nemotron (fast on a
    # GPU), nemotron = always try, off = voice-embedding clustering only.
    live_rediarize: str = "auto"  # auto | nemotron | off
    live_rediarize_seconds: float = 30.0
    # Where live speaker labels come from: streaming = Nemotron streaming (NVIDIA GPU; the
    # same speaker keeps the same label from the start, about a second behind the audio),
    # clustering = voice embeddings + online clustering, corrected by live_rediarize;
    # auto = streaming when Nemotron can run on CUDA, else clustering.
    live_diarizer: str = "auto"  # auto | streaming | clustering
    # CPU threads for the live transcriber (Parakeet/ONNX). It re-runs every few seconds for
    # the whole recording; all cores would starve the desktop.
    live_threads: int = 2
    # Live audio quieter than this (dBFS) is not sent to the transcriber at all.
    live_silence_db: float = -55.0
    # Transcribe less often (up to 4x the interval) while the live transcript falls behind
    # or the CPU is busy, instead of competing with the desktop.
    live_adaptive: bool = True
    # Live copilot: running notes (summary, decisions, action items, open questions) from
    # the live transcript while recording, refreshed at most this often, using the default
    # model. Needs the live transcript.
    copilot: bool = True
    copilot_interval_seconds: int = 180
    # The notes as a board of topics, updated by operations (services/copilot_board.py); off,
    # or with the built-in model (too small for it), the flat lists as before.
    copilot_board: bool = True
    # Each new point, decision, action item or question of the copilot is added once as a line
    # under a Copilot heading at the end of the meeting's live notes (services/copilot_notes.py).
    copilot_to_notes: bool = True

    # Alert (toast + desktop notification) when one of these comma-separated words is
    # heard in the live transcript from anyone but your own mic. Usually your name.
    mention_keywords: str = ""
    live_speaker_threshold: float = 0.45

    # whisperx transcriber
    hf_token: str = ""
    whisper_model_size: str = "medium.en"
    whisper_compute_type: str = "float16"
    whisper_batch_size: int = 8
    whisper_vad: str = "silero"  # silero | pyannote

    # parakeet transcriber (ONNX Runtime, no torch)
    parakeet_model: str = "nemo-parakeet-tdt-0.6b-v3"
    # "int8" (default: 4x smaller, single file) or "" (fp32, external-data file)
    parakeet_quantization: str = "int8"
    onnx_provider: str = "cpu"  # cpu | cuda

    # remote transcriber: any OpenAI-compatible /audio/transcriptions server
    # Phonon-2 (transcribers/phonon.py, English only): the `phonon` program from Fermion's
    # fermion-research package; blank finds it on PATH.
    phonon_command: str = ""
    remote_stt_url: str = ""  # e.g. http://127.0.0.1:8484/v1
    remote_stt_model: str = "whisper-1"
    remote_stt_api_key: str = ""
    # Final transcriptions on another of your computers paired for library sync, with its
    # engine and GPU: its sync id (services/peer_compute.py), blank = this computer. Live
    # transcription while recording stays here.
    transcribe_on: str = ""
    # When that computer cannot be reached, or fails, transcribe here instead (off: the job fails).
    transcribe_on_fallback: bool = True

    # pyannote diarizer; its embedding model also serves voice profiles under nemotron
    diarization_model: str = "pyannote/speaker-diarization-community-1"

    # LLM providers
    ollama_url: str = "http://localhost:11434"
    vllm_url: str = "http://localhost:8000"
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    default_provider: str = "ollama"
    default_model: str = ""
    # OpenAI and Anthropic may be used at all. Off: those providers are not even created, so no
    # setting, meeting type or request can send a meeting to them (a team server that promises
    # meetings stay on it).
    cloud_models: bool = True
    # Before sending anything to a cloud provider (openai, anthropic), replace emails, phone
    # numbers, ID, account and card numbers and the names of people in your meetings with
    # placeholders, and put them back in the reply.
    cloud_redaction: bool = False
    # Social Security, account, routing and card numbers and dates of birth said in a meeting
    # are written as [SSN], [account ••1234] etc. in Markdown and Obsidian exports.
    redact_exports: bool = True
    # ... and in the saved transcript itself, right after transcription (the audio is kept
    # as it is). Summaries, search and everything else then only ever see the markers.
    redact_stored_transcripts: bool = False

    # Server mode: when set, every /api request and the WebSocket must carry it
    # (Authorization: Bearer <token>, or ?token=). /health stays open.
    api_token: str = ""
    # Team mode: this backend is a team server, used by several people from their browsers
    # (docs/team-server.md): everyone signs in and has their own meetings (access.py).
    team_mode: bool = False
    # A team from this desktop install (services/team_host.py): a second listener on the local
    # network, HTTPS with a certificate made for this machine, on team_port. team_owner_id is the
    # person at this computer, whose requests on 127.0.0.1 need no token.
    share_on_network: bool = False
    team_port: int = 8443
    team_owner_id: str = ""
    # Quitting the app leaves the backend serving the team (api/app_watch.py, /health).
    keep_sharing_after_quit: bool = False
    # Stay awake all the time it is shared, not only while recording (services/awake.py).
    keep_awake_while_sharing: bool = False
    # Serve the Tailscale name with a real certificate from `tailscale cert` (no browser warning).
    team_tailscale_cert: bool = False
    # On a team server, share a meeting with the team members invited to it (their calendar
    # email matches theirs), so everyone in the meeting can read it (services/sharing.py).
    share_with_invitees: bool = True
    # Serve the web app from this folder (the `build/` of `pnpm build`), so browsers need
    # nothing installed. Blank: only the desktop app's own copy of the UI.
    web_dir: str = ""
    # Before each recording, say how the people in it agreed to be recorded (all parties
    # informed, in the room, one party where the law allows); it goes into the meeting's
    # history. consent_script: what to read out, shown with it.
    require_consent: bool = False
    # Records (services/records.py): for this many years after a meeting, deleting it or its
    # audio needs an admin and a reason, and audio retention leaves it alone. 0 = off.
    records_retention_years: int = 0
    # Flagged phrases (services/supervision.py): lines of a meeting's final transcript with one
    # of these (comma- or line-separated) are flagged, and the meeting waits in the Review view
    # until a reviewer marks it reviewed. Empty: nothing is flagged.
    review_phrases: str = ""
    consent_script: str = (
        "Before we start: I'd like to record this conversation so I can keep accurate notes. "
        "Is that all right with you?"
    )
    # The address phones open to reach this backend when it is not the LAN address, e.g.
    # https://desk.tail1234.ts.net from `tailscale serve` (docs/remote-access.md). Blank: LAN.
    phone_url: str = ""
    # Remote access: run the mnemosyne-link sidecar (services/link.py) so paired computers
    # can reach this backend from anywhere over an end-to-end encrypted iroh connection.
    remote_access: bool = False
    # Relays for remote access, comma-separated (e.g. https://relay.example.org, an iroh-relay
    # you run). Blank: Mnemosyne's relay while use_our_servers is on, else none (direct and
    # local-network connections only; n0's public relays are never used). Paired computers
    # follow home's choice.
    remote_relays: str = ""
    # Use Mnemosyne's servers (services/ours.py) for what is not configured: its relay for
    # remote access, sync, contacts and guest notes; its host for publishing and as a mirror of
    # guest notes. None = automatic: on, except on a dedicated team server
    # (team_mode without team_owner_id; resolve_use_our_servers). The API shows the effective value.
    use_our_servers: bool | None = None
    # Publishing a meeting (services/publishing.py, docs/plans/2026-10-12-hashseq-collaboration.md
    # phase 7): a curated, encrypted copy readers open with a link. publish_host: the address of
    # a publish host (publish-host/, e.g. https://pub.example.org); blank = Mnemosyne's host
    # while use_our_servers is on, else none, so meetings can only be published from this
    # computer. publish_host_token: the upload token a closed host
    # asks for (X-Upload-Token); blank for an open host.
    publish_host: str = ""
    publish_host_token: str = ""
    # Team servers only: members (owners) and admins may publish meetings only once an admin
    # turns this on. The desktop app always may (publishing.allowed).
    allow_publishing: bool = False
    # How long a new publication stays up, in days (a publish host keeps one at most 365).
    publish_default_expiry_days: int = 90
    # Guest notes (phase 9): a live notes room outsiders join with a link. guest_host: a publish
    # host that serves rooms; blank = publish_host, else Mnemosyne's host (use_our_servers).
    # Team servers: off until an admin turns allow_guest_notes on. guest_notes_end_hours: how
    # long after the recording stops a room is ended.
    guest_host: str = ""
    allow_guest_notes: bool = False
    guest_notes_end_hours: int = 12
    # How guest notes reach guests: auto = iroh to this computer, else a tunnel, else a publish
    # host. guest_page_url: where the guest page is served from; blank = the default GitHub
    # Pages copy.
    guest_transport: Literal["auto", "iroh", "tunnel", "host"] = "auto"
    guest_page_url: str = ""

    # Calendar: private ICS address (or a local .ics path). Recordings started during
    # a meeting are named after it and remember its attendees.
    # Where meetings come from: "off", "ics" (calendar_ics_url) or "desktop" (the calendars of
    # GNOME Online Accounts / evolution-data-server; calendar_desktop_calendars is a
    # comma-separated list of their ids, blank = all).
    calendar_source: str = "ics"
    calendar_ics_url: str = ""
    calendar_desktop_calendars: str = ""
    calendar_auto_name: bool = True

    # Storage: delete audio (never transcripts) of transcribed sessions older than
    # this many days. 0 keeps audio forever.
    audio_retention_days: int = 0

    # Unload the speech models after this many minutes without use, freeing GPU memory for
    # other programs; they load again for the next transcription. 0 keeps them loaded.
    unload_models_after_minutes: int = 15

    # Narration voices (docs/plans/2026-11-20-narration-voices.md, synthesis/registry.py):
    # auto | qwen3 | kitten | demo | none. auto = Qwen3-TTS 1.7B when installed, else KittenTTS 2
    # (Settings -> Voices).
    synthesizer: str = "auto"
    # KittenTTS 2's weights: "" = the lossless default (954 MB), "emb4" = half the size.
    kitten_weights: str = ""
    # How names and jargon are said when narrating: `written -> spoken`, one per line
    # (synthesis/text.py), e.g. "Mnemosyne -> nee-MOSS-ih-nee".
    narration_pronunciations: str = ""

    # Backups (services/backup.py): where they go ("" = ~/Documents/Mnemosyne backups), how
    # often one is made on its own (days; 0 = only when asked) and how many are kept.
    backup_dir: str = ""
    backup_interval_days: int = 0
    backup_keep: int = 3

    # Linking action items across meetings into one task (services/task_links.py): "exact" =
    # the same text (normalized) in another meeting's open task; "related" = also close text
    # (at least 20 characters) when that meeting is related (recurring title or same people).
    task_linking: Literal["off", "exact", "related"] = "related"
    # Let the summary model help: its prompt lists the open tasks of related meetings and it may
    # mark an action item as continuing one (`"continues"`). Off by default; never used with the
    # built-in model (too small to judge it). Needs task_linking not "off".
    task_linking_llm: bool = False

    # GitHub issues from action items
    github_repo: str = ""  # owner/name
    github_token: str = ""  # fine-grained token with Issues: read and write on that repo
    github_labels: str = "meeting-action"  # comma-separated

    # Linear issues from action items: a personal API key and the team key (e.g. "ENG").
    linear_api_key: str = ""
    linear_team: str = ""

    # Jira Cloud issues from action items.
    jira_url: str = ""  # https://yourteam.atlassian.net
    jira_email: str = ""
    jira_api_token: str = ""
    jira_project: str = ""  # project key, e.g. "OPS"
    jira_issue_type: str = "Task"

    # HubSpot (services/hubspot.py): a private app's access token; tasks are assigned to the
    # HubSpot user with this email; push after every summary of a meeting whose contacts were
    # already confirmed.
    hubspot_token: str = ""
    hubspot_owner_email: str = ""
    hubspot_auto_push: bool = False

    # Posting follow-ups: a Slack incoming webhook, and/or a Matrix room.
    slack_webhook_url: str = ""
    matrix_homeserver: str = ""  # https://matrix.org
    matrix_access_token: str = ""
    matrix_room_id: str = ""  # !abc123:matrix.org

    # Search and Ask: add meaning-based matches to keyword search (model2vec, CPU).
    semantic_search: bool = True
    embedding_model: str = "minishlab/potion-retrieval-32M"

    # Summaries
    summary_style: str = "meeting"  # see summarization/prompts.py STYLES
    summary_instructions: str = ""  # appended to every summary prompt
    # Kinds of meeting (standup, 1:1, customer call...) with their own summary style,
    # instructions, Obsidian folder, local-only and auto-record, matched by title.
    meeting_types: list[MeetingType] = Field(default_factory=list)
    # During a recording of a meeting without a type, suggest one from the first minutes of the
    # live transcript (services/type_suggest.py); it never picks by itself.
    meeting_type_suggest: bool = True
    # Transcripts longer than this (formatted characters, about 4 per token) are summarized
    # in parts and then merged, so small context windows still work. 0 never splits.
    summary_chunk_chars: int = 40000
    # A Summary section at the end of the meeting's live notes follows the summary (and
    # replaces the copilot's lines); edits made there change the summary.
    summary_in_notes: bool = True

    # Auto-record: "off", "ask" (offer to record when a meeting app starts using the mic or a
    # calendar meeting starts) or "auto" (just start). Auto-started recordings stop after the
    # app stops (60 s grace) or 5 minutes after the calendar meeting ends.
    auto_record: str = "off"
    auto_record_calendar: bool = True  # also when a calendar meeting starts (not just apps)
    # Any recording (started by hand too) with no SPEECH on any source for this many minutes is
    # warned about and stopped 2 minutes later, its silent tail cut (audio/silence_watch.py).
    # 0 = never.
    auto_stop_silence_minutes: int = 10
    auto_record_ignore_apps: str = "easyeffects, jamesdsp, pavucontrol, obs, audacity"

    # Digest: a scheduled digest of the week's meetings. digest_weekday is 0 (Monday)
    # to 6 (Sunday), -1 turns the schedule off; it runs at or after digest_hour.
    digest_weekday: int = -1
    digest_hour: int = 17

    # Export
    # Layouts for the markdown export (the Export tab, many meetings, destinations).
    export_templates: list[ExportTemplate] = Field(default_factory=list)
    # Notion (services/notion.py): an internal integration's token, the page or database (URL or
    # id) shared with it, and what goes in a meeting's page: a template's id, else these parts.
    notion_token: str = ""
    notion_parent: str = ""
    notion_template: str = ""
    notion_parts: list[str] = Field(
        default_factory=lambda: ["summary", "decisions", "action_items", "open_questions", "notes"]
    )

    # Google Docs (services/google_docs.py): an OAuth client of type "Desktop app", the account's
    # refresh token and address (written by the sign-in), the app's own Drive folder (made on the
    # first send; drive.file lets the app write only there), and what goes in a Doc.
    google_client_id: str = ""
    google_client_secret: str = ""
    google_refresh_token: str = ""
    google_account: str = ""
    google_docs_folder_name: str = "Mnemosyne meetings"
    google_docs_folder_id: str = ""
    google_docs_template: str = ""
    google_docs_parts: list[str] = Field(
        default_factory=lambda: ["summary", "decisions", "action_items", "open_questions", "notes"]
    )

    @field_validator("notion_parts", "google_docs_parts")
    @classmethod
    def _known_parts(cls, value: list[str]) -> list[str]:
        from .export.templates import PARTS

        return [p for p in value if p in PARTS]

    obsidian_vault_path: str = ""
    obsidian_subfolder: str = "meetings/mnemosyne"
    obsidian_tags: str = "meeting, mnemosyne"  # comma-separated
    obsidian_link_people: bool = True  # participants as [[Name]] links
    obsidian_include_transcript: bool = True
    obsidian_auto_export: bool = False  # export after every summary
    # Also keep a note per person (meetings, tasks) in <subfolder>/people/, unless the vault
    # already has a note with that person's name.
    obsidian_people_notes: bool = False
    # Also add each exported meeting (a line, and your open tasks from it) to that day's daily
    # note; its folder and date format come from the vault's Daily Notes settings unless
    # obsidian_daily_folder is set.
    obsidian_daily_notes: bool = False
    obsidian_daily_folder: str = ""
    # Which action items are written as checkboxes (`- [ ]`) in exported notes: "mine" = yours
    # and the ones you follow; everyone else's are plain bullets under "Others", so vault-wide
    # task queries list only your work. "all" = every item is a checkbox.
    obsidian_task_scope: Literal["mine", "all"] = "mine"
    # Words in exported notes (summary, decisions, action items, open questions, chapters,
    # topics) that are the exact name of a note already in the vault become [[links]], once
    # per section (export/links.py).
    obsidian_link_notes: bool = True
    # Every export also rewrites <subfolder>/Decisions.md: the decisions of all meetings, newest
    # first, each under a link to its note (export/topic_notes.py).
    obsidian_decisions_log: bool = False
    # Meetings other people shared with you (phase 8) stay out of these unless turned on: Ask,
    # the semantic search index (keyword search always finds them), the weekly digest, and
    # Obsidian (meeting notes, export-all, the decisions log, person notes, vault ticks).
    shared_in_ask: bool = False
    shared_in_search: bool = False
    shared_in_digest: bool = False
    shared_in_obsidian: bool = False

    @field_validator("publish_default_expiry_days")
    @classmethod
    def _clamp_expiry(cls, v: int) -> int:
        return max(1, min(365, v))

    @field_validator("guest_notes_end_hours")
    @classmethod
    def _end_hours(cls, v: int) -> int:
        if v < 1:
            raise ValueError("guest_notes_end_hours must be at least 1")
        return v

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[Callable[[], dict], ...]:
        def environment() -> dict:
            values = env_settings()
            # LANGUAGE belongs to the desktop locale, not the people speaking.
            values.pop("language", None)
            if language := os.environ.get(_LANGUAGE_ENV):
                values["language"] = language
            return values

        toml = TomlConfigSettingsSource(settings_cls, toml_file=config_file_path())
        return (init_settings, environment, toml)

    # ---- helpers -------------------------------------------------------

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"

    @property
    def recordings_dir(self) -> Path:
        return self.data_dir / "recordings"

    @property
    def models_dir(self) -> Path:
        """Models Mnemosyne downloads itself (ONNX diarization, the built-in summary model)."""
        return self.data_dir / "models"

    @property
    def assets_dir(self) -> Path:
        """Files attached to meetings as resources (services/assets.py)."""
        return self.data_dir / "assets"

    @property
    def notes_media_dir(self) -> Path:
        """Images in the meetings' notes, a folder per meeting (services/notes_media.py)."""
        return self.data_dir / "notes_media"

    @property
    def voices_dir(self) -> Path:
        """Narration voices' clips and prompts, a folder per voice (services/voices.py)."""
        return self.data_dir / "voices"

    @property
    def narrations_dir(self) -> Path:
        """Narrated audio (services/narration.py)."""
        return self.data_dir / "narrations"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mnemosyne.db"

    def env_overrides(self) -> list[str]:
        """Field names whose value is being forced by the environment."""
        names = []
        for name in type(self).model_fields:
            if name == "data_dir":
                if os.environ.get("MNEMOSYNE_DATA_DIR"):
                    names.append(name)
                continue
            key = _LANGUAGE_ENV if name == "language" else name.upper()
            if os.environ.get(key):
                names.append(name)
        return names

    def secrets_set(self) -> dict[str, bool]:
        return {name: bool(getattr(self, name)) for name in SECRET_FIELDS}

    def public_dict(self) -> dict:
        """Serializable view with secrets blanked."""
        data = self.model_dump(mode="json")
        for name in SECRET_FIELDS:
            data[name] = ""
        data["use_our_servers"] = self.our_servers  # the effective value, not "automatic"
        return data

    @property
    def our_servers(self) -> bool:
        """`use_our_servers` as it takes effect."""
        return resolve_use_our_servers(self.use_our_servers, team_mode=dedicated_team_server(self))


def hosts_team(settings) -> bool:
    """A main computer that hosts a team right now: team mode with an owner at this computer
    (services/team_host.py sets both when the desktop shares itself). Derived, never stored.
    Turning hosting off keeps `team_owner_id` but clears `team_mode`, so this is then False."""
    return bool(getattr(settings, "team_mode", False)) and bool(
        getattr(settings, "team_owner_id", "")
    )


def personal_allowed(settings) -> bool:
    """Whether personal features (library sync, pairing, contacts, sharing with people) exist on
    this computer at all: on a plain main computer and on one that hosts a team, not on a
    dedicated team server. Derived, never stored."""
    return not getattr(settings, "team_mode", False) or bool(getattr(settings, "team_owner_id", ""))


def dedicated_team_server(settings) -> bool:
    """A team server that is nobody's own computer (deploy/team/): team mode with no owner at
    the machine. Everything team mode refuses today stays refused there. Derived, never stored."""
    return bool(getattr(settings, "team_mode", False)) and not getattr(
        settings, "team_owner_id", ""
    )


def resolve_use_our_servers(value: bool | None, *, team_mode: bool) -> bool:
    """Whether Mnemosyne's servers (services/ours.py) are used: what was set, else on, except on
    a dedicated team server (meetings stay on it). Callers pass `team_mode=` the result of
    `dedicated_team_server`: a main computer that hosts a team keeps its own remote access and
    guest notes. `cloud_models` has no say: it is about LLM providers."""
    if value is not None:
        return value
    return not team_mode


CONFIG_VERSION = 1


# What went wrong reading the settings, for the app to tell the user (routes/system.py).
STARTUP_PROBLEMS: list[str] = []


def load_settings() -> Settings:
    try:
        settings = Settings()
    except Exception as e:  # a damaged file, or values this version no longer accepts
        settings = _repair_config(e)
    if settings.config_version < CONFIG_VERSION:
        _migrate(settings)
        if config_file_path().exists():
            save_settings(settings)
    return settings


def _repair_config(error: Exception) -> Settings:
    """Start anyway when the config file is the problem: a file that is not TOML is set aside
    (defaults are used), values that no longer validate are reset one by one. The original is
    kept next to it as config.toml.broken. A backend that will not start is worse than one
    that forgot a setting."""
    import shutil
    import tomllib

    path = config_file_path()
    if not path.exists():
        raise error  # the environment (.env) is at fault; nothing here to repair
    broken = path.with_name(path.name + ".broken")
    shutil.copy2(path, broken)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        path.unlink()
        note = (
            f"The settings file could not be read, so defaults are in use (it was kept as {broken})"
        )
    else:
        errors = error.errors() if hasattr(error, "errors") else []
        bad = {str(e["loc"][0]) for e in errors if e.get("loc")} & set(data)
        if not bad:
            raise error
        kept = {k: v for k, v in data.items() if k not in bad}
        tmp = path.with_suffix(".toml.tmp")
        tmp.write_text(tomli_w.dumps(kept))
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        names = ", ".join(sorted(bad))
        note = f"Reset settings this version could not use: {names} (the old file is {broken})"
    logger.error("%s", note)
    STARTUP_PROBLEMS.append(note)
    return Settings()


def _migrate(settings: Settings) -> None:
    """Upgrade values an older version wrote to the config file."""
    if settings.config_version < 1 and "diarizer" not in settings.env_overrides():
        # Before 0.8.0 every saved config said "pyannote" (the only diarizer); move it to
        # "auto" so machines with an NVIDIA GPU get Nemotron.
        if settings.diarizer == "pyannote":
            settings.diarizer = "auto"
    settings.config_version = CONFIG_VERSION


def save_settings(settings: Settings, path: Path | None = None) -> Path:
    """Persist all settings to the TOML config file (mode 0600)."""
    path = path or config_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = settings.model_dump(mode="json")
    data["data_dir"] = str(settings.data_dir)
    if os.environ.get(_LANGUAGE_ENV):
        # A temporary override must not replace the saved preference, even during migration.
        data["language"] = TomlConfigSettingsSource(Settings, toml_file=path)().get("language")
    # TOML has no null; omitted keys fall back to defaults on load.
    data = {k: v for k, v in data.items() if v is not None}
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(tomli_w.dumps(data))
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    logger.info("Saved settings to %s", path)
    return path
