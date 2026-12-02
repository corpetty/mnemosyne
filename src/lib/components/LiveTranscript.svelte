<script lang="ts">
	import { transcriptState } from '$lib/stores/transcript.svelte.js';
	import { audioState } from '$lib/stores/audio.svelte.js';
	import { sessionState } from '$lib/stores/session.svelte.js';
	import { wsState } from '$lib/stores/websocket.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { LiveLine } from '$lib/stores/transcript.svelte.js';

	// Tall while recording, next to the copilot; compact elsewhere.
	let { tall = false }: { tall?: boolean } = $props();

	function formatTime(seconds: number): string {
		const m = Math.floor(seconds / 60);
		const s = Math.floor(seconds % 60);
		return `${m}:${String(s).padStart(2, '0')}`;
	}

	let container = $state<HTMLDivElement>();
	// Follow new lines only while the view is at the bottom: someone scrolled up to reread
	// something is not yanked back down every few seconds.
	let following = true;
	function onScroll() {
		if (container) following = container.scrollHeight - container.scrollTop - container.clientHeight < 40;
	}
	$effect(() => {
		void transcriptState.liveSegments.length;
		void transcriptState.livePartials;
		if (container && following) container.scrollTop = container.scrollHeight;
	});

	const partials = $derived(Object.values(transcriptState.livePartials).filter((p) => p.text));
	const mentioned = $derived(new Set(transcriptState.mentionStarts));
	// Only in the meeting it belongs to (another meeting may be open while recording).
	const here = $derived(
		!!transcriptState.liveSessionId && transcriptState.liveSessionId === sessionState.activeSession?.id
	);
	const recordingHere = $derived(
		audioState.isRecording && audioState.activeSessionId === transcriptState.liveSessionId
	);
	const show = $derived(
		here && (recordingHere || transcriptState.liveSegments.length > 0 || partials.length > 0)
	);

	// Lines marked "Not said": loaded again when the recording screen shows up or the
	// connection comes back, so a reopened window shows what was marked.
	$effect(() => {
		const id = transcriptState.liveSessionId;
		if (!show || !id || !wsState.connected) return;
		transcriptState.loadFlags(id).catch(() => {});
		transcriptState.loadEdits(id).catch(() => {});
	});

	const keyOf = (line: LiveLine) => `${line.source}|${line.rawStart ?? line.start}|${line.rawEnd ?? line.end}`;

	// Correcting a line: one at a time, in place. Enter keeps it, Escape leaves it as it was.
	let editing = $state<string | null>(null);
	let draft = $state('');
	function canEdit(line: LiveLine, flagged: boolean): boolean {
		return recordingHere && !flagged && line.source !== undefined && transcriptState.inCurrentPart(line);
	}
	function startEdit(line: LiveLine) {
		editing = keyOf(line);
		draft = transcriptState.textOf(line);
		following = false; // new lines must not scroll the line being corrected away
	}
	function focusInput(el: HTMLInputElement) {
		el.focus();
		el.select();
	}
	async function saveEdit(line: LiveLine) {
		if (editing !== keyOf(line)) return;
		editing = null;
		const text = draft.replace(/\s+/g, ' ').trim();
		if (!text || text === transcriptState.textOf(line)) return;
		try {
			await transcriptState.editLine(line, text);
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not correct the line');
		}
	}
	function onEditKey(e: KeyboardEvent, line: LiveLine) {
		if (e.key === 'Enter') {
			e.preventDefault();
			void saveEdit(line);
		} else if (e.key === 'Escape') {
			e.preventDefault();
			editing = null;
		}
	}

	// Lines whose request is out, so a double click does not send two.
	let busy = $state<Record<string, boolean>>({});
	async function toggleFlag(line: LiveLine, flagged: boolean) {
		const key = keyOf(line);
		if (busy[key]) return;
		busy[key] = true;
		try {
			if (flagged) await transcriptState.unflagLine(line);
			else await transcriptState.flagLine(line);
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not change the mark');
		} finally {
			delete busy[key];
		}
	}
</script>

{#if show}
	<div class="rounded-lg border border-gray-800 bg-gray-900/60">
		<div class="flex items-center gap-2 px-3 py-1.5 border-b border-gray-800 text-xs text-gray-500">
			{#if recordingHere}
				<span class="w-1.5 h-1.5 rounded-full bg-red-500"></span>
				<span>Live transcript</span>
				{#if transcriptState.liveStatus}<span class="text-gray-600">· {transcriptState.liveStatus}</span>{/if}
			{:else}
				<span>Live transcript (provisional)</span>
			{/if}
		</div>
		<div bind:this={container} onscroll={onScroll} class="{tall ? 'h-[60vh]' : 'max-h-64'} overflow-y-auto p-3 space-y-1.5 text-sm">
			{#each transcriptState.liveSegments as seg}
				{@const hit = mentioned.has(seg.start)}
				{@const flagged = !!transcriptState.flagOf(seg)}
				{@const edit = transcriptState.editOf(seg)}
				{@const editable = canEdit(seg, flagged)}
				<div class="group flex gap-3 {hit ? 'rounded bg-amber-900/30 ring-1 ring-amber-700/60' : ''}" title={hit ? 'You were mentioned' : undefined}>
					<span class="w-12 text-right text-xs font-mono text-gray-600 flex-shrink-0">{formatTime(seg.start)}</span>
					<span class="w-20 flex-shrink-0 font-medium {transcriptState.getSpeakerColor(seg.speaker)}">{seg.speaker}</span>
					{#if editing === keyOf(seg)}
						<input
							type="text"
							bind:value={draft}
							use:focusInput
							onkeydown={(e) => onEditKey(e, seg)}
							onblur={() => saveEdit(seg)}
							aria-label="Correct the line"
							class="flex-1 min-w-0 -my-0.5 rounded border border-gray-700 bg-gray-950 px-1.5 py-0.5 text-sm text-gray-100 focus:border-blue-600 focus:outline-none"
						/>
					{:else}
						<!-- svelte-ignore a11y_no_static_element_interactions -->
						<span
							class="flex-1 {flagged ? 'text-gray-600 line-through' : 'text-gray-300'}"
							ondblclick={() => editable && startEdit(seg)}
						>{transcriptState.textOf(seg)}{#if edit}<span
									class="ml-1.5 text-xs text-gray-600"
									title="Heard: “{edit.heard}”. The final transcript makes the same correction."
								>edited</span>{/if}</span>
					{/if}
					{#if editable && editing !== keyOf(seg)}
						<button
							type="button"
							onclick={() => startEdit(seg)}
							aria-label="Correct the line"
							title="Correct the line"
							class="flex-shrink-0 self-start px-1 text-gray-500 hover:text-gray-200 opacity-0 group-hover:opacity-100 focus:opacity-100"
						>
							<svg viewBox="0 0 16 16" class="h-3.5 w-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
								<path d="M10.5 2.5l3 3L6 13H3v-3z" />
							</svg>
						</button>
					{/if}
					{#if flagged}
						<button
							type="button"
							onclick={() => toggleFlag(seg, true)}
							class="flex-shrink-0 self-start text-xs text-gray-500 hover:text-gray-200 focus:text-gray-200"
						>Undo</button>
					{:else if recordingHere && seg.source !== undefined}
						<button
							type="button"
							onclick={() => toggleFlag(seg, false)}
							aria-label="Not said"
							title="Not said"
							class="flex-shrink-0 self-start px-1 text-gray-500 hover:text-gray-200 opacity-0 group-hover:opacity-100 focus:opacity-100"
						>
							<svg viewBox="0 0 16 16" class="h-3.5 w-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true">
								<circle cx="8" cy="8" r="6.2" />
								<path d="M3.6 12.4 12.4 3.6" />
							</svg>
						</button>
					{/if}
				</div>
			{/each}
			{#each partials as p}
				<div class="flex gap-3 italic text-gray-500">
					<span class="w-12 flex-shrink-0"></span>
					<span class="w-20 flex-shrink-0 {transcriptState.getSpeakerColor(p.speaker)} opacity-70">{p.speaker}</span>
					<span>{p.text}…</span>
				</div>
			{/each}
			{#if transcriptState.liveSegments.length === 0 && partials.length === 0}
				<p class="text-xs text-gray-600">Listening… text appears a few seconds behind speech.</p>
			{/if}
		</div>
	</div>
{/if}
