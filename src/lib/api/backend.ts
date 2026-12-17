import type {
  SessionComments,
  ObjectComments,
  Comment,
  CommentCreate,
  ActiveRecording,
  KeepRecordingResponse,
  TranscriptSegment,
  ExternalNotes,
  Asset,
  LibraryAsset,
  AgendaItem,
  MeetingType,
  TypeSuggestion,
  Bookmark,
  LiveEdit,
  LiveFlag,
  SessionHistory,
  AddCorrectionResult,
  GlossarySuggestion,
  BackupStatus,
  RestoreResponse,
  Ask,
  DesktopCalendar,
  EncryptionEnabled,
  EncryptionStatus,
  Quote,
  EchoCancelStatus,
  Digest,
  MeetingStats,
  TaskItem,
  TaskMention,
  TaskObject,
  TaskSuggestion,
  SessionLinks,
  DecisionObject,
  DecisionMention,
  Brief,
  IndexStatus,
  PersonSummary,
  PersonDetail,
  TopicCount,
  Thread,
  PhoneLink,
  PairingCode,
  ContactInfo,
  ContactsResponse,
  ContactPullInfo,
  ShareParts,
  PeerShareInfo,
  ShareStatus,
  PairedDevice,
  PrepareResult,
  ConnectedDevice,
  SystemRole,
  RemoteAccess,
  SyncStatus,
  SystemInfo,
  Diagnostics,
  CopilotNotes,
  IssueResult,
  HubSpotMatches,
  HubSpotPushResult,
  Publication,
  GuestRoom,
  PublicationDefaults,
  PublicationListItem,
  PublicationSelection,
  HubSpotState,
  RepoCheck,
  Level,
  SelfTestResult,
  CalendarResponse,
  CleanupResult,
  AudioDevice,
  Job,
  ProviderModels,
  RecordingStatus,
  SearchHit,
  SessionDetail,
  SummaryEdit,
  VersionInfo,
  SessionSpeaker,
  SessionSummary,
  Me,
  UserInfo,
  UserInvite,
  MeetingRecord,
  RecordVersion,
  Deletion,
  MeetingSupervision,
  Shares,
  LocalModelStatus,
  TeamStatus,
  UserPrefs,
  Organization,
  OrganizationDetail,
  OrganizationSummary,
  HubSpotSync,
  SupervisionQueueItem,
  SettingsResponse,
  SettingsUpdate,
  SpeakerProfile,
  StartRecordingResponse,
  StopRecordingResponse,
  ImportLinkResponse,
  LinkTool,
  StorageReport,
  SummaryStyle,
  Voice,
  VoiceEngine,
  ConsentChallenge,
  Narration,
  NarrationRequest,
  MarkdownExport,
  MarkdownExportRequest,
  ManyMarkdownRequest,
  SubtitlesRequest,
  SubtitlesExport,
  ExportTemplate,
  TemplateCheckResult,
  NotionResult,
  NotionState,
  NotionCheck,
  GoogleDocResult,
  GoogleDocState,
  GoogleStatus
} from '$lib/types/index.js';

import { connectionState } from '$lib/stores/connection.svelte.js';
import {
  getLocalDeviceLevel,
  getLocalDevices,
  getLocalEchoCancel,
  runLocalSelfTest,
  setLocalEchoCancel
} from '$lib/api/local.js';

function base(): string {
  return connectionState.url;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${base()}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...connectionState.headers(), ...(options?.headers ?? {}) }
  });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* plain text */
    }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json();
}

// Health
export async function getHealth(): Promise<{
  status: string;
  version: string;
  host?: string;
  auth_required?: boolean;
  team_mode?: boolean;
  cloud_models?: boolean;
  consent_required?: boolean;
}> {
  return request('/health');
}

// Devices
// A computer that uses a main computer records with ITS OWN devices (api/local.ts), never the main
// computer's: the device list, level checks, self-test and echo cancellation go to the local backend.
export async function getDevices(): Promise<AudioDevice[]> {
  if (connectionState.devicesAreLocal) return getLocalDevices();
  return request('/api/devices');
}

// Audio
export async function startRecording(
  deviceIds: number[],
  sessionId?: string,
  consent?: string | null,
  forTeam = false
): Promise<StartRecordingResponse> {
  return request('/api/audio/start', {
    method: 'POST',
    body: JSON.stringify({
      device_ids: deviceIds,
      session_id: sessionId ?? null,
      consent: consent ?? null,
      ...(forTeam ? { for_team: true } : {})
    })
  });
}

/** Record from this browser (a team server): it then sends the audio itself
 * (app/browser-capture.ts). */
export async function startBrowserRecording(body: {
  sources: ('mic' | 'system')[];
  sample_rate: number;
  labels: Record<string, string>;
  session_id: string | null;
  consent: string | null;
}): Promise<StartRecordingResponse> {
  return request('/api/audio/start-browser', { method: 'POST', body: JSON.stringify(body) });
}

export async function stopRecording(
  sessionId: string,
  transcribe?: boolean
): Promise<StopRecordingResponse> {
  return request(`/api/audio/stop/${sessionId}`, {
    method: 'POST',
    body: JSON.stringify({ transcribe: transcribe ?? null })
  });
}

export async function getRecordingStatus(sessionId: string): Promise<RecordingStatus> {
  return request(`/api/audio/status/${sessionId}`);
}

/** Save what was recorded and go on as the next part of the meeting (a source failed). */
export async function restartRecording(sessionId: string): Promise<StartRecordingResponse> {
  return request(`/api/audio/restart/${sessionId}`, { method: 'POST' });
}

/** Keep recording: the backend no longer stops this recording for silence. */
export async function keepRecording(sessionId: string): Promise<KeepRecordingResponse> {
  return request(`/api/audio/keep/${sessionId}`, { method: 'POST' });
}

/** Recordings in progress: after a restart of the app, the backend may still be recording. */
export async function getActiveRecordings(): Promise<ActiveRecording[]> {
  return request('/api/audio/active');
}

// Sessions
export async function listSessions(): Promise<SessionSummary[]> {
  return request('/api/sessions');
}

export async function createSession(name?: string): Promise<SessionDetail> {
  return request('/api/sessions', {
    method: 'POST',
    body: JSON.stringify({ name: name ?? 'Untitled Session' })
  });
}

export async function getSession(sessionId: string): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}`);
}

export async function renameSession(sessionId: string, name: string): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}`, {
    method: 'PATCH',
    body: JSON.stringify({ name })
  });
}

/** `reason`: needed within the records period (backend services/records.py). */
export async function deleteSession(sessionId: string, reason = ''): Promise<void> {
  const q = reason ? `?reason=${encodeURIComponent(reason)}` : '';
  return request(`/api/sessions/${sessionId}${q}`, { method: 'DELETE' });
}

export async function updateNotes(sessionId: string, notes: string): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/notes`, {
    method: 'POST',
    body: JSON.stringify({ notes })
  });
}

/** Save a summary edited by hand: text, topics, decisions, questions, items, chapters, facts. */
export async function editSummary(sessionId: string, edit: SummaryEdit): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/summary`, {
    method: 'PUT',
    body: JSON.stringify(edit)
  });
}

/** Keep an edited follow-up draft. */
export async function saveFollowup(sessionId: string, text: string): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/followup`, {
    method: 'PUT',
    body: JSON.stringify({ text })
  });
}

/** `otherId` joins `sessionId` (its parts in recording order), then is deleted. A job. */
export async function combineSessions(sessionId: string, otherId: string): Promise<Job> {
  return request(`/api/sessions/${sessionId}/combine`, {
    method: 'POST',
    body: JSON.stringify({ other_id: otherId })
  });
}

export async function transcribeSession(sessionId: string): Promise<Job> {
  return request(`/api/sessions/${sessionId}/transcribe`, { method: 'POST' });
}

// Jobs
export async function listJobs(activeOnly = false): Promise<Job[]> {
  return request(`/api/jobs?active_only=${activeOnly}`);
}

// Notes from other assistants (Gemini in Google Meet, Zoom, Otter, Teams Copilot...)
export async function addExternalNotes(sessionId: string, text: string, source = ''): Promise<ExternalNotes> {
  return request(`/api/sessions/${sessionId}/external-notes`, { method: 'POST', body: JSON.stringify({ text, source }) });
}

export async function uploadExternalNotes(sessionId: string, file: File, source = ''): Promise<ExternalNotes> {
  const form = new FormData();
  form.append('file', file, file.name);
  if (source) form.append('source', source);
  const res = await fetch(`${base()}/api/sessions/${sessionId}/external-notes/file`, {
    method: 'POST',
    body: form,
    headers: connectionState.headers()
  });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* plain text */
    }
    throw new Error(detail);
  }
  return res.json();
}

export async function deleteExternalNotes(sessionId: string, notesId: string): Promise<void> {
  await request(`/api/sessions/${sessionId}/external-notes/${notesId}`, { method: 'DELETE' });
}

// Resources (links and files) for meetings, from a shared library
export async function listAssets(q = ''): Promise<LibraryAsset[]> {
  return request(`/api/assets?q=${encodeURIComponent(q)}`);
}

export async function addLink(url: string, title = '', sessionId?: string, context = ''): Promise<Asset> {
  return request('/api/assets/link', { method: 'POST', body: JSON.stringify({ url, title, session_id: sessionId ?? null, context }) });
}

export async function uploadAsset(file: File, sessionId?: string): Promise<Asset> {
  const form = new FormData();
  form.append('file', file, file.name);
  if (sessionId) form.append('session_id', sessionId);
  const res = await fetch(`${base()}/api/assets/file`, { method: 'POST', body: form, headers: connectionState.headers() });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* plain text */
    }
    throw new Error(detail);
  }
  return res.json();
}

export async function attachAsset(sessionId: string, assetId: string, context = ''): Promise<Asset[]> {
  return request(`/api/sessions/${sessionId}/assets`, { method: 'POST', body: JSON.stringify({ asset_id: assetId, context }) });
}

/** What a resource is for in this meeting; the summary is told. */
export async function setAssetContext(sessionId: string, assetId: string, context: string): Promise<Asset[]> {
  return request(`/api/sessions/${sessionId}/assets/${assetId}`, { method: 'PATCH', body: JSON.stringify({ context }) });
}

export async function detachAsset(sessionId: string, assetId: string): Promise<Asset[]> {
  return request(`/api/sessions/${sessionId}/assets/${assetId}`, { method: 'DELETE' });
}

export function assetFileUrl(assetId: string): string {
  return connectionState.withToken(`${base()}/api/assets/${assetId}/file`);
}

/** Choose a meeting's type (a name from settings.meeting_types, or "none"). */
export async function setMeetingType(sessionId: string, name: string): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/meeting-type`, { method: 'PUT', body: JSON.stringify({ name }) });
}

/** Starter meeting types to copy into Settings (backend services/meeting_type_presets.py). */
export async function listMeetingTypePresets(): Promise<MeetingType[]> {
  return request('/api/meeting-types/presets');
}

/** The type suggested while the meeting was recorded, or null. */
export async function getTypeSuggestion(sessionId: string): Promise<TypeSuggestion | null> {
  return request(`/api/sessions/${sessionId}/type-suggestion`);
}

export async function dismissTypeSuggestion(sessionId: string): Promise<void> {
  await request(`/api/sessions/${sessionId}/type-suggestion/dismiss`, { method: 'POST' });
}

/** Every meeting of this meeting's calendar series gets the type (this one included). */
export async function useTypeForSeries(sessionId: string, name: string): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/meeting-type/series`, { method: 'POST', body: JSON.stringify({ name }) });
}

/** A meeting's agenda, in order (the copilot marks points covered as they come up). */
export async function setAgenda(sessionId: string, items: AgendaItem[]): Promise<AgendaItem[]> {
  return request(`/api/sessions/${sessionId}/agenda`, { method: 'PUT', body: JSON.stringify({ items }) });
}

/** A meeting's parts, files, audio waiting to be saved, and log (services/history.py). */
export async function getHistory(sessionId: string): Promise<SessionHistory> {
  return request(`/api/sessions/${sessionId}/history`);
}

/** Save audio recorded but not in the meeting yet (an interrupted recording) as its next part. */
export async function recoverSession(sessionId: string): Promise<Job> {
  return request(`/api/sessions/${sessionId}/recover`, { method: 'POST' });
}

/** Mark a moment of a meeting: `at` seconds on its timeline, or (while recording) now. */
export async function addBookmark(sessionId: string, at?: number, note = ''): Promise<Bookmark> {
  return request(`/api/sessions/${sessionId}/bookmarks`, {
    method: 'POST',
    body: JSON.stringify({ at: at ?? null, note })
  });
}

export async function updateBookmark(sessionId: string, id: string, note: string): Promise<Bookmark> {
  return request(`/api/sessions/${sessionId}/bookmarks/${id}`, { method: 'PATCH', body: JSON.stringify({ note }) });
}

export async function deleteBookmark(sessionId: string, id: string): Promise<void> {
  await request(`/api/sessions/${sessionId}/bookmarks/${id}`, { method: 'DELETE' });
}

/** Live lines marked "Not said" while recording; the final transcript leaves them out. */
export async function getLiveFlags(sessionId: string): Promise<LiveFlag[]> {
  return request(`/api/sessions/${sessionId}/live-flags`);
}

/** Mark a live line (its source and the seconds the live_segment event gave) as not said. */
export async function addLiveFlag(
  sessionId: string,
  line: { source: string; start: number; end: number; text: string }
): Promise<LiveFlag> {
  return request(`/api/sessions/${sessionId}/live-flags`, { method: 'POST', body: JSON.stringify(line) });
}

export async function deleteLiveFlag(sessionId: string, flagId: string): Promise<void> {
  await request(`/api/sessions/${sessionId}/live-flags/${flagId}`, { method: 'DELETE' });
}

/** Live lines corrected while recording; the final transcript makes the same corrections. */
export async function getLiveEdits(sessionId: string): Promise<LiveEdit[]> {
  return request(`/api/sessions/${sessionId}/live-edits`);
}

/** Correct a live line (its source and the seconds the live_segment event gave). Text set back to
 *  what was heard takes the correction back: null. */
export async function setLiveEdit(
  sessionId: string,
  line: { source: string; start: number; end: number; heard: string; text: string }
): Promise<LiveEdit | null> {
  return request(`/api/sessions/${sessionId}/live-edits`, { method: 'PUT', body: JSON.stringify(line) });
}

/** Glossary entries a transcript correction suggests (a misheard name, product, acronym). */
export async function suggestGlossary(before: string, after: string): Promise<GlossarySuggestion[]> {
  return request('/api/glossary/suggest', { method: 'POST', body: JSON.stringify({ before, after }) });
}

/** Add `heard -> correct` to the glossary; with a session, also fix the rest of its transcript. */
export async function addGlossaryCorrection(
  heard: string,
  correct: string,
  sessionId?: string
): Promise<AddCorrectionResult> {
  return request('/api/glossary/corrections', {
    method: 'POST',
    body: JSON.stringify({ heard, correct, session_id: sessionId ?? null })
  });
}

export async function getJob(jobId: string): Promise<Job> {
  return request(`/api/jobs/${jobId}`);
}

export async function cancelJob(jobId: string): Promise<Job> {
  return request(`/api/jobs/${jobId}/cancel`, { method: 'POST' });
}

// Models & Summarization
export async function listModels(): Promise<ProviderModels[]> {
  return request('/api/models');
}

export async function summarizeSession(
  sessionId: string,
  provider = '',
  model = '',
  style = '',
  revise = ''
): Promise<Job> {
  return request(`/api/sessions/${sessionId}/summarize`, {
    method: 'POST',
    body: JSON.stringify({ provider, model, style, revise })
  });
}

export async function listSummaryStyles(): Promise<SummaryStyle[]> {
  return request('/api/summary-styles');
}

export async function getExportMarkdown(sessionId: string): Promise<{ markdown: string }> {
  return request(`/api/sessions/${sessionId}/export/markdown`);
}

/** The meeting as one markdown file with only the chosen parts (Export tab, "Download as markdown"). */
export async function exportMarkdownParts(
  sessionId: string,
  body: MarkdownExportRequest
): Promise<MarkdownExport> {
  return request(`/api/sessions/${sessionId}/export/markdown`, {
    method: 'POST',
    body: JSON.stringify(body)
  });
}

/** Write that file to a path the desktop's save dialog chose (this computer only). */
export async function saveMarkdownParts(
  sessionId: string,
  body: MarkdownExportRequest & { path: string }
): Promise<{ path: string }> {
  return request(`/api/sessions/${sessionId}/export/markdown/save`, {
    method: 'POST',
    body: JSON.stringify(body)
  });
}

/** Send the meeting to Notion: a page the first time, its content replaced after. */
export async function sendToNotion(sessionId: string): Promise<NotionResult> {
  return request(`/api/sessions/${sessionId}/export/notion`, { method: 'POST' });
}

/** Where the meeting went in Notion (empty when never sent). */
export async function getNotionState(sessionId: string): Promise<NotionState> {
  return request(`/api/sessions/${sessionId}/export/notion`);
}

/** Several meetings to Notion, as a `notion_export` job. */
export async function sendManyToNotion(sessionIds: string[]): Promise<Job> {
  return request('/api/export/notion', { method: 'POST', body: JSON.stringify({ session_ids: sessionIds }) });
}

/** Can the Notion token reach the configured page or database. */
export async function checkNotion(): Promise<NotionCheck> {
  return request('/api/export/notion/check', { method: 'POST' });
}

/** Whether a Google account is connected for Google Docs. */
export async function googleStatus(): Promise<GoogleStatus> {
  return request('/api/export/google/status');
}

/** Start signing in to Google: open the returned URL in the browser (this computer only). */
export async function googleConnect(): Promise<{ auth_url: string }> {
  return request('/api/export/google/connect', { method: 'POST' });
}

/** Forget the Google account. */
export async function googleDisconnect(): Promise<GoogleStatus> {
  return request('/api/export/google/disconnect', { method: 'POST' });
}

/** Send the meeting to Google Docs: a Doc the first time, its content replaced after. */
export async function sendToGoogleDocs(sessionId: string): Promise<GoogleDocResult> {
  return request(`/api/sessions/${sessionId}/export/google-docs`, { method: 'POST' });
}

/** Where the meeting went in Google Docs (empty when never sent). */
export async function getGoogleDocState(sessionId: string): Promise<GoogleDocState> {
  return request(`/api/sessions/${sessionId}/export/google-docs`);
}

/** Several meetings to Google Docs, as a `google_docs_export` job. */
export async function sendManyToGoogleDocs(sessionIds: string[]): Promise<Job> {
  return request('/api/export/google-docs', { method: 'POST', body: JSON.stringify({ session_ids: sessionIds }) });
}

/** Example export templates to copy from. */
export async function listTemplateStarters(): Promise<ExportTemplate[]> {
  return request('/api/export/templates/starters');
}

/** Does an export template compile (its error and line when not). */
export async function checkTemplate(body: string): Promise<TemplateCheckResult> {
  return request('/api/export/templates/check', { method: 'POST', body: JSON.stringify({ body }) });
}

/** The transcript as SRT or WebVTT subtitles. */
export async function exportSubtitles(sessionId: string, body: SubtitlesRequest): Promise<SubtitlesExport> {
  return request(`/api/sessions/${sessionId}/export/subtitles`, { method: 'POST', body: JSON.stringify(body) });
}

export async function saveSubtitles(
  sessionId: string,
  body: SubtitlesRequest & { path: string }
): Promise<{ path: string }> {
  return request(`/api/sessions/${sessionId}/export/subtitles/save`, { method: 'POST', body: JSON.stringify(body) });
}

/** Several meetings as one markdown file or a zip: the file itself and its name. */
export async function exportManyMarkdown(body: ManyMarkdownRequest): Promise<{ blob: Blob; filename: string }> {
  const res = await fetch(`${base()}/api/export/markdown`, {
    method: 'POST',
    body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', ...connectionState.headers() }
  });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* plain text */
    }
    throw new Error(`${res.status}: ${detail}`);
  }
  const name = res.headers.get('x-filename');
  const fallback = body.format === 'zip' ? 'meetings.zip' : 'meetings.md';
  return { blob: await res.blob(), filename: name ? decodeURIComponent(name) : fallback };
}

export async function saveManyMarkdown(body: ManyMarkdownRequest & { path: string }): Promise<{ path: string }> {
  return request('/api/export/markdown/save', { method: 'POST', body: JSON.stringify(body) });
}

// Export
export async function exportToObsidian(
  sessionId: string
): Promise<{ path: string; message: string }> {
  return request(`/api/sessions/${sessionId}/export/obsidian`, { method: 'POST' });
}

/** Write every summarized meeting to the vault again (an `obsidian_export_all` job). */
export async function exportAllToObsidian(): Promise<Job> {
  return request('/api/export/obsidian/all', { method: 'POST' });
}

// Settings
export async function getSettings(): Promise<SettingsResponse> {
  return request('/api/settings');
}

export async function updateSettings(update: SettingsUpdate): Promise<SettingsResponse> {
  return request('/api/settings', { method: 'PUT', body: JSON.stringify(update) });
}

// Speakers
export async function getSessionSpeakers(sessionId: string): Promise<SessionSpeaker[]> {
  return request(`/api/sessions/${sessionId}/speakers`);
}

export async function renameSessionSpeaker(
  sessionId: string,
  label: string,
  name: string,
  enroll = true
): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/speakers/rename`, {
    method: 'POST',
    body: JSON.stringify({ label, name, enroll })
  });
}

export async function makeQuote(
  sessionId: string,
  firstIdx: number,
  lastIdx: number,
  audio: boolean
): Promise<Quote> {
  return request(`/api/sessions/${sessionId}/clip`, {
    method: 'POST',
    body: JSON.stringify({ first_idx: firstIdx, last_idx: lastIdx, audio })
  });
}

export function clipUrl(sessionId: string, clipId: string): string {
  return connectionState.withToken(`${base()}/api/sessions/${sessionId}/clips/${clipId}`);
}

export async function saveClip(sessionId: string, clipId: string, path: string): Promise<{ path: string }> {
  return request(`/api/sessions/${sessionId}/clips/${clipId}/save`, {
    method: 'POST',
    body: JSON.stringify({ path })
  });
}

// Encryption at rest
// ---- people on a team server (backend services/users.py) ------------------------------

export async function getMe(): Promise<Me> {
  return request('/api/users/me');
}

export async function redeemInvite(code: string, device: string): Promise<{ token: string; user: UserInfo }> {
  return request('/api/users/redeem', { method: 'POST', body: JSON.stringify({ code, device }) });
}

export async function signOut(): Promise<void> {
  await request('/api/users/me/signout', { method: 'POST' });
}

export async function getMyPrefs(): Promise<UserPrefs> {
  return request('/api/users/me/prefs');
}

export async function setMyPrefs(prefs: UserPrefs): Promise<UserPrefs> {
  return request('/api/users/me/prefs', { method: 'PUT', body: JSON.stringify(prefs) });
}

export async function getShares(sessionId: string): Promise<Shares> {
  return request(`/api/sessions/${sessionId}/shares`);
}

export async function setShares(sessionId: string, team: boolean, userIds: string[]): Promise<Shares> {
  return request(`/api/sessions/${sessionId}/shares`, { method: 'PUT', body: JSON.stringify({ team, user_ids: userIds }) });
}

export async function listUsers(): Promise<UserInfo[]> {
  return request('/api/users');
}

export async function addUser(name: string, email: string, role: string): Promise<UserInvite> {
  return request('/api/users', { method: 'POST', body: JSON.stringify({ name, email, role }) });
}

export async function changeUser(
  id: string,
  change: { name?: string; email?: string; role?: string; disabled?: boolean }
): Promise<UserInfo> {
  return request(`/api/users/${id}`, { method: 'PATCH', body: JSON.stringify(change) });
}

export async function inviteUser(id: string): Promise<UserInvite> {
  return request(`/api/users/${id}/invite`, { method: 'POST' });
}

export async function signOutUser(id: string): Promise<void> {
  await request(`/api/users/${id}/signout`, { method: 'POST' });
}

export async function getEncryption(): Promise<EncryptionStatus> {
  return request('/api/encryption');
}

export async function enableEncryption(): Promise<EncryptionEnabled> {
  return request('/api/encryption/enable', { method: 'POST' });
}

export async function disableEncryption(): Promise<EncryptionStatus> {
  return request('/api/encryption/disable', { method: 'POST' });
}

export async function unlockEncryption(recoveryCode: string): Promise<EncryptionStatus> {
  return request('/api/encryption/unlock', {
    method: 'POST',
    body: JSON.stringify({ recovery_code: recoveryCode })
  });
}

export async function setSpeakersReviewed(sessionId: string, reviewed = true): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/speakers/reviewed`, {
    method: 'POST',
    body: JSON.stringify({ reviewed })
  });
}

export async function listSpeakers(): Promise<SpeakerProfile[]> {
  return request('/api/speakers');
}

export async function renameSpeakerProfile(id: string, name: string): Promise<SpeakerProfile> {
  return request(`/api/speakers/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) });
}

export async function deleteSpeakerProfile(id: string): Promise<void> {
  return request(`/api/speakers/${id}`, { method: 'DELETE' });
}

// Transcript editing
export async function updateSegment(
  sessionId: string,
  idx: number,
  update: { text?: string; speaker?: string }
): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/segments/${idx}`, {
    method: 'PATCH',
    body: JSON.stringify(update)
  });
}

export async function deleteSegment(sessionId: string, idx: number): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/segments/${idx}`, { method: 'DELETE' });
}

export async function insertSegment(
  sessionId: string,
  index: number,
  segment: TranscriptSegment
): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/segments`, {
    method: 'POST',
    body: JSON.stringify({ index, segment })
  });
}

export async function mergeSegmentUp(sessionId: string, idx: number): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/segments/${idx}/merge`, { method: 'POST' });
}

export async function splitSegment(
  sessionId: string,
  idx: number,
  offset: number
): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/segments/${idx}/split`, {
    method: 'POST',
    body: JSON.stringify({ offset })
  });
}

// Search
export async function search(q: string, limit = 20): Promise<SearchHit[]> {
  return request(`/api/search?q=${encodeURIComponent(q)}&limit=${limit}`);
}

// Playback & import
export function audioUrl(sessionId: string, recordingId?: string): string {
  const q = recordingId ? `?recording=${encodeURIComponent(recordingId)}` : '';
  return connectionState.withToken(`${base()}/api/audio/file/${sessionId}${q}`);
}

export async function getTeam(): Promise<TeamStatus> {
  return request('/api/team');
}

/** Share this computer with a team, or change how (only from the desktop app on this computer). */
export async function setTeam(change: {
  enabled?: boolean;
  name?: string;
  keep_sharing_after_quit?: boolean;
  keep_awake_while_sharing?: boolean;
  tailscale_cert?: boolean;
}): Promise<TeamStatus> {
  return request('/api/team', { method: 'PUT', body: JSON.stringify(change) });
}

export async function getLocalModel(): Promise<LocalModelStatus> {
  return request('/api/local-model');
}

export async function downloadLocalModel(model: string): Promise<Job> {
  return request('/api/local-model/download', { method: 'POST', body: JSON.stringify({ model }) });
}

export async function removeLocalModel(model: string): Promise<void> {
  await request(`/api/local-model/${model}`, { method: 'DELETE' });
}

export async function pullOllamaModel(model: string): Promise<Job> {
  return request('/api/ollama/pull', { method: 'POST', body: JSON.stringify({ model }) });
}

/** Download the speech and search models now (a `prepare_models` job), as setup does. */
export async function prepareModels(): Promise<Job> {
  return request('/api/system/prepare', { method: 'POST' });
}

/** Install Phonon-2 for English transcription (an `install_phonon` job, about 1 GB). */
export async function installPhonon(): Promise<Job> {
  return request('/api/system/phonon', { method: 'POST' });
}

/** Remove Phonon-2 (its environment and model); a transcriber set to it then uses Parakeet. */
export async function removePhonon(): Promise<void> {
  await request('/api/system/phonon', { method: 'DELETE' });
}

/** A short real meeting (AMI corpus) imported, transcribed and summarized: try the app first. */
export async function importSample(): Promise<StopRecordingResponse> {
  return request('/api/audio/sample', { method: 'POST' });
}

/** A meeting from a video, podcast episode or audio file link: made at once; its `import_link` job
 * downloads, transcribes, picks a meeting type and summarizes (backend services/media_link.py). */
export async function importLink(
  url: string,
  opts: { name?: string; summarize?: boolean } = {}
): Promise<ImportLinkResponse> {
  return request('/api/links/import', {
    method: 'POST',
    body: JSON.stringify({ url, name: opts.name ?? null, summarize: opts.summarize ?? null })
  });
}

/** The link downloader (yt-dlp and Deno, kept up to date by the backend). */
export async function getLinkTool(): Promise<LinkTool> {
  return request('/api/links/tool');
}

/** Install or update yt-dlp and Deno now (an `install_link_tool` job). */
export async function updateLinkTool(): Promise<Job> {
  return request('/api/links/tool', { method: 'POST' });
}

export async function removeLinkTool(): Promise<void> {
  await request('/api/links/tool', { method: 'DELETE' });
}

export async function importAudio(
  file: File,
  opts: { name?: string; transcribe?: boolean; sessionId?: string; forTeam?: boolean } = {}
): Promise<StopRecordingResponse> {
  const form = new FormData();
  form.append('file', file, file.name);
  if (opts.name) form.append('name', opts.name);
  if (opts.sessionId) form.append('session_id', opts.sessionId); // added as the meeting's next part
  if (opts.transcribe === false) form.append('transcribe', 'false');
  if (opts.forTeam) form.append('for_team', 'true'); // recorded here, moves to the team once transcribed
  const res = await fetch(`${base()}/api/audio/import`, {
    method: 'POST',
    body: form,
    headers: connectionState.headers()
  });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* plain text */
    }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json();
}

// Echo cancellation
export type { EchoCancelStatus };

export async function getEchoCancel(): Promise<EchoCancelStatus> {
  if (connectionState.devicesAreLocal) return getLocalEchoCancel();
  return request('/api/audio/echo-cancel');
}

/** `mic`: the microphone's node name to cancel echo on ("" = the default source; omitted = keep).
 * `noise`: DeepFilterNet behind it, and how far it turns noise down in dB (omitted = keep);
 * turning it on downloads the plugin first, so that call can take a while. */
export async function setEchoCancel(
  enabled: boolean,
  mic?: string,
  noise?: { noise_suppression?: boolean; noise_suppression_db?: number; noise_suppression_record?: boolean; make_default?: boolean },
): Promise<EchoCancelStatus> {
  if (connectionState.devicesAreLocal) return setLocalEchoCancel(enabled, mic, noise);
  return request('/api/audio/echo-cancel', {
    method: 'POST',
    body: JSON.stringify({ enabled, mic, ...noise }),
  });
}

// Ask across meetings
export async function askQuestion(question: string, provider = '', model = ''): Promise<Job> {
  return request('/api/ask', { method: 'POST', body: JSON.stringify({ question, provider, model }) });
}

export async function listAsks(limit = 50): Promise<Ask[]> {
  return request(`/api/asks?limit=${limit}`);
}

export async function deleteAsk(id: string): Promise<void> {
  return request(`/api/asks/${id}`, { method: 'DELETE' });
}

export async function getSessionStats(id: string): Promise<MeetingStats> {
  return request(`/api/sessions/${id}/stats`);
}

export async function draftFollowup(sessionId: string, style: 'email' | 'chat'): Promise<Job> {
  return request(`/api/sessions/${sessionId}/followup`, { method: 'POST', body: JSON.stringify({ style }) });
}

export async function getBrief(title: string, attendees: string[], exclude?: string): Promise<Brief> {
  const q = new URLSearchParams({ title });
  for (const a of attendees) q.append('attendees', a);
  if (exclude) q.set('exclude', exclude);
  return request(`/api/brief?${q}`);
}

export async function getIndexStatus(): Promise<IndexStatus> {
  return request('/api/search/index');
}

export async function rebuildIndex(): Promise<IndexStatus> {
  return request('/api/search/index/rebuild', { method: 'POST' });
}

export async function listPeople(): Promise<PersonSummary[]> {
  return request('/api/people');
}

export async function getPerson(name: string): Promise<PersonDetail> {
  return request(`/api/people/${encodeURIComponent(name)}`);
}

export async function listOrganizations(): Promise<OrganizationSummary[]> {
  return request('/api/organizations');
}

export async function getOrganization(id: string): Promise<OrganizationDetail> {
  return request(`/api/organizations/${id}`);
}

export async function saveOrganization(
  body: { name: string; members: { name: string; email?: string; source?: 'manual' | 'hubspot' }[] },
  id?: string
): Promise<Organization> {
  return request(id ? `/api/organizations/${id}` : '/api/organizations', {
    method: id ? 'PUT' : 'POST',
    body: JSON.stringify(body)
  });
}

export async function deleteOrganization(id: string): Promise<void> {
  await request(`/api/organizations/${id}`, { method: 'DELETE' });
}

export async function syncOrganizationsFromHubSpot(): Promise<HubSpotSync> {
  return request('/api/organizations/sync-hubspot', { method: 'POST' });
}

export async function listTopics(): Promise<TopicCount[]> {
  return request('/api/topics');
}

/** Rename a topic across meetings, or merge it into another (an existing topic's name). */
export async function renameTopic(old: string, name: string): Promise<{ meetings: number; remembered: boolean }> {
  return request('/api/topics/rename', { method: 'POST', body: JSON.stringify({ old, new: name }) });
}

export async function getThread(q: string): Promise<Thread> {
  return request(`/api/topics/thread?q=${encodeURIComponent(q)}`);
}

export async function summarizeThread(q: string): Promise<Job> {
  return request('/api/topics/thread/summary', { method: 'POST', body: JSON.stringify({ q }) });
}

export async function saveTopicNote(query: string, explanation = ''): Promise<{ path: string; message: string }> {
  return request('/api/topics/obsidian', { method: 'POST', body: JSON.stringify({ query, explanation }) });
}

export async function saveAskNote(askId: string): Promise<{ path: string; message: string }> {
  return request(`/api/asks/${askId}/obsidian`, { method: 'POST' });
}

export async function setLocalOnly(sessionId: string, localOnly: boolean): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/local-only`, {
    method: 'PUT',
    body: JSON.stringify({ local_only: localOnly })
  });
}

export async function getPhoneLink(): Promise<PhoneLink> {
  return request('/api/server/phone');
}

type PairingKind = 'phone' | 'desktop' | 'sync' | 'contact';

/** Fired after `preparePairing`, with its answer: the Settings form takes the new state, or its
 * next Save would turn remote access off again. */
export const PAIRING_PREPARED = 'mnemosyne:pairing-prepared';

/**
 * Make this computer ready for a pairing: the backend makes the API token (and, for everything
 * but a phone, turns remote access on and waits for it). When it made the token, this window is
 * the one that sent none, and it must carry the new one from now on or its next request is
 * refused. Call it before any pairing route; it throws the backend's reason when it cannot.
 */
export async function preparePairing(kind: PairingKind): Promise<void> {
  const r = await request<PrepareResult>('/api/pairing/prepare', {
    method: 'POST',
    body: JSON.stringify({ kind })
  });
  if (r.new_api_token) connectionState.save(connectionState.url, r.new_api_token, connectionState.remote);
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(PAIRING_PREPARED, { detail: r }));
}

/** A one-time pairing code: for a phone, the phone page addresses carrying it; for a computer,
 * the invite to paste on it. The API token and remote access are made first. */
/** A one-time pairing code; `minutes` is how long it works (the backend's default is an hour). */
export async function createPairingCode(kind: PairingKind = 'phone', minutes?: number): Promise<PairingCode> {
  await preparePairing(kind);
  return request('/api/pairing/codes', { method: 'POST', body: JSON.stringify({ kind, minutes }) });
}

/** Everything connected to this computer in one list: phones, computers, sync peers, contacts. */
export async function getConnectedDevices(): Promise<ConnectedDevice[]> {
  return request('/api/connections/devices');
}

/** Remove one of them: `device.remove` is the path to DELETE (the route differs by kind). */
export async function removeConnectedDevice(path: string): Promise<void> {
  await request(path, { method: 'DELETE' });
}

/** `main`, or `team` on a team server. */
export async function getSystemRole(): Promise<SystemRole> {
  return request('/api/system/role');
}

// ---- Sharing with people (contacts and per-meeting shares) -------------------------------------

export async function getContacts(): Promise<ContactsResponse> {
  return request('/api/contacts');
}

/** A one-time contact code; `invite` is what the other person pastes in their app. */
export async function createContactCode(minutes?: number): Promise<PairingCode> {
  await preparePairing('contact');
  return request('/api/contacts/codes', { method: 'POST', body: JSON.stringify({ minutes }) });
}

export async function pairContact(invite: string): Promise<ContactInfo> {
  await preparePairing('contact');
  return request('/api/contacts/pair', { method: 'POST', body: JSON.stringify({ invite }) });
}

/** An empty name goes back to the one on their card. */
export async function renameContact(person: string, name: string): Promise<ContactInfo> {
  return request(`/api/contacts/${person}`, { method: 'PATCH', body: JSON.stringify({ name }) });
}

export async function removeContact(person: string): Promise<void> {
  await request(`/api/contacts/${person}`, { method: 'DELETE' });
}

export async function pullContact(person: string): Promise<ContactPullInfo> {
  return request(`/api/contacts/${person}/pull`, { method: 'POST' });
}

export async function getPeerShares(sessionId: string): Promise<PeerShareInfo[]> {
  return request(`/api/sessions/${sessionId}/peer-shares`);
}

export async function putPeerShare(sessionId: string, person: string, parts: ShareParts): Promise<PeerShareInfo> {
  return request(`/api/sessions/${sessionId}/peer-shares/${person}`, { method: 'PUT', body: JSON.stringify(parts) });
}

export async function removePeerShare(sessionId: string, person: string): Promise<void> {
  await request(`/api/sessions/${sessionId}/peer-shares/${person}`, { method: 'DELETE' });
}

/** 404 when the meeting is not shared with this person. */
export async function getShareStatus(sessionId: string): Promise<ShareStatus> {
  return request(`/api/sessions/${sessionId}/share-status`);
}

export async function getRemoteAccess(): Promise<RemoteAccess> {
  return request('/api/pairing/remote');
}

export async function listPairedDevices(): Promise<PairedDevice[]> {
  return request('/api/pairing/devices');
}

export async function removePairedDevice(id: string): Promise<void> {
  await request(`/api/pairing/devices/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export async function getSyncStatus(): Promise<SyncStatus> {
  return request('/api/sync/status');
}

export async function syncPair(invite: string, name = ''): Promise<void> {
  await preparePairing('sync');
  await request('/api/sync/pair', { method: 'POST', body: JSON.stringify({ invite, name }) });
}

export async function syncNow(): Promise<void> {
  await request('/api/sync/now', { method: 'POST' });
}

export async function removeSyncPeer(id: string): Promise<void> {
  await request(`/api/sync/peers/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export async function getSystemInfo(): Promise<SystemInfo> {
  return request('/api/system');
}

export async function getDiagnostics(): Promise<Diagnostics> {
  return request('/api/system/diagnostics');
}

export async function getCopilotNotes(sessionId: string): Promise<CopilotNotes | null> {
  return request(`/api/sessions/${sessionId}/copilot`);
}

export async function askCopilot(sessionId: string, question: string): Promise<Job> {
  return request(`/api/sessions/${sessionId}/copilot/ask`, { method: 'POST', body: JSON.stringify({ question }) });
}

// Action items across meetings
export async function listActionItems(status: 'open' | 'done' | 'all' = 'open'): Promise<TaskItem[]> {
  return request(`/api/action-items?status=${status}`);
}

export async function setActionItemDone(sessionId: string, idx: number, done: boolean): Promise<TaskItem> {
  return request(`/api/sessions/${sessionId}/action-items/${idx}`, {
    method: 'PATCH',
    body: JSON.stringify({ done })
  });
}

/** Change an action item's text, owner, due date (null clears them), done or follow (star) state;
 * fields left out stay. */
export async function updateActionItem(
  sessionId: string,
  idx: number,
  changes: { text?: string; owner?: string | null; due?: string | null; done?: boolean; follow?: boolean }
): Promise<TaskItem> {
  return request(`/api/sessions/${sessionId}/action-items/${idx}`, {
    method: 'PATCH',
    body: JSON.stringify(changes)
  });
}

// Tasks across meetings: one object per task, linked action items share it (backend task_links.py)
export async function listTasks(status: 'open' | 'done' | 'all' = 'all'): Promise<TaskObject[]> {
  return request(`/api/tasks?status=${status}`);
}

/** Tick or star a whole task: every meeting that mentions it follows. */
export async function updateTask(key: string, changes: { done?: boolean; follow?: boolean }): Promise<TaskObject> {
  return request(`/api/tasks/${encodeURIComponent(key)}`, { method: 'PATCH', body: JSON.stringify(changes) });
}

/** Change an action item typed in the notes: done, follow or due (null clears it). Text and owner change in the notes. */
export async function updateNotesItem(
  sessionId: string,
  itemId: string,
  changes: { done?: boolean; follow?: boolean; due?: string | null }
): Promise<TaskItem> {
  return request(`/api/sessions/${sessionId}/notes-items/${encodeURIComponent(itemId)}`, {
    method: 'PATCH',
    body: JSON.stringify(changes)
  });
}

type ItemRef = { session_id: string; item_id: string };
const itemRef = (m: TaskMention): ItemRef => ({ session_id: m.session_id, item_id: m.item_id });

/** Make two action items one task (or merge their tasks); the first one's state wins. */
export async function linkTasks(a: TaskMention, b: TaskMention): Promise<TaskObject> {
  return request('/api/tasks/link', { method: 'POST', body: JSON.stringify({ a: itemRef(a), b: itemRef(b) }) });
}

/** Take one meeting's item out of a task; it becomes a task of its own. */
export async function unlinkTaskMention(key: string, m: TaskMention): Promise<TaskObject> {
  return request(
    `/api/tasks/${encodeURIComponent(key)}/mentions/${encodeURIComponent(m.session_id)}/${encodeURIComponent(m.item_id)}`,
    { method: 'DELETE' }
  );
}

export async function listTaskSuggestions(): Promise<TaskSuggestion[]> {
  return request('/api/tasks/suggestions');
}

export async function applyTaskSuggestion(s: TaskSuggestion): Promise<TaskObject> {
  return request('/api/tasks/suggestions/apply', { method: 'POST', body: JSON.stringify({ a: itemRef(s.a), b: itemRef(s.b) }) });
}

/** Never suggest these two together again. Answers 204, so it does not go through request(). */
export async function dismissTaskSuggestion(s: TaskSuggestion): Promise<void> {
  const res = await fetch(`${base()}/api/tasks/suggestions/dismiss`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...connectionState.headers() },
    body: JSON.stringify({ a: itemRef(s.a), b: itemRef(s.b) })
  });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* plain text */
    }
    throw new Error(`${res.status}: ${detail}`);
  }
}

// Links between meetings: the same task or decision in other meetings
export async function getSessionLinks(sessionId: string): Promise<SessionLinks> {
  return request(`/api/sessions/${encodeURIComponent(sessionId)}/links`);
}

export async function listDecisions(linked?: boolean): Promise<DecisionObject[]> {
  return request(`/api/decisions${linked === undefined ? '' : `?linked=${linked}`}`);
}

/** Say two decisions are one; the newer meeting's wording becomes the current one. */
export async function linkDecisions(
  a: { session_id: string; decision_id: string },
  b: { session_id: string; decision_id: string }
): Promise<DecisionObject> {
  return request('/api/decisions/link', { method: 'POST', body: JSON.stringify({ a, b }) });
}

/** Take one meeting's decision out of its object; it stands alone again. */
export async function unlinkDecisionMention(key: string, sessionId: string, decisionId: string): Promise<DecisionObject> {
  return request(
    `/api/decisions/${encodeURIComponent(key)}/mentions/${encodeURIComponent(sessionId)}/${encodeURIComponent(decisionId)}`,
    { method: 'DELETE' }
  );
}

// Digests
export async function createDigest(start: string, end: string, provider = '', model = ''): Promise<Job> {
  return request('/api/digests', { method: 'POST', body: JSON.stringify({ start, end, provider, model }) });
}

export async function listDigests(limit = 50): Promise<Digest[]> {
  return request(`/api/digests?limit=${limit}`);
}

export async function deleteDigest(id: string): Promise<void> {
  return request(`/api/digests/${id}`, { method: 'DELETE' });
}

// Storage
export async function getStorage(): Promise<StorageReport> {
  return request('/api/storage');
}

// Backups
export async function getBackups(): Promise<BackupStatus> {
  return request('/api/backup');
}

export async function backUpNow(): Promise<Job> {
  return request('/api/backup', { method: 'POST' });
}

/** Stage a restore (a backup in the backup folder, by name); the backend applies it when it
 *  next starts. */
export async function restoreBackup(name: string): Promise<RestoreResponse> {
  return request('/api/backup/restore', { method: 'POST', body: JSON.stringify({ name }) });
}

export async function deleteSessionAudio(sessionId: string, reason = ''): Promise<SessionDetail> {
  const q = reason ? `?reason=${encodeURIComponent(reason)}` : '';
  return request(`/api/sessions/${sessionId}/audio${q}`, { method: 'DELETE' });
}

// ---- records (backend services/records.py) --------------------------------------------

export async function getMeetingRecord(sessionId: string): Promise<MeetingRecord> {
  return request(`/api/sessions/${sessionId}/records`);
}

export async function getRecordVersion(sessionId: string, versionId: number): Promise<RecordVersion> {
  return request(`/api/sessions/${sessionId}/versions/${versionId}`);
}

/** Earlier versions of a meeting, oldest first (quick: no seal check). */
export async function listVersions(sessionId: string): Promise<VersionInfo[]> {
  return request(`/api/sessions/${sessionId}/versions`);
}

/** Put an earlier version's summary back; the current one is kept as a version. */
export async function restoreSummaryVersion(sessionId: string, versionId: number): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/versions/${versionId}/restore-summary`, { method: 'POST' });
}

export async function setLegalHold(sessionId: string, reason: string): Promise<MeetingRecord> {
  return request(`/api/sessions/${sessionId}/legal-hold`, { method: 'PUT', body: JSON.stringify({ reason }) });
}

export async function getSupervisionQueue(): Promise<SupervisionQueueItem[]> {
  return request('/api/supervision');
}

export async function getMeetingSupervision(sessionId: string): Promise<MeetingSupervision> {
  return request(`/api/sessions/${sessionId}/supervision`);
}

export async function markReviewed(sessionId: string, note: string): Promise<MeetingSupervision> {
  return request(`/api/sessions/${sessionId}/supervision/review`, { method: 'POST', body: JSON.stringify({ note }) });
}

export async function scanForFlaggedPhrases(): Promise<Job> {
  return request('/api/supervision/scan', { method: 'POST' });
}

export async function startRecordsExport(body: {
  session_ids?: string[];
  start?: string | null;
  end?: string | null;
}): Promise<Job> {
  return request('/api/records/export', { method: 'POST', body: JSON.stringify(body) });
}

/** Where to download an export (once), token included for a plain link. */
export function recordsExportUrl(exportId: string): string {
  return connectionState.withToken(`${base()}/api/records/exports/${exportId}`);
}

export async function getDeletions(start = '', end = ''): Promise<Deletion[]> {
  const q = new URLSearchParams();
  if (start) q.set('start', start);
  if (end) q.set('end', end);
  return request(`/api/records/deletions?${q}`);
}

export async function runCleanup(days: number, dryRun: boolean): Promise<CleanupResult> {
  return request(`/api/storage/cleanup?days=${days}&dry_run=${dryRun}`, { method: 'POST' });
}

// Calendar
export async function listDesktopCalendars(): Promise<DesktopCalendar[]> {
  return request('/api/calendar/desktop');
}

export async function getCalendar(hours = 12, refresh = false): Promise<CalendarResponse> {
  return request(`/api/calendar?hours=${hours}&refresh=${refresh}`);
}

export async function setAttendees(sessionId: string, attendees: string[]): Promise<SessionDetail> {
  return request(`/api/sessions/${sessionId}/attendees`, {
    method: 'PUT',
    body: JSON.stringify({ attendees })
  });
}

// Levels and the system-audio self-test
export async function getDeviceLevel(deviceId: number, seconds = 1): Promise<Level> {
  if (connectionState.devicesAreLocal) return getLocalDeviceLevel(deviceId, seconds);
  return request(`/api/audio/level/${deviceId}?seconds=${seconds}`);
}

export async function runSelfTest(deviceId: number): Promise<SelfTestResult> {
  if (connectionState.devicesAreLocal) return runLocalSelfTest(deviceId);
  return request('/api/audio/self-test', { method: 'POST', body: JSON.stringify({ device_id: deviceId }) });
}

// GitHub issues from action items
export async function checkGitHub(): Promise<RepoCheck> {
  return request('/api/integrations/github/check');
}

export type TrackerName = 'github' | 'linear' | 'jira';
export type DestinationName = 'slack' | 'matrix';

export async function createIssues(sessionId: string, tracker: TrackerName, indices: number[]): Promise<IssueResult> {
  return request(`/api/sessions/${sessionId}/action-items/${tracker}`, {
    method: 'POST',
    body: JSON.stringify({ indices })
  });
}

export async function getIntegrations(): Promise<{ trackers: TrackerName[]; destinations: DestinationName[]; crm: 'hubspot'[] }> {
  return request('/api/integrations');
}

export async function checkIntegration(name: 'linear' | 'jira' | 'slack' | 'matrix' | 'hubspot'): Promise<{ ok: boolean; message: string }> {
  return request(`/api/integrations/${name}/check`);
}

// HubSpot: the meeting, a note and its action items as tasks, on the confirmed contacts
export async function getHubSpotState(sessionId: string): Promise<HubSpotState> {
  return request(`/api/sessions/${sessionId}/crm/hubspot`);
}

export async function getHubSpotMatches(sessionId: string): Promise<HubSpotMatches> {
  return request(`/api/sessions/${sessionId}/crm/hubspot/matches`);
}

export async function pushToHubSpot(sessionId: string, contactIds: string[]): Promise<HubSpotPushResult> {
  return request(`/api/sessions/${sessionId}/crm/hubspot`, {
    method: 'POST',
    body: JSON.stringify({ contact_ids: contactIds })
  });
}

export async function sendFollowup(sessionId: string, destination: DestinationName, text: string): Promise<{ ok: boolean; message: string }> {
  return request(`/api/sessions/${sessionId}/followup/send`, {
    method: 'POST',
    body: JSON.stringify({ destination, text })
  });
}

// Comments and threads on a meeting (backend routes/comments.py)
const commentsPath = (sessionId: string) => `/api/sessions/${encodeURIComponent(sessionId)}/comments`;

export async function listComments(sessionId: string): Promise<SessionComments> {
  return request(commentsPath(sessionId));
}

export async function addComment(sessionId: string, body: CommentCreate): Promise<Comment> {
  return request(commentsPath(sessionId), { method: 'POST', body: JSON.stringify(body) });
}

export async function editComment(sessionId: string, cid: string, text: string): Promise<Comment> {
  return request(`${commentsPath(sessionId)}/${encodeURIComponent(cid)}`, { method: 'PATCH', body: JSON.stringify({ text }) });
}

export async function deleteComment(sessionId: string, cid: string): Promise<{ deleted: boolean }> {
  return request(`${commentsPath(sessionId)}/${encodeURIComponent(cid)}`, { method: 'DELETE' });
}

export async function resolveComment(sessionId: string, cid: string): Promise<Comment> {
  return request(`${commentsPath(sessionId)}/${encodeURIComponent(cid)}/resolve`, { method: 'POST' });
}

export async function reopenComment(sessionId: string, cid: string): Promise<Comment> {
  return request(`${commentsPath(sessionId)}/${encodeURIComponent(cid)}/reopen`, { method: 'POST' });
}

/** Let readers of the published link see a reader's comment (the meeting's owner or an admin). */
export async function approveComment(sessionId: string, cid: string): Promise<Comment> {
  return request(`${commentsPath(sessionId)}/${encodeURIComponent(cid)}/approve`, { method: 'POST' });
}

/** Keep a comment from readers of the published link, whatever the approval setting. */
export async function hideComment(sessionId: string, cid: string): Promise<Comment> {
  return request(`${commentsPath(sessionId)}/${encodeURIComponent(cid)}/hide`, { method: 'POST' });
}

// Comments on a task across the meetings that mention it
export async function taskComments(key: string): Promise<ObjectComments> {
  return request(`/api/tasks/${encodeURIComponent(key)}/comments`);
}

export async function postTaskComment(key: string, text: string, parentId = ''): Promise<Comment> {
  return request(`/api/tasks/${encodeURIComponent(key)}/comments`, {
    method: 'POST',
    body: JSON.stringify({ text, parent_id: parentId })
  });
}

// Guest notes: a room on the publish host where people with a link edit the meeting's notes.
const guestPath = (sessionId: string) => `/api/sessions/${encodeURIComponent(sessionId)}/guest-notes`;

export async function getGuestNotes(sessionId: string): Promise<GuestRoom | null> {
  return request(guestPath(sessionId));
}

export async function startGuestNotes(sessionId: string): Promise<GuestRoom> {
  return request(guestPath(sessionId), { method: 'PUT' });
}

export async function endGuestNotes(sessionId: string): Promise<GuestRoom> {
  return request(`${guestPath(sessionId)}/end`, { method: 'POST' });
}

export async function newGuestLink(sessionId: string): Promise<GuestRoom> {
  return request(`${guestPath(sessionId)}/new-link`, { method: 'POST' });
}

export async function stopGuestNotes(sessionId: string): Promise<GuestRoom | null> {
  return request(guestPath(sessionId), { method: 'DELETE' });
}

// Publishing a meeting (backend routes/publishing.py): a curated, encrypted copy readers open
// with a link, or one HTML file.
export async function getPublication(sessionId: string): Promise<Publication | null> {
  return request(`/api/sessions/${sessionId}/publication`);
}

export async function getPublicationDefaults(sessionId: string): Promise<PublicationDefaults> {
  return request(`/api/sessions/${sessionId}/publication/defaults`);
}

/** The manifest readers would get, unsealed (viewer/src/format.ts `Manifest`), except that a
 * quote's clip is `{preview_url, seconds, mime}`. */
export async function previewPublication(sessionId: string, selection: PublicationSelection): Promise<unknown> {
  return request(`/api/sessions/${sessionId}/publication/preview`, {
    method: 'POST',
    body: JSON.stringify(selection)
  });
}

/** Publish, or update the live publication: a `publish` job whose result is {publication}. */
export async function publishSession(sessionId: string, selection: PublicationSelection): Promise<Job> {
  return request(`/api/sessions/${sessionId}/publication`, { method: 'PUT', body: JSON.stringify(selection) });
}

export async function unpublishSession(sessionId: string): Promise<Publication> {
  return request(`/api/sessions/${sessionId}/publication`, { method: 'DELETE' });
}

/** Replace the link: a `publish` job (unpublish, then publish with the same choices) whose result is {publication}. */
export async function replacePublication(sessionId: string): Promise<Job> {
  return request(`/api/sessions/${sessionId}/publication/replace`, { method: 'POST' });
}

/** Stop one reader (by `rid`) commenting on the published page; `hide` also hides their comments. */
export async function blockReader(sessionId: string, rid: string, hide: boolean): Promise<Publication> {
  return request(`/api/sessions/${sessionId}/publication/readers/${encodeURIComponent(rid)}/block?hide=${hide}`, {
    method: 'POST'
  });
}

/** Let a blocked reader comment again (their hidden comments stay hidden). */
export async function unblockReader(sessionId: string, rid: string): Promise<Publication> {
  return request(`/api/sessions/${sessionId}/publication/readers/${encodeURIComponent(rid)}/unblock`, {
    method: 'POST'
  });
}

export async function listPublications(): Promise<PublicationListItem[]> {
  return request('/api/publications');
}

/** One HTML file: a `publication_file` job whose result is {token, filename, size}. */
export async function startPublicationFile(
  sessionId: string,
  selection: PublicationSelection,
  password: string | null
): Promise<Job> {
  return request(`/api/sessions/${sessionId}/publication/file`, {
    method: 'POST',
    body: JSON.stringify({ selection, password })
  });
}

/** Where to fetch a made file (once: it is deleted after the download), token included. */
export function publicationFileUrl(sessionId: string, token: string): string {
  return connectionState.withToken(`${base()}/api/sessions/${sessionId}/publication/file/${encodeURIComponent(token)}`);
}

/** Write a made file to a path the desktop app's save dialog chose (the backend deletes it). */
export async function savePublicationFile(sessionId: string, token: string, path: string): Promise<{ path: string }> {
  return request(`/api/sessions/${sessionId}/publication/file/${token}/save`, {
    method: 'POST',
    body: JSON.stringify({ path })
  });
}

/** A backend-relative URL (e.g. a preview clip's `/api/audio/file/<id>#t=1,2`) made absolute,
 * with the token before the media fragment so the fragment still reaches the player. */
export function backendMediaUrl(path: string): string {
  const hash = path.indexOf('#');
  const head = hash < 0 ? path : path.slice(0, hash);
  const frag = hash < 0 ? '' : path.slice(hash);
  return connectionState.withToken(`${base()}${head}`) + frag;
}

// ---- images in the notes (routes/notes_media.py) -------------------------------------------------
// An <img> cannot carry the bearer token, so the bytes are fetched here and shown from object URLs.

const notesMediaPath = (sessionId: string, sha256: string) => `/api/sessions/${sessionId}/notes/media/${sha256}`;

/** One image of the meeting's notes as stored; null when it is not here yet (404). Other failures throw "<status>: <detail>". */
export async function getNotesMedia(sessionId: string, sha256: string): Promise<Blob | null> {
  const res = await fetch(`${base()}${notesMediaPath(sessionId, sha256)}`, { headers: connectionState.headers() });
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`${res.status}: Could not load the image`);
  return res.blob();
}

/** Store an image under its SHA-256 (201 stored, 200 already there); rejects with "<status>: <detail>". */
export async function putNotesMedia(sessionId: string, sha256: string, bytes: Uint8Array, contentType: string): Promise<void> {
  const res = await fetch(`${base()}${notesMediaPath(sessionId, sha256)}`, {
    method: 'PUT',
    body: bytes as BodyInit,
    headers: { 'Content-Type': contentType, ...connectionState.headers() }
  });
  if (res.ok) return;
  let detail = await res.text();
  try {
    detail = JSON.parse(detail).detail ?? detail;
  } catch {
    /* plain text */
  }
  throw new Error(`${res.status}: ${detail}`);
}

// ---- narration voices (routes/voices.py) -----------------------------------------------------------
// A voice is its owner's alone. Checking recordings, consent and narrating run as jobs.

/** The narration engine here: installed or not, its licence and attribution. */
export async function getVoiceEngine(): Promise<VoiceEngine> {
  return request('/api/voices/engine');
}

/** Install a narration engine (an `install_voice_engine` job). KittenTTS's weights are not open
 * source, so it needs `acceptLicense`. */
export async function installVoiceEngine(engine: string, acceptLicense: boolean): Promise<Job> {
  return request('/api/voices/engine', { method: 'POST', body: JSON.stringify({ engine, accept_license: acceptLicense }) });
}

export async function removeVoiceEngine(engine: string): Promise<void> {
  await request(`/api/voices/engine/${engine}`, { method: 'DELETE' });
}

export async function getVoiceScript(): Promise<string[]> {
  return request('/api/voices/script');
}

export async function listVoices(): Promise<Voice[]> {
  return request('/api/voices');
}

export async function createVoice(name: string, language = 'en'): Promise<Voice> {
  return request('/api/voices', { method: 'POST', body: JSON.stringify({ name, language }) });
}

export async function getVoice(voiceId: string): Promise<Voice> {
  return request(`/api/voices/${voiceId}`);
}

export async function renameVoice(voiceId: string, name: string): Promise<Voice> {
  return request(`/api/voices/${voiceId}`, { method: 'PATCH', body: JSON.stringify({ name }) });
}

/** Use clip `idx` as the voice's reference ("sounds like me"); -1 lets the engine pick. */
export async function setVoiceReference(voiceId: string, idx: number): Promise<Voice> {
  return request(`/api/voices/${voiceId}`, { method: 'PATCH', body: JSON.stringify({ reference_idx: idx }) });
}

export async function deleteVoice(voiceId: string): Promise<void> {
  await request(`/api/voices/${voiceId}`, { method: 'DELETE' });
}

async function postForm<T>(path: string, form: FormData): Promise<T> {
  const res = await fetch(`${base()}${path}`, { method: 'POST', body: form, headers: connectionState.headers() });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* plain text */
    }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json();
}

/** Add a recording: one take of a script sentence (`text` given, `single`), or a longer upload
 * the backend cuts into pieces. A `voice_audio` job whose result is `{ voice }`. */
export async function addVoiceAudio(voiceId: string, audio: Blob, filename: string, text = '', single = false): Promise<Job> {
  const form = new FormData();
  form.append('file', audio, filename);
  form.append('text', text);
  form.append('single', single ? 'true' : 'false');
  return postForm(`/api/voices/${voiceId}/audio`, form);
}

export async function correctVoiceClip(voiceId: string, idx: number, text: string): Promise<Voice> {
  return request(`/api/voices/${voiceId}/clips/${idx}`, { method: 'PATCH', body: JSON.stringify({ text }) });
}

export async function deleteVoiceClip(voiceId: string, idx: number): Promise<Voice> {
  return request(`/api/voices/${voiceId}/clips/${idx}`, { method: 'DELETE' });
}

export function voiceClipUrl(voiceId: string, idx: number): string {
  return connectionState.withToken(`${base()}/api/voices/${voiceId}/clips/${idx}/audio`);
}

/** The statement to read aloud now, with random words shown only this once. */
export async function getConsentChallenge(voiceId: string, name = ''): Promise<ConsentChallenge> {
  return request(`/api/voices/${voiceId}/consent/challenge`, { method: 'POST', body: JSON.stringify({ name }) });
}

/** The live recording of the statement: a `voice_consent` job whose result is a ConsentResult. */
export async function sendConsent(voiceId: string, audio: Blob, filename: string): Promise<Job> {
  const form = new FormData();
  form.append('file', audio, filename);
  return postForm(`/api/voices/${voiceId}/consent`, form);
}

/** Narrate in a voice (a `narrate` job; its result is `{ narration_id }`). */
export async function narrate(body: NarrationRequest): Promise<Job> {
  return request('/api/narrations', { method: 'POST', body: JSON.stringify(body) });
}

export async function listNarrations(sourceKind?: string, sourceId?: string): Promise<Narration[]> {
  const q = new URLSearchParams();
  if (sourceKind) q.set('source_kind', sourceKind);
  if (sourceId) q.set('source_id', sourceId);
  return request(`/api/narrations${q.size ? `?${q}` : ''}`);
}

export async function getNarration(narrationId: string): Promise<Narration> {
  return request(`/api/narrations/${narrationId}`);
}

export async function deleteNarration(narrationId: string): Promise<void> {
  await request(`/api/narrations/${narrationId}`, { method: 'DELETE' });
}

export function narrationAudioUrl(narrationId: string): string {
  return connectionState.withToken(`${base()}/api/narrations/${narrationId}/audio`);
}
