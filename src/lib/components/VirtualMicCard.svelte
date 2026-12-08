<script lang="ts">
	// Settings > Recording > Virtual microphone: the echo-cancelled (and denoised) mic other apps
	// pick, managed without the Recording tab's device picker (api: /api/audio/echo-cancel).
	import { onDestroy } from 'svelte';
	import { audioState } from '$lib/stores/audio.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import { getDeviceLevel, getEchoCancel, setEchoCancel, type EchoCancelStatus } from '$lib/api/backend.js';
	import { invokeShell } from '$lib/app/controller.svelte.js';
	import type { Level } from '$lib/types/index.js';
	import LevelMeter from './LevelMeter.svelte';

	let echo = $state<EchoCancelStatus | null>(null);
	let loadError = $state<string | null>(null);
	let busy = $state<'toggle' | 'mic' | 'noise' | 'download' | 'default' | null>(null);

	// Remove = DeepFilterNet's full attenuation, Turn down = 24 dB, Off = no noise suppressor.
	const NOISE = [
		{ value: 'remove', db: 100, label: 'Remove' },
		{ value: 'down', db: 24, label: 'Turn down' },
		{ value: 'off', db: 0, label: 'Off' }
	] as const;

	const mics = $derived(audioState.inputDevices.filter((d) => !d.is_echo_cancelled && !d.is_monitor));
	const sourceLabel = $derived(
		echo?.source_description ??
			(echo?.noise_suppression.active ? 'Mnemosyne: mic (clean)' : 'Mnemosyne: mic (echo cancelled)')
	);
	const noiseChoice = $derived.by(() => {
		const ns = echo?.noise_suppression;
		if (!ns?.enabled) return 'off';
		return ns.db >= 100 ? 'remove' : ns.db === 24 ? 'down' : 'custom';
	});

	async function load() {
		try {
			echo = await getEchoCancel();
			loadError = null;
			await invokeShell('set_virtual_mic_state', { on: echo.active && !echo.voice_processing });
		} catch (e) {
			loadError = e instanceof Error ? e.message : 'Could not read the virtual microphone';
		}
	}

	async function apply(
		kind: NonNullable<typeof busy>,
		enabled: boolean,
		mic?: string,
		change?: Parameters<typeof setEchoCancel>[2]
	) {
		busy = kind;
		try {
			echo = await setEchoCancel(enabled, mic, change);
			await audioState.loadDevices(); // the source is a new node after a restart
			await invokeShell('set_virtual_mic_state', { on: echo.active && !echo.voice_processing });
			return echo;
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not change the virtual microphone');
			return null;
		} finally {
			busy = null;
		}
	}

	async function toggle() {
		if (!echo) return;
		stopMeter();
		const st = await apply('toggle', !echo.active);
		if (st && !st.voice_processing) toastState.info(st.active ? 'Virtual microphone on' : 'Virtual microphone off');
	}

	async function changeMic(name: string) {
		if (!echo) return;
		stopMeter();
		const st = await apply('mic', echo.enabled, name);
		if (st?.pending_mic) toastState.info('The new microphone is used from the next recording');
	}

	async function changeNoise(value: string) {
		if (!echo) return;
		const level = NOISE.find((n) => n.value === value);
		if (!level) return;
		stopMeter();
		const turnsOn = level.value !== 'off' && !echo.noise_suppression.enabled;
		const kind = turnsOn && !echo.noise_suppression.downloaded ? 'download' : 'noise';
		const st = await apply(
			kind,
			echo.enabled,
			undefined,
			level.value === 'off' ? { noise_suppression: false } : { noise_suppression: true, noise_suppression_db: level.db }
		);
		if (st?.noise_suppression.pending) toastState.info('Noise suppression changes from the next recording');
	}

	async function changeRecordDenoised(on: boolean) {
		if (!echo) return;
		await apply('noise', echo.enabled, undefined, { noise_suppression_record: on });
	}

	async function changeDefault(on: boolean) {
		if (!echo) return;
		const st = await apply('default', echo.enabled, undefined, { make_default: on });
		if (st?.default_mic.pending) toastState.info('The default microphone changes from the next recording');
		else if (st?.default_mic.reason) toastState.error(st.default_mic.reason);
	}

	// A live level of the virtual source without recording: one-second samples, one after another,
	// while the meter is on (records the source, never plays anything). While recording, the
	// recording's own levels are shown instead.
	let metering = $state(false);
	let level = $state<Level | null>(null);
	let meterRun = 0;

	function stopMeter() {
		metering = false;
		meterRun++;
		level = null;
	}

	async function startMeter() {
		const run = ++meterRun;
		metering = true;
		while (metering && run === meterRun) {
			const id = echo?.source_node_id;
			if (!echo?.active || id == null) break;
			if (audioState.isRecording) {
				level = audioState.levels[String(id)] ?? null;
				await new Promise((r) => setTimeout(r, 500));
				continue;
			}
			try {
				const l = await getDeviceLevel(id, 1);
				if (run === meterRun) level = l;
			} catch (e) {
				if (run === meterRun) toastState.error(e instanceof Error ? e.message : 'Could not read the level');
				break;
			}
		}
		if (run === meterRun) metering = false;
	}

	onDestroy(stopMeter);

	$effect(() => {
		audioState.loadDevices();
		load();
	});
</script>

<section data-testid="virtual-mic-card">
	<h3 class="text-lg font-semibold text-gray-200 mb-1">Virtual microphone</h3>
	{#if loadError}
		<p class="text-xs text-red-400">{loadError}</p>
	{:else if !echo}
		<p class="text-xs text-gray-500">Loading…</p>
	{:else if echo.voice_processing}
		<!-- A Mac: no virtual source, only our own recordings go through voice processing. -->
		<p class="text-xs text-gray-500 mb-3">
			On a Mac there is no virtual microphone for other apps: Mnemosyne records the microphone through Apple's voice
			processing, which takes out what your speakers play and turns noise down. Calls in other apps use their own
			echo cancellation.
		</p>
		{#if echo.supported}
			<label class="flex items-center gap-2">
				<input
					type="checkbox"
					checked={echo.active}
					disabled={busy !== null || audioState.isRecording}
					onchange={toggle}
					class="rounded border-gray-600 bg-gray-800"
				/>
				<span class="text-sm text-gray-300">Record microphones through voice processing</span>
			</label>
		{:else}
			<p class="text-xs text-gray-500">Unavailable: {echo.reason}</p>
		{/if}
	{:else if !echo.supported}
		<p class="text-xs text-gray-500">
			A microphone with the echo (and optionally the noise) taken out, for Zoom, Meet and other apps. Unavailable
			here: {echo.reason}
		</p>
	{:else}
		{@const ns = echo.noise_suppression}
		{@const dm = echo.default_mic}
		<p class="text-xs text-gray-500 mb-3">
			A microphone with what your speakers play taken out (and optionally keyboard, fan and room noise), for Zoom,
			Meet and any other app, so you can call without headphones.
		</p>

		<div class="rounded-lg border border-gray-800 bg-gray-900/60 p-3 space-y-3">
			<div class="flex items-start justify-between gap-3">
				<div class="text-sm" data-testid="virtual-mic-status">
					{#if echo.active}
						<p class="text-green-300">Running</p>
						<p class="text-xs text-gray-400 mt-0.5">
							In other apps pick <span class="font-medium text-gray-200">“{sourceLabel}”</span> as the microphone.
						</p>
						<p class="text-xs text-gray-500">
							Listens to {#if echo.listening_to}{echo.listening_to_description ?? echo.listening_to}{echo.mic ? '' : ' (the default microphone)'}{:else}the default microphone{/if}.
						</p>
						<p class="text-xs {ns.enabled && !ns.active ? 'text-amber-400/80' : 'text-gray-500'}">
							Noise suppression:
							{#if ns.active}on{:else if ns.enabled}fell back to plain echo cancellation{ns.reason ? ` (${ns.reason})` : ''}{:else}off{/if}
						</p>
					{:else}
						<p class="text-gray-400">Off</p>
						{#if echo.enabled}
							<p class="text-xs text-amber-400/80">Turned on, but not running{echo.reason ? `: ${echo.reason}` : ''}</p>
						{/if}
					{/if}
				</div>
				<button
					onclick={toggle}
					disabled={busy !== null || audioState.isRecording}
					data-testid="virtual-mic-toggle"
					class="shrink-0 px-3 py-1 text-xs rounded border transition-colors disabled:opacity-50 {echo.active
						? 'bg-green-900/40 border-green-700 text-green-300'
						: 'bg-gray-800 border-gray-700 text-gray-300 hover:bg-gray-700'}"
				>
					{busy === 'toggle' ? '…' : echo.active ? 'Turn off' : 'Turn on'}
				</button>
			</div>

			<div class="grid grid-cols-2 gap-3">
				<label class="block">
					<span class="block text-xs text-gray-400 mb-1">Microphone it listens to</span>
					<select
						value={echo.pending_mic ?? echo.mic ?? ''}
						onchange={(e) => changeMic((e.currentTarget as HTMLSelectElement).value)}
						disabled={busy !== null}
						aria-label="Microphone the virtual microphone listens to"
						class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200"
					>
						<option value="">System default mic</option>
						{#each mics as d (d.name)}<option value={d.name}>{d.description}</option>{/each}
						{#if echo.mic && !mics.some((d) => d.name === echo?.mic)}
							<option value={echo.mic}>{echo.mic_description ?? echo.mic} (not connected)</option>
						{/if}
					</select>
				</label>
				{#if ns.supported}
					<label class="block">
						<span class="block text-xs text-gray-400 mb-1">Noise</span>
						<select
							value={noiseChoice}
							onchange={(e) => changeNoise((e.currentTarget as HTMLSelectElement).value)}
							disabled={busy !== null}
							aria-label="Noise suppression"
							class="w-full bg-gray-800 border border-gray-700 rounded px-2 py-1 text-sm text-gray-200"
						>
							{#each NOISE as n (n.value)}<option value={n.value}>{n.label}</option>{/each}
							{#if noiseChoice === 'custom'}<option value="custom" disabled>{ns.db} dB</option>{/if}
						</select>
						{#if busy === 'download'}
							<span class="text-[11px] text-gray-500">Downloading the noise suppressor ({ns.download_mb} MB)…</span>
						{:else if !ns.downloaded && !ns.enabled}
							<span class="text-[11px] text-gray-600">Turning it on downloads it once ({ns.download_mb} MB)</span>
						{/if}
					</label>
				{/if}
			</div>

			{#if ns.supported && ns.enabled}
				<label class="flex items-center gap-2 text-xs text-gray-400">
					<input
						type="checkbox"
						checked={ns.record}
						disabled={busy !== null}
						onchange={(e) => changeRecordDenoised((e.currentTarget as HTMLInputElement).checked)}
						class="rounded border-gray-600 bg-gray-800"
					/>
					Record it denoised too (off: Mnemosyne records the mic before noise suppression, which transcribes better)
				</label>
			{/if}

			{#if dm.supported}
				<div>
					<label class="flex items-center gap-2">
						<input
							type="checkbox"
							checked={dm.enabled}
							disabled={busy !== null}
							onchange={(e) => changeDefault((e.currentTarget as HTMLInputElement).checked)}
							data-testid="virtual-mic-default"
							class="rounded border-gray-600 bg-gray-800"
						/>
						<span class="text-sm text-gray-300">Make it the default microphone</span>
					</label>
					<p class="ml-6 text-[11px] text-gray-500">
						{#if dm.active}
							It is the default now; {dm.previous_description ?? dm.previous ?? 'the microphone from before'} is the default
							again when it stops.
						{:else if dm.enabled && dm.reason}
							<span class="text-amber-400/80">{dm.reason}</span>
						{:else if dm.pending}
							Changes from the next recording.
						{:else}
							Apps that just use “the default microphone” get it without picking it; the default from before comes back
							when it stops.
						{/if}
					</p>
				</div>
			{/if}

			{#if echo.active && echo.source_node_id != null}
				<div class="flex items-center gap-3">
					<span class="text-xs text-gray-400">Level</span>
					<LevelMeter {level} />
					<button
						type="button"
						onclick={() => (metering ? stopMeter() : startMeter())}
						class="text-[11px] text-gray-500 hover:text-gray-200"
						data-testid="virtual-mic-meter"
						title="Listens to the virtual microphone (records nothing, plays nothing)"
					>
						{metering ? 'stop' : 'show level'}
					</button>
				</div>
			{/if}
		</div>

		<p class="mt-2 text-[11px] text-gray-600">
			The virtual microphone exists only while Mnemosyne (or its tray icon) is running; quitting removes it. The tray's
			“Virtual mic” item and <code>mnemosyne --mic on|off</code> turn it on and off.
		</p>
	{/if}
</section>
