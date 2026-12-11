<script lang="ts">
	import {
		getSettings,
		googleConnect,
		googleDisconnect,
		googleStatus,
		listTemplateStarters,
		updateSettings
	} from '$lib/api/backend.js';
	import { openExternal } from '$lib/app/diagnostics.js';
	import { MARKDOWN_PARTS, exportChoice } from '$lib/stores/exportChoice.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { ExportTemplate, GoogleStatus, MarkdownPart } from '$lib/types/index.js';

	// Google Docs (backend services/google_docs.py), saved on its own: the Settings form never
	// sends these keys. The client secret and the sign-in are secrets: never read back.

	let status = $state<GoogleStatus | null>(null);
	let clientId = $state('');
	let clientSecret = $state('');
	let secretSet = $state(false);
	let folderName = $state('');
	let template = $state('');
	let parts = $state<MarkdownPart[]>([]);
	let templates = $state<ExportTemplate[]>([]);
	let busy = $state(false);
	let waiting = $state(false);

	const CHOOSABLE = MARKDOWN_PARTS.filter((p) => p.key !== 'properties');

	$effect(() => {
		Promise.all([getSettings(), listTemplateStarters(), googleStatus()])
			.then(([s, starters, st]) => {
				clientId = s.values.google_client_id;
				secretSet = s.secrets_set.google_client_secret ?? false;
				folderName = s.values.google_docs_folder_name;
				template = s.values.google_docs_template;
				parts = s.values.google_docs_parts as MarkdownPart[];
				templates = [...s.values.export_templates, ...starters];
				status = st;
			})
			.catch(() => {});
	});

	function flip(key: MarkdownPart) {
		parts = parts.includes(key) ? parts.filter((p) => p !== key) : [...parts, key];
	}

	async function save(quiet = false) {
		busy = true;
		try {
			const s = await updateSettings({
				google_client_id: clientId.trim(),
				...(clientSecret ? { google_client_secret: clientSecret.trim() } : {}),
				google_docs_folder_name: folderName.trim() || 'Mnemosyne meetings',
				google_docs_template: template,
				google_docs_parts: parts
			});
			secretSet = s.secrets_set.google_client_secret ?? false;
			clientSecret = '';
			status = await googleStatus();
			if (!quiet) toastState.success('Google Docs settings saved');
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not save');
		} finally {
			busy = false;
		}
	}

	async function connect() {
		await save(true);
		try {
			const { auth_url } = await googleConnect();
			await openExternal(auth_url);
		} catch (e) {
			toastState.error(e instanceof Error ? e.message.replace(/^\d+: /, '') : 'Could not start signing in');
			return;
		}
		// The browser comes back to this computer; wait for the sign-in to end (10 minutes at most).
		waiting = true;
		const until = Date.now() + 600_000;
		while (waiting && Date.now() < until) {
			await new Promise((r) => setTimeout(r, 1500));
			const st = await googleStatus().catch(() => null);
			if (st && !st.signing_in) {
				status = st;
				break;
			}
		}
		waiting = false;
		exportChoice.googleReady = !!status?.connected;
		if (status?.connected) toastState.success(`Connected as ${status.account || 'your Google account'}`);
	}

	async function disconnect() {
		if (!confirm('Disconnect the Google account? Docs already made stay in your Drive.')) return;
		status = await googleDisconnect();
		exportChoice.googleReady = false;
	}

	const input = 'w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-200 placeholder-gray-600';
</script>

<section>
	<h3 class="text-lg font-semibold text-gray-200 mb-1">Google Docs</h3>
	<p class="text-xs text-gray-500 mb-3">
		Send a meeting to Google Docs (Export tab). Mnemosyne makes a folder in your Drive and puts each meeting there
		as a Doc; it can see only the files it made. Sending again replaces the Doc's content and keeps its link. It
		needs an OAuth client of type “Desktop app” from a Google Cloud project (APIs &amp; Services → Credentials,
		with the Drive API turned on).
	</p>
	<div class="grid grid-cols-2 gap-3">
		<label>
			<span class="block text-xs text-gray-400 mb-1">OAuth client id</span>
			<input bind:value={clientId} placeholder="….apps.googleusercontent.com" autocomplete="off" class={input} />
		</label>
		<label>
			<span class="block text-xs text-gray-400 mb-1">Client secret {secretSet ? '(set)' : ''}</span>
			<input type="password" bind:value={clientSecret} placeholder={secretSet ? 'Leave blank to keep it' : 'GOCSPX-…'} autocomplete="off" class={input} />
		</label>
		<div class="col-span-2 flex items-center gap-3 text-sm">
			{#if status?.connected}
				<span class="text-green-400">Connected{status.account ? ` as ${status.account}` : ''}</span>
				<button onclick={disconnect} class="text-xs text-red-400 hover:text-red-300">Disconnect</button>
			{:else if waiting}
				<span class="text-gray-400">Finish signing in in your browser…</span>
				<button onclick={() => (waiting = false)} class="text-xs text-gray-400 hover:text-gray-200">Stop waiting</button>
			{:else}
				<button
					onclick={connect}
					disabled={busy || !clientId.trim()}
					class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
				>
					Connect a Google account
				</button>
			{/if}
		</div>
		<label class="col-span-2">
			<span class="block text-xs text-gray-400 mb-1">Folder name in Drive (you can move or rename it there later)</span>
			<input bind:value={folderName} placeholder="Mnemosyne meetings" class={input} />
		</label>
		<label class="col-span-2">
			<span class="block text-xs text-gray-400 mb-1">What goes in a Doc</span>
			<select bind:value={template} class={input}>
				<option value="">The parts ticked below</option>
				{#each templates as t (t.id)}
					<option value={t.id}>Template: {t.name}</option>
				{/each}
			</select>
		</label>
		{#if !template}
			<div class="col-span-2 grid grid-cols-2 gap-x-4 gap-y-1 md:grid-cols-3">
				{#each CHOOSABLE as p (p.key)}
					<label class="flex items-center gap-2 text-sm text-gray-300">
						<input type="checkbox" checked={parts.includes(p.key)} onchange={() => flip(p.key)} class="accent-indigo-500" />
						{p.label}
					</label>
				{/each}
			</div>
		{/if}
	</div>
	<div class="mt-3">
		<button onclick={() => save()} disabled={busy} class="px-3 py-1.5 text-sm rounded bg-indigo-600 hover:bg-indigo-700 disabled:bg-gray-700 text-white">Save</button>
	</div>
</section>
