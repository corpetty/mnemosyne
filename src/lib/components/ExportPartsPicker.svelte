<script lang="ts">
	import { MARKDOWN_PARTS, exportChoice } from '$lib/stores/exportChoice.svelte.js';
	import type { MarkdownPart } from '$lib/types/index.js';
	import type { Snippet } from 'svelte';

	let {
		has = () => true,
		onchange = () => {},
		transcriptExtra
	}: {
		/** Whether the meeting has this part (else it is shown greyed out, "(none)"). */
		has?: (key: MarkdownPart) => boolean;
		onchange?: () => void;
		/** More transcript options (a one-meeting range), shown with the transcript's. */
		transcriptExtra?: Snippet;
	} = $props();

	function changed() {
		exportChoice.save();
		onchange();
	}

	$effect(() => {
		exportChoice.load();
	});
</script>

<div class="space-y-2">
	<label class="flex items-center gap-2 text-xs text-gray-500">
		Layout
		<select
			bind:value={exportChoice.template}
			onchange={changed}
			aria-label="Layout"
			class="bg-gray-800 border border-gray-700 rounded px-1.5 py-0.5 text-xs text-gray-300"
		>
			<option value="">The parts I tick</option>
			{#if exportChoice.templates.length}
				<optgroup label="My templates">
					{#each exportChoice.templates as t (t.id)}
						<option value={t.id}>{t.name} (.{t.extension})</option>
					{/each}
				</optgroup>
			{/if}
			<optgroup label="Examples">
				{#each exportChoice.starters as t (t.id)}
					<option value={t.id}>{t.name}</option>
				{/each}
			</optgroup>
		</select>
		<span class="text-gray-600">Templates are made in Settings · Notes.</span>
	</label>
	{#if !exportChoice.template}
	<div class="grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-2 md:grid-cols-3">
		{#each MARKDOWN_PARTS as part (part.key)}
			{@const there = has(part.key)}
			<label class="flex items-center gap-2 text-sm {there ? 'text-gray-300' : 'text-gray-600'}">
				<input
					type="checkbox"
					checked={exportChoice.chosen.has(part.key) && there}
					disabled={!there}
					onchange={() => {
						exportChoice.toggle(part.key);
						onchange();
					}}
					class="accent-indigo-500"
				/>
				{part.label}
				{#if !there}<span class="text-xs">(none)</span>{/if}
			</label>
		{/each}
	</div>
	{/if}
	{#if has('transcript') && (exportChoice.template || exportChoice.chosen.has('transcript'))}
		<div class="flex flex-wrap items-center gap-x-4 gap-y-1 rounded border border-gray-800 px-3 py-2 text-xs text-gray-400" aria-label="Transcript options">
			<span class="text-gray-500">Transcript:</span>
			<label class="flex items-center gap-1.5">
				<input type="checkbox" bind:checked={exportChoice.timestamps} onchange={changed} class="accent-indigo-500" />
				Timestamps
			</label>
			<label class="flex items-center gap-1.5">
				<input type="checkbox" bind:checked={exportChoice.merge} onchange={changed} class="accent-indigo-500" />
				One paragraph per speaker turn
			</label>
			{@render transcriptExtra?.()}
		</div>
	{/if}
	{#if !exportChoice.template}
	<label class="flex items-center gap-2 text-xs text-gray-500">
		<input type="checkbox" bind:checked={exportChoice.obsidian} onchange={changed} class="accent-indigo-500" />
		Obsidian style: [[people]] links and block ids
	</label>
	{/if}
</div>
