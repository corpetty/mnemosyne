<script lang="ts">
	import { uiState } from '$lib/stores/ui.svelte.js';
	import { sessionState } from '$lib/stores/session.svelte.js';
	import type { SessionSummary } from '$lib/types/index.js';
	import SearchBox from './SearchBox.svelte';
	import LibrarySwitch from './LibrarySwitch.svelte';
	import MovingToTeam from './MovingToTeam.svelte';
	import { canChange } from '$lib/app/access.js';
	import { connectionState } from '$lib/stores/connection.svelte.js';
	import { teamState } from '$lib/stores/team.svelte.js';
	import JobProgress from './JobProgress.svelte';
	import { jobsState } from '$lib/stores/jobs.svelte.js';
	import { contactsState } from '$lib/stores/contacts.svelte.js';
	import { syncState } from '$lib/stores/sync.svelte.js';
	import { importAudio, importLink } from '$lib/api/backend.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import { transcriptState } from '$lib/stores/transcript.svelte.js';

	const statusBadge: Record<string, string> = {
		created: 'bg-gray-700 text-gray-300',
		recording: 'bg-red-900 text-red-300',
		encoding: 'bg-yellow-900 text-yellow-300',
		transcribing: 'bg-yellow-900 text-yellow-300',
		completed: 'bg-green-900 text-green-300',
		error: 'bg-red-900 text-red-300'
	};

	function formatDate(dateStr: string): string {
		const d = new Date(dateStr);
		return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
	}

	async function handleNew() {
		await sessionState.createSession();
	}

	async function handleSelect(session: SessionSummary) {
		await sessionState.selectSession(session.id);
	}

	const statusLabel: Record<string, string> = {
		created: 'new',
		recording: 'recording',
		encoding: 'saving',
		transcribing: 'transcribing',
		completed: 'done',
		error: 'error'
	};

	// Deleting takes two clicks: the first arms the button for a few seconds.
	let confirming = $state<string | null>(null);
	let confirmTimer: ReturnType<typeof setTimeout> | undefined;
	async function handleDelete(e: Event, session: SessionSummary) {
		e.stopPropagation();
		if (confirming !== session.id) {
			confirming = session.id;
			clearTimeout(confirmTimer);
			confirmTimer = setTimeout(() => (confirming = null), 4000);
			return;
		}
		confirming = null;
		if (await sessionState.deleteSession(session.id)) toastState.info(`Deleted “${session.name}”`);
	}

	let fileInput = $state<HTMLInputElement>();
	// "Import…" from the command palette.
	let importsSeen = uiState.importRequest;
	$effect(() => {
		if (uiState.importRequest !== importsSeen) {
			importsSeen = uiState.importRequest;
			fileInput?.click();
		}
	});
	let importing = $state(false);
	let dragOver = $state(false);

	async function importFiles(files: FileList | File[] | null) {
		if (!files || files.length === 0) return;
		importing = true;
		let last: string | null = null;
		for (const file of Array.from(files)) {
			try {
				toastState.info(`Importing ${file.name}…`);
				const res = await importAudio(file);
				last = res.session.id;
				if (res.job_id) transcriptState.expectJob(res.session.id);
			} catch (e) {
				toastState.error(`${file.name}: ${e instanceof Error ? e.message : 'import failed'}`);
			}
		}
		importing = false;
		await sessionState.loadSessions();
		if (last) await sessionState.selectSession(last);
	}

	// A meeting from a link (a YouTube video, a podcast episode, an audio file's address): the
	// backend downloads, transcribes, picks the meeting type and summarizes (services/media_link.py).
	let importMenu = $state(false);
	let importRow = $state<HTMLDivElement>();
	function closeMenuOutside(e: MouseEvent) {
		if (importMenu && importRow && !importRow.contains(e.target as Node)) importMenu = false;
	}
	let linkOpen = $state(false);
	let linkUrl = $state('');
	let linkInput = $state<HTMLInputElement>();
	let linksSeen = uiState.linkRequest;
	$effect(() => {
		if (uiState.linkRequest !== linksSeen) {
			linksSeen = uiState.linkRequest;
			openLink();
		}
	});
	function openLink() {
		linkOpen = true;
		setTimeout(() => linkInput?.focus(), 0);
	}
	async function importFromLink(url: string) {
		url = url.trim();
		if (!url) return;
		importing = true;
		try {
			const res = await importLink(url);
			linkOpen = false;
			linkUrl = '';
			toastState.info('Importing the link: downloading, then transcribing');
			await sessionState.loadSessions();
			await sessionState.selectSession(res.session.id);
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'The link could not be imported');
		} finally {
			importing = false;
		}
	}

	function onDrop(e: DragEvent) {
		e.preventDefault();
		dragOver = false;
		const files = e.dataTransfer?.files ?? null;
		if (files && files.length) return importFiles(files);
		const url = (e.dataTransfer?.getData('text/uri-list') || e.dataTransfer?.getData('text/plain') || '')
			.split('\n')
			.find((l) => /^https?:\/\//.test(l.trim()));
		if (url) void importFromLink(url);
	}

	// Shared with me by other people sit in a group of their own at the bottom.
	const ownSessions = $derived(sessionState.sessions.filter((x) => !x.shared_from));
	const sharedSessions = $derived(sessionState.sessions.filter((x) => !!x.shared_from));
	$effect(() => {
		if (sharedSessions.length && !contactsState.loaded) void contactsState.load();
	});
</script>

<svelte:window onclick={closeMenuOutside} />

{#snippet row(session: SessionSummary)}
		<!-- svelte-ignore a11y_no_static_element_interactions -->
		<div
			onclick={() => handleSelect(session)}
			onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') handleSelect(session); }}
			role="button"
			tabindex="0"
			class="w-full text-left px-3 py-2 rounded-lg transition-colors cursor-pointer
				{sessionState.activeSession?.id === session.id
				? 'bg-gray-800 border border-gray-600'
				: 'hover:bg-gray-800/50'}"
		>
			<div class="flex items-center justify-between">
				<span class="text-sm font-medium text-gray-200 truncate">{#if session.local_only}<span title="Local only" class="mr-1">🔒</span>{/if}{session.name}</span>
				{#if canChange(session)}<button
					onclick={(e) => handleDelete(e, session)}
					onkeydown={(e) => e.stopPropagation()}
					class="shrink-0 text-xs px-1 rounded transition-colors {confirming === session.id
						? 'bg-red-900/60 text-red-200'
						: 'text-gray-600 hover:text-red-400'}"
					title={confirming === session.id ? 'Click again to delete for good' : 'Delete meeting'}
					aria-label={confirming === session.id ? `Confirm deleting ${session.name}` : `Delete ${session.name}`}
				>
					{confirming === session.id ? 'Delete?' : '✕'}
				</button>{/if}
			</div>
			<div class="flex items-center gap-2 mt-1">
				<span class="text-xs px-1.5 py-0.5 rounded {statusBadge[session.status] ?? statusBadge.created}">
					{statusLabel[session.status] ?? session.status}
				</span>
				<span class="text-xs text-gray-500">{formatDate(session.created_at)}</span>
				{#if session.origin}
					<span class="truncate text-xs text-gray-500" title="Recorded on {syncState.name(session.origin)}">{syncState.name(session.origin)}</span>
				{/if}
				{#if connectionState.me?.team_mode && session.owner_id && session.owner_id !== connectionState.me.id}
					<span class="truncate text-xs text-blue-300/70" title="Shared with you">{teamState.name(session.owner_id) || 'shared'}</span>
				{/if}
			</div>
			{#if session.shared_from}
				<div class="mt-0.5 truncate text-xs text-gray-500">from {contactsState.name(session.shared_from)}</div>
			{/if}
			{#if jobsState.active(session.id, 'transcribe') ?? jobsState.active(session.id, 'import_link')}
				{@const busy = (jobsState.active(session.id, 'transcribe') ?? jobsState.active(session.id, 'import_link'))!}
				<div class="mt-1.5"><JobProgress job={busy} compact /></div>
			{/if}
		</div>
{/snippet}


<!-- svelte-ignore a11y_no_static_element_interactions -->
<div
	class="space-y-2 rounded-lg transition-colors {dragOver ? 'ring-2 ring-blue-500/60 bg-blue-950/20' : ''}"
	ondragover={(e) => { e.preventDefault(); dragOver = true; }}
	ondragleave={() => (dragOver = false)}
	ondrop={onDrop}
>
	<LibrarySwitch />
	<SearchBox />
	<div bind:this={importRow} class="relative flex gap-2">
		<button
			onclick={handleNew}
			disabled={sessionState.creating}
			class="flex-1 px-3 py-2 text-sm rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-medium transition-colors disabled:opacity-60"
		>
			New meeting
		</button>
		<button
			onclick={() => (importMenu = !importMenu)}
			disabled={importing}
			title="Import a file or a link (or drop either here)"
			aria-haspopup="menu"
			aria-expanded={importMenu}
			class="px-3 py-2 text-sm rounded-lg bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 transition-colors disabled:opacity-50"
		>
			{importing ? '…' : 'Import'}
		</button>
		{#if importMenu}
			<!-- svelte-ignore a11y_no_static_element_interactions -->
			<div
				role="menu"
				tabindex="-1"
				onkeydown={(e) => { if (e.key === 'Escape') importMenu = false; }}
				class="absolute right-0 top-full z-20 mt-1 w-56 rounded-lg border border-gray-700 bg-gray-900 p-1 shadow-lg"
			>
				<button
					role="menuitem"
					onclick={() => { importMenu = false; fileInput?.click(); }}
					class="block w-full rounded px-2 py-1.5 text-left text-sm text-gray-200 hover:bg-gray-800"
				>
					An audio or video file…
				</button>
				<button
					role="menuitem"
					onclick={() => { importMenu = false; openLink(); }}
					title="A YouTube video, a podcast episode or an audio file's address"
					class="block w-full rounded px-2 py-1.5 text-left text-sm text-gray-200 hover:bg-gray-800"
				>
					A link (YouTube, podcast…)…
				</button>
			</div>
		{/if}
		<input
			bind:this={fileInput}
			type="file"
			accept="audio/*,video/*,.ogg,.opus,.wav,.mp3,.m4a,.flac,.webm,.mp4,.mkv,.mov,.caf,.3gp,.amr,.aiff"
			multiple
			onchange={(e) => { importFiles((e.currentTarget as HTMLInputElement).files); (e.currentTarget as HTMLInputElement).value = ''; }}
			class="hidden"
		/>
	</div>

	{#if linkOpen}
		<form
			class="flex gap-2"
			onsubmit={(e) => { e.preventDefault(); void importFromLink(linkUrl); }}
		>
			<input
				bind:this={linkInput}
				bind:value={linkUrl}
				type="url"
				required
				placeholder="https://… video or podcast episode"
				aria-label="Link to import"
				onkeydown={(e) => { if (e.key === 'Escape') linkOpen = false; }}
				class="min-w-0 flex-1 rounded-lg border border-gray-700 bg-gray-900 px-2 py-1.5 text-sm text-gray-200 placeholder-gray-600"
			/>
			<button
				type="submit"
				disabled={importing || !linkUrl.trim()}
				class="rounded-lg bg-blue-600 px-3 py-1.5 text-sm text-white hover:bg-blue-700 disabled:opacity-50"
			>
				Import
			</button>
		</form>
	{/if}

	{#if sessionState.loading}
		<p class="text-gray-500 text-sm px-2">Loading...</p>
	{/if}

	<div class="space-y-1">
		{#each ownSessions as session (session.id)}
			{@render row(session)}
		{/each}
		{#if sharedSessions.length}
			<h3 class="px-2 pt-3 pb-1 text-xs font-semibold uppercase tracking-wide text-gray-500">Shared with me</h3>
			{#each sharedSessions as session (session.id)}
				{@render row(session)}
			{/each}
		{/if}

		{#if sessionState.sessions.length === 0 && !sessionState.loading}
			<p class="text-gray-500 text-sm text-center py-4">No meetings yet</p>
		{/if}
		<MovingToTeam />
	</div>
</div>
