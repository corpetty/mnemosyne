<script lang="ts">
	import { checkNotion, getSettings, listTemplateStarters, updateSettings } from '$lib/api/backend.js';
	import { MARKDOWN_PARTS, exportChoice } from '$lib/stores/exportChoice.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { ExportTemplate, MarkdownPart } from '$lib/types/index.js';

	// Notion (backend services/notion.py), saved on its own: the Settings form never sends these
	// keys. The token is a secret: shown as set or not, never read back.

	let tokenSet = $state(false);
	let token = $state('');
	let parent = $state('');
	let template = $state('');
	let parts = $state<MarkdownPart[]>([]);
	let templates = $state<ExportTemplate[]>([]);
	let status = $state('');
	let busy = $state(false);

	// Notion has its own title and properties: no frontmatter.
	const CHOOSABLE = MARKDOWN_PARTS.filter((p) => p.key !== 'properties');

	$effect(() => {
		Promise.all([getSettings(), listTemplateStarters()])
			.then(([s, starters]) => {
				tokenSet = s.secrets_set.notion_token ?? false;
				parent = s.values.notion_parent;
				template = s.values.notion_template;
				parts = s.values.notion_parts as MarkdownPart[];
				templates = [...s.values.export_templates, ...starters];
			})
			.catch(() => {});
	});

	function flip(key: MarkdownPart) {
		parts = parts.includes(key) ? parts.filter((p) => p !== key) : [...parts, key];
	}

	async function save() {
		busy = true;
		status = '';
		try {
			const s = await updateSettings({
				...(token ? { notion_token: token } : {}),
				notion_parent: parent.trim(),
				notion_template: template,
				notion_parts: parts
			});
			tokenSet = s.secrets_set.notion_token ?? false;
			token = '';
			exportChoice.notionReady = tokenSet && !!s.values.notion_parent;
			toastState.success('Notion settings saved');
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not save');
		} finally {
			busy = false;
		}
	}

	async function forget() {
		if (!confirm('Remove the Notion token from this computer?')) return;
		const s = await updateSettings({ notion_token: null });
		tokenSet = s.secrets_set.notion_token ?? false;
		exportChoice.notionReady = false;
	}

	async function test() {
		status = 'Checking…';
		try {
			const r = await checkNotion();
			status = r.ok ? `✓ Notion can reach that ${r.kind}` : `✗ ${r.error}`;
		} catch (e) {
			status = e instanceof Error ? e.message : 'Check failed';
		}
	}

	const input = 'w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-200 placeholder-gray-600';
</script>

<section>
	<h3 class="text-lg font-semibold text-gray-200 mb-1">Notion</h3>
	<p class="text-xs text-gray-500 mb-3">
		Send a meeting to Notion as a page (Export tab). Make an internal integration in Notion (Settings → Connections →
		Develop or build), paste its token here, then share one page or database with it (⋯ → Connections). Under a
		page each meeting is a child page; in a database it is a row, dated when the database has a date property.
		Sending again replaces the page's content and keeps its link.
	</p>
	<div class="grid grid-cols-2 gap-3">
		<label class="col-span-2">
			<span class="block text-xs text-gray-400 mb-1">Integration token {tokenSet ? '(set)' : ''}</span>
			<div class="flex gap-2">
				<input type="password" bind:value={token} placeholder={tokenSet ? 'Leave blank to keep it' : 'ntn_…'} autocomplete="off" class={input} />
				{#if tokenSet}
					<button onclick={forget} class="px-3 text-xs text-red-400 hover:text-red-300">Remove</button>
				{/if}
			</div>
		</label>
		<label class="col-span-2">
			<span class="block text-xs text-gray-400 mb-1">Page or database to put meetings in (its link)</span>
			<input bind:value={parent} placeholder="https://www.notion.so/…" class={input} />
		</label>
		<label class="col-span-2">
			<span class="block text-xs text-gray-400 mb-1">What goes in a page</span>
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
	<div class="mt-3 flex items-center gap-2">
		<button onclick={save} disabled={busy} class="px-3 py-1.5 text-sm rounded bg-indigo-600 hover:bg-indigo-700 disabled:bg-gray-700 text-white">Save</button>
		<button onclick={test} disabled={!tokenSet || !parent} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">Test</button>
		{#if status}<span class="text-xs text-gray-400">{status}</span>{/if}
	</div>
</section>
