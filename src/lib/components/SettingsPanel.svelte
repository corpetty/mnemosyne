<script lang="ts">
	import { onExternalClick } from '$lib/app/externalLink.js';
	import { PAIRING_PREPARED, deleteSpeakerProfile, getSettings, getSystemInfo, getSystemRole, listModels, listSpeakers, renameSpeakerProfile, updateSettings } from '$lib/api/backend.js';
	import { loadAutoRecordSettings, openSetup, refreshMe } from '$lib/app/controller.svelte.js';
	import { updateState } from '$lib/stores/update.svelte.js';
	import { uiState } from '$lib/stores/ui.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import { connectionState, LOCAL_BACKEND, SAME_ORIGIN } from '$lib/stores/connection.svelte.js';
	import ContactsSettings from './ContactsSettings.svelte';
	import MyDevices from './MyDevices.svelte';
	import ThisComputer, { type Role } from './ThisComputer.svelte';
	import StorageSettings from './StorageSettings.svelte';
	import BackupSettings from './BackupSettings.svelte';
	import VirtualMicCard from './VirtualMicCard.svelte';
	import ObsidianExportAll from './ObsidianExportAll.svelte';
	import ExportTemplatesSettings from './ExportTemplatesSettings.svelte';
	import NotionSettings from './NotionSettings.svelte';
	import GoogleDocsSettings from './GoogleDocsSettings.svelte';
	import MeetingTypesSettings from './MeetingTypesSettings.svelte';
	import { calendarState } from '$lib/stores/calendar.svelte.js';
	import { checkGitHub, checkIntegration, getIndexStatus, listDesktopCalendars, rebuildIndex } from '$lib/api/backend.js';
	import { collectDiagnostics } from '$lib/app/diagnostics.js';
	import ReportProblem from './ReportProblem.svelte';
	import EncryptionSettings from './EncryptionSettings.svelte';
	import TeamPeopleSettings from './TeamPeopleSettings.svelte';
	import TeamHostSettings from './TeamHostSettings.svelte';
	import TeamMembership from './TeamMembership.svelte';
	import WindowSettings from './WindowSettings.svelte';
	import GpuSupportCard from './GpuSupportCard.svelte';
	import PhononCard from './PhononCard.svelte';
	import VoicesSettings from './VoicesSettings.svelte';
	import MyPreferences from './MyPreferences.svelte';
	import LocalModelCard from './LocalModelCard.svelte';
	import RecordsSettings from './RecordsSettings.svelte';
	import PublicationsList from './PublicationsList.svelte';
	import { publishingState } from '$lib/stores/publishing.svelte.js';
	import { syncState } from '$lib/stores/sync.svelte.js';
	import type { DesktopCalendar, IndexStatus, ProviderModels, SettingsResponse, SettingsUpdate, SpeakerProfile, SystemInfo } from '$lib/types/index.js';

	// a team server or a computer that hosts a team: settings belong to its admins (members and reviewers only read them).
	const readOnly = $derived(!!connectionState.me?.id && connectionState.me.role !== 'admin');
	const teamAdmin = $derived(!!connectionState.me?.team_mode && connectionState.me.role === 'admin');
	// This computer's role is derived, not stored: a team server when team mode is on (the role
	// endpoint), "uses my main computer" when this window is connected through remote access, else main.
	let systemRole = $state<'main' | 'team' | null>(null);
	let hostsTeamRole = $state<boolean | null>(null);
	$effect(() => {
		void connectionState.me?.team_mode; // a team server was started or stopped
		getSystemRole()
			.then((r) => {
				systemRole = r.role;
				hostsTeamRole = r.hosts_team;
			})
			.catch(() => {
				systemRole = null;
				hostsTeamRole = null;
			});
	});
	const teamMode = $derived(
		systemRole ? systemRole === 'team' : !!connectionState.me?.team_mode && !connectionState.me.hosts_team
	);
	const role = $derived<Role>(teamMode ? 'team' : connectionState.remote ? 'satellite' : 'main');
	// A main computer that also hosts a team (role stays main): the team section is shown there too.
	const hostsTeam = $derived(hostsTeamRole ?? !!connectionState.me?.hosts_team);
	let settings = $state<SettingsResponse | null>(null);
	let preview = $state<{ language: string; info: SystemInfo }>();
	const system = $derived(preview?.info);
	// The desktop's calendars come from GNOME Online Accounts: not on the Mac.
	const calendarSources = $derived(
		[['off', 'No calendar'], ['desktop', "This computer's calendars"], ['ics', 'Private ICS address']].filter(
			([value]) => !(value === 'desktop' && system?.platform.startsWith('Darwin'))
		)
	);
	let providers = $state<ProviderModels[]>([]);
	let voices = $state<SpeakerProfile[]>([]);
	let loading = $state(false);
	let saving = $state(false);
	let error = $state('');

	// Editable copy of the values
	let form = $state<SettingsUpdate>({});
	// Secret inputs are separate: '' = keep current, text = replace
	type SecretKey =
		| 'hf_token'
		| 'openai_api_key'
		| 'anthropic_api_key'
		| 'remote_stt_api_key'
		| 'api_token'
		| 'calendar_ics_url'
		| 'github_token'
		| 'linear_api_key'
		| 'jira_api_token'
		| 'hubspot_token'
		| 'slack_webhook_url'
		| 'matrix_access_token'
		| 'publish_host_token';
	const SECRET_KEYS: SecretKey[] = [
		'hf_token',
		'openai_api_key',
		'anthropic_api_key',
		'remote_stt_api_key',
		'api_token',
		'calendar_ics_url',
		'github_token',
		'linear_api_key',
		'jira_api_token',
		'hubspot_token',
		'slack_webhook_url',
		'matrix_access_token',
		'publish_host_token'
	];
	const emptySecrets = (): Record<SecretKey, string> => ({
		hf_token: '',
		openai_api_key: '',
		anthropic_api_key: '',
		remote_stt_api_key: '',
		api_token: '',
		calendar_ics_url: '',
		github_token: '',
		linear_api_key: '',
		jira_api_token: '',
		hubspot_token: '',
		slack_webhook_url: '',
		matrix_access_token: '',
		publish_host_token: ''
	});
	let connUrl = $state(connectionState.url);
	let connToken = $state(connectionState.token);

	async function applyConnection(url: string, token: string | null) {
		if (connectionState.remote) {
			// Leaving remote access: stop this app's tunnel and forget the other machine.
			await import('@tauri-apps/api/core')
				.then(({ invoke }) => invoke('remote_forget'))
				.catch(() => {});
		}
		// null: this computer's own backend, with the token it made for itself.
		if (token === null) connectionState.useLocal();
		else connectionState.save(url, token);
		location.reload();
	}
	let secrets = $state<Record<SecretKey, string>>(emptySecrets());
	// The effective value; sent only after the person changes it (the backend keeps "automatic" otherwise).
	let useOurServers = $state(true);
	let ourTouched = $state(false);
	const blankHost = $derived(useOurServers ? "Blank: Mnemosyne's host" : 'Blank: none, served by this computer');
	// The desktop app starts its own backend on 127.0.0.1; --host only applies to one started by hand.
	const inDesktopApp = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
	const blankRelay = $derived(useOurServers ? "Blank: Mnemosyne's relay" : 'Blank: none');

	const WHISPER_MODELS = ['tiny', 'base', 'small', 'medium', 'medium.en', 'large-v2', 'large-v3', 'large-v3-turbo'];
	const COMPUTE_TYPES = ['float16', 'int8', 'float32'];
	const SPOKEN_LANGUAGES: Record<string, string> = {
		ru: 'Russian (Русский)', en: 'English', ar: 'Arabic', zh: 'Chinese', nl: 'Dutch',
		fr: 'French', de: 'German', hi: 'Hindi', it: 'Italian', ja: 'Japanese', ko: 'Korean',
		pl: 'Polish', pt: 'Portuguese', es: 'Spanish', tr: 'Turkish', uk: 'Ukrainian'
	};
	let customLanguage = $state(false);

	// The backend resolves Automatic for the draft, not just the last saved language.
	$effect(() => {
		const language = form.language;
		if (language == null) return;
		let current = true;
		const timer = setTimeout(async () => {
			const info = await getSystemInfo(language).catch(() => null);
			if (current && info) preview = { language, info };
		}, customLanguage ? 250 : 0);
		return () => {
			current = false;
			clearTimeout(timer);
		};
	});

	const automatic = $derived(preview?.language === form.language ? system : undefined);
	const finalEngine = $derived(form.transcriber === 'auto' ? automatic?.transcriber_in_use : form.transcriber);
	const liveEngine = $derived(
		form.live_transcription && (form.live_transcriber === 'auto' ? automatic?.live_transcriber_in_use : form.live_transcriber)
	);
	const usesWhisper = $derived(finalEngine === 'whisperx' || liveEngine === 'whisperx');

	function chooseLanguage(code: string) {
		customLanguage = code === 'other';
		form.language = customLanguage ? '' : code;
	}

	function locked(field: string): boolean {
		return settings?.env_overrides.includes(field) ?? false;
	}

	async function load() {
		loading = true;
		error = '';
		try {
			settings = await getSettings();
			const v = settings.values;
			customLanguage = !!v.language && !Object.hasOwn(SPOKEN_LANGUAGES, v.language);
			useOurServers = v.use_our_servers;
			ourTouched = false;
			form = {
				phone_url: v.phone_url,
				remote_access: v.remote_access,
				remote_relays: v.remote_relays,
				transcriber: v.transcriber,
				diarizer: v.diarizer,
				transcribe_on: v.transcribe_on,
				transcribe_on_fallback: v.transcribe_on_fallback,
				language: v.language,
				max_speakers: v.max_speakers,
				local_speaker_name: v.local_speaker_name,
				remote_speaker_name: v.remote_speaker_name,
				echo_dedup: v.echo_dedup,
				mic_speech_gate: v.mic_speech_gate,
				echo_similarity: v.echo_similarity,
				auto_label_speakers: v.auto_label_speakers,
				speaker_match_threshold: v.speaker_match_threshold,
				per_source_transcription: v.per_source_transcription,
				live_transcription: v.live_transcription,
				require_consent: v.require_consent,
				records_retention_years: v.records_retention_years,
				review_phrases: v.review_phrases,
				consent_script: v.consent_script,
				live_transcriber: v.live_transcriber,
				live_interval_seconds: v.live_interval_seconds,
				unload_models_after_minutes: v.unload_models_after_minutes,
				live_diarization: v.live_diarization,
				live_rediarize: v.live_rediarize,
				live_diarizer: v.live_diarizer,
				live_speaker_threshold: v.live_speaker_threshold,
				mention_keywords: v.mention_keywords,
				live_threads: v.live_threads,
				live_adaptive: v.live_adaptive,
				copilot: v.copilot,
				copilot_interval_seconds: v.copilot_interval_seconds,
				copilot_to_notes: v.copilot_to_notes,
				summary_in_notes: v.summary_in_notes,
				whisper_model_size: v.whisper_model_size,
				whisper_compute_type: v.whisper_compute_type,
				publish_host: v.publish_host,
				publish_default_expiry_days: v.publish_default_expiry_days,
				shared_in_ask: v.shared_in_ask,
				shared_in_search: v.shared_in_search,
				shared_in_digest: v.shared_in_digest,
				shared_in_obsidian: v.shared_in_obsidian,
				allow_publishing: v.allow_publishing,
				allow_guest_notes: v.allow_guest_notes,
				guest_host: v.guest_host,
				guest_transport: v.guest_transport,
				guest_page_url: v.guest_page_url,
				guest_notes_end_hours: v.guest_notes_end_hours,
				whisper_batch_size: v.whisper_batch_size,
				parakeet_model: v.parakeet_model,
				parakeet_quantization: v.parakeet_quantization,
				onnx_provider: v.onnx_provider,
				remote_stt_url: v.remote_stt_url,
				phonon_command: v.phonon_command,
				remote_stt_model: v.remote_stt_model,
				diarization_model: v.diarization_model,
				auto_transcribe: v.auto_transcribe,
				glossary: v.glossary,
				glossary_llm_correct: v.glossary_llm_correct,
				auto_summarize: v.auto_summarize,
				auto_name_sessions: v.auto_name_sessions,
				calendar_auto_name: v.calendar_auto_name,
				calendar_source: v.calendar_source,
				calendar_desktop_calendars: v.calendar_desktop_calendars,
				github_repo: v.github_repo,
				github_labels: v.github_labels,
				linear_team: v.linear_team,
				jira_url: v.jira_url,
				jira_email: v.jira_email,
				jira_project: v.jira_project,
				jira_issue_type: v.jira_issue_type,
				hubspot_owner_email: v.hubspot_owner_email,
				hubspot_auto_push: v.hubspot_auto_push,
				matrix_homeserver: v.matrix_homeserver,
				matrix_room_id: v.matrix_room_id,
				ollama_url: v.ollama_url,
				vllm_url: v.vllm_url,
				default_provider: v.default_provider,
				default_model: v.default_model,
				cloud_redaction: v.cloud_redaction,
				cloud_models: v.cloud_models,
				redact_exports: v.redact_exports,
				redact_stored_transcripts: v.redact_stored_transcripts,
				auto_record: v.auto_record,
				auto_record_calendar: v.auto_record_calendar,
				auto_stop_silence_minutes: v.auto_stop_silence_minutes,
				auto_record_ignore_apps: v.auto_record_ignore_apps,
				summary_style: v.summary_style,
				summary_instructions: v.summary_instructions,
				summary_chunk_chars: v.summary_chunk_chars,
				semantic_search: v.semantic_search,
				embedding_model: v.embedding_model,
				obsidian_tags: v.obsidian_tags,
				obsidian_link_people: v.obsidian_link_people,
				obsidian_include_transcript: v.obsidian_include_transcript,
				obsidian_auto_export: v.obsidian_auto_export,
				obsidian_people_notes: v.obsidian_people_notes,
				obsidian_daily_notes: v.obsidian_daily_notes,
				obsidian_daily_folder: v.obsidian_daily_folder,
				obsidian_task_scope: v.obsidian_task_scope,
				task_linking: v.task_linking,
				task_linking_llm: v.task_linking_llm,
				obsidian_link_notes: v.obsidian_link_notes,
				obsidian_decisions_log: v.obsidian_decisions_log,
				digest_weekday: v.digest_weekday,
				digest_hour: v.digest_hour
			};
			providers = await listModels();
			voices = await listSpeakers();
			void syncState.load(); // the paired computers, for "Transcribe on"

			updateState.probe();
		} catch (e) {
			error = e instanceof Error ? e.message : 'Failed to load settings';
		} finally {
			loading = false;
		}
	}

	let indexStatus = $state<IndexStatus | null>(null);
	async function refreshIndexStatus() {
		try {
			indexStatus = await getIndexStatus();
		} catch {
			indexStatus = null;
		}
	}
	async function handleRebuild() {
		indexStatus = await rebuildIndex();
		toastState.info('Re-indexing all meetings in the background');
	}
	$effect(() => {
		refreshIndexStatus();
		const t = setInterval(refreshIndexStatus, 5000);
		return () => clearInterval(t);
	});

	// Pairing something made the API token and turned remote access on (backend
	// services/pairing_prep.py): take that into the form, or the next Save would undo it.
	$effect(() => {
		const onPrepared = (e: Event) => {
			const r = (e as CustomEvent<{ remote_access: boolean; api_token_set: boolean }>).detail;
			if (!settings) return;
			settings.values.remote_access = r.remote_access;
			settings.secrets_set.api_token = r.api_token_set;
			if (r.remote_access) form.remote_access = true;
			connToken = connectionState.token;
		};
		window.addEventListener(PAIRING_PREPARED, onPrepared);
		return () => window.removeEventListener(PAIRING_PREPARED, onPrepared);
	});

	async function save() {
		saving = true;
		error = '';
		try {
			const update: SettingsUpdate = { ...form };
			// Only an explicit choice is sent: saving must not freeze the automatic value.
			if (ourTouched) update.use_our_servers = useOurServers;
			for (const key of SECRET_KEYS) {
				if (secrets[key] !== '') update[key] = secrets[key];
			}
			settings = await updateSettings(update);
			// A new API token on the backend this window talks to: carry it, or the next request is refused.
			if (secrets.api_token !== '') {
				connectionState.save(connectionState.url, secrets.api_token, connectionState.remote);
				connToken = connectionState.token;
			}
			loadAutoRecordSettings();
			calendarState.start(); // the calendar may have been turned on, off or changed
			void refreshMe(); // supervision on or off shows or hides the Review view
			void publishingState.loadSettings(); // publish host, default expiry, members may publish
			secrets = emptySecrets();
			providers = await listModels();
			toastState.success('Settings saved');
		} catch (e) {
			error = e instanceof Error ? e.message : 'Failed to save settings';
		} finally {
			saving = false;
		}
	}

	let copyingDiagnostics = $state(false);
	let logFile = $state('');

	/** Versions, engines, recent errors, settings without secrets and the backend log tail. */
	async function copyDiagnostics() {
		copyingDiagnostics = true;
		try {
			const d = await collectDiagnostics();
			logFile = d.logFile;
			await navigator.clipboard.writeText(d.text);
			toastState.success('Diagnostics copied; read them before posting publicly');
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not collect diagnostics');
		} finally {
			copyingDiagnostics = false;
		}
	}
	let reporting = $state(false);

	let desktopCalendars = $state<DesktopCalendar[] | null>(null);
	const chosenCalendars = $derived(
		(form.calendar_desktop_calendars ?? '').split(',').map((x) => x.trim()).filter(Boolean)
	);
	async function loadDesktopCalendars() {
		desktopCalendars = null;
		desktopCalendars = await listDesktopCalendars().catch(() => []);
	}
	function toggleCalendar(uid: string) {
		const next = chosenCalendars.includes(uid) ? chosenCalendars.filter((u) => u !== uid) : [...chosenCalendars, uid];
		form.calendar_desktop_calendars = next.join(',');
	}
	$effect(() => {
		if (form.calendar_source === 'desktop' && desktopCalendars === null) loadDesktopCalendars();
	});

	let calTest = $state<string | null>(null);
	async function testCalendar() {
		calTest = 'Checking…';
		await calendarState.refresh(true);
		calTest = !calendarState.configured
			? 'No calendar configured (save first).'
			: calendarState.error
				? `Error: ${calendarState.error}`
				: `OK: ${calendarState.upcoming.length} meeting(s) in the next 12 hours${calendarState.current ? `, now: ${calendarState.current.title}` : ''}.`;
	}

	let integrationTest = $state<Record<string, string>>({});
	async function testIntegration(name: 'linear' | 'jira' | 'slack' | 'matrix' | 'hubspot') {
		integrationTest = { ...integrationTest, [name]: 'Checking…' };
		try {
			const r = await checkIntegration(name);
			integrationTest = { ...integrationTest, [name]: `${r.ok ? '✓' : '✗'} ${r.message}` };
		} catch (e) {
			integrationTest = { ...integrationTest, [name]: e instanceof Error ? e.message : 'Check failed' };
		}
	}

	let ghTest = $state<string | null>(null);
	async function testGitHub() {
		ghTest = 'Checking…';
		try {
			const r = await checkGitHub();
			ghTest = `${r.ok ? '✓' : '✗'} ${r.message}`;
		} catch (e) {
			ghTest = e instanceof Error ? e.message : 'Check failed';
		}
	}

	async function clearSecret(key: SecretKey) {
		try {
			settings = await updateSettings({ [key]: null });
			providers = await listModels();
		} catch (e) {
			error = e instanceof Error ? e.message : 'Failed to clear';
		}
	}

	$effect(() => {
		load();
	});

	async function renameVoice(v: SpeakerProfile) {
		const name = prompt('Rename speaker', v.name);
		if (!name || name === v.name) return;
		try {
			await renameSpeakerProfile(v.id, name);
			voices = await listSpeakers();
		} catch (e) {
			error = e instanceof Error ? e.message : 'Rename failed';
		}
	}

	async function forgetVoice(v: SpeakerProfile) {
		if (!confirm(`Forget ${v.name}'s voice? Existing transcripts keep the name.`)) return;
		await deleteSpeakerProfile(v.id);
		voices = await listSpeakers();
	}

	const TABS = [
		{ id: 'general', label: 'General' },
		{ id: 'recording', label: 'Recording' },
		{ id: 'transcription', label: 'Transcription' },
		{ id: 'ai', label: 'AI' },
		{ id: 'notes', label: 'Notes' },
		{ id: 'voices', label: 'Voices' },
		{ id: 'devices', label: 'Devices and people' }
	] as const;
	const tab = $derived(uiState.settingsTab);

	const inputClass =
		'bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-200 disabled:opacity-60 w-full';
	const labelClass = 'block text-xs text-gray-500 mb-1';
</script>

{#snippet languageWarnings(includeFinal: boolean)}
	{#if form.language && !form.language.toLowerCase().startsWith('en')}
		{#if (includeFinal ? usesWhisper : liveEngine === 'whisperx') && form.whisper_model_size?.endsWith('.en')}
			<p class="text-xs text-amber-400" role="status">{form.whisper_model_size} is English-only. Choose a multilingual Whisper model such as large-v3 in Transcription.</p>
		{/if}
		{#if (includeFinal && finalEngine === 'phonon') || liveEngine === 'phonon'}
			<p class="text-xs text-amber-400" role="status">
				Phonon-2 is English-only.
				{#if finalEngine === 'phonon' && liveEngine === 'phonon'}
					Choose another transcriber for the final and live transcripts in Transcription and Recording.
				{:else if liveEngine === 'phonon'}
					Choose another live transcriber in Recording.
				{:else}
					Choose another transcriber in Transcription.
				{/if}
			</p>
		{/if}
	{/if}
{/snippet}

<div class="space-y-6">
	<nav class="flex flex-wrap gap-1 border-b border-gray-800 pb-2" aria-label="Settings sections">
		{#each TABS as t (t.id)}
			<button
				onclick={() => (uiState.settingsTab = t.id)}
				aria-current={tab === t.id ? 'page' : undefined}
				class="px-3 py-1 text-sm rounded {tab === t.id ? 'bg-gray-700 text-gray-100' : 'text-gray-400 hover:text-gray-200 hover:bg-gray-800'}"
			>{t.label}</button>
		{/each}
		<button onclick={openSetup} class="ml-auto px-3 py-1 text-xs rounded text-gray-500 hover:text-gray-300">Run setup again</button>
	</nav>

	{#if tab === 'general' && connectionState.me?.team_mode && connectionState.me.id}
		<MyPreferences />
	{/if}
	{#if tab === 'voices'}
		<VoicesSettings />
	{/if}
	{#if readOnly}
		<p class="rounded border border-gray-800 bg-gray-900 px-3 py-2 text-sm text-gray-400">
			Settings on this server are managed by your administrator.
		</p>
	{/if}
	{#if role === 'satellite' && tab !== 'devices'}
		<p class="text-sm text-gray-400">These are your main computer's settings.</p>
	{/if}
	{#if tab === 'general' && !readOnly}
		<RecordsSettings />
		<label class="block max-w-xs">
			<span class={labelClass}>Records period (years; 0 = off): deleting a meeting or its audio sooner needs an admin and a reason</span>
			<input type="number" min="0" max="30" bind:value={form.records_retention_years} disabled={locked('records_retention_years')} class={inputClass} />
		</label>
	{/if}
	{#if tab === 'general'}
		<section>
			<h3 class="text-lg font-semibold text-gray-200 mb-1">Troubleshooting</h3>
			<p class="text-xs text-gray-500 mb-3">
				Copies versions, GPU, engines, recent errors, your settings (keys, names and addresses left out) and the end of
				the backend log, ready to paste into an issue. Read it before posting publicly: the log can mention meeting names.
			</p>
			<div class="flex flex-wrap items-center gap-3">
				<button
					onclick={copyDiagnostics}
					disabled={copyingDiagnostics}
					class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
				>{copyingDiagnostics ? 'Collecting…' : 'Copy diagnostics'}</button>
				<button
					onclick={() => (reporting = true)}
					class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300"
				>Report a problem…</button>
				{#if logFile}
					<span class="text-xs text-gray-500">Backend log: <code class="text-gray-400 select-all">{logFile}</code></span>
				{/if}
			</div>
		</section>
		{#if reporting}
			<ReportProblem onclose={() => (reporting = false)} />
		{/if}

		<EncryptionSettings />
	{/if}

	{#if loading && !settings}
		<p class="text-gray-500 text-sm">Loading settings...</p>
	{:else if settings}
		{#if tab === 'recording'}
			<VirtualMicCard />
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Consent</h3>
				<p class="text-xs text-gray-500 mb-3">
					Before each recording, say how the people in it agreed to be recorded (everyone told and agreed, told in the
					room, or one-party consent); it is kept in the meeting's history. Always asked on a team server.
				</p>
				<label class="flex items-center gap-2 mb-2">
					<input type="checkbox" bind:checked={form.require_consent} disabled={locked('require_consent')} class="rounded border-gray-600 bg-gray-800" />
					<span class="text-sm text-gray-300">Ask before every recording</span>
				</label>
				<label class="block">
					<span class={labelClass}>What to read out (shown when asking)</span>
					<textarea rows="3" bind:value={form.consent_script} disabled={locked('consent_script')} class={inputClass}></textarea>
				</label>
			</section>
			<!-- Auto-record -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Auto-record</h3>
				<p class="text-xs text-gray-500 mb-3">
					Notice when a meeting starts: an app (Zoom, Teams, a browser call…) starts using the microphone, or a calendar meeting begins.
				</p>
				<div class="grid grid-cols-2 gap-3">
					<label>
						<span class={labelClass}>When a meeting starts</span>
						<select bind:value={form.auto_record} disabled={locked('auto_record')} class={inputClass}>
							<option value="off">Do nothing</option>
							<option value="ask">Ask me</option>
							<option value="auto">Start recording</option>
						</select>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.auto_record_calendar} disabled={locked('auto_record_calendar') || form.auto_record === 'off' || form.calendar_source === 'off'} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Also when a calendar meeting starts (otherwise only when a meeting app opens the microphone)</span>
					</label>
					<label class="col-span-2">
						<span class={labelClass}>Ignore these apps (comma-separated)</span>
						<input type="text" bind:value={form.auto_record_ignore_apps} disabled={locked('auto_record_ignore_apps')} class={inputClass} />
					</label>
					<p class="col-span-2 text-[11px] text-gray-600 -mt-1">
						Recordings started automatically stop a minute after the app stops using the microphone, or 5 minutes after the calendar meeting ends. They use the devices you last selected; the app must be open.
					</p>
				</div>
			</section>

			<!-- Stop on silence (backend audio/silence_watch.py) -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">When nobody speaks</h3>
				<p class="text-xs text-gray-500 mb-3">
					A recording left running after the meeting stops by itself: when nobody has spoken on any source (microphone or call audio) for this long, you are told, and two minutes later it stops. Speech, not sound, counts: background noise or music without voices does not keep it going. The silent end is left out of what is saved, up to a minute after the last speech. "Keep recording" on the notice keeps it going until you stop it.
				</p>
				<label class="block max-w-xs">
					<span class={labelClass}>Minutes without speech (0 = never stop)</span>
					<input type="number" min="0" max="240" bind:value={form.auto_stop_silence_minutes} disabled={locked('auto_stop_silence_minutes')} class={inputClass} />
				</label>
			</section>

			<!-- Live -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Live transcript</h3>
				<p class="text-xs text-gray-500 mb-3">Provisional text while recording, a few seconds behind speech. The final transcription replaces it.</p>
				<div class="grid grid-cols-2 gap-3">
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.live_transcription} disabled={locked('live_transcription')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Show live transcript while recording</span>
					</label>
					<label>
						<span class={labelClass}>Live transcriber</span>
						<select bind:value={form.live_transcriber} disabled={locked('live_transcriber')} class={inputClass}>
							<option value="auto">Automatic (Phonon-2 for English when installed, else Parakeet)</option>
							<option value="parakeet">Parakeet (ONNX, CPU)</option>
							<option value="phonon">Phonon-2 (English only, CPU, needs phonon installed)</option>
							<option value="remote">Remote server</option>
							<option value="whisperx">WhisperX (GPU, competes with final jobs)</option>
						</select>
						{#if form.live_transcriber === 'auto' && automatic}
							<span class="text-xs text-gray-500">Uses {automatic.live_transcriber_in_use} here.</span>
						{/if}
						{@render languageWarnings(false)}
					</label>
					<label>
						<span class={labelClass}>Update interval (seconds)</span>
						<input type="number" min="2" max="30" step="1" bind:value={form.live_interval_seconds} disabled={locked('live_interval_seconds')} class={inputClass} />
					</label>
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.live_diarization} disabled={locked('live_diarization') || form.diarizer === 'none'} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Tell speakers apart live (known voices are named)</span>
					</label>
					<label>
						<span class={labelClass}>Live speaker labels</span>
						<select bind:value={form.live_diarizer} disabled={locked('live_diarizer') || !form.live_diarization} class={inputClass}>
							<option value="auto">Automatic: Nemotron streaming on NVIDIA, else voice clustering</option>
							<option value="streaming">Nemotron streaming (NVIDIA GPU, needs NeMo)</option>
							<option value="clustering">Voice clustering</option>
						</select>
					</label>
					<label>
						<span class={labelClass}>Live speaker separation, voice clustering (0.35 merges more … 0.6 splits more)</span>
						<input type="number" min="0.2" max="0.9" step="0.05" bind:value={form.live_speaker_threshold} disabled={locked('live_speaker_threshold') || !form.live_diarization || form.live_diarizer === 'streaming'} class={inputClass} />
					</label>
					<label>
						<span class={labelClass}>Correct voice-clustering labels every 30 s with the full diarizer</span>
						<select bind:value={form.live_rediarize} disabled={locked('live_rediarize') || !form.live_diarization || form.live_diarizer === 'streaming'} class={inputClass}>
							<option value="auto">When the diarizer is Nemotron (recommended)</option>
							<option value="nemotron">Always with Nemotron (needs NeMo)</option>
							<option value="off">Off</option>
						</select>
					</label>
					<label>
						<span class={labelClass}>CPU threads for the live transcript (more is not faster; all cores freezes the desktop)</span>
						<input type="number" min="1" max="8" bind:value={form.live_threads} disabled={locked('live_threads') || !form.live_transcription} class={inputClass} />
					</label>
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.live_adaptive} disabled={locked('live_adaptive') || !form.live_transcription} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Slow the live transcript down when it falls behind or the computer is busy</span>
					</label>
					<label>
						<span class={labelClass}>Label for the system-audio channel</span>
						<input type="text" bind:value={form.remote_speaker_name} disabled={locked('remote_speaker_name')} class={inputClass} />
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.copilot} disabled={locked('copilot') || !form.live_transcription} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Copilot: keep running notes (so far, decided, to do, open) while recording, with the default model</span>
					</label>
					<label class="col-span-2">
						<span class="flex items-center gap-2">
							<input type="checkbox" bind:checked={form.copilot_to_notes} disabled={locked('copilot_to_notes') || !form.copilot} class="rounded border-gray-600 bg-gray-800" />
							<span class="text-sm text-gray-300">Add the copilot's points to the notes as it goes</span>
						</span>
						<span class="block text-[11px] text-gray-600 mt-1">Under a Copilot heading at the end of the notes; anyone may edit or delete them</span>
					</label>
					<label>
						<span class={labelClass}>Refresh the notes at most every (seconds)</span>
						<input type="number" min="30" step="30" bind:value={form.copilot_interval_seconds} disabled={locked('copilot_interval_seconds') || !form.copilot} class={inputClass} />
					</label>
					<label class="col-span-2">
						<span class={labelClass}>Alert me when these are said while recording (comma-separated, e.g. your name)</span>
						<input type="text" bind:value={form.mention_keywords} disabled={locked('mention_keywords')} placeholder="Corey, infra team" class={inputClass} />
						<span class="block text-[11px] text-gray-600 mt-1">A toast and a desktop notification, from anyone but your own mic. Needs the live transcript.</span>
					</label>
				</div>
			</section>

			<!-- Calendar -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Calendar</h3>
				<p class="text-xs text-gray-500 mb-3">
					Recordings started during a meeting are named after it, its invitees are offered when you name speakers, and
					auto-record can start with it.
				</p>
				<div class="flex flex-wrap gap-2 mb-3" role="radiogroup" aria-label="Calendar source">
					{#each calendarSources as [value, label] (value)}
						<!-- relative: the sr-only radio is positioned inside the label, not far down the page -->
						<label class="relative flex items-center gap-2 rounded border px-3 py-1.5 text-sm cursor-pointer {form.calendar_source === value ? 'border-blue-600 bg-blue-950/30 text-gray-100' : 'border-gray-700 text-gray-400'}">
							<input type="radio" name="calendar-source" value={value} bind:group={form.calendar_source} disabled={locked('calendar_source')} class="sr-only" />
							{label}
						</label>
					{/each}
				</div>
				<div class="grid grid-cols-2 gap-3">
					{#if form.calendar_source === 'desktop'}
						<div class="col-span-2 space-y-2">
							<p class="text-xs text-gray-500">
								Work calendars that cannot share an ICS address (Google Workspace, Microsoft 365): add the account in
								<strong class="text-gray-400">GNOME Settings → Online Accounts</strong> with Calendar turned on, and it shows up
								here. Nothing is signed in to from Mnemosyne itself. Leave all unticked to use every calendar.
							</p>
							{#if desktopCalendars === null}
								<p class="text-xs text-gray-500">Looking for calendars…</p>
							{:else if desktopCalendars.length === 0}
								<p class="text-xs text-amber-300">No calendars found on this computer yet.</p>
							{:else}
								<ul class="space-y-1">
									{#each desktopCalendars as c (c.uid)}
										<li>
											<label class="flex items-center gap-2 text-sm text-gray-300">
												<input type="checkbox" checked={chosenCalendars.includes(c.uid)} onchange={() => toggleCalendar(c.uid)} class="rounded border-gray-600 bg-gray-800" />
												{c.name} <span class="text-xs text-gray-500">· {c.account}</span>
											</label>
										</li>
									{/each}
								</ul>
							{/if}
							<button onclick={loadDesktopCalendars} class="text-xs text-gray-500 hover:text-gray-300">Look again</button>
						</div>
					{:else if form.calendar_source === 'ics'}
					<label class="col-span-2">
						<span class={labelClass}>
							ICS address (Google: Settings → your calendar → "Secret address in iCal format"; Fastmail, Proton, Outlook and Nextcloud have the same; a local .ics path also works)
							{#if settings.secrets_set.calendar_ics_url}<span class="text-green-500 ml-1">set</span>{/if}
						</span>
						<div class="flex gap-2">
							<input type="password" bind:value={secrets.calendar_ics_url} disabled={locked('calendar_ics_url')} placeholder={settings.secrets_set.calendar_ics_url ? '•••••••• (leave blank to keep)' : 'https://calendar.google.com/calendar/ical/.../basic.ics'} class={inputClass} />
							{#if settings.secrets_set.calendar_ics_url && !locked('calendar_ics_url')}
								<button onclick={() => clearSecret('calendar_ics_url')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
							{/if}
						</div>
					</label>
					{/if}
					{#if form.calendar_source !== 'off'}
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.calendar_auto_name} disabled={locked('calendar_auto_name')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Name new recordings after the current meeting</span>
					</label>
					<div class="flex items-center gap-2">
						<button onclick={testCalendar} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">Test</button>
						{#if calTest}<span class="text-xs text-gray-400">{calTest}</span>{/if}
					</div>
					{/if}
				</div>
			</section>

			<!-- Speakers -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Speakers</h3>
				<p class="text-xs text-gray-500 mb-3">Rename a speaker in a transcript to teach the app their voice; matching voices are labelled automatically afterwards.</p>
				<div class="grid grid-cols-2 gap-3">
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.auto_label_speakers} disabled={locked('auto_label_speakers')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Label known voices automatically</span>
					</label>
					<label>
						<span class={labelClass}>Voice match threshold (cosine, 0.4 loose … 0.8 strict)</span>
						<input type="number" min="0.3" max="0.95" step="0.05" bind:value={form.speaker_match_threshold} disabled={locked('speaker_match_threshold')} class={inputClass} />
					</label>
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.echo_dedup} disabled={locked('echo_dedup')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Drop mic segments that repeat the speakers (no headphones)</span>
					</label>
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.mic_speech_gate} disabled={locked('mic_speech_gate')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Drop mic lines without speech</span>
						<span class="text-xs text-gray-500">Keyboard clicks and silence the transcriber turns into words</span>
					</label>
					<label>
						<span class={labelClass}>Echo text similarity (0.6 aggressive … 0.95 strict)</span>
						<input type="number" min="0.5" max="1" step="0.05" bind:value={form.echo_similarity} disabled={locked('echo_similarity')} class={inputClass} />
					</label>
				</div>
				<div class="mt-3">
					<h4 class="text-sm font-semibold text-gray-300 mb-1">Known voices</h4>
					{#if voices.length === 0}
						<p class="text-xs text-gray-600">None yet. Rename a speaker in a transcript with "remember voice" ticked.</p>
					{:else}
						<div class="flex flex-wrap gap-2">
							{#each voices as v (v.id)}
								<div class="flex items-center gap-2 bg-gray-900 border border-gray-700 rounded px-2 py-1 text-xs">
									<span class="text-gray-200 font-medium">{v.name}</span>
									<span class="text-gray-600">{v.sample_count} sample{v.sample_count !== 1 ? 's' : ''}</span>
									<button onclick={() => renameVoice(v)} class="text-gray-500 hover:text-gray-200">rename</button>
									<button onclick={() => forgetVoice(v)} class="text-gray-500 hover:text-red-400">forget</button>
								</div>
							{/each}
						</div>
					{/if}
				</div>
			</section>

			<div class="flex items-center gap-3">
				<button
					onclick={save}
					disabled={saving || readOnly}
					class="px-4 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 disabled:bg-gray-700 text-white font-medium transition-colors"
				>
					{saving ? 'Saving...' : 'Save settings'}
				</button>
				<button onclick={load} disabled={loading} class="text-sm text-gray-400 hover:text-gray-200">Reload</button>
				{#if error}<span class="text-sm text-red-400">{error}</span>{/if}
			</div>
		{/if}

		{#if tab === 'transcription'}
			<GpuSupportCard />
			<!-- Transcription -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-3">Transcription</h3>
				{#if syncState.peers.length > 0 || form.transcribe_on}
					<div class="grid grid-cols-2 gap-3 mb-3">
						<label>
							<span class={labelClass}>Transcribe on</span>
							<select bind:value={form.transcribe_on} disabled={locked('transcribe_on')} class={inputClass}>
								<option value="">This computer</option>
								{#each syncState.peers as p}<option value={p.id}>{p.name} (paired computer)</option>{/each}
								{#if form.transcribe_on && !syncState.peers.some((p) => p.id === form.transcribe_on)}
									<option value={form.transcribe_on}>A computer no longer paired (this one is used)</option>
								{/if}
							</select>
							<span class="text-xs text-gray-500">
								{#if form.transcribe_on}
									The audio goes to that computer through the sync connection, is transcribed with its transcriber and diarizer, and is deleted there after. Live transcription while recording stays here.
								{:else}
									Send final transcriptions to a computer in library sync with this one (Devices and people → My devices), to use its GPU and models.
								{/if}
							</span>
						</label>
						{#if form.transcribe_on}
							<label class="flex items-center gap-2 self-start mt-6">
								<input type="checkbox" bind:checked={form.transcribe_on_fallback} disabled={locked('transcribe_on_fallback')} class="rounded border-gray-600 bg-gray-800" />
								<span class="text-sm text-gray-300">When it cannot be reached, transcribe on this computer</span>
							</label>
						{/if}
					</div>
					{#if form.transcribe_on}
						<p class="text-xs text-gray-500 mb-2">The engines below are for this computer: live transcription, and transcription here when the other one cannot.</p>
					{/if}
				{/if}
				<div class="grid grid-cols-2 gap-3">
					<label>
						<span class={labelClass}>Transcriber</span>
						<select bind:value={form.transcriber} disabled={locked('transcriber')} class={inputClass}>
							<option value="auto">Automatic (Phonon-2 for English when installed, else WhisperX on a GPU, else Parakeet)</option>
							<option value="whisperx">WhisperX (GPU, torch)</option>
							<option value="parakeet">Parakeet TDT (ONNX, CPU/GPU)</option>
							<option value="phonon">Phonon-2 (English only, CPU, needs phonon installed)</option>
							<option value="remote">Remote OpenAI-compatible server</option>
						</select>
						{#if form.transcriber === 'auto' && automatic}
							<span class="text-xs text-gray-500">Uses {automatic.transcriber_in_use} here.</span>
						{/if}
					</label>
					<label>
						<span class={labelClass}>Diarizer</span>
						<select bind:value={form.diarizer} disabled={locked('diarizer')} class={inputClass}>
							<option value="auto">Automatic (Nemotron on an NVIDIA GPU, else pyannote with a token, else ONNX on the CPU)</option>
							<option value="nemotron">Nemotron (NVIDIA GPU, NeMo)</option>
							<option value="pyannote">pyannote (GPU, torch)</option>
							<option value="onnx">On the CPU (ONNX)</option>
							<option value="none">None (single speaker)</option>
						</select>
					</label>

					{#if usesWhisper}
						<label>
							<span class={labelClass}>Whisper model</span>
							<select bind:value={form.whisper_model_size} disabled={locked('whisper_model_size')} class={inputClass}>
								{#each WHISPER_MODELS as m}<option value={m}>{m}</option>{/each}
							</select>
						</label>
						<label>
							<span class={labelClass}>Compute type</span>
							<select bind:value={form.whisper_compute_type} disabled={locked('whisper_compute_type')} class={inputClass}>
								{#each COMPUTE_TYPES as c}<option value={c}>{c}</option>{/each}
							</select>
						</label>
						<label>
							<span class={labelClass}>Batch size</span>
							<input type="number" min="1" max="64" bind:value={form.whisper_batch_size} disabled={locked('whisper_batch_size')} class={inputClass} />
						</label>
					{/if}
					{#if form.transcriber === 'parakeet'}
						<label>
							<span class={labelClass}>Parakeet model (onnx-asr name)</span>
							<input type="text" bind:value={form.parakeet_model} disabled={locked('parakeet_model')} class={inputClass} />
						</label>
						<label>
							<span class={labelClass}>Quantization</span>
							<select bind:value={form.parakeet_quantization} disabled={locked('parakeet_quantization')} class={inputClass}>
								<option value="">fp32 (larger; needs a non-symlinked model cache)</option>
								<option value="int8">int8 (default: smaller, faster on CPU)</option>
							</select>
						</label>
						<label>
							<span class={labelClass}>ONNX provider</span>
							<select bind:value={form.onnx_provider} disabled={locked('onnx_provider')} class={inputClass}>
								<option value="cpu">CPU</option>
								<option value="cuda">CUDA (needs onnxruntime-gpu)</option>
							</select>
						</label>
					{/if}
					{#if form.transcriber === 'phonon' || form.transcriber === 'auto' || form.live_transcriber === 'phonon' || form.live_transcriber === 'auto' || system?.phonon}
						<PhononCard onapplied={load} />
					{/if}
					{#if form.transcriber === 'phonon' || form.live_transcriber === 'phonon'}
						<label class="col-span-2">
							<span class={labelClass}>phonon program (blank: Mnemosyne's own install, else PATH)</span>
							<input type="text" bind:value={form.phonon_command} disabled={locked('phonon_command')} placeholder="phonon, or a path like ~/.local/bin/phonon" class={inputClass} />
						</label>
						<p class="col-span-2 text-xs text-gray-500">
							Mnemosyne starts <code>phonon serve</code> when it transcribes and stops it when idle. Leave the program blank
							to use the install above, or give your own (<code>pip install fermion-research</code>, with CPU PyTorch; see
							fermionresearch.com/docs/speech). If neither is there, Parakeet is used.
						</p>
					{/if}
					{#if form.transcriber === 'remote'}
						<label>
							<span class={labelClass}>Server base URL (…/v1)</span>
							<input type="text" bind:value={form.remote_stt_url} disabled={locked('remote_stt_url')} placeholder="http://127.0.0.1:8484/v1" class={inputClass} />
						</label>
						<label>
							<span class={labelClass}>Model name</span>
							<input type="text" bind:value={form.remote_stt_model} disabled={locked('remote_stt_model')} class={inputClass} />
						</label>
						<label>
							<span class={labelClass}>
								API key
								{#if settings.secrets_set.remote_stt_api_key}<span class="text-green-500 ml-1">set</span>{/if}
							</span>
							<div class="flex gap-2">
								<input type="password" bind:value={secrets.remote_stt_api_key} disabled={locked('remote_stt_api_key')} placeholder={settings.secrets_set.remote_stt_api_key ? '•••••••• (leave blank to keep)' : 'optional'} class={inputClass} />
								{#if settings.secrets_set.remote_stt_api_key && !locked('remote_stt_api_key')}
									<button onclick={() => clearSecret('remote_stt_api_key')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
								{/if}
							</div>
						</label>
					{/if}

					{#if form.diarizer !== 'none'}
						<label>
							<span class={labelClass}>pyannote model (also voice profiles)</span>
							<input type="text" bind:value={form.diarization_model} disabled={locked('diarization_model')} class={inputClass} />
						</label>
						<label>
							<span class={labelClass}>Max speakers</span>
							<input type="number" min="1" max="20" bind:value={form.max_speakers} disabled={locked('max_speakers')} class={inputClass} />
						</label>
						<label class="col-span-2">
							<span class={labelClass}>
								HuggingFace token (needed for the pyannote and Nemotron diarizers; voice profiles work without it)
								{#if settings.secrets_set.hf_token}<span class="text-green-500 ml-1">set</span>{/if}
							</span>
							<div class="flex gap-2">
								<input type="password" bind:value={secrets.hf_token} disabled={locked('hf_token')} placeholder={settings.secrets_set.hf_token ? '•••••••• (leave blank to keep)' : 'hf_...'} class={inputClass} />
								{#if settings.secrets_set.hf_token && !locked('hf_token')}
									<button onclick={() => clearSecret('hf_token')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
								{/if}
							</div>
						</label>
					{/if}

					<div class="space-y-2">
						<label class="block">
							<span class={labelClass}>Spoken language</span>
							<select
								value={customLanguage ? 'other' : form.language ?? ''}
								onchange={(e) => chooseLanguage(e.currentTarget.value)}
								disabled={locked('language')}
								class={inputClass}
							>
								<option value="">Detect automatically</option>
								{#each Object.entries(SPOKEN_LANGUAGES) as [code, name]}
									<option value={code}>{name}</option>
								{/each}
								<option value="other">Other language…</option>
							</select>
						</label>
						{#if customLanguage}
							<label class="block">
								<span class={labelClass}>Language code</span>
								<input type="text" bind:value={form.language} disabled={locked('language')} placeholder="e.g. sv" class={inputClass} />
							</label>
							{#if form.language?.includes('_')}
								<p class="text-xs text-amber-400">Choose the language spoken in the meeting, not a system locale like en_GB.</p>
							{/if}
						{/if}
						{@render languageWarnings(true)}
					</div>
					<label>
						<span class={labelClass}>Your name in transcripts (mic channel)</span>
						<input type="text" bind:value={form.local_speaker_name} disabled={locked('local_speaker_name')} class={inputClass} />
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.per_source_transcription} disabled={locked('per_source_transcription')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Transcribe mic and system audio separately (mic = you, no diarization needed)</span>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.auto_transcribe} disabled={locked('auto_transcribe')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Transcribe automatically after recording</span>
					</label>
					<label>
						<span class={labelClass}>Free the speech models after (idle minutes, 0 = never)</span>
						<input type="number" min="0" step="5" bind:value={form.unload_models_after_minutes} disabled={locked('unload_models_after_minutes')} class={inputClass} />
					</label>
				</div>
			</section>

			<!-- Glossary -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Names and terms</h3>
				<p class="text-xs text-gray-500 mb-3">
					One per line. Plain lines are names and jargon to spell correctly (used as a hint for WhisperX, for summaries and Ask).
					Lines like <code class="text-gray-400">walk you -> Waku</code> are corrections applied to every transcript (whole words, any case). <code class="text-gray-400">#</code> starts a comment.
				</p>
				<textarea
					bind:value={form.glossary}
					disabled={locked('glossary')}
					rows="6"
					placeholder={"Waku\nNimbus\nJakub Sokołowski\nwalk you -> Waku"}
					class="{inputClass} font-mono"
				></textarea>
				<label class="flex items-center gap-2 mt-2">
					<input type="checkbox" bind:checked={form.glossary_llm_correct} disabled={locked('glossary_llm_correct')} class="rounded border-gray-600 bg-gray-800" />
					<span class="text-sm text-gray-300">After transcription, let the LLM fix misheard names and terms from this list (uses the default provider; lines are never rephrased)</span>
				</label>
			</section>

			<div class="flex items-center gap-3">
				<button
					onclick={save}
					disabled={saving || readOnly}
					class="px-4 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 disabled:bg-gray-700 text-white font-medium transition-colors"
				>
					{saving ? 'Saving...' : 'Save settings'}
				</button>
				<button onclick={load} disabled={loading} class="text-sm text-gray-400 hover:text-gray-200">Reload</button>
				{#if error}<span class="text-sm text-red-400">{error}</span>{/if}
			</div>
		{/if}

		{#if tab === 'ai'}
			{#if !readOnly}
				<section aria-label="Built-in model">
					<h3 class="text-lg font-semibold text-gray-200 mb-1">Built-in model</h3>
					<LocalModelCard
						ollama
						onReady={(p, m) => {
							form.default_provider = p;
							form.default_model = m;
							void listModels().then((v) => (providers = v));
						}}
					/>
				</section>
			{/if}
			<!-- LLM providers -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-3">Summarization</h3>
				<div class="grid grid-cols-2 gap-3">
					<label>
						<span class={labelClass}>Ollama URL</span>
						<input type="text" bind:value={form.ollama_url} disabled={locked('ollama_url')} class={inputClass} />
					</label>
					<label>
						<span class={labelClass}>vLLM URL</span>
						<input type="text" bind:value={form.vllm_url} disabled={locked('vllm_url')} class={inputClass} />
					</label>
					<label>
						<span class={labelClass}>
							OpenAI API key
							{#if settings.secrets_set.openai_api_key}<span class="text-green-500 ml-1">set</span>{/if}
						</span>
						<div class="flex gap-2">
							<input type="password" bind:value={secrets.openai_api_key} disabled={locked('openai_api_key')} placeholder={settings.secrets_set.openai_api_key ? '•••••••• (leave blank to keep)' : 'sk-...'} class={inputClass} />
							{#if settings.secrets_set.openai_api_key && !locked('openai_api_key')}
								<button onclick={() => clearSecret('openai_api_key')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
							{/if}
						</div>
					</label>
					<label>
						<span class={labelClass}>
							Anthropic API key
							{#if settings.secrets_set.anthropic_api_key}<span class="text-green-500 ml-1">set</span>{/if}
						</span>
						<div class="flex gap-2">
							<input type="password" bind:value={secrets.anthropic_api_key} disabled={locked('anthropic_api_key')} placeholder={settings.secrets_set.anthropic_api_key ? '•••••••• (leave blank to keep)' : 'sk-ant-...'} class={inputClass} />
							{#if settings.secrets_set.anthropic_api_key && !locked('anthropic_api_key')}
								<button onclick={() => clearSecret('anthropic_api_key')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
							{/if}
						</div>
					</label>
					<label>
						<span class={labelClass}>Default provider</span>
						<select bind:value={form.default_provider} disabled={locked('default_provider')} class={inputClass}>
							{#each providers as p}<option value={p.provider}>{p.label}</option>{/each}
							{#if !providers.some((p) => p.provider === form.default_provider)}
								<option value={form.default_provider}>{form.default_provider}</option>
							{/if}
						</select>
					</label>
					<label>
						<span class={labelClass}>Default model (blank = first available)</span>
						<input type="text" bind:value={form.default_model} disabled={locked('default_model')} list="model-options" class={inputClass} />
						<datalist id="model-options">
							{#each providers.find((p) => p.provider === form.default_provider)?.models ?? [] as m}
								<option value={m}></option>
							{/each}
						</datalist>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.cloud_models} disabled={locked('cloud_models')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Allow OpenAI and Anthropic (off: no meeting can be sent to a cloud model, whatever else is set)</span>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.cloud_redaction} disabled={locked('cloud_redaction')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Hide names, emails, phone numbers and ID, account and card numbers from OpenAI and Anthropic (swapped for placeholders, restored in the reply)</span>
					</label>
					<p class="col-span-2 text-[11px] text-gray-600 -mt-1">Meetings marked local-only (lock in the meeting header) are never sent to them at all.</p>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.redact_exports} disabled={locked('redact_exports')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Redact Social Security, account, routing and card numbers and dates of birth in Markdown and Obsidian exports</span>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.redact_stored_transcripts} disabled={locked('redact_stored_transcripts')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Also redact them in saved transcripts</span>
					</label>
					<p class="col-span-2 text-[11px] text-gray-600 -mt-1">They become [SSN], [account ••1234] and the like, keeping at most the last four digits. Saved transcripts are redacted when a meeting is transcribed; the audio is kept as recorded.</p>
				</div>
			</section>

			<MeetingTypesSettings />

			<!-- Search -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Search and Ask</h3>
				<p class="text-xs text-gray-500 mb-3">
					Besides exact words, find passages by meaning ("spending" finds "costs"). Uses a small local model (downloaded once,
					about 250 MB, CPU only); meetings are indexed in the background.
				</p>
				<label class="flex items-center gap-2 mb-2">
					<input type="checkbox" bind:checked={form.semantic_search} disabled={locked('semantic_search')} class="rounded border-gray-600 bg-gray-800" />
					<span class="text-sm text-gray-300">Search by meaning too</span>
				</label>
				<label class="block max-w-md mb-2">
					<span class={labelClass}>Embedding model (Hugging Face, model2vec)</span>
					<input type="text" bind:value={form.embedding_model} disabled={locked('embedding_model') || !form.semantic_search} class={inputClass} />
				</label>
				{#if indexStatus}
					<p class="text-xs {indexStatus.error ? 'text-yellow-600' : 'text-gray-500'}">
						{#if indexStatus.error}
							{indexStatus.error}
						{:else if !indexStatus.enabled}
							Off.
						{:else}
							{indexStatus.indexed_sessions} of {indexStatus.total_sessions} meetings indexed{#if indexStatus.pending}, {indexStatus.pending} pending{/if}{#if !indexStatus.ready} · model not loaded yet{/if}.
						{/if}
						<button onclick={handleRebuild} class="ml-2 text-gray-400 hover:text-gray-200 underline">Rebuild</button>
					</p>
				{/if}
			</section>

			<!-- Provider status -->
			<section class="border-t border-gray-800 pt-4">
				<h3 class="text-sm font-semibold text-gray-300 mb-2">Provider status</h3>
				<div class="space-y-2">
					{#each providers as p}
						<div class="bg-gray-900 border border-gray-700 rounded-lg p-3">
							<div class="flex items-center justify-between mb-1">
								<span class="text-sm font-medium text-gray-200 {p.provider === p.label ? 'capitalize' : ''}">{p.label}</span>
								<span class="text-xs px-2 py-0.5 rounded {p.models.length > 0 ? 'bg-green-900 text-green-300' : 'bg-gray-800 text-gray-500'}">
									{p.models.length} model{p.models.length !== 1 ? 's' : ''}
								</span>
							</div>
							{#if p.models.length > 0}
								<div class="flex flex-wrap gap-1">
									{#each p.models as model}
										<span class="text-xs bg-gray-800 text-gray-400 px-2 py-0.5 rounded">{model}</span>
									{/each}
								</div>
							{:else}
								<p class="text-xs text-gray-600">No models available (check connection or API key)</p>
							{/if}
						</div>
					{/each}
				</div>
			</section>

			<div class="flex items-center gap-3">
				<button
					onclick={save}
					disabled={saving || readOnly}
					class="px-4 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 disabled:bg-gray-700 text-white font-medium transition-colors"
				>
					{saving ? 'Saving...' : 'Save settings'}
				</button>
				<button onclick={load} disabled={loading} class="text-sm text-gray-400 hover:text-gray-200">Reload</button>
				{#if error}<span class="text-sm text-red-400">{error}</span>{/if}
			</div>
		{/if}

		{#if tab === 'notes'}
			<!-- Summaries & export -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-3">Summaries and export</h3>
				<div class="grid grid-cols-2 gap-3">
					<label>
						<span class={labelClass}>Default summary style</span>
						<select bind:value={form.summary_style} disabled={locked('summary_style')} class={inputClass}>
							<option value="meeting">meeting</option>
							<option value="standup">standup</option>
							<option value="interview">interview</option>
							<option value="lecture">lecture</option>
							<option value="brainstorm">brainstorm</option>
						</select>
					</label>
					<label>
						<span class={labelClass}>Obsidian tags (comma-separated)</span>
						<input type="text" bind:value={form.obsidian_tags} disabled={locked('obsidian_tags')} class={inputClass} />
					</label>
					<label>
						<span class={labelClass}>Summarize in parts above (characters; 0 = never)</span>
						<input type="number" min="0" step="5000" bind:value={form.summary_chunk_chars} disabled={locked('summary_chunk_chars')} class={inputClass} />
						<span class="block text-[11px] text-gray-600 mt-1">Long meetings are summarized part by part and merged. About 4 characters per token: 40000 fits an 16k-token model.</span>
					</label>
					<label class="col-span-2">
						<span class={labelClass}>Extra instructions for every summary (project names, jargon, what to emphasize)</span>
						<textarea bind:value={form.summary_instructions} disabled={locked('summary_instructions')} rows="3" class={inputClass}></textarea>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.auto_summarize} disabled={locked('auto_summarize')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Summarize automatically after transcription (uses the default provider, model and style)</span>
					</label>
					<label class="col-span-2">
						<span class="flex items-center gap-2">
							<input type="checkbox" bind:checked={form.summary_in_notes} disabled={locked('summary_in_notes')} class="rounded border-gray-600 bg-gray-800" />
							<span class="text-sm text-gray-300">Keep the summary at the end of the notes</span>
						</span>
						<span class="block text-[11px] text-gray-600 mt-1">A Summary section follows the summary and replaces the copilot's lines; edits made there change the summary</span>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.auto_name_sessions} disabled={locked('auto_name_sessions')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Name untitled sessions from the summary</span>
					</label>
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.obsidian_link_people} disabled={locked('obsidian_link_people')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Link named participants as [[Person]]</span>
					</label>
					<label class="flex items-center gap-2">
						<input type="checkbox" bind:checked={form.obsidian_include_transcript} disabled={locked('obsidian_include_transcript')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Include the full transcript in exported notes</span>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.obsidian_people_notes} disabled={locked('obsidian_people_notes')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Keep a note per person (meetings and tasks) in the people/ folder, unless you already have a note for them</span>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.obsidian_daily_notes} disabled={locked('obsidian_daily_notes')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Add each meeting and your open tasks from it to that day's daily note</span>
					</label>
					{#if form.obsidian_daily_notes}
						<label class="col-span-2">
							<span class={labelClass}>Daily notes folder (blank: as set in Obsidian's Daily Notes)</span>
							<input type="text" bind:value={form.obsidian_daily_folder} disabled={locked('obsidian_daily_folder')} placeholder="e.g. Journal" class={inputClass} />
						</label>
					{/if}
					<label class="col-span-2">
						<span class={labelClass}>Action items written as checkboxes in notes</span>
						<select bind:value={form.obsidian_task_scope} disabled={locked('obsidian_task_scope')} class={inputClass}>
							<option value="mine">Mine and the ones I follow (others' as plain bullets)</option>
							<option value="all">Everyone's</option>
						</select>
						<span class="block text-[11px] text-gray-600 mt-1">Vault-wide task queries (Tasks, Dataview) list every unticked checkbox, so keep other people's items out of them.</span>
					</label>
					<label class="col-span-2">
						<span class={labelClass}>Link tasks across meetings</span>
						<select bind:value={form.task_linking} disabled={locked('task_linking')} class={inputClass}>
							<option value="related">Same wording, or close wording in related meetings</option>
							<option value="exact">Only the same wording</option>
							<option value="off">Off</option>
						</select>
						<span class="block text-[11px] text-gray-600 mt-1">A task that comes up in a later meeting becomes one task: ticking it anywhere ticks it everywhere.</span>
					</label>
					<label class="col-span-2">
						<span class="flex items-center gap-2">
							<input type="checkbox" bind:checked={form.task_linking_llm} disabled={locked('task_linking_llm') || form.task_linking === 'off'} class="rounded border-gray-600 bg-gray-800" />
							<span class="text-sm text-gray-300">Let the summary model link tasks too</span>
						</span>
						<span class="block text-[11px] text-gray-600 mt-1">Shows the model open tasks from related meetings. Never with the built-in model; off by default.</span>
					</label>
					<label class="col-span-2">
						<span class="flex items-center gap-2">
							<input type="checkbox" bind:checked={form.obsidian_link_notes} disabled={locked('obsidian_link_notes')} class="rounded border-gray-600 bg-gray-800" />
							<span class="text-sm text-gray-300">Link to the notes in my vault</span>
						</span>
						<span class="block text-[11px] text-gray-600 mt-1">Words that are the name of a note in your vault become links.</span>
					</label>
					<label class="col-span-2">
						<span class="flex items-center gap-2">
							<input type="checkbox" bind:checked={form.obsidian_decisions_log} disabled={locked('obsidian_decisions_log')} class="rounded border-gray-600 bg-gray-800" />
							<span class="text-sm text-gray-300">Keep a decisions log</span>
						</span>
						<span class="block text-[11px] text-gray-600 mt-1">Decisions.md lists every meeting's decisions by date, rewritten on each export.</span>
					</label>
					<label class="flex items-center gap-2 col-span-2">
						<input type="checkbox" bind:checked={form.obsidian_auto_export} disabled={locked('obsidian_auto_export')} class="rounded border-gray-600 bg-gray-800" />
						<span class="text-sm text-gray-300">Export to Obsidian automatically after each summary (overwrites that session's note)</span>
					</label>
					<ObsidianExportAll />
					<div class="col-span-2"><ExportTemplatesSettings /></div>
					<label>
						<span class={labelClass}>Weekly digest</span>
						<select bind:value={form.digest_weekday} disabled={locked('digest_weekday')} class={inputClass}>
							<option value={-1}>Off (generate from the Digest view)</option>
							{#each ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'] as day, i}
								<option value={i}>Every {day}</option>
							{/each}
						</select>
					</label>
					<label>
						<span class={labelClass}>At or after (hour, 0 to 23)</span>
						<input type="number" min="0" max="23" bind:value={form.digest_hour} disabled={locked('digest_hour') || (form.digest_weekday ?? -1) < 0} class={inputClass} />
					</label>
					<p class="col-span-2 text-[11px] text-gray-600 -mt-1">
						Covers Monday to Sunday of that week, once per week, while the app is running. Written to the vault's digests/ folder.
					</p>
				</div>
			</section>

			<NotionSettings />

			<GoogleDocsSettings />

			<!-- GitHub -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">GitHub issues</h3>
				<p class="text-xs text-gray-500 mb-3">
					Turn selected action items into issues. Use a fine-grained token limited to this repository with "Issues: read and write". Save, then Test.
				</p>
				<div class="grid grid-cols-2 gap-3">
					<label>
						<span class={labelClass}>Repository (owner/name)</span>
						<input type="text" bind:value={form.github_repo} disabled={locked('github_repo')} placeholder="corpetty/notes" class={inputClass} />
					</label>
					<label>
						<span class={labelClass}>Labels (comma-separated)</span>
						<input type="text" bind:value={form.github_labels} disabled={locked('github_labels')} class={inputClass} />
					</label>
					<label class="col-span-2">
						<span class={labelClass}>
							Token
							{#if settings.secrets_set.github_token}<span class="text-green-500 ml-1">set</span>{/if}
						</span>
						<div class="flex gap-2">
							<input type="password" bind:value={secrets.github_token} disabled={locked('github_token')} placeholder={settings.secrets_set.github_token ? '•••••••• (leave blank to keep)' : 'github_pat_…'} class={inputClass} />
							{#if settings.secrets_set.github_token && !locked('github_token')}
								<button onclick={() => clearSecret('github_token')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
							{/if}
						</div>
					</label>
					<div class="flex items-center gap-2 col-span-2">
						<button onclick={testGitHub} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">Test</button>
						{#if ghTest}<span class="text-xs text-gray-400">{ghTest}</span>{/if}
					</div>
				</div>
			</section>

			<!-- Other issue trackers and chat -->
			<section>
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Linear, Jira, Slack, Matrix and HubSpot</h3>
				<p class="text-xs text-gray-500 mb-3">
					Action items can also become Linear or Jira issues, and follow-ups can be posted to Slack or a Matrix room. Fill in
					what you use, save, then Test.
				</p>
				{#snippet secret(key: SecretKey, placeholder: string, label: string)}
					<label class="block">
						<span class={labelClass}>{label}{#if settings?.secrets_set[key]}<span class="text-green-500 ml-1">set</span>{/if}</span>
						<div class="flex gap-2">
							<input type="password" bind:value={secrets[key]} disabled={locked(key)} placeholder={settings?.secrets_set[key] ? '•••••••• (leave blank to keep)' : placeholder} class={inputClass} />
							{#if settings?.secrets_set[key] && !locked(key)}
								<button onclick={() => clearSecret(key)} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
							{/if}
						</div>
					</label>
				{/snippet}
				{#snippet test(name: 'linear' | 'jira' | 'slack' | 'matrix' | 'hubspot')}
					<div class="flex items-center gap-2 col-span-2">
						<button onclick={() => testIntegration(name)} class="px-3 py-1 text-xs rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">Test</button>
						{#if integrationTest[name]}<span class="text-xs text-gray-400">{integrationTest[name]}</span>{/if}
					</div>
				{/snippet}
				<div class="space-y-4">
					<div class="grid grid-cols-2 gap-3">
						<h4 class="col-span-2 text-sm font-medium text-gray-300">Linear</h4>
						{@render secret('linear_api_key', 'lin_api_…', 'Personal API key')}
						<label>
							<span class={labelClass}>Team key</span>
							<input type="text" bind:value={form.linear_team} disabled={locked('linear_team')} placeholder="ENG" class={inputClass} />
						</label>
						{@render test('linear')}
					</div>
					<div class="grid grid-cols-2 gap-3">
						<h4 class="col-span-2 text-sm font-medium text-gray-300">Jira Cloud</h4>
						<label>
							<span class={labelClass}>Site</span>
							<input type="text" bind:value={form.jira_url} disabled={locked('jira_url')} placeholder="https://yourteam.atlassian.net" class={inputClass} />
						</label>
						<label>
							<span class={labelClass}>Email</span>
							<input type="text" bind:value={form.jira_email} disabled={locked('jira_email')} class={inputClass} />
						</label>
						{@render secret('jira_api_token', 'API token', 'API token')}
						<label>
							<span class={labelClass}>Project key · issue type</span>
							<div class="flex gap-2">
								<input type="text" bind:value={form.jira_project} disabled={locked('jira_project')} placeholder="OPS" class={inputClass} />
								<input type="text" bind:value={form.jira_issue_type} disabled={locked('jira_issue_type')} class={inputClass} />
							</div>
						</label>
						{@render test('jira')}
					</div>
					<div class="grid grid-cols-2 gap-3">
						<h4 class="col-span-2 text-sm font-medium text-gray-300">Slack</h4>
						<div class="col-span-2">{@render secret('slack_webhook_url', 'https://hooks.slack.com/services/…', 'Incoming webhook URL')}</div>
						{@render test('slack')}
					</div>
					<div class="grid grid-cols-2 gap-3">
						<h4 class="col-span-2 text-sm font-medium text-gray-300">Matrix</h4>
						<label>
							<span class={labelClass}>Homeserver</span>
							<input type="text" bind:value={form.matrix_homeserver} disabled={locked('matrix_homeserver')} placeholder="https://matrix.org" class={inputClass} />
						</label>
						<label>
							<span class={labelClass}>Room id</span>
							<input type="text" bind:value={form.matrix_room_id} disabled={locked('matrix_room_id')} placeholder="!abc123:matrix.org" class={inputClass} />
						</label>
						<div class="col-span-2">{@render secret('matrix_access_token', 'syt_…', 'Access token (of a bot or your account)')}</div>
						{@render test('matrix')}
					</div>
					<div class="grid grid-cols-2 gap-3">
						<h4 class="col-span-2 text-sm font-medium text-gray-300">HubSpot</h4>
						<p class="col-span-2 text-[11px] text-gray-600 -mt-2">
							Send a meeting to the client's HubSpot record: the summary as a meeting, a note with decisions and client facts,
							action items as tasks. Create a private app (Settings → Integrations → Private Apps) with the scopes
							crm.objects.contacts.read and .write, crm.objects.companies.read and crm.objects.owners.read.
						</p>
						<div class="col-span-2">{@render secret('hubspot_token', 'pat-…', 'Private app access token')}</div>
						<label>
							<span class={labelClass}>Assign tasks to (HubSpot user's email)</span>
							<input type="email" bind:value={form.hubspot_owner_email} disabled={locked('hubspot_owner_email')} placeholder="you@example.com" class={inputClass} />
						</label>
						<label class="flex items-center gap-2 text-sm text-gray-300 self-end pb-1.5">
							<input type="checkbox" bind:checked={form.hubspot_auto_push} disabled={locked('hubspot_auto_push')} class="rounded border-gray-600 bg-gray-800" />
							Update HubSpot after each summary (meetings already sent once)
						</label>
						{@render test('hubspot')}
					</div>
				</div>
			</section>

			<div class="flex items-center gap-3">
				<button
					onclick={save}
					disabled={saving || readOnly}
					class="px-4 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 disabled:bg-gray-700 text-white font-medium transition-colors"
				>
					{saving ? 'Saving...' : 'Save settings'}
				</button>
				<button onclick={load} disabled={loading} class="text-sm text-gray-400 hover:text-gray-200">Reload</button>
				{#if error}<span class="text-sm text-red-400">{error}</span>{/if}
			</div>
		{/if}

		{#if tab === 'general'}
			<WindowSettings />

			{#if updateState.supported}
				<!-- Updates -->
				<section>
					<h3 class="text-lg font-semibold text-gray-200 mb-1">Updates</h3>
					<p class="text-xs text-gray-500 mb-3">
						Checked once at start. Updates are signed and downloaded from the GitHub release; deb and rpm installs ask for your password.
					</p>
					<div class="flex items-center gap-3 text-sm">
						<button
							onclick={() => updateState.check()}
							disabled={updateState.status === 'checking' || updateState.status === 'downloading'}
							class="px-3 py-1.5 text-xs rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-200 disabled:opacity-50"
						>
							{updateState.status === 'checking' ? 'Checking…' : 'Check for updates'}
						</button>
						{#if updateState.status === 'none'}
							<span class="text-gray-400">Up to date ({updateState.current})</span>
						{:else if updateState.status === 'available'}
							<span class="text-emerald-400">{updateState.version} is available</span>
							<button onclick={() => updateState.install()} class="text-xs text-emerald-400 hover:text-emerald-300 underline">Update and restart</button>
						{:else if updateState.status === 'error'}
							<span class="text-red-400 text-xs">{updateState.error}</span>
						{/if}
					</div>
				</section>
			{/if}

			{#if !readOnly}
				<!-- An admin's: their data comes from admin-only routes. -->
				<StorageSettings locked={locked('audio_retention_days')} />
				<BackupSettings />
			{/if}

			<div class="flex items-center gap-3">
				<button
					onclick={save}
					disabled={saving || readOnly}
					class="px-4 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 disabled:bg-gray-700 text-white font-medium transition-colors"
				>
					{saving ? 'Saving...' : 'Save settings'}
				</button>
				<button onclick={load} disabled={loading} class="text-sm text-gray-400 hover:text-gray-200">Reload</button>
				{#if error}<span class="text-sm text-red-400">{error}</span>{/if}
			</div>
		{/if}

		{#if tab === 'devices' && connectionState.inTeam}
			<!-- The team's library: what Settings shows here is the host's. This computer's own devices,
			     sharing and links are in its own library; only the team card is about this computer. -->
			<TeamMembership />
			<p class="text-xs text-gray-500">This computer's devices, sharing and links are in Your library.</p>
		{/if}

		{#if tab === 'devices' && !connectionState.inTeam}
			<!-- Devices and people: this computer, my devices, people, links, advanced, team server -->
			<ThisComputer {role} {readOnly} />
			{#if role === 'satellite'}
				<p class="text-sm text-gray-400">These are your main computer's settings.</p>
			{/if}
			<!-- Joining a team another computer hosts: a computer of one's own that does not host a team
			     (and the team's own library, whose settings are the host's, still reaches this card). -->
			{#if !SAME_ORIGIN && !teamMode && !hostsTeam && (role === 'satellite' || (role === 'main' && !readOnly))}
				<TeamMembership />
			{/if}

			{#if role === 'main' && !readOnly}
				<MyDevices
					remoteAccess={settings.values.remote_access}
					relays={settings.values.remote_relays}
					ourServers={settings.values.use_our_servers !== false}
					phoneUrl={settings.values.phone_url}
				>
					{#snippet phoneAddress()}
						<label class="block max-w-md">
							<span class={labelClass}>Phone address</span>
							<input type="text" bind:value={form.phone_url} disabled={locked('phone_url')} placeholder="blank: this computer's network address" class={inputClass} />
							<span class="text-xs text-gray-600">An HTTPS name phones can reach from anywhere, such as <code>https://desk.tail1234.ts.net</code> from <code>tailscale serve</code>. Save settings before pairing. See docs/remote-access.md.</span>
						</label>
					{/snippet}
				</MyDevices>
			{/if}

			{#if role !== 'team' && !readOnly}
				<section aria-label="People">
					<h3 class="text-lg font-semibold text-gray-200 mb-1">People</h3>
					<ContactsSettings />
					<div class="mt-3 space-y-1.5">
						{#each [['shared_in_ask', 'Meetings people share with you appear in Ask'], ['shared_in_search', 'Meetings people share with you appear in search'], ['shared_in_digest', 'Meetings people share with you appear in the weekly digest'], ['shared_in_obsidian', 'Meetings people share with you appear in Obsidian']] as const as [key, label] (key)}
							<label class="flex items-center gap-2 text-sm text-gray-300">
								<input type="checkbox" bind:checked={form[key]} disabled={locked(key)} class="rounded border-gray-600 bg-gray-800" />
								{label}
							</label>
						{/each}
					</div>
				</section>
			{/if}

			<section aria-label="Links for people without Mnemosyne">
				<h3 class="text-lg font-semibold text-gray-200 mb-1">Links for people without Mnemosyne</h3>
				<p class="text-xs text-gray-500 mb-3">
					A published meeting is a chosen part of it, encrypted, that others open with a link or as one file. A live-notes
					link lets the people in a meeting type into the notes. The key is in the link: a host only ever stores encrypted data.
				</p>
				<div class="space-y-3">
					<label class="block max-w-xs">
						<span class={labelClass}>New pages expire after</span>
						<select bind:value={form.publish_default_expiry_days} disabled={locked('publish_default_expiry_days')} class={inputClass}>
							{#each [...new Set([30, 90, 365, settings.values.publish_default_expiry_days])].sort((a, b) => a - b) as d (d)}
								<option value={d}>{d === 365 ? '1 year' : `${d} days`}</option>
							{/each}
						</select>
					</label>
					<label class="flex flex-wrap items-center gap-2 text-sm text-gray-300">
						<span>Live-notes links end</span>
						<input type="number" min="1" step="1" bind:value={form.guest_notes_end_hours} disabled={locked('guest_notes_end_hours')} aria-label="Hours after a recording stops" class="{inputClass} !w-20" />
						<span>hours after a recording stops</span>
					</label>
					<p class="text-xs text-gray-500">
						{#if form.publish_host?.trim()}
							Pages are kept on your publish host {form.publish_host.trim()}.
						{:else if useOurServers}
							Pages are kept on Mnemosyne's server.
						{:else}
							Pages are kept on this computer.
						{/if}
						Change this under Advanced.
					</p>
					<PublicationsList />
				</div>
			</section>

			<details class="rounded border border-gray-800 px-3 py-2" aria-label="Advanced">
				<summary class="cursor-pointer text-lg font-semibold text-gray-200">Advanced</summary>
				<div class="mt-3 space-y-5">
					<div>
						<label class="flex items-center gap-2 text-sm text-gray-300">
							<input type="checkbox" bind:checked={useOurServers} onchange={() => (ourTouched = true)} disabled={locked('use_our_servers')} class="rounded border-gray-600 bg-gray-800" />
							Use Mnemosyne's relay and notes server
						</label>
						<span class="mt-1 block text-xs text-gray-500">
							Our relay (relay.petty.services) connects your devices and guests' browsers, and our host (notes.petty.services) keeps guest notes and published meetings, all end-to-end encrypted. Off: only the relays and host you set below.
							<a href="https://notes.petty.services/privacy" onclick={onExternalClick} target="_blank" rel="noopener noreferrer" class="underline hover:text-gray-300">Privacy notice</a>
						</span>
					</div>

					<div class="grid grid-cols-2 gap-3">
						<label class="col-span-2">
							<span class={labelClass}>Relays (comma-separated)</span>
							<input type="text" bind:value={form.remote_relays} disabled={locked('remote_relays')} placeholder={blankRelay} class={inputClass} />
							<span class="mt-1 block text-xs text-gray-500">iroh-relay servers you run, e.g. <code>https://relay.example.org</code> (docs/remote-access.md). Paired computers follow this; after changing it, pair them again. Also used by live-notes links.</span>
						</label>
						<label class="col-span-2">
							<span class={labelClass}>Publish host ({useOurServers ? "blank: Mnemosyne's host" : 'blank: none, links are served by this computer'})</span>
							<input type="url" bind:value={form.publish_host} disabled={locked('publish_host')} placeholder={blankHost} class={inputClass} />
						</label>
						<label class="col-span-2">
							<span class={labelClass}>Upload token{#if settings.secrets_set.publish_host_token}<span class="text-green-500 ml-1">set</span>{/if}</span>
							<div class="flex gap-2">
								<input type="password" bind:value={secrets.publish_host_token} disabled={locked('publish_host_token')} placeholder={settings.secrets_set.publish_host_token ? '•••••••• (leave blank to keep)' : 'only if the host asks for one'} class={inputClass} />
								{#if settings.secrets_set.publish_host_token && !locked('publish_host_token')}
									<button onclick={() => clearSecret('publish_host_token')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
								{/if}
							</div>
						</label>
						<label class="col-span-2">
							<span class={labelClass}>How guests reach the notes</span>
							<select bind:value={form.guest_transport} disabled={locked('guest_transport')} class={inputClass}>
								<option value="auto">Automatic (recommended)</option>
								<option value="iroh">Straight to this computer (iroh)</option>
								<option value="tunnel">A tunnel to this computer</option>
								<option value="host">A publish host</option>
							</select>
							<span class="mt-1 block text-xs text-gray-500">Automatic connects guests straight to this computer, through a tunnel if that fails, or through the publish host.</span>
						</label>
						<label class="col-span-2">
							<span class={labelClass}>Guest page address</span>
							<input type="url" bind:value={form.guest_page_url} disabled={locked('guest_page_url')} placeholder="Blank: https://corpetty.github.io/mnemosyne/n/" class={inputClass} />
							<span class="mt-1 block text-xs text-gray-500">Where the guest page is loaded from. It holds no notes: they arrive encrypted.</span>
						</label>
						<label class="col-span-2">
							<span class={labelClass}>Guest notes host</span>
							<input type="url" bind:value={form.guest_host} disabled={locked('guest_host')} placeholder={form.publish_host ? "Blank: the publish host above" : blankHost} class={inputClass} />
							<span class="mt-1 block text-xs text-gray-500">Where guests' notes are relayed, encrypted. Blank uses the publish host.</span>
						</label>
					</div>

					<!-- Connection (stored in this app instance, not on the backend) -->
					<div>
						<h4 class="text-sm font-medium text-gray-300 mb-1">Connect to a backend by address</h4>
						<p class="text-xs text-gray-500 mb-3">
							Which backend this window talks to. Recording happens where the backend runs; a remote backend is for
							working with sessions on another machine (e.g. a GPU box). Currently:
							<code class="text-gray-400">{connectionState.url}</code>{#if connectionState.host}{' on '}<span class="text-gray-300">{connectionState.host}</span>{/if}.
						</p>
						<div class="grid grid-cols-2 gap-3">
							{#if !SAME_ORIGIN}
								<!-- Loaded from a server (a team server): that server is the backend. -->
								<label>
									<span class={labelClass}>Backend URL</span>
									<input type="text" bind:value={connUrl} placeholder={LOCAL_BACKEND} class={inputClass} />
								</label>
							{/if}
							<label>
								<span class={labelClass}>API token (if the backend requires one)</span>
								<input type="password" bind:value={connToken} placeholder="optional" class={inputClass} />
							</label>
						</div>
						<div class="flex items-center gap-3 mt-2">
							<button onclick={() => applyConnection(connUrl, connToken)} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">Connect</button>
							{#if !connectionState.isLocal && !SAME_ORIGIN}
								<button onclick={() => applyConnection(LOCAL_BACKEND, null)} class="text-sm text-gray-400 hover:text-gray-200">Use local backend</button>
							{/if}
						</div>
					</div>

					<!-- This computer's own token and remote access (pairing makes both when they are needed) -->
					<div>
						<h4 class="text-sm font-medium text-gray-300 mb-1">This computer's API token</h4>
						{#if !inDesktopApp}
							<p class="text-xs text-gray-500 mb-3">
								To let other machines use this backend, run it with <code class="text-gray-400">--host 0.0.0.0</code> and set a token here; every request must then carry it.
							</p>
						{/if}
						<label class="block max-w-md">
							<span class={labelClass}>
								API token (made for you when you add a device or a person)
								{#if settings.secrets_set.api_token}<span class="text-green-500 ml-1">set</span>{/if}
							</span>
							<div class="flex gap-2">
								<input type="password" bind:value={secrets.api_token} disabled={locked('api_token')} placeholder={settings.secrets_set.api_token ? '•••••••• (leave blank to keep)' : 'leave empty for local-only use'} class={inputClass} />
								{#if settings.secrets_set.api_token && !locked('api_token')}
									<button onclick={() => clearSecret('api_token')} class="text-xs text-gray-500 hover:text-red-400">Clear</button>
								{/if}
							</div>
						</label>
						<label class="flex items-center gap-2 mt-3 text-sm text-gray-300">
							<input type="checkbox" bind:checked={form.remote_access} disabled={locked('remote_access')} />
							Let paired computers reach this computer from anywhere
						</label>
					</div>
				</div>
			</details>

			{#if (role === 'team' || hostsTeam) && !readOnly}
				<section aria-label={hostsTeam ? 'Your team settings' : 'Team server settings'}>
					<h3 class="text-lg font-semibold text-gray-200 mb-3">{hostsTeam ? 'Your team' : 'Team server'}</h3>
					<div class="space-y-5">
						{#if teamAdmin}<TeamPeopleSettings />{/if}
						{#if teamAdmin}
							<div class="space-y-2">
								<label class="flex items-center gap-2 text-sm text-gray-300">
									<input type="checkbox" bind:checked={form.allow_publishing} disabled={locked('allow_publishing')} class="rounded border-gray-600 bg-gray-800" />
									Allow members to publish
								</label>
								<label class="flex items-center gap-2 text-sm text-gray-300">
									<input type="checkbox" bind:checked={form.allow_guest_notes} disabled={locked('allow_guest_notes')} class="rounded border-gray-600 bg-gray-800" />
									Allow guest notes
								</label>
							</div>
						{/if}
						<section aria-label="Flagged phrases">
							<h3 class="text-lg font-semibold text-gray-200 mb-1">Flagged phrases</h3>
							<p class="text-xs text-gray-500 mb-3">
								Lines of a meeting's transcript that use one of these phrases are flagged, and the meeting waits in the Review view
								until a reviewer marks it reviewed. A flag is a line to read in context, not a finding. Empty: nothing is flagged.
								{#if hostsTeam}On this computer they apply to your team's meetings, not your own.{/if}
							</p>
							<label class="block">
								<span class={labelClass}>Phrases (comma-separated; changing them checks every meeting again)</span>
								<textarea rows="3" bind:value={form.review_phrases} disabled={locked('review_phrases')} placeholder="guarantee, off the record, between you and me" class={inputClass}></textarea>
							</label>
						</section>
						<TeamHostSettings part="options" />
					</div>
				</section>
			{/if}

			<div class="flex items-center gap-3">
				<button
					onclick={save}
					disabled={saving || readOnly}
					class="px-4 py-1.5 text-sm rounded bg-blue-600 hover:bg-blue-700 disabled:bg-gray-700 text-white font-medium transition-colors"
				>
					{saving ? 'Saving...' : 'Save settings'}
				</button>
				<button onclick={load} disabled={loading} class="text-sm text-gray-400 hover:text-gray-200">Reload</button>
				{#if error}<span class="text-sm text-red-400">{error}</span>{/if}
			</div>
		{/if}

		<p class="text-xs text-gray-600">
			{#if settings.config_file}Saved to <code class="text-gray-500">{settings.config_file}</code>.{/if}
			{#if settings.env_overrides.length > 0}
				Locked fields are set by environment variables: {settings.env_overrides.join(', ')}.
			{/if}
		</p>
	{:else if error}
		<p class="text-sm text-red-400">{error}</p>
	{/if}
</div>
