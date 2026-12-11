# Export templates, Notion and Google Docs

Status: planned 2026-12-11, after the markdown export with parts (#39) and the many-meetings export,
rich-text copy and subtitles (#40). Corey chose: templates, then Notion and Google Docs as direct
destinations (not email for now).

## 1. Export templates

A person writes how a meeting comes out: their own layout, their own headings, only the fields they
want. Used by the one-meeting download, the many-meetings dialog (one file or a zip) and the
destinations below.

- **Engine:** Jinja2's `SandboxedEnvironment` (already installed through model2vec; made a direct
  dependency). No autoescape (the output is markdown or text), `trim_blocks` + `lstrip_blocks`, a
  lenient undefined (a missing field is empty, not an error). The sandbox stops attribute games and
  caps `range`; templates are settings, so only the owner (or an admin on a team server) writes them.
- **Storage:** `Settings.export_templates: list[ExportTemplate]` (`id`, `name`, `body`,
  `extension` "md" | "txt"). Personal on a team host (`PERSONAL_SETTINGS`): members get none.
- **Context** (services/export_templates.py `context`), plain values only:
  - `meeting`: `title`, `date` (YYYY-MM-DD), `time` (HH:MM), `duration_minutes`, `participants`,
    `attendees`, `topics`, `summary`, `decisions` (texts), `action_items` (`text`, `owner`, `due`,
    `done`; the summary's and the notes'), `open_questions`, `chapters` (`start`, `time`, `title`),
    `agenda` (`text`, `covered`), `bookmarks` (`time`, `note`, `said`), `notes` (plain: chips as
    text, images as `[image: caption]`), `transcript` (`time`, `speaker`, `text`, after the
    transcript options), `resources` (`title`, `url`), `sections` (`title`, `entries`).
  - `parts`: each part of the built-in note already rendered as markdown (`parts.summary`,
    `parts.action_items`, ... with their `##` headings), so `{{ parts.summary }}` is enough for
    most templates.
  - filter `mmss` (seconds -> 12:34).
- **Safety:** `redact_exports` applies to the transcript before and to the whole output after, as for
  the vault. Rendering runs in a thread. A syntax error answers 400 with the line.
- **API:** `MarkdownExportRequest.template` / `ManyMarkdownRequest.template` (a template id, or
  `template_body` for the editor's preview of an unsaved template); with one, `parts` is ignored and
  the file gets the template's extension. `POST /api/export/templates/check {body}` ->
  `{ok, error, line}`.
- **UI:** Settings > Notes: "Export templates" (list, edit name / extension / body, Check, Preview
  on the open meeting, two starters: "Client recap", "Standup"). Export tab and the many-meetings
  dialog: a "Layout" select, "Parts I choose" or a template; with a template the parts picker hides
  and only the transcript options stay.
- **Later:** a meeting type's default template (`MeetingType.export_template`).

## 2. Notion

- **Auth:** an internal integration token (Notion "Develop or build" > integrations), pasted in
  Settings; secret (`SECRET_FIELDS`, personal). The person shares a parent page or database with
  the integration; we never ask for workspace-wide access.
- **Target:** `notion_parent` = a page or database URL/id. A database gets a row per meeting (title
  property + Date when the database has a date property); a page gets a child page.
- **Content:** the markdown (parts or a template) sent as is: `POST /v1/pages` takes a `markdown`
  field in place of `children` (developers.notion.com "Working with markdown content", checked
  2026-12-11; `Notion-Version: 2026-12-01`, `markdown_version: "v2"`, `allow_async` for large
  pages). Database parents are data sources now (`parent: {data_source_id}`): resolve a database
  URL to its data source first. Read that guide again when building it: the docs' examples
  disagreed on the version (2026-12-01 vs 2026-03-11). No block converter of our own.
- **Updating:** `notion_pages` table (session id -> page id, last pushed hash): sending again
  replaces the page's children (archive the old blocks, append the new), keeping the page and its
  URL. A deleted page (404/archived) makes a new one.
- **Where:** Export tab "Send to Notion", many-meetings dialog (one page each), and optionally
  `notion_auto` after each summary (a job, like Obsidian auto-export). History line `exported_notion`.
- **Tests:** httpx MockTransport against recorded request shapes; no network in tests (conftest).

## 3. Google Docs

- **Auth:** OAuth 2.0 for installed apps, PKCE, loopback redirect on a random port, scope
  `drive.file` only (we can touch only files we created). The refresh token goes in the keyring
  next to the encryption key (`ShellKeyStore` on the Mac), never in config.toml.
- **Needs from Corey:** a Google Cloud project with an OAuth client of type "Desktop app" (its id
  is not a secret for desktop clients; it ships in the app), the consent screen published (drive.file
  is not a restricted scope, so no security assessment), and `google_client_id` as an override in
  Settings for people who bring their own. Until then the feature is hidden unless a client id is set.
- **Content:** Drive `files.create` multipart upload of the markdown with
  `mimeType: application/vnd.google-apps.document` (Drive converts markdown on import); optional
  folder (`google_docs_folder`, picked from the folders the app made or by URL). Sending again uses
  `files.update` with the same conversion, so the Doc keeps its link (`google_docs` table, like
  notion_pages).
- **Where:** the same buttons as Notion. History line `exported_google_docs`.
- **Tests:** MockTransport for the token exchange, refresh and upload.
- **As built (2026-12-11):** the refresh token is a secret setting like every other integration's
  token (config.toml, mode 0600), not the keyring. There is no client id shipped in the app yet:
  the person brings their own Desktop client (id and secret in Settings) until Corey makes one, and
  the Send buttons only appear once an account is connected. The content goes up as HTML (the
  markdown rendered with markdown-it-py), which Drive converts reliably; a markdown upload's
  conversion is not documented well enough to lean on. One folder the app makes
  (`google_docs_folder_name`), no folder picker. State in `sessions.crm["google_docs"]`, no table.
  History `google_docs_sent` (and Notion's `notion_sent`).

## Order

1. Templates (one PR). 2. Notion (one PR). 3. Google Docs once the OAuth client exists (one PR).
Each released when its CI and the Release dry run pass.
