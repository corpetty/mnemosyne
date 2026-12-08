<script lang="ts">
	import { focusOnMount } from '$lib/app/focus.js';
	import { addLink, attachAsset, detachAsset, listAssets, setAssetContext, uploadAsset } from '$lib/api/backend.js';
	import { fmtTime, openResource } from '$lib/app/resources.js';
	import { playerState } from '$lib/stores/player.svelte.js';
	import { sessionState } from '$lib/stores/session.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { Asset, LibraryAsset, ResourceMention } from '$lib/types/index.js';

	// Links and files for this meeting. They come from a library shared by every meeting, so
	// what was shared in an earlier one can be attached again. Each can say what it is for in
	// this meeting (its context); the summary reads them and links them where they come up.
	let { compact = false }: { compact?: boolean } = $props();

	const session = $derived(sessionState.activeSession);
	const items = $derived(session?.assets ?? []);
	let url = $state('');
	let busy = $state(false);
	let picking = $state(false);
	let query = $state('');
	let library = $state<LibraryAsset[]>([]);

	async function refresh() {
		await sessionState.refreshActive();
	}

	async function run(op: () => Promise<unknown>, ok?: string) {
		busy = true;
		try {
			await op();
			await refresh();
			if (ok) toastState.success(ok);
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Something went wrong');
		} finally {
			busy = false;
		}
	}

	function addUrl() {
		const u = url.trim();
		if (!u || !session) return;
		url = '';
		run(() => addLink(u, '', session.id));
	}

	function chooseFile() {
		const input = document.createElement('input');
		input.type = 'file';
		input.onchange = () => {
			const f = input.files?.[0];
			if (f && session) run(() => uploadAsset(f, session.id), `Added ${f.name}`);
		};
		input.click();
	}

	const open = (asset: Asset) => openResource(asset);

	// Editing one resource's context in place.
	let editing = $state<string | null>(null);
	let draft = $state('');

	function startEdit(asset: Asset) {
		editing = asset.id;
		draft = asset.context;
	}

	function saveContext(asset: Asset) {
		if (editing !== asset.id) return; // Enter saved it; the blur that follows is a no-op
		const text = draft.trim();
		editing = null;
		if (!session || text === asset.context) return;
		run(() => setAssetContext(session.id, asset.id, text));
	}

	// Where the summary says each resource came up.
	const mentions = $derived(
		new Map<string, ResourceMention>((session?.summary_data?.resource_mentions ?? []).map((m) => [m.asset_id, m]))
	);

	function showMoment(seconds: number) {
		if (!session) return;
		const idx = session.transcript.findIndex((seg) => seg.start >= seconds - 0.01);
		sessionState.pendingOpen = { sessionId: session.id, idx: idx < 0 ? null : idx };
		if (playerState.available) playerState.seek(seconds, false);
	}

	async function search() {
		try {
			library = await listAssets(query.trim());
		} catch {
			library = [];
		}
	}

	$effect(() => {
		if (picking) search();
	});

	const attached = $derived(new Set(items.map((a) => a.id)));
</script>

{#if session && (items.length || !compact)}
	<section class={compact ? 'space-y-1.5' : 'rounded-lg border border-gray-800 bg-gray-900/40 p-3 space-y-2'} aria-label="Resources">
		<header class="flex items-baseline gap-2">
			<h4 class="text-[11px] font-semibold uppercase tracking-wide text-gray-500">Resources</h4>
			{#if items.length}<span class="text-xs text-gray-500">{items.length}</span>{/if}
			<button onclick={() => (picking = true)} class="ml-auto text-xs text-blue-400 hover:text-blue-300">From earlier meetings…</button>
		</header>
		{#if items.length}
			<ul class="space-y-1 text-sm">
				{#each items as asset (asset.id)}
					{@const m = mentions.get(asset.id)}
					<li class="group">
						<div class="flex items-center gap-2">
							<span aria-hidden="true">{asset.kind === 'link' ? '🔗' : '📄'}</span>
							<button onclick={() => open(asset)} class="truncate text-left text-gray-200 hover:text-white hover:underline" title={asset.url ?? asset.filename ?? ''}>
								{asset.title}
							</button>
							{#if asset.source === 'calendar'}<span class="text-[10px] text-gray-500">from the invite</span>{/if}
							<span class="ml-auto flex shrink-0 items-center gap-1 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100">
								{#if editing !== asset.id}
									<button onclick={() => startEdit(asset)} disabled={busy} class="px-1 text-xs text-gray-500 hover:text-gray-200">
										{asset.context ? 'Edit context' : 'Add context'}
									</button>
								{/if}
								<button
									onclick={() => run(() => detachAsset(session.id, asset.id))}
									disabled={busy}
									class="px-1 text-gray-500 hover:text-gray-200"
									aria-label={`Take ${asset.title} off this meeting`}
								>✕</button>
							</span>
						</div>
						{#if editing === asset.id}
							<input
								use:focusOnMount
								bind:value={draft}
								onkeydown={(e) => {
									if (e.key === 'Enter') saveContext(asset);
									else if (e.key === 'Escape') {
										e.stopPropagation();
										editing = null;
									}
								}}
								onblur={() => saveContext(asset)}
								maxlength={2000}
								aria-label={`What ${asset.title} is for in this meeting`}
								placeholder="What is it for here? “The deck Sam presents”, “the ticket for the login bug”"
								class="mt-1 ml-6 w-[calc(100%-1.5rem)] bg-gray-800 border border-gray-700 rounded px-2 py-1 text-xs text-gray-200"
							/>
						{:else if asset.context}
							<p class="ml-6 text-xs text-gray-400">{asset.context}</p>
						{/if}
						{#if m}
							<p class="ml-6 text-[11px] text-gray-500">
								Came up{#if m.at != null}&nbsp;<button onclick={() => showMoment(m.at!)} class="font-mono text-blue-400 hover:text-blue-300" title="Show where it came up in the transcript">{fmtTime(m.at)}</button>{/if}{#if m.note}: {m.note}{/if}
							</p>
						{/if}
					</li>
				{/each}
			</ul>
		{:else}
			<p class="text-xs text-gray-500">Docs, decks and tickets for this meeting. Say what each is for, and the summary links it where it comes up.</p>
		{/if}
		<div class="flex gap-2">
			<input
				bind:value={url}
				onkeydown={(e) => e.key === 'Enter' && addUrl()}
				disabled={busy}
				placeholder="Paste a link, then Enter"
				class="min-w-0 flex-1 bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200"
			/>
			<button onclick={chooseFile} disabled={busy} class="px-2 py-1 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">Add a file</button>
		</div>
	</section>
{/if}

<svelte:window onkeydown={(e) => picking && e.key === 'Escape' && (picking = false)} />

{#if picking && session}
	<div class="fixed inset-0 z-40 flex items-start justify-center bg-black/50 px-4 pt-[12vh]" role="presentation" onclick={() => (picking = false)}>
		<div
			class="w-full max-w-lg space-y-3 rounded-lg border border-gray-700 bg-gray-900 p-4 shadow-2xl"
			role="dialog"
			aria-modal="true"
			aria-label="Resources from earlier meetings"
			tabindex="-1"
			onclick={(e) => e.stopPropagation()}
			onkeydown={() => {}}
		>
			<h3 class="text-lg font-semibold text-gray-100">Resources from earlier meetings</h3>
			<input use:focusOnMount bind:value={query} oninput={search} aria-label="Find a resource" placeholder="Find a resource" class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-200" />
			<ul class="max-h-80 overflow-y-auto divide-y divide-gray-800" aria-label="Library">
				{#each library as item (item.asset.id)}
					<li class="flex items-center gap-2 px-1 py-2 text-sm">
						<span aria-hidden="true">{item.asset.kind === 'link' ? '🔗' : '📄'}</span>
						<span class="truncate text-gray-200">{item.asset.title}</span>
						<span class="shrink-0 text-xs text-gray-500">{item.used} meeting{item.used === 1 ? '' : 's'}</span>
						{#if attached.has(item.asset.id)}
							<span class="ml-auto text-xs text-gray-500">attached</span>
						{:else}
							<button onclick={() => run(() => attachAsset(session.id, item.asset.id), 'Attached')} class="ml-auto text-xs text-blue-400 hover:text-blue-300">Attach</button>
						{/if}
					</li>
				{:else}
					<li class="px-1 py-2 text-sm text-gray-500">Nothing yet: resources you add to meetings collect here.</li>
				{/each}
			</ul>
		</div>
	</div>
{/if}
