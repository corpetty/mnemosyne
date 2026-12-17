<script lang="ts">
	import { onMount } from 'svelte';
	import { getLinkTool, removeLinkTool, updateLinkTool } from '$lib/api/backend.js';
	import { jobsState } from '$lib/stores/jobs.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { LinkTool } from '$lib/types/index.js';

	// The link downloader (backend services/media_tool.py): yt-dlp and Deno in a folder of their own,
	// installed on the first link import and kept up to date (sites change what yt-dlp has to do).
	let tool = $state<LinkTool | null>(null);
	let jobId = $state<string | null>(null);
	let removing = $state(false);

	async function refresh() {
		tool = await getLinkTool().catch(() => null);
	}
	onMount(refresh);

	const job = $derived(
		jobId
			? (jobsState.jobs[jobId] ?? null)
			: (Object.values(jobsState.jobs).find(
					(j) => j.kind === 'install_link_tool' && (j.status === 'queued' || j.status === 'running')
				) ?? null)
	);
	const busy = $derived(!!job && (job.status === 'queued' || job.status === 'running'));
	$effect(() => {
		if (job?.status === 'completed') {
			jobId = null;
			void refresh();
		}
	});

	async function update() {
		try {
			const j = await updateLinkTool();
			jobsState.track(j);
			jobId = j.id;
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not start the update');
		}
	}

	async function remove() {
		if (!confirm('Remove yt-dlp and Deno? The next link import installs them again.')) return;
		removing = true;
		try {
			await removeLinkTool();
			await refresh();
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not remove it');
		} finally {
			removing = false;
		}
	}
	const when = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
</script>

{#if tool}
	<section aria-label="Link downloader" class="col-span-2 rounded border border-gray-800 bg-gray-900 p-3 text-sm space-y-2">
		<h4 class="font-semibold text-gray-200">Importing from links {tool.installed ? `· yt-dlp ${tool.version}` : ''}</h4>
		<p class="text-xs text-gray-400">
			"Link" in the meetings list makes a meeting from a YouTube video, a podcast episode or any page yt-dlp can read:
			downloaded, transcribed, given a meeting type and summarized. Direct links to audio files need nothing more; for
			the rest Mnemosyne installs yt-dlp and Deno (which YouTube needs) in a folder of their own, about 125 MB, on the
			first such link, and keeps them up to date: sites change often and old versions stop working.
		</p>
		{#if busy}
			<p class="text-xs text-gray-300">
				<span class="inline-block w-2 h-2 rounded-full bg-blue-500 animate-pulse mr-1"></span>
				{job?.message || 'Updating…'}
			</p>
		{:else}
			{#if job?.status === 'failed'}<p class="text-xs text-red-400">{job.error}</p>{/if}
			<div class="flex items-center gap-3">
				{#if tool.installed}
					<span class="text-xs text-gray-500">
						{Math.round(tool.bytes / 1e6)} MB on disk{tool.updated_at ? `, updated ${when(tool.updated_at)}` : ''}
					</span>
				{/if}
				{#if tool.installable}
					<button onclick={update} class="px-3 py-1 text-xs rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">
						{tool.installed ? 'Update now' : 'Install now'}
					</button>
				{:else}
					<span class="text-xs text-gray-500">Installing it needs uv, which this backend does not have.</span>
				{/if}
				{#if tool.installed}
					<button onclick={remove} disabled={removing} class="px-3 py-1 text-xs rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 disabled:opacity-50">Remove</button>
				{/if}
			</div>
		{/if}
	</section>
{/if}
