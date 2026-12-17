/** App-level view state shared by the shell components. */
export type Tab = 'recording' | 'transcript' | 'summary' | 'notes' | 'export';
export type BackendStatus = 'checking' | 'connected' | 'unreachable';
export type SettingsTab = 'general' | 'recording' | 'transcription' | 'ai' | 'notes' | 'voices' | 'devices';
export type ShellStage = 'installing' | 'starting' | 'ready' | 'error' | null;

/** What the main area shows when no meeting is open (an open meeting always wins). */
export type View = 'home' | 'ask' | 'tasks' | 'people' | 'topics' | 'digest' | 'review' | 'settings' | 'setup';

class UiState {
  view = $state<View>('home');
  settingsTab = $state<SettingsTab>('recording');
  activeTab = $state<Tab>('recording');
  sidebarCollapsed = $state(false);
  /** The Ctrl+K command palette, and what it asked other views to open. */
  paletteOpen = $state(false);
  /** The "Export meetings" dialog (several meetings as markdown). */
  exportMeetingsOpen = $state(false);
  /** Quit was asked for while recording (window closed, tray Quit): the quit dialog. */
  quitAsk = $state(false);
  quitSaving = $state(false);
  personRequest = $state<string | null>(null);
  /** A comment (id) the transcript should scroll to and open, set by search. */
  focusComment = $state<string | null>(null);
  /** A notes comment (id) the Notes tab should select in the text and open ("Go to" in the Comments card). */
  focusNotesComment = $state<string | null>(null);
  topicRequest = $state<string | null>(null);
  importRequest = $state(0); // bumped to open the sidebar's file picker
  linkRequest = $state(0); // bumped to open the sidebar's "import from a link" box
  /** Meetings are encrypted and the key is missing: show the unlock screen. */
  locked = $state(false);
  /** Recording needs a word on consent first (the server's require_consent, team mode). `moveId`: not a
   * recording but a meeting waiting to move to the team, which asks how its people agreed. */
  consentAsk = $state<{ fresh: boolean; moveId?: string } | null>(null);
  /** a team server and this browser is not signed in: show the sign-in screen. */
  signIn = $state(false);
  signInError = $state('');

  backendStatus = $state<BackendStatus>('checking');
  // Progress from the Tauri shell while it installs/starts the backend (release builds).
  shellStage = $state<ShellStage>(null);
  shellMessage = $state('');
  shellLog = $state<string[]>([]);
  /** Background install of the GPU extra (release builds with an NVIDIA driver). */
  gpuInstall = $state<{ state: 'installing' | 'done' | 'error'; message: string } | null>(null);

  closePanels() {
    this.view = 'home';
  }
}

export const uiState = new UiState();
