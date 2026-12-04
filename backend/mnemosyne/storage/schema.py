"""The database schema: tables, indexes, search triggers and the version number.

Executed by SessionRepository._open (sqlite.py); columns added later are migrated there.
"""

from __future__ import annotations

from .voices import VOICE_SCHEMA

SCHEMA_VERSION = 17

# guest_rooms columns added after phase 9 (additive migration in `_migrate_columns`).
_GUEST_ROOM_ADDED = (
    ("transport", "TEXT NOT NULL DEFAULT 'host'"),
    ("endpoint_id", "TEXT NOT NULL DEFAULT ''"),
    ("relay", "TEXT NOT NULL DEFAULT ''"),
    ("public_url", "TEXT NOT NULL DEFAULT ''"),
    ("mirror_host_url", "TEXT NOT NULL DEFAULT ''"),
    ("mirror_token", "TEXT NOT NULL DEFAULT ''"),
    ("mirror_last_seq", "INTEGER NOT NULL DEFAULT 0"),
)


# The search index follows its tables by rowid: an index row has the rowid of the row it
# indexes, so removing one is a lookup. (Matching on session_id and idx, UNINDEXED columns,
# scanned the whole index once per removed line: rewriting a long transcript took minutes.)
FTS_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS segments_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts(rowid, text, session_id, idx)
    VALUES (new.rowid, new.text, new.session_id, new.idx);
END;
CREATE TRIGGER IF NOT EXISTS segments_ad AFTER DELETE ON segments BEGIN
    DELETE FROM segments_fts WHERE rowid = old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS segments_au AFTER UPDATE OF text ON segments BEGIN
    DELETE FROM segments_fts WHERE rowid = old.rowid;
    INSERT INTO segments_fts(rowid, text, session_id, idx)
    VALUES (new.rowid, new.text, new.session_id, new.idx);
END;
CREATE TRIGGER IF NOT EXISTS sessions_ai AFTER INSERT ON sessions BEGIN
    INSERT INTO sessions_fts(rowid, name, summary, notes, session_id)
    VALUES (new.rowid, new.name, new.summary, new.notes, new.id);
END;
CREATE TRIGGER IF NOT EXISTS sessions_au AFTER UPDATE OF name, summary, notes ON sessions BEGIN
    DELETE FROM sessions_fts WHERE rowid = old.rowid;
    INSERT INTO sessions_fts(rowid, name, summary, notes, session_id)
    VALUES (new.rowid, new.name, new.summary, new.notes, new.id);
END;
CREATE TRIGGER IF NOT EXISTS sessions_ad AFTER DELETE ON sessions BEGIN
    DELETE FROM sessions_fts WHERE rowid = old.rowid;
END;
"""

# Keyword search over comments (text + the quote they were written about); a deleted comment is
# not indexed. Own constant: it needs the comments table, which comes late in SCHEMA.
COMMENT_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS comments_fts USING fts5(
    text, quote, session_id UNINDEXED, comment_id UNINDEXED,
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS comments_ai AFTER INSERT ON comments WHEN new.deleted = 0 BEGIN
    INSERT INTO comments_fts(rowid, text, quote, session_id, comment_id)
    VALUES (new.rowid, new.text, new.quote, new.session_id, new.id);
END;
CREATE TRIGGER IF NOT EXISTS comments_au AFTER UPDATE OF text, quote, deleted, session_id
ON comments BEGIN
    DELETE FROM comments_fts WHERE rowid = old.rowid;
    INSERT INTO comments_fts(rowid, text, quote, session_id, comment_id)
    SELECT new.rowid, new.text, new.quote, new.session_id, new.id WHERE new.deleted = 0;
END;
CREATE TRIGGER IF NOT EXISTS comments_ad AFTER DELETE ON comments BEGIN
    DELETE FROM comments_fts WHERE rowid = old.rowid;
END;
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    audio_file TEXT,
    summary TEXT NOT NULL DEFAULT '',
    summary_data TEXT,
    notes TEXT NOT NULL DEFAULT '',
    participants TEXT NOT NULL DEFAULT '[]',
    attendees TEXT NOT NULL DEFAULT '[]',
    local_only INTEGER NOT NULL DEFAULT 0,
    copilot_notes TEXT,
    speakers_reviewed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_created ON sessions(created_at DESC);
CREATE TABLE IF NOT EXISTS segments (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    speaker TEXT NOT NULL,
    start REAL NOT NULL,
    "end" REAL NOT NULL,
    words TEXT,
    PRIMARY KEY (session_id, idx)
);
CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    device_id INTEGER NOT NULL,
    device_name TEXT NOT NULL,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    part INTEGER NOT NULL DEFAULT 0,
    part_offset REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_recordings_session ON recordings(session_id);
CREATE TABLE IF NOT EXISTS speakers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    embedding TEXT NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    text, session_id UNINDEXED, idx UNINDEXED,
    tokenize='unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
    name, summary, notes, session_id UNINDEXED,
    tokenize='unicode61 remove_diacritics 2'
);
{FTS_TRIGGERS}CREATE TABLE IF NOT EXISTS asks (
    id TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    citations TEXT NOT NULL DEFAULT '[]',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS digests (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    markdown TEXT NOT NULL,
    session_ids TEXT NOT NULL DEFAULT '[]',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    path TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunk_vectors (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,           -- lines | summary
    first_idx INTEGER NOT NULL,   -- -1 for a summary
    last_idx INTEGER NOT NULL,
    text_hash TEXT NOT NULL,
    vec BLOB NOT NULL,            -- float16, unit length
    PRIMARY KEY (session_id, kind, first_idx)
);
-- Voices by space (the model family that made the vector): a profile holds one running mean per
-- space, a meeting one vector per label and space. speakers.embedding is no longer read.
CREATE TABLE IF NOT EXISTS speaker_voices (
    speaker_id TEXT NOT NULL REFERENCES speakers(id) ON DELETE CASCADE,
    space TEXT NOT NULL,
    embedding TEXT NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (speaker_id, space)
);
CREATE TABLE IF NOT EXISTS session_voices (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    space TEXT NOT NULL,
    embedding TEXT NOT NULL,
    PRIMARY KEY (session_id, label, space)
);

-- A bookmark is kept as (part, seconds into it): a part's place on the meeting's timeline is
-- known only once its recording is saved (services/parts.py).
CREATE TABLE IF NOT EXISTS bookmarks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    part INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bookmarks_session ON bookmarks(session_id);

-- Comments travel inside their meeting (library sync). `anchor` is JSON: {part, start, end} for
-- a transcript span, {exact, prefix, suffix} for summary text; `target_id` names a summary
-- block. A deleted comment with replies stays as an empty row (`deleted`).
CREATE TABLE IF NOT EXISTS comments (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    parent_id TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    anchor TEXT NOT NULL DEFAULT '{}',
    quote TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    author_id TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    mentions TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT NOT NULL DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0,
    approved_at TEXT,
    hidden_at TEXT
);
CREATE INDEX IF NOT EXISTS comments_session ON comments(session_id);
{COMMENT_FTS}
-- Live lines marked "Not said" while recording (keyboard noise heard as "yeah"): the final
-- transcript drops its lines that overlap them (services/live_flags.py). start/"end" are the
-- live transcript's own seconds, i.e. into `part`'s recording, as the live_segment events had.
CREATE TABLE IF NOT EXISTS live_flags (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    start REAL NOT NULL,
    "end" REAL NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    part INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS live_flags_session ON live_flags(session_id);
-- Live lines corrected while recording: the final transcript makes the same corrections where
-- it heard the same words (services/live_flags.py). One per line: (part, source, start, "end").
-- Kept on this computer only: transcription runs where the audio is.
CREATE TABLE IF NOT EXISTS live_edits (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    part INTEGER NOT NULL,
    source TEXT NOT NULL,
    start REAL NOT NULL,
    "end" REAL NOT NULL,
    heard TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (session_id, part, source, start, "end")
);

-- Resources (links, files) in a library; a meeting lists those attached to it.
-- path: a file's place under <data_dir>/assets (relative, so backups move), maybe .enc.
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT,
    filename TEXT,
    size INTEGER,
    path TEXT,
    text TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS external_notes (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    text TEXT NOT NULL,
    filename TEXT,
    added_at TEXT NOT NULL
);
-- What happened to a meeting (services/history.py): recordings started and stopped, parts
-- saved or recovered, capture problems, imports, transcriptions. detail is a JSON object.
CREATE TABLE IF NOT EXISTS session_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    part INTEGER,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS session_events_session ON session_events(session_id);
-- The meeting note last written to the Obsidian vault (services/vault_sync.py write_note):
-- the merge history of its text (export/note_merge.py), the checkbox statuses and the hash of
-- the bytes written, so the next export can tell what the user changed. boxes is JSON.
CREATE TABLE IF NOT EXISTS vault_notes (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    history BLOB NOT NULL,
    boxes TEXT NOT NULL,
    written_sha TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- A meeting summary as a mergeable document (services/summary_doc.py): per-block merge
-- histories, the LLM's last output as the base of three-way rules, deleted ids, and what the
-- last Obsidian export rendered. JSON; summary_data stays the projection read everywhere.
CREATE TABLE IF NOT EXISTS summary_docs (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    doc TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- Live shared notes (services/shared_notes.py): the frames clients sent, in arrival order, as
-- the relay got them (opaque hashseq bytes: 0xDE deltas, 0xAF artifacts), with who sent each.
-- `folded` frames are in the snapshot; their rows stay for per-frame authorship.
CREATE TABLE IF NOT EXISTS shared_notes_ops (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    frame BLOB NOT NULL,
    author_id TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL,
    folded INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, seq)
);
-- The folded document (the sidecar's snapshot, up to `folded_seq`), its markdown as last
-- folded (Session.notes differing from it = written around the document, which catches up),
-- its plain text and each comment mark's range in it as last folded (`comment_ranges`, JSON
-- {comment id: [start, end) | null}, code points; services/comments.py places notes comments
-- from them), its line refs as last folded (`refs`, JSON: the sidecar's `refs` list, each
-- {line, ref, index, md_line} with md_line a line of `markdown`; services/notes_sections.py),
-- and the last edit shown.
CREATE TABLE IF NOT EXISTS shared_notes (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    snapshot BLOB,
    folded_seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    last_by TEXT NOT NULL DEFAULT '',
    last_at TEXT,
    markdown TEXT,
    plain TEXT,
    comment_ranges TEXT,
    refs TEXT
);
-- Images in the notes (services/notes_media.py): one row per stored blob of a meeting, the
-- file under <data_dir>/notes_media/<session_id>/<sha256>.<ext>[.enc]. `last_seen_at` is when
-- the document last referenced it (a fold's `media`, or the upload); unseen for 7 days = swept.
-- `by` is who uploaded it (a user id, "" on the desktop, "guest", a contact).
CREATE TABLE IF NOT EXISTS notes_media (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    sha256 TEXT NOT NULL,
    ext TEXT NOT NULL,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_id, sha256)
);
CREATE TABLE IF NOT EXISTS session_assets (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL,
    PRIMARY KEY (session_id, asset_id)
);
-- Records (services/records.py). Earlier transcripts and summaries, kept when replaced.
CREATE TABLE IF NOT EXISTS session_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    reason TEXT NOT NULL,
    by TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    summary_data TEXT
);
CREATE INDEX IF NOT EXISTS session_versions_session ON session_versions(session_id);
-- Seals: a hash of the meeting's content and audio files, chained to the previous seal.
CREATE TABLE IF NOT EXISTS session_seals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    reason TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    audio TEXT NOT NULL DEFAULT '{}',
    prev TEXT NOT NULL DEFAULT '',
    chain TEXT NOT NULL,
    format INTEGER NOT NULL DEFAULT 1,
    manifest TEXT,
    audio_stat TEXT
);
CREATE INDEX IF NOT EXISTS session_seals_session ON session_seals(session_id);
-- Flagged phrases (services/supervision.py): transcript lines with a review phrase, and
-- reviewers' sign-offs. A meeting is reviewed when a review is newer than its newest flag.
CREATE TABLE IF NOT EXISTS supervision_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    start REAL NOT NULL,
    speaker TEXT NOT NULL DEFAULT '',
    phrase TEXT NOT NULL,
    text TEXT NOT NULL,
    found_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS supervision_flags_session ON supervision_flags(session_id);
CREATE TABLE IF NOT EXISTS supervision_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    by_id TEXT NOT NULL DEFAULT '',
    by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS supervision_reviews_session ON supervision_reviews(session_id);
-- A team server's per-person preferences (services/prefs.py), as JSON.
CREATE TABLE IF NOT EXISTS user_prefs (
    user_id TEXT PRIMARY KEY,
    data TEXT NOT NULL DEFAULT '{}'
);
-- Meetings shared on a team server (access.py): read access for user_id, or everyone ("*").
CREATE TABLE IF NOT EXISTS session_shares (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    by TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL,
    PRIMARY KEY (session_id, user_id)
);
CREATE INDEX IF NOT EXISTS session_shares_user ON session_shares(user_id);
-- Organizations (services/organizations.py): people grouped by who they are with. Members are
-- people by name (as in transcripts and calendars), with an email when known.
CREATE TABLE IF NOT EXISTS organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    hubspot_company_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS organization_members (
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    PRIMARY KEY (organization_id, name)
);
-- Meetings and audio deleted: who, when, why. Outlives what it describes.
CREATE TABLE IF NOT EXISTS deletions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    session_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    what TEXT NOT NULL,
    by TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    chain_head TEXT NOT NULL DEFAULT '',
    manifest_hash TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT '',
    shared_from TEXT NOT NULL DEFAULT ''
);
-- Publications (services/publishing.py): a meeting's curated, encrypted copy, readable with a
-- link that carries `key`. `token` authorizes updates on a publish host; `place` is "local" or
-- "host"; selection, clip_blobs (span -> sealed clip, reused by later versions) are JSON;
-- published_digest is a hash of what the last version showed (`behind`). One live (not
-- unpublished) row per meeting. A change here is a new version of the meeting for library sync
-- (the row travels in SyncSession.publications); `origin` is the computer whose files serve a
-- "local" publication ('' = this one, else its sync id). sign_key and box_key are the raw private
-- owner keys of a live publication (NULL until `follow` or `comments` is first on): they travel
-- with the row in library sync like key and token, and nowhere else. blocked_readers is JSON,
-- {rid: {"at": iso, "on": bool, "name": text}}: readers the owner turned comments off for
-- (live publications, M4). Newest "at" wins per rid, so a block and an unblock both travel.
CREATE TABLE IF NOT EXISTS publications (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    key BLOB NOT NULL,
    token TEXT NOT NULL,
    place TEXT NOT NULL,
    host_url TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL,
    selection TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    unpublished_at TEXT,
    clip_blobs TEXT NOT NULL DEFAULT '{}',
    published_digest TEXT NOT NULL DEFAULT '',
    published_by TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT '',
    sign_key BLOB,
    box_key BLOB,
    blocked_readers TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS publications_session ON publications(session_id);
CREATE UNIQUE INDEX IF NOT EXISTS publications_live ON publications(session_id)
    WHERE unpublished_at IS NULL;
-- Guest notes rooms (phase 9): one per meeting. `key` is the room's secret, `token` the
-- publisher token on the host, `room_token` the room's own token. Belongs to the machine that
-- started it: never travels in library sync and is not a new version of the meeting.
CREATE TABLE IF NOT EXISTS guest_rooms (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    room TEXT NOT NULL,
    key BLOB NOT NULL,
    token TEXT NOT NULL,
    room_token TEXT NOT NULL,
    host_url TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_by TEXT NOT NULL DEFAULT '',
    ended_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    auto_end_at TEXT NOT NULL DEFAULT '',
    last_seq INTEGER NOT NULL DEFAULT 0,
    transport TEXT NOT NULL DEFAULT 'host',
    endpoint_id TEXT NOT NULL DEFAULT '',
    relay TEXT NOT NULL DEFAULT '',
    public_url TEXT NOT NULL DEFAULT '',
    mirror_host_url TEXT NOT NULL DEFAULT '',
    mirror_token TEXT NOT NULL DEFAULT '',
    mirror_last_seq INTEGER NOT NULL DEFAULT 0
);
-- Library sync (services/sync): the states served to each peer, the last few per meeting (the
-- base of a three-way merge), and meetings deleted. No foreign key: a tombstone outlives its
-- meeting, that is its job.
CREATE TABLE IF NOT EXISTS sync_served (
    session_id TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    rev INTEGER NOT NULL,
    state TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (session_id, peer_id, rev)
);
-- A tombstone's owner_id: whose meeting it was here ('' for one learned from a peer; '?' for
-- one from before the column on a computer that had owners), so a computer with a team owner
-- serves only its owner's (`tombstones_since`).
CREATE TABLE IF NOT EXISTS sync_tombstones (
    session_id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    device TEXT NOT NULL,
    name TEXT NOT NULL,
    owner_id TEXT NOT NULL DEFAULT ''
);
-- Contacts (services/contacts.py): other people's keys, global to the library, not meeting data.
-- `card` is their signed card, `secret` the pair's shared secret, `machines` runtime state per
-- endpoint (the dialed loopback address), `cursors` pull cursors per endpoint. A removed
-- contact keeps its row (removed_at) so the removal can travel in library sync.
CREATE TABLE IF NOT EXISTS contacts (
    person TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    my_name TEXT NOT NULL DEFAULT '',
    card TEXT NOT NULL,
    secret TEXT NOT NULL,
    machines TEXT NOT NULL DEFAULT '{}',
    cursors TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    removed_at TEXT NOT NULL DEFAULT ''
);
-- Meetings shared with a contact (phase 8; services/shares.py): `person` is the contact's key,
-- `parts` the chosen parts as JSON. A revoked share keeps its row (`revoked_at`) so the
-- revocation travels in library sync and reaches the contact as a tombstone.
CREATE TABLE IF NOT EXISTS peer_shares (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    person TEXT NOT NULL,
    parts TEXT NOT NULL,
    by TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revoked_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (session_id, person)
);
CREATE INDEX IF NOT EXISTS peer_shares_person ON peer_shares(person);
-- Who had a share of a meeting when it was deleted: the cascade removes peer_shares, and the
-- contact still has to be told. Local bookkeeping, not synced (each machine tells its own).
CREATE TABLE IF NOT EXISTS peer_share_tombstones (
    session_id TEXT NOT NULL,
    person TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (session_id, person)
);
-- Signatures over a subject (a record id or a frame hash): who signed, and the signature.
-- Also the idempotency check for contributions that arrive twice.
CREATE TABLE IF NOT EXISTS signatures (
    subject TEXT PRIMARY KEY,
    signer TEXT NOT NULL,
    sig TEXT NOT NULL,
    at TEXT NOT NULL
);
-- A meeting someone shared with this person, as last received (services/share_pull.py): the
-- sharer's key, the parts they chose (JSON), the SharedMeeting's digest (an equal one is not
-- applied again) and who else it is shared with (JSON list of names). Local, never synced.
CREATE TABLE IF NOT EXISTS shared_meetings (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    person TEXT NOT NULL,
    parts TEXT NOT NULL,
    digest TEXT NOT NULL,
    shared_with TEXT NOT NULL DEFAULT '[]',
    received_at TEXT NOT NULL
);

-- What I did on a meeting someone shared with me, waiting to be sent to its owner's computer
-- (services/share_push.py): `id` is the signed record's id (a resend is the same record), `person`
-- the owner. Comments and action-item flags only; my typed notes frames are read from the notes
-- log past a per-meeting cursor (meta `share_pushed_seq:<session>`). status: pending | accepted |
-- rejected (`reason` says why). Local, never synced.
CREATE TABLE IF NOT EXISTS share_outbox (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    person TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    frame_hashes TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT NOT NULL DEFAULT '',
    pushed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_share_outbox_session ON share_outbox(session_id, status);
CREATE INDEX IF NOT EXISTS idx_share_outbox_person ON share_outbox(person, status);
"""
SCHEMA = SCHEMA.replace("{FTS_TRIGGERS}", FTS_TRIGGERS).replace("{COMMENT_FTS}", COMMENT_FTS)
SCHEMA += VOICE_SCHEMA  # narration voices (storage/voices.py)
