<script lang="ts">
	import { checkTemplate, exportMarkdownParts, getSettings, listTemplateStarters, updateSettings } from '$lib/api/backend.js';
	import { exportChoice } from '$lib/stores/exportChoice.svelte.js';
	import { sessionState } from '$lib/stores/session.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { ExportTemplate } from '$lib/types/index.js';

	// The person's export templates (settings.export_templates), saved on their own: the
	// Settings form never sends this key, so it cannot overwrite them.

	let templates = $state<ExportTemplate[]>([]);
	let starters = $state<ExportTemplate[]>([]);
	let editing = $state<ExportTemplate | null>(null); // a copy while it is edited
	let problem = $state('');
	let preview = $state('');
	let busy = $state(false);

	$effect(() => {
		Promise.all([getSettings(), listTemplateStarters()])
			.then(([s, st]) => {
				templates = s.values.export_templates;
				starters = st;
			})
			.catch(() => {});
	});

	function newId(): string {
		return 't' + Math.random().toString(16).slice(2, 10);
	}

	function start(from?: ExportTemplate) {
		editing = from
			? { ...from, id: templates.some((t) => t.id === from.id) ? from.id : newId(), name: from.name }
			: { id: newId(), name: 'My layout', extension: 'md', body: '# {{ meeting.title }}\n\n{{ parts.summary }}{{ parts.action_items }}' };
		problem = preview = '';
	}

	async function persist(next: ExportTemplate[]) {
		busy = true;
		try {
			const s = await updateSettings({ export_templates: next });
			templates = s.values.export_templates;
			await exportChoice.load(true);
			return true;
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not save the templates');
			return false;
		} finally {
			busy = false;
		}
	}

	async function check(): Promise<boolean> {
		if (!editing) return false;
		const r = await checkTemplate(editing.body);
		problem = r.ok ? '' : `Line ${r.line ?? '?'}: ${r.error}`;
		return r.ok;
	}

	async function saveOne() {
		if (!editing || !editing.name.trim()) return;
		if (!(await check())) return;
		const t = { ...editing, name: editing.name.trim() };
		const exists = templates.some((x) => x.id === t.id);
		if (await persist(exists ? templates.map((x) => (x.id === t.id ? t : x)) : [...templates, t])) {
			toastState.success(`Saved “${t.name}”`);
			editing = null;
		}
	}

	async function remove(t: ExportTemplate) {
		if (!confirm(`Delete the template “${t.name}”?`)) return;
		await persist(templates.filter((x) => x.id !== t.id));
		if (editing?.id === t.id) editing = null;
	}

	async function showPreview() {
		const session = sessionState.activeSession;
		if (!editing || !session) return;
		try {
			preview = (await exportMarkdownParts(session.id, { parts: [], obsidian: false, template: '', template_body: editing.body })).markdown;
			problem = '';
		} catch (e) {
			problem = e instanceof Error ? e.message.replace(/^400: /, '') : 'Could not render it';
			preview = '';
		}
	}

	const input = 'bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200';
</script>

<div class="space-y-3 rounded border border-gray-800 p-3">
	<div>
		<h4 class="text-sm font-medium text-gray-300">Export templates</h4>
		<p class="text-[11px] text-gray-600">
			Your own layout for “Download as markdown”, in Jinja: <code>{'{{ meeting.title }}'}</code>,
			<code>{'{% for a in meeting.action_items %}'}</code>, or a whole part such as <code>{'{{ parts.summary }}'}</code>.
		</p>
	</div>

	{#if templates.length}
		<ul class="divide-y divide-gray-800 rounded border border-gray-800">
			{#each templates as t (t.id)}
				<li class="flex items-center gap-2 px-2 py-1.5 text-sm">
					<span class="flex-1 text-gray-200">{t.name} <span class="text-xs text-gray-500">.{t.extension}</span></span>
					<button onclick={() => start(t)} class="text-xs text-indigo-400 hover:text-indigo-300">Edit</button>
					<button onclick={() => remove(t)} disabled={busy} class="text-xs text-red-400 hover:text-red-300">Delete</button>
				</li>
			{/each}
		</ul>
	{/if}

	{#if !editing}
		<div class="flex flex-wrap items-center gap-2 text-xs">
			<button onclick={() => start()} class="px-3 py-1.5 rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">New template</button>
			{#each starters as s (s.id)}
				<button onclick={() => start({ ...s, id: newId() })} class="px-2 py-1 rounded border border-gray-800 text-gray-400 hover:text-gray-200">
					Start from “{s.name}”
				</button>
			{/each}
		</div>
	{:else}
		<div class="space-y-2">
			<div class="flex items-center gap-2">
				<input bind:value={editing.name} aria-label="Template name" placeholder="Name" class="{input} flex-1" />
				<select bind:value={editing.extension} aria-label="File type" class={input}>
					<option value="md">.md</option>
					<option value="txt">.txt</option>
				</select>
			</div>
			<textarea
				bind:value={editing.body}
				aria-label="Template"
				rows="12"
				spellcheck="false"
				class="{input} w-full font-mono text-xs leading-5"
			></textarea>
			<details class="text-[11px] text-gray-500">
				<summary class="cursor-pointer">What a template can use</summary>
				<p class="mt-1">
					<code>meeting</code>: title, date, time, duration_minutes, participants, attendees, topics, summary, decisions,
					action_items (text, owner, due, done), open_questions, chapters (time, title), sections (title, entries),
					agenda (text, covered), bookmarks (time, note, said), notes, transcript (time, speaker, text), resources
					(title, url).
				</p>
				<p class="mt-1">
					<code>parts</code>: properties, participants, summary, decisions, action_items, open_questions, agenda,
					resources, bookmarks, notes, other_notes, transcript (each as markdown with its heading). Filter
					<code>mmss</code> turns seconds into 12:34.
				</p>
			</details>
			{#if problem}<p class="text-xs text-red-400">{problem}</p>{/if}
			<div class="flex flex-wrap items-center gap-2">
				<button onclick={saveOne} disabled={busy || !editing.name.trim()} class="px-3 py-1.5 text-sm rounded bg-indigo-600 hover:bg-indigo-700 disabled:bg-gray-700 text-white">Save</button>
				<button onclick={check} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">Check</button>
				<button
					onclick={showPreview}
					disabled={!sessionState.activeSession}
					title={sessionState.activeSession ? `On “${sessionState.activeSession.name}”` : 'Open a meeting to preview on it'}
					class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
				>
					Preview
				</button>
				<button onclick={() => (editing = null)} class="ml-auto px-3 py-1.5 text-sm text-gray-400 hover:text-gray-200">Cancel</button>
			</div>
			{#if preview}
				<pre class="max-h-72 overflow-auto rounded border border-gray-800 bg-gray-900 p-3 text-[11px] leading-4 text-gray-400 whitespace-pre-wrap">{preview}</pre>
			{/if}
		</div>
	{/if}
</div>
