<script lang="ts">
	import { getSettings, listAssets, listMeetingTypePresets, listSummaryStyles, updateSettings } from '$lib/api/backend.js';
	import { loadAutoRecordSettings } from '$lib/app/controller.svelte.js';
	import { SECTION_KINDS, blankType, fullType, typeEffects, type MeetingType } from '$lib/app/meetingTypes.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import type { LibraryAsset, SummaryStyle } from '$lib/types/index.js';

	// Kinds of meeting and their playbooks (backend services/meeting_types.py,
	// docs/plans/2026-12-07-meeting-type-playbooks.md): how a meeting is recognized, what it
	// prepares (agenda, resources) and what its summary holds (style, sections, what changed).
	let kinds = $state<MeetingType[]>([]);
	let saved = $state('');
	let styles = $state<SummaryStyle[]>([]);
	let presets = $state<MeetingType[]>([]);
	let assets = $state<LibraryAsset[]>([]);
	let open = $state<Record<number, boolean>>({});
	let busy = $state(false);

	$effect(() => {
		Promise.all([getSettings(), listSummaryStyles(), listMeetingTypePresets()])
			.then(([s, st, pr]) => {
				kinds = (s.values.meeting_types ?? []).map(fullType);
				saved = JSON.stringify(kinds);
				styles = st;
				presets = pr.map(fullType);
			})
			.catch(() => {});
		listAssets()
			.then((a) => (assets = a))
			.catch(() => {});
	});

	const changed = $derived(JSON.stringify(kinds) !== saved);
	const assetTitle = (id: string) => assets.find((a) => a.asset.id === id)?.asset.title ?? 'a resource that is gone';

	function addPreset(e: Event) {
		const select = e.currentTarget as HTMLSelectElement;
		const preset = presets.find((p) => p.name === select.value);
		select.value = '';
		if (!preset) return;
		const taken = new Set(kinds.map((k) => k.name));
		let name = preset.name;
		for (let n = 2; taken.has(name); n++) name = `${preset.name} ${n}`;
		kinds = [...kinds, { ...structuredClone($state.snapshot(preset)), name }];
		open[kinds.length - 1] = true;
	}

	function addType() {
		kinds = [...kinds, blankType()];
		open[kinds.length - 1] = true;
	}

	async function save() {
		const clean = kinds
			.filter((k) => k.name.trim())
			.map((k) => ({
				...k,
				name: k.name.trim(),
				sections: k.sections.filter((s) => s.title.trim()),
				resources: k.resources.filter((r) => r.asset_id)
			}));
		if (new Set(clean.map((k) => k.name)).size !== clean.length) {
			toastState.error('Two meeting types have the same name');
			return;
		}
		busy = true;
		try {
			const s = await updateSettings({ meeting_types: clean });
			kinds = (s.values.meeting_types ?? []).map(fullType);
			saved = JSON.stringify(kinds);
			loadAutoRecordSettings();
			toastState.success('Meeting types saved');
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not save');
		} finally {
			busy = false;
		}
	}

	const input = 'w-full bg-gray-800 border border-gray-700 rounded px-2 py-1.5 text-sm text-gray-200';
	const label = 'block text-xs text-gray-500 mb-1';
	const group = 'text-[11px] font-semibold uppercase tracking-wide text-gray-500 sm:col-span-2 mt-1';
	const check = 'rounded border-gray-600 bg-gray-800';
	const small = 'text-xs text-gray-500 hover:text-gray-300';
</script>

<section>
	<h3 class="text-lg font-semibold text-gray-200 mb-1">Meeting types</h3>
	<p class="text-xs text-gray-500 mb-3">
		A type is a playbook: it recognizes a meeting (calendar series, people, organization, title), prepares it (agenda,
		resources) and shapes its summary (style, extra sections, what changed since last time). Choose another type in the
		meeting's header.
	</p>
	<div class="space-y-3">
		{#each kinds as kind, i (i)}
			<div class="rounded-lg border border-gray-800 bg-gray-900/40 p-3" aria-label={`Meeting type ${kind.name || i + 1}`}>
				<div class="flex items-center gap-2">
					<input bind:value={kind.name} placeholder="e.g. Standup" aria-label="Name" class="{input} max-w-xs font-medium" />
					{#if kind.preset}<span class="text-[11px] text-gray-500">from a preset</span>{/if}
					<button onclick={() => (open[i] = !open[i])} class="ml-auto {small}" aria-expanded={!!open[i]}>
						{open[i] ? 'Close' : 'Edit'}
					</button>
				</div>
				<ul class="mt-2 text-xs text-gray-400 space-y-0.5" aria-label="What this type does">
					{#each typeEffects(kind, assetTitle) as effect}<li>· {effect}</li>{/each}
				</ul>
				{#if open[i]}
					<div class="mt-3 grid gap-3 sm:grid-cols-2">
						<h4 class={group}>Recognize</h4>
						<label><span class={label}>Title contains (comma-separated)</span><input bind:value={kind.match} placeholder="standup, daily sync" class={input} /></label>
						<label><span class={label}>People (names, emails or @domain)</span><input bind:value={kind.match_people} placeholder="dana@acme.com, @acme.com" class={input} /></label>
						<label><span class={label}>Organizations (comma-separated)</span><input bind:value={kind.match_organizations} placeholder="Acme" class={input} /></label>
						<div class="text-xs text-gray-500 self-end pb-1.5">
							{#if kind.match_series.length}
								{kind.match_series.length === 1 ? 'One calendar series' : `${kind.match_series.length} calendar series`}
								<button onclick={() => (kind.match_series = [])} class="ml-2 {small}">Forget</button>
							{:else}
								Calendar series: choose “Use for this series” in a meeting's type menu.
							{/if}
						</div>

						<h4 class={group}>Before the meeting</h4>
						<label class="sm:col-span-2"><span class={label}>Agenda (one point per line, for a meeting without one)</span><textarea bind:value={kind.agenda_template} rows="3" placeholder="Wins&#10;Blockers" class={input}></textarea></label>
						<label class="flex items-center gap-2 sm:col-span-2"><input type="checkbox" bind:checked={kind.carry_open_items} class={check} /><span class="text-sm text-gray-300">Add the open items of the last meeting of the series to the agenda</span></label>
						<div class="sm:col-span-2 space-y-2">
							<span class={label}>Resources attached</span>
							{#each kind.resources as res, r (r)}
								<div class="flex gap-2">
									<select bind:value={res.asset_id} class="{input} max-w-xs" aria-label="Resource">
										<option value="">Choose a resource</option>
										{#each assets as a (a.asset.id)}<option value={a.asset.id}>{a.asset.title}</option>{/each}
										{#if res.asset_id && !assets.some((a) => a.asset.id === res.asset_id)}<option value={res.asset_id}>(gone)</option>{/if}
									</select>
									<input bind:value={res.context} placeholder="What it is for in these meetings" class={input} aria-label="Resource context" />
									<button onclick={() => (kind.resources = kind.resources.filter((_, j) => j !== r))} class={small} aria-label="Remove resource">✕</button>
								</div>
							{/each}
							{#if assets.length}
								<button onclick={() => (kind.resources = [...kind.resources, { asset_id: '', context: '' }])} class={small}>+ Add a resource</button>
							{:else}
								<p class="text-xs text-gray-600">Add links or files to the resource library from a meeting first.</p>
							{/if}
						</div>

						<h4 class={group}>The summary</h4>
						<label>
							<span class={label}>Summary style</span>
							<select bind:value={kind.summary_style} class={input}>
								<option value="">Default</option>
								{#each styles as st (st.id)}<option value={st.id}>{st.id}</option>{/each}
							</select>
						</label>
						<label class="flex items-center gap-2 self-end pb-1.5"><input type="checkbox" bind:checked={kind.series_memory} class={check} /><span class="text-sm text-gray-300">Say what changed since the last meeting of the series</span></label>
						<label class="sm:col-span-2"><span class={label}>Extra summary instructions</span><textarea bind:value={kind.instructions} rows="2" placeholder="e.g. List blockers per person." class={input}></textarea></label>
						<div class="sm:col-span-2 space-y-2">
							<span class={label}>Extra sections (made again, not merged, each time the summary is)</span>
							{#each kind.sections as sec, j (j)}
								<div class="grid gap-2 sm:grid-cols-[1fr_8rem_2fr_auto] items-start">
									<input bind:value={sec.title} placeholder="Title, e.g. Blockers" class={input} aria-label="Section title" />
									<select bind:value={sec.kind} class={input} aria-label="Section kind">
										{#each SECTION_KINDS as k (k.id)}<option value={k.id}>{k.label}</option>{/each}
									</select>
									<input bind:value={sec.prompt} placeholder="What goes in it" class={input} aria-label="Section prompt" />
									<button onclick={() => (kind.sections = kind.sections.filter((_, n) => n !== j))} class="{small} pt-1.5" aria-label="Remove section">✕</button>
								</div>
							{/each}
							<button onclick={() => (kind.sections = [...kind.sections, { key: '', title: '', kind: 'list', prompt: '' }])} class={small}>+ Add a section</button>
						</div>
						<label class="sm:col-span-2"><span class={label}>Follow-up style</span><input bind:value={kind.followup_style} placeholder="e.g. A warm note to the customer with dates" class={input} /></label>

						<h4 class={group}>Elsewhere</h4>
						<label><span class={label}>Obsidian folder (blank: the default)</span><input bind:value={kind.obsidian_folder} placeholder="meetings/standups" class={input} /></label>
						<div class="space-y-1 self-end">
							<label class="flex items-center gap-2"><input type="checkbox" bind:checked={kind.local_only} class={check} /><span class="text-sm text-gray-300">Local only (never a cloud model)</span></label>
							<label class="flex items-center gap-2"><input type="checkbox" bind:checked={kind.auto_record} class={check} /><span class="text-sm text-gray-300">Record when such a calendar meeting starts</span></label>
						</div>
						<button onclick={() => (kinds = kinds.filter((_, j) => j !== i))} class="sm:col-span-2 justify-self-start text-xs text-gray-500 hover:text-red-300">Remove this type</button>
					</div>
				{/if}
			</div>
		{/each}
	</div>
	<div class="mt-3 flex flex-wrap gap-3">
		<button onclick={addType} class="px-3 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">Add a meeting type</button>
		{#if presets.length}
			<select onchange={addPreset} aria-label="Add from a preset" class="px-2 py-1.5 text-sm rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300">
				<option value="">Add from a preset…</option>
				{#each presets as p (p.name)}<option value={p.name}>{p.name}</option>{/each}
			</select>
		{/if}
		<button onclick={save} disabled={busy || !changed} class="px-3 py-1.5 text-sm rounded bg-blue-700 hover:bg-blue-600 text-white disabled:opacity-50">Save meeting types</button>
	</div>
</section>
