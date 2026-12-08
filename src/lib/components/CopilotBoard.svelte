<script lang="ts">
	// The live copilot's notes as topics (backend services/copilot_board.py): what is discussed
	// now, the topics in time order with their points, and decisions, to-dos, open questions and
	// parked subjects gathered across topics. The meeting type's board sections group a topic's
	// points, and its watch-for subjects show as chips that light up once they came up.
	// `compact` (the copilot writes into the notes, which then hold every item): only Now, the
	// watch-for chips, the topic timeline and Catch me up.
	import type { CopilotItem } from '$lib/notes/copilotLines.js';
	import type { BoardItem, BoardThread, CopilotBoard } from '$lib/types/index.js';

	let {
		board,
		compact = false,
		canAdd = false,
		added = null,
		onAdd
	}: {
		board: CopilotBoard;
		compact?: boolean;
		canAdd?: boolean;
		added?: string | null;
		onAdd?: (item: CopilotItem, key: string) => void;
	} = $props();

	function mmss(sec: number | null | undefined): string {
		if (sec == null) return '';
		const m = Math.floor(sec / 60);
		const s = Math.floor(sec % 60);
		return m >= 60
			? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}:${String(s).padStart(2, '0')}`
			: `${m}:${String(s).padStart(2, '0')}`;
	}

	const now = $derived(board.threads.find((t) => t.id === board.now) ?? null);
	const decisions = $derived(board.threads.flatMap((t) => t.decisions.map((x) => ({ x, t }))));
	const actions = $derived(board.threads.flatMap((t) => t.actions.map((x) => ({ x, t }))));
	const open = $derived(board.threads.flatMap((t) => t.questions.filter((q) => !q.answer).map((x) => ({ x, t }))));
	const watch = $derived(board.watch ?? []); // older backends send none

	// A topic's points grouped by section, in the order the sections first appear ('' = none).
	function groups(t: BoardThread): { section: string; points: BoardItem[] }[] {
		const out: { section: string; points: BoardItem[] }[] = [];
		for (const p of t.points) {
			const section = p.section ?? '';
			let g = out.find((x) => x.section === section);
			if (!g) out.push((g = { section, points: [] }));
			g.points.push(p);
		}
		return out;
	}
	const pointText = (p: BoardItem) => (p.section ? `${p.section}: ${p.text}` : p.text);

	// Topics the person opened or closed; the current one is open unless they closed it.
	let toggled = $state<Record<string, boolean>>({});
	const isOpen = (t: BoardThread) => toggled[t.id] ?? t.id === board.now;

	// Catch me up: what came onto the board since the person last looked.
	let seen = $state<Set<string> | null>(null);
	function ids(b: CopilotBoard): string[] {
		return [
			...b.threads.flatMap((t) => [t.id, ...t.points, ...t.decisions, ...t.actions, ...t.questions].map((x) => (typeof x === 'string' ? x : x.id))),
			...b.parked.map((k) => k.id),
			...(b.watch ?? []).filter((w) => w.seen_at != null).map((w) => `${w.id}:seen`),
			...b.threads.flatMap((t) => t.questions.filter((q) => q.answer).map((q) => `${q.id}:answer`))
		];
	}
	$effect(() => {
		if (seen === null) seen = new Set(ids(board)); // what was there when the panel opened
	});
	type Fresh = { label: string; text: string; at: number | null | undefined; topic: string };
	const fresh = $derived.by((): Fresh[] => {
		if (!seen) return [];
		const out: Fresh[] = [];
		const s = seen;
		for (const t of board.threads) {
			if (!s.has(t.id)) out.push({ label: 'Topic', text: t.title, at: t.started_at, topic: '' });
			const add = (label: string, items: BoardItem[]) => {
				for (const x of items) if (!s.has(x.id)) out.push({ label, text: x.owner ? `${x.text} · ${x.owner}` : x.text, at: x.at, topic: t.title });
			};
			for (const p of t.points) if (!s.has(p.id)) out.push({ label: p.section ?? '', text: p.text, at: p.at, topic: t.title });
			add('Decided', t.decisions);
			add('To do', t.actions);
			add('Question', t.questions);
			for (const q of t.questions)
				if (q.answer && !s.has(`${q.id}:answer`)) out.push({ label: 'Answered', text: `${q.text} ${q.answer}`, at: q.answered_at, topic: t.title });
		}
		for (const k of board.parked) if (!s.has(k.id)) out.push({ label: 'Parked', text: k.text, at: k.at, topic: '' });
		for (const w of watch)
			if (w.seen_at != null && !s.has(`${w.id}:seen`))
				out.push({ label: 'Came up', text: w.note ? `${w.text}: ${w.note}` : w.text, at: w.seen_at, topic: board.threads.find((t) => t.id === w.thread)?.title ?? '' });
		return out;
	});
	let catching = $state(false);
	function caughtUp() {
		seen = new Set(ids(board));
		catching = false;
	}
</script>

{#snippet addButton(item: CopilotItem, key: string)}
	{#if canAdd && onAdd}
		<button
			type="button"
			onclick={() => onAdd(item, key)}
			aria-label="Add to notes: {item.text}"
			class="ml-2 text-xs text-purple-300 hover:text-purple-100 focus:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100 {added === key ? 'opacity-100' : 'opacity-0'}"
			>{added === key ? '✓ Added' : '+ Add to notes'}</button
		>
	{/if}
{/snippet}

{#snippet time(sec: number | null | undefined)}
	{#if sec != null}<span class="ml-1.5 font-mono text-[11px] text-gray-500">{mmss(sec)}</span>{/if}
{/snippet}

<div class="space-y-3 text-sm" aria-label="Copilot board">
	<div class="flex items-center gap-2">
		<span class="text-[11px] font-semibold uppercase tracking-wide text-gray-500">Now</span>
		{#if now}
			<span class="text-gray-100" aria-live="polite">{now.title}</span>
			{#if now.started_at != null}<span class="text-xs text-gray-500">since {mmss(now.started_at)}</span>{/if}
		{:else}
			<span class="text-gray-500">between topics</span>
		{/if}
		{#if fresh.length}
			<button onclick={() => (catching = !catching)} class="ml-auto text-xs text-purple-300 hover:text-purple-100" aria-expanded={catching}>
				Catch me up ({fresh.length})
			</button>
		{/if}
	</div>

	{#if watch.length}
		<div class="flex flex-wrap items-center gap-1.5" aria-label="Watch for">
			<span class="text-[11px] font-semibold uppercase tracking-wide text-gray-500">Watch for</span>
			{#each watch as w (w.id)}
				{#if w.seen_at != null}
					<span class="rounded-full border border-green-800 bg-green-950/40 px-2 py-0.5 text-xs text-green-300" title={w.note || undefined}>✓ {w.text} <span class="font-mono text-[11px] text-green-500/80">{mmss(w.seen_at)}</span></span>
				{:else}
					<span class="rounded-full border border-gray-700 px-2 py-0.5 text-xs text-gray-400" title="Not yet">{w.text}</span>
				{/if}
			{/each}
		</div>
	{/if}

	{#if catching && fresh.length}
		<div class="rounded border border-purple-900/60 bg-gray-900/60 p-2 space-y-1" aria-label="New since you looked">
			<ul class="space-y-0.5 text-gray-200">
				{#each fresh as f, i (i)}
					<li>
						{#if f.label}<span class="text-gray-500">{f.label}:</span>{/if}
						{f.text}{@render time(f.at)}{#if f.topic}<span class="text-xs text-gray-500">{' · '}{f.topic}</span>{/if}
					</li>
				{/each}
			</ul>
			<button onclick={caughtUp} class="text-xs text-purple-300 hover:text-purple-100">Got it</button>
		</div>
	{/if}

	<ol class="space-y-1" aria-label="Topics">
		{#each board.threads as t (t.id)}
			<li class="rounded border {t.id === board.now ? 'border-purple-800/70 bg-purple-950/30' : 'border-gray-800 bg-gray-900/30'}">
				<button
					onclick={() => (toggled[t.id] = !isOpen(t))}
					disabled={compact}
					aria-expanded={compact ? undefined : isOpen(t)}
					class="flex w-full items-center gap-2 px-2 py-1 text-left"
				>
					{#if !compact}<span class="text-xs text-gray-500" aria-hidden="true">{isOpen(t) ? '▾' : '▸'}</span>{/if}
					<span class={t.status === 'done' ? 'text-gray-400' : 'text-gray-100'}>{t.title}</span>
					{#if t.status === 'done'}<span class="text-[10px] text-gray-500">done</span>{/if}
					{#if t.agenda.length}<span class="text-[10px] text-green-400">agenda {t.agenda.join(', ')}</span>{/if}
					<span class="ml-auto font-mono text-[11px] text-gray-500">{mmss(t.started_at)}</span>
					{#if compact}
						<span class="text-[11px] text-gray-500">{t.points.length + t.decisions.length + t.actions.length + t.questions.length} items</span>
					{/if}
				</button>
				{#if !compact && isOpen(t)}
					<ul class="space-y-0.5 px-2 pb-2 pl-6 text-gray-200">
						{#each groups(t).filter((g) => !g.section) as g (g.section)}
							{#each g.points as p (p.id)}<li class="group list-disc">{p.text}{@render time(p.at)}{@render addButton({ kind: 'summary', text: p.text }, p.id)}</li>{/each}
						{/each}
						{#each t.questions.filter((q) => q.answer) as q (q.id)}
							<li class="text-gray-300">✓ {q.text} <span class="text-gray-400">{q.answer}</span>{@render time(q.answered_at)}</li>
						{/each}
						{#each groups(t).filter((g) => g.section) as g (g.section)}
							<li class="list-none pt-1 text-[11px] font-semibold uppercase tracking-wide text-gray-500">{g.section}</li>
							{#each g.points as p (p.id)}<li class="group list-disc">{p.text}{@render time(p.at)}{@render addButton({ kind: 'summary', text: pointText(p) }, p.id)}</li>{/each}
						{/each}
						{#if !t.points.length && !t.questions.some((q) => q.answer)}<li class="text-xs text-gray-500">Nothing noted yet.</li>{/if}
					</ul>
				{/if}
			</li>
		{/each}
	</ol>

	{#if !compact}
		<div class="grid gap-3 sm:grid-cols-2">
			{#if decisions.length}
				<div>
					<h4 class="text-[11px] font-semibold uppercase tracking-wide text-gray-500 mb-1">Decided</h4>
					<ul class="space-y-0.5 text-gray-200">{#each decisions as { x, t } (x.id)}<li class="group" title={t.title}>✔ {x.text}{@render time(x.at)}{@render addButton({ kind: 'decision', text: x.text }, x.id)}</li>{/each}</ul>
				</div>
			{/if}
			{#if actions.length}
				<div>
					<h4 class="text-[11px] font-semibold uppercase tracking-wide text-gray-500 mb-1">To do</h4>
					<ul class="space-y-0.5 text-gray-200">{#each actions as { x, t } (x.id)}<li class="group" title={t.title}>○ {x.text}{#if x.owner}<span class="text-gray-500">{' · '}{x.owner}</span>{/if}{@render time(x.at)}{@render addButton({ kind: 'action', text: x.text, owner: x.owner }, x.id)}</li>{/each}</ul>
				</div>
			{/if}
			{#if open.length}
				<div>
					<h4 class="text-[11px] font-semibold uppercase tracking-wide text-gray-500 mb-1">Open</h4>
					<ul class="space-y-0.5 text-gray-300">{#each open as { x, t } (x.id)}<li class="group" title={t.title}>? {x.text}{@render time(x.at)}{@render addButton({ kind: 'question', text: x.text }, x.id)}</li>{/each}</ul>
				</div>
			{/if}
			{#if board.parked.length}
				<div>
					<h4 class="text-[11px] font-semibold uppercase tracking-wide text-gray-500 mb-1">Parked</h4>
					<ul class="space-y-0.5 text-gray-400">{#each board.parked as k (k.id)}<li class="group">⏸ {k.text}{@render time(k.at)}{@render addButton({ kind: 'summary', text: k.text }, k.id)}</li>{/each}</ul>
				</div>
			{/if}
		</div>
	{/if}
</div>
