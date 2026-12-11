<script lang="ts">
	import { copyRich, copyText } from '$lib/app/clipboard.js';
	import { openExternal } from '$lib/app/diagnostics.js';
	import {
		exportMarkdownParts,
		exportSubtitles,
		getGoogleDocState,
		getNotionState,
		saveMarkdownParts,
		saveSubtitles,
		sendToGoogleDocs,
		sendToNotion
	} from '$lib/api/backend.js';
	import { connectionState } from '$lib/stores/connection.svelte.js';
	import { exportChoice } from '$lib/stores/exportChoice.svelte.js';
	import { sessionState } from '$lib/stores/session.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { MarkdownExportRequest, MarkdownPart, SessionDetail } from '$lib/types/index.js';
	import ExportPartsPicker from './ExportPartsPicker.svelte';

	const HAS: Record<MarkdownPart, (s: SessionDetail) => boolean> = {
		properties: () => true,
		participants: (s) => s.participants.length > 0,
		summary: (s) => !!s.summary,
		decisions: (s) => !!s.summary_data?.decisions.length,
		action_items: (s) => !!s.summary_data?.action_items.length || s.notes_items.length > 0,
		open_questions: (s) => !!s.summary_data?.open_questions.length,
		agenda: (s) => s.agenda.length > 0,
		resources: (s) => s.assets.length > 0,
		bookmarks: (s) => s.bookmarks.length > 0,
		notes: (s) => !!s.notes,
		other_notes: (s) => s.external_notes.length > 0,
		transcript: (s) => s.transcript.length > 0
	};

	let busy = $state(false);
	let preview = $state('');
	// The transcript's range, for this meeting only: "" = all of it, "c<n>" = a chapter, "custom".
	let range = $state('');
	let from = $state('');
	let to = $state('');

	const session = $derived(sessionState.activeSession);
	const has = (key: MarkdownPart) => !!session && HAS[key](session);
	const parts = $derived(session ? exportChoice.parts(has) : []);
	// Something to export: a template, or at least one part this meeting has.
	const ready = $derived(!!exportChoice.template || parts.length > 0);
	const chapters = $derived(session?.summary_data?.chapters ?? []);

	$effect(() => {
		void session?.id; // another meeting: the whole transcript again
		range = '';
		from = to = '';
		preview = '';
	});

	/** "12:34", "1:02:03" or "75" (seconds) -> seconds; "" -> null. */
	function seconds(text: string): number | null | undefined {
		const t = text.trim();
		if (!t) return null;
		if (!/^\d+(:\d{1,2}){0,2}$/.test(t)) return undefined;
		return t.split(':').reduce((acc, n) => acc * 60 + Number(n), 0);
	}

	function span(): { start: number | null; end: number | null } {
		if (range.startsWith('c')) {
			const n = Number(range.slice(1));
			return { start: chapters[n].start, end: chapters[n + 1]?.start ?? null };
		}
		if (range === 'custom') {
			const start = seconds(from);
			const end = seconds(to);
			if (start === undefined || end === undefined) throw new Error('Write times as 12:34');
			return { start, end };
		}
		return { start: null, end: null };
	}

	function request(): MarkdownExportRequest {
		return {
			parts,
			obsidian: exportChoice.obsidian,
			transcript: { timestamps: exportChoice.timestamps, merge: exportChoice.merge, ...span() },
			template: exportChoice.template
		};
	}

	async function make() {
		if (!session) throw new Error('No meeting');
		return exportMarkdownParts(session.id, request());
	}

	async function download() {
		if (!session || !ready) return;
		busy = true;
		try {
			const { isTauri } = await import('@tauri-apps/api/core');
			if (isTauri() && connectionState.isLocal) {
				const { save } = await import('@tauri-apps/plugin-dialog');
				const name = (await make()).filename;
				const ext = name.split('.').pop() ?? 'md';
				const path = await save({ defaultPath: name, filters: [{ name: ext === 'txt' ? 'Text' : 'Markdown', extensions: [ext] }] });
				if (!path) return;
				await saveMarkdownParts(session.id, { ...request(), path });
				toastState.success(`Saved ${path}`);
			} else {
				const file = await make();
				const a = document.createElement('a');
				a.href = URL.createObjectURL(new Blob([file.markdown], { type: 'text/markdown;charset=utf-8' }));
				a.download = file.filename;
				document.body.appendChild(a);
				a.click();
				a.remove();
				setTimeout(() => URL.revokeObjectURL(a.href), 10_000);
			}
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not make the file');
		} finally {
			busy = false;
		}
	}

	async function copy(rich = false) {
		if (!ready) return;
		busy = true;
		try {
			const { markdown } = await make();
			if (rich) await copyRich(markdown, 'Copied as rich text');
			else await copyText(markdown, 'Copied as markdown');
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not make the markdown');
		} finally {
			busy = false;
		}
	}

	async function togglePreview() {
		if (preview) {
			preview = '';
			return;
		}
		try {
			preview = (await make()).markdown;
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not make the preview');
		}
	}

	let speakers = $state(true);

	// Destinations: where this meeting went before (its page or Doc), when it was sent.
	let notionUrl = $state('');
	let googleUrl = $state('');
	$effect(() => {
		const id = session?.id;
		notionUrl = '';
		googleUrl = '';
		const mine = () => sessionState.activeSession?.id === id;
		if (id && exportChoice.notionReady)
			getNotionState(id)
				.then((s) => mine() && (notionUrl = s.url))
				.catch(() => {});
		if (id && exportChoice.googleReady)
			getGoogleDocState(id)
				.then((s) => mine() && (googleUrl = s.url))
				.catch(() => {});
	});

	async function sendTo(where: 'notion' | 'google') {
		if (!session) return;
		const name = where === 'notion' ? 'Notion' : 'Google Docs';
		busy = true;
		try {
			const r = where === 'notion' ? await sendToNotion(session.id) : await sendToGoogleDocs(session.id);
			if (where === 'notion') notionUrl = r.url;
			else googleUrl = r.url;
			toastState.success(r.created ? `Sent to ${name}` : `Updated in ${name}`);
		} catch (e) {
			toastState.error(e instanceof Error ? e.message.replace(/^\d+: /, '') : `Could not send it to ${name}`);
		} finally {
			busy = false;
		}
	}


	async function subtitles(format: 'srt' | 'vtt') {
		if (!session) return;
		busy = true;
		try {
			const { isTauri } = await import('@tauri-apps/api/core');
			const made = await exportSubtitles(session.id, { format, speakers });
			if (isTauri() && connectionState.isLocal) {
				const { save } = await import('@tauri-apps/plugin-dialog');
				const path = await save({ defaultPath: made.filename, filters: [{ name: 'Subtitles', extensions: [format] }] });
				if (!path) return;
				await saveSubtitles(session.id, { format, speakers, path });
				toastState.success(`Saved ${path}`);
			} else {
				const a = document.createElement('a');
				a.href = URL.createObjectURL(new Blob([made.text], { type: 'text/plain;charset=utf-8' }));
				a.download = made.filename;
				document.body.appendChild(a);
				a.click();
				a.remove();
				setTimeout(() => URL.revokeObjectURL(a.href), 10_000);
			}
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not make the subtitles');
		} finally {
			busy = false;
		}
	}

	const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
</script>

{#if session}
	<section class="space-y-3" aria-label="Download as markdown">
		<h3 class="text-sm font-medium text-gray-300">Download as markdown</h3>
		<ExportPartsPicker {has} onchange={() => (preview = '')}>
			{#snippet transcriptExtra()}
				<label class="flex items-center gap-1.5">
					Range
					<select
						bind:value={range}
						onchange={() => (preview = '')}
						class="bg-gray-800 border border-gray-700 rounded px-1.5 py-0.5 text-xs text-gray-300"
					>
						<option value="">Whole meeting</option>
						{#each chapters as chapter, n (n)}
							<option value={`c${n}`}>{clock(chapter.start)} {chapter.title}</option>
						{/each}
						<option value="custom">From… to…</option>
					</select>
				</label>
				{#if range === 'custom'}
					<input
						bind:value={from}
						oninput={() => (preview = '')}
						placeholder="0:00"
						aria-label="From"
						class="w-16 bg-gray-800 border border-gray-700 rounded px-1.5 py-0.5 text-xs text-gray-300"
					/>
					<span>to</span>
					<input
						bind:value={to}
						oninput={() => (preview = '')}
						placeholder="end"
						aria-label="To"
						class="w-16 bg-gray-800 border border-gray-700 rounded px-1.5 py-0.5 text-xs text-gray-300"
					/>
				{/if}
			{/snippet}
		</ExportPartsPicker>
		<div class="flex items-center gap-2">
			<button
				onclick={download}
				disabled={busy || !ready}
				class="px-4 py-1.5 text-sm rounded bg-indigo-600 hover:bg-indigo-700 disabled:bg-gray-700 disabled:text-gray-500 text-white font-medium transition-colors"
			>
				Download .md
			</button>
			<button
				onclick={() => copy()}
				disabled={busy || !ready}
				class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
			>
				Copy
			</button>
			<button
				onclick={() => copy(true)}
				disabled={busy || !ready}
				title="Formatted, for pasting into a document, mail or chat"
				class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
			>
				Copy as rich text
			</button>
			<button
				onclick={togglePreview}
				disabled={!ready}
				class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
			>
				{preview ? 'Hide preview' : 'Preview'}
			</button>
			{#if !ready}<span class="text-xs text-gray-500">Choose at least one part</span>{/if}
		</div>
		{#if exportChoice.notionReady || exportChoice.googleReady}
			<div class="flex flex-wrap items-center gap-2 text-xs text-gray-400" aria-label="Send to">
				{#if exportChoice.notionReady}
					<button onclick={() => sendTo('notion')} disabled={busy} class="px-3 py-1 rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">
						{notionUrl ? 'Update in Notion' : 'Send to Notion'}
					</button>
					{#if notionUrl}
						<button onclick={() => openExternal(notionUrl)} class="text-indigo-400 hover:text-indigo-300">Open the page</button>
					{/if}
				{/if}
				{#if exportChoice.googleReady}
					<button onclick={() => sendTo('google')} disabled={busy} class="px-3 py-1 rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">
						{googleUrl ? 'Update in Google Docs' : 'Send to Google Docs'}
					</button>
					{#if googleUrl}
						<button onclick={() => openExternal(googleUrl)} class="text-indigo-400 hover:text-indigo-300">Open the Doc</button>
					{/if}
				{/if}
				<span class="text-gray-600">What goes in is set in Settings · Notes.</span>
			</div>
		{/if}
		{#if session.transcript.length}
			<div class="flex flex-wrap items-center gap-2 text-xs text-gray-400" aria-label="Subtitles">
				<span class="text-gray-500">Transcript as subtitles:</span>
				<button onclick={() => subtitles('srt')} disabled={busy} class="px-2 py-1 rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">.srt</button>
				<button onclick={() => subtitles('vtt')} disabled={busy} class="px-2 py-1 rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">.vtt</button>
				<label class="flex items-center gap-1.5">
					<input type="checkbox" bind:checked={speakers} class="accent-indigo-500" />
					Speaker names
				</label>
			</div>
		{/if}
		{#if preview}
			<pre class="max-h-96 overflow-auto text-[11px] leading-4 text-gray-400 bg-gray-900 border border-gray-800 rounded p-3 whitespace-pre-wrap">{preview}</pre>
		{/if}
	</section>
{/if}
