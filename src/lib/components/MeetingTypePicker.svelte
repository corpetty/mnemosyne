<script lang="ts">
	import { dismissTypeSuggestion, getSettings, getTypeSuggestion, setMeetingType, useTypeForSeries } from '$lib/api/backend.js';
	import { fullType, typeEffects, type MeetingType } from '$lib/app/meetingTypes.js';
	import { sessionState } from '$lib/stores/session.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import { wsState } from '$lib/stores/websocket.svelte.js';
	import type { BackendEvent, TypeSuggestion } from '$lib/types/index.js';

	// The open meeting's type (Settings → AI → Meeting types); shown once any type exists.
	// Also: what the type does, "Use for this series", and the type suggested while recording.
	let names = $state<string[]>([]);
	let kinds = $state<MeetingType[]>([]);
	let suggestion = $state<TypeSuggestion | null>(null);
	let showInfo = $state(false);
	$effect(() => {
		getSettings()
			.then((s) => {
				names = s.meeting_type_names;
				kinds = (s.values.meeting_types ?? []).map(fullType);
			})
			.catch(() => {});
	});
	const session = $derived(sessionState.activeSession);
	const current = $derived(session?.meeting_type && session.meeting_type !== 'none' ? session.meeting_type : 'none');
	const kind = $derived(kinds.find((k) => k.name === current) ?? null);
	const inSeries = $derived(!!(kind && session?.series && kind.match_series.includes(session.series)));

	// The suggestion: asked for when the meeting changes, pushed while it is recorded.
	$effect(() => {
		const id = session?.id;
		const untyped = !session?.meeting_type;
		suggestion = null;
		if (!id || !untyped) return;
		getTypeSuggestion(id)
			.then((s) => {
				if (sessionState.activeSession?.id === id) suggestion = s;
			})
			.catch(() => {});
		return wsState.onMessage((raw) => {
			const msg = raw as BackendEvent;
			if (msg.type === 'meeting_type_suggestion' && msg.session_id === id) suggestion = msg;
		});
	});

	async function choose(name: string) {
		if (!session) return;
		try {
			sessionState.update(await setMeetingType(session.id, name));
			suggestion = null;
			await sessionState.loadSessions();
		} catch (err) {
			toastState.error(err instanceof Error ? err.message : 'Could not set the type');
		}
	}

	async function dismiss() {
		if (!session) return;
		suggestion = null;
		await dismissTypeSuggestion(session.id).catch(() => {});
	}

	async function forSeries() {
		if (!session || !kind) return;
		try {
			sessionState.update(await useTypeForSeries(session.id, kind.name));
			kinds = kinds.map((k) => ({
				...k,
				match_series:
					k.name === kind.name
						? [...k.match_series.filter((s) => s !== session.series), session.series]
						: k.match_series.filter((s) => s !== session.series)
			}));
			toastState.success(`Every meeting of this series is now “${kind.name}”`);
		} catch (err) {
			toastState.error(err instanceof Error ? err.message : 'Could not change the type');
		}
	}
</script>

{#if session && names.length}
	<div class="relative flex items-center gap-1">
		<select
			value={current}
			onchange={(e) => choose((e.currentTarget as HTMLSelectElement).value)}
			aria-label="Meeting type"
			title="Meeting type: how it is prepared and what its summary holds"
			class="bg-transparent border border-gray-800 rounded px-1.5 py-0.5 text-xs text-gray-400 hover:text-gray-200"
		>
			<option value="none">No type</option>
			{#each names as name (name)}<option value={name}>{name}</option>{/each}
		</select>
		{#if kind}
			<button
				onclick={() => (showInfo = !showInfo)}
				aria-label="What this type does"
				aria-expanded={showInfo}
				class="text-xs text-gray-500 hover:text-gray-200 px-1">ⓘ</button
			>
		{/if}
		{#if showInfo && kind}
			<div class="absolute right-0 top-7 z-30 w-80 rounded-lg border border-gray-700 bg-gray-900 p-3 shadow-xl text-xs" role="dialog" aria-label={`${kind.name}: what it does`}>
				<h4 class="font-semibold text-gray-200 mb-1">{kind.name}</h4>
				<ul class="space-y-0.5 text-gray-400">
					{#each typeEffects(kind) as effect}<li>· {effect}</li>{/each}
				</ul>
				{#if session.series}
					<div class="mt-2 pt-2 border-t border-gray-800">
						{#if inSeries}
							<p class="text-gray-500">Every meeting of this calendar series gets this type.</p>
						{:else}
							<button onclick={forSeries} class="text-blue-300 hover:text-blue-200">Use for this series</button>
							<p class="text-gray-600">Every meeting of this calendar series gets “{kind.name}”.</p>
						{/if}
					</div>
				{/if}
				<button onclick={() => (showInfo = false)} class="absolute top-2 right-2 text-gray-500 hover:text-gray-300" aria-label="Close">✕</button>
			</div>
		{/if}
		{#if suggestion && !session.meeting_type}
			<div class="absolute right-0 top-7 z-20 w-72 rounded-lg border border-blue-800 bg-gray-900 p-3 shadow-xl text-xs" role="status" aria-label="Meeting type suggestion">
				<p class="text-gray-200">This looks like a {suggestion.name}. Use that type?</p>
				{#if suggestion.reason}<p class="text-gray-500 mt-0.5">{suggestion.reason}</p>{/if}
				{#if kinds.find((k) => k.name === suggestion?.name)}
					{@const k = kinds.find((k) => k.name === suggestion?.name)!}
					<ul class="mt-1 space-y-0.5 text-gray-500">
						{#each typeEffects(k).slice(0, 3) as effect}<li>· {effect}</li>{/each}
					</ul>
				{/if}
				<div class="mt-2 flex gap-2">
					<button onclick={() => suggestion && choose(suggestion.name)} class="px-2 py-1 rounded bg-blue-700 hover:bg-blue-600 text-white">Use {suggestion.name}</button>
					<button onclick={dismiss} class="px-2 py-1 rounded text-gray-400 hover:text-gray-200">Not now</button>
				</div>
			</div>
		{/if}
	</div>
{/if}
