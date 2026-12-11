<script lang="ts">
	import { focusOnMount } from '$lib/app/focus.js';
	import { copyRich, copyText } from '$lib/app/clipboard.js';
	import { exportManyMarkdown, saveManyMarkdown, sendManyToGoogleDocs, sendManyToNotion } from '$lib/api/backend.js';
	import { waitForJob } from '$lib/app/voiceRecording.js';
	import { connectionState } from '$lib/stores/connection.svelte.js';
	import { exportChoice } from '$lib/stores/exportChoice.svelte.js';
	import { sessionState } from '$lib/stores/session.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import { uiState } from '$lib/stores/ui.svelte.js';
	import type { ManyMarkdownRequest } from '$lib/types/index.js';
	import ExportPartsPicker from './ExportPartsPicker.svelte';

	// Several meetings as markdown: pick them (search, dates), the parts, one file or a zip.
	// Meetings shared with you are the owner's to export and are not listed (the backend skips them too).

	let filter = $state('');
	let from = $state(''); // yyyy-mm-dd, inclusive
	let to = $state('');
	let picked = $state(new Set<string>(sessionState.activeSession ? [sessionState.activeSession.id] : []));
	let format = $state<'combined' | 'zip'>('combined');
	let busy = $state(false);

	const own = $derived(sessionState.sessions.filter((s) => !s.shared_from));
	const shown = $derived(
		own.filter((s) => {
			const day = s.created_at.slice(0, 10);
			if (from && day < from) return false;
			if (to && day > to) return false;
			return !filter.trim() || s.name.toLowerCase().includes(filter.trim().toLowerCase());
		})
	);
	const parts = $derived(exportChoice.parts());
	const ready = $derived(!!exportChoice.template || parts.length > 0);
	const allShown = $derived(shown.length > 0 && shown.every((s) => picked.has(s.id)));

	function flip(id: string) {
		const next = new Set(picked);
		if (next.has(id)) next.delete(id);
		else next.add(id);
		picked = next;
	}

	function flipShown() {
		const next = new Set(picked);
		for (const s of shown) {
			if (allShown) next.delete(s.id);
			else next.add(s.id);
		}
		picked = next;
	}

	function body(): ManyMarkdownRequest {
		return {
			session_ids: [...picked],
			parts,
			obsidian: exportChoice.obsidian,
			transcript: { timestamps: exportChoice.timestamps, merge: exportChoice.merge },
			format,
			template: exportChoice.template
		};
	}

	function close() {
		uiState.exportMeetingsOpen = false;
	}

	async function download() {
		busy = true;
		try {
			const { isTauri } = await import('@tauri-apps/api/core');
			if (isTauri() && connectionState.isLocal) {
				const { save } = await import('@tauri-apps/plugin-dialog');
				const layout = exportChoice.template
					? [...exportChoice.templates, ...exportChoice.starters].find((t) => t.id === exportChoice.template)
					: undefined;
				const ext = format === 'zip' ? 'zip' : (layout?.extension ?? 'md');
				const first = own.filter((s) => picked.has(s.id)).map((s) => s.created_at.slice(0, 10)).sort()[0];
				const path = await save({
					defaultPath: `meetings-${first ?? 'export'}.${ext}`,
					filters: [{ name: format === 'zip' ? 'Zip' : ext === 'txt' ? 'Text' : 'Markdown', extensions: [ext] }]
				});
				if (!path) return;
				await saveManyMarkdown({ ...body(), path });
				toastState.success(`Saved ${path}`);
			} else {
				const { blob, filename } = await exportManyMarkdown(body());
				const a = document.createElement('a');
				a.href = URL.createObjectURL(blob);
				a.download = filename;
				document.body.appendChild(a);
				a.click();
				a.remove();
				setTimeout(() => URL.revokeObjectURL(a.href), 10_000);
			}
			close();
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not export the meetings');
		} finally {
			busy = false;
		}
	}

	async function copy(rich: boolean) {
		busy = true;
		try {
			const text = await (await exportManyMarkdown({ ...body(), format: 'combined' })).blob.text();
			if (rich) await copyRich(text, 'Copied as rich text');
			else await copyText(text, 'Copied as markdown');
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not export the meetings');
		} finally {
			busy = false;
		}
	}

	async function sendTo(where: 'notion' | 'google') {
		const name = where === 'notion' ? 'Notion' : 'Google Docs';
		busy = true;
		try {
			const ids = [...picked];
			const job = await waitForJob(await (where === 'notion' ? sendManyToNotion(ids) : sendManyToGoogleDocs(ids)));
			const r = job.result as { sent?: number; failed?: number; errors?: string[] } | null;
			if (job.status !== 'completed') throw new Error(job.error ?? `Could not send them to ${name}`);
			if (r?.failed) toastState.error(`Sent ${r.sent} to ${name}, ${r.failed} failed: ${r.errors?.[0] ?? ''}`);
			else toastState.success(`Sent ${r?.sent ?? 0} meetings to ${name}`);
			close();
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : `Could not send them to ${name}`);
		} finally {
			busy = false;
		}
	}

	const day = (iso: string) =>
		new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
</script>

<div class="fixed inset-0 z-40 flex items-start justify-center bg-black/50 px-4 pt-[8vh]" role="presentation" onclick={close}>
	<div
		class="flex max-h-[84vh] w-full max-w-2xl flex-col gap-3 rounded-lg border border-gray-700 bg-gray-900 p-4 shadow-2xl"
		role="dialog"
		aria-modal="true"
		aria-label="Export meetings"
		tabindex="-1"
		onclick={(e) => e.stopPropagation()}
		onkeydown={(e) => e.key === 'Escape' && close()}
	>
		<h3 class="text-lg font-semibold text-gray-100">Export meetings as markdown</h3>
		<div class="flex flex-wrap items-center gap-2 text-xs text-gray-400">
			<input
				use:focusOnMount
				bind:value={filter}
				placeholder="Find a meeting"
				aria-label="Find a meeting"
				class="flex-1 min-w-40 bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200 placeholder-gray-600"
			/>
			<label class="flex items-center gap-1">From <input type="date" bind:value={from} aria-label="From date" class="bg-gray-800 border border-gray-700 rounded px-1.5 py-0.5 text-gray-300" /></label>
			<label class="flex items-center gap-1">to <input type="date" bind:value={to} aria-label="To date" class="bg-gray-800 border border-gray-700 rounded px-1.5 py-0.5 text-gray-300" /></label>
		</div>
		<div class="flex items-center justify-between text-xs text-gray-500">
			<label class="flex items-center gap-2">
				<input type="checkbox" checked={allShown} onchange={flipShown} disabled={!shown.length} class="accent-indigo-500" />
				All {shown.length} shown
			</label>
			<span>{picked.size} chosen</span>
		</div>
		<ul class="min-h-24 flex-1 overflow-y-auto rounded border border-gray-800" aria-label="Meetings">
			{#each shown as s (s.id)}
				<li>
					<label class="flex cursor-pointer items-baseline gap-3 px-2 py-1.5 text-sm hover:bg-gray-800">
						<input type="checkbox" checked={picked.has(s.id)} onchange={() => flip(s.id)} class="accent-indigo-500" />
						<span class="w-28 shrink-0 text-xs text-gray-500">{day(s.created_at)}</span>
						<span class="truncate text-gray-200">{s.name}</span>
					</label>
				</li>
			{:else}
				<li class="px-2 py-3 text-sm text-gray-500">No meetings match.</li>
			{/each}
		</ul>
		<ExportPartsPicker />
		<div class="flex flex-wrap items-center gap-4 text-sm text-gray-300">
			<label class="flex items-center gap-1.5"><input type="radio" bind:group={format} value="combined" class="accent-indigo-500" /> One file</label>
			<label class="flex items-center gap-1.5"><input type="radio" bind:group={format} value="zip" class="accent-indigo-500" /> A zip, one file per meeting</label>
		</div>
		<div class="flex flex-wrap items-center gap-2">
			<button
				onclick={download}
				disabled={busy || !picked.size || !ready}
				class="px-4 py-1.5 text-sm rounded bg-indigo-600 hover:bg-indigo-700 disabled:bg-gray-700 disabled:text-gray-500 text-white font-medium"
			>
				{busy ? 'Exporting…' : format === 'zip' ? 'Download .zip' : 'Download .md'}
			</button>
			<button onclick={() => copy(false)} disabled={busy || !picked.size || !ready} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">Copy</button>
			<button onclick={() => copy(true)} disabled={busy || !picked.size || !ready} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">Copy as rich text</button>
			{#if exportChoice.notionReady}
				<button
					onclick={() => sendTo('notion')}
					disabled={busy || !picked.size}
					title="One page each, with what Settings · Notes says goes in"
					class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
				>
					Send to Notion
				</button>
			{/if}
			{#if exportChoice.googleReady}
				<button
					onclick={() => sendTo('google')}
					disabled={busy || !picked.size}
					title="One Doc each, with what Settings · Notes says goes in"
					class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50"
				>
					Send to Google Docs
				</button>
			{/if}
			<button onclick={close} class="ml-auto px-3 py-1.5 text-sm text-gray-400 hover:text-gray-200">Cancel</button>
		</div>
		<p class="text-xs text-gray-600">One file has no properties block: each meeting starts with its title and date. Transcript ranges apply to one meeting only.</p>
	</div>
</div>
