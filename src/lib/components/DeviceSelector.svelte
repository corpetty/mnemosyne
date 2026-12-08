<script lang="ts">
	import { audioState } from '$lib/stores/audio.svelte.js';
	import { getEchoCancel, type EchoCancelStatus } from '$lib/api/backend.js';
	import { uiState } from '$lib/stores/ui.svelte.js';
	import { openView } from '$lib/app/controller.svelte.js';
	import { toastState } from '$lib/stores/toast.svelte.js';
	import { getDeviceLevel, runSelfTest } from '$lib/api/backend.js';
	import type { Level, SelfTestResult } from '$lib/types/index.js';
	import LevelMeter from './LevelMeter.svelte';

	let checked = $state<Record<number, Level>>({});
	let checking = $state<number | null>(null);
	let testResult = $state<Record<number, SelfTestResult>>({});
	let testing = $state<number | null>(null);

	async function checkLevel(id: number) {
		checking = id;
		try {
			checked = { ...checked, [id]: await getDeviceLevel(id, 1.5) };
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Could not read level');
		} finally {
			checking = null;
		}
	}

	async function selfTest(id: number) {
		testing = id;
		try {
			testResult = { ...testResult, [id]: await runSelfTest(id) };
		} catch (e) {
			toastState.error(e instanceof Error ? e.message : 'Self-test failed');
		} finally {
			testing = null;
		}
	}

	function meterFor(id: number): Level | null {
		return audioState.isRecording ? (audioState.levels[String(id)] ?? null) : (checked[id] ?? null);
	}

	// The virtual microphone is managed in Settings > Recording (VirtualMicCard); here only its status.
	let echo = $state<EchoCancelStatus | null>(null);

	async function loadEcho() {
		try {
			echo = await getEchoCancel();
		} catch {
			echo = null;
		}
	}

	function openVirtualMic() {
		uiState.settingsTab = 'recording';
		openView('settings');
	}

	$effect(() => {
		audioState.loadDevices();
		loadEcho();
	});
</script>

{#if echo && echo.supported}
	{@const name = echo.source_description ?? (echo.noise_suppression.active ? 'Mnemosyne: mic (clean)' : 'Mnemosyne: mic (echo cancelled)')}
	<p class="text-[11px] text-gray-500" data-testid="virtual-mic-line">
		{#if echo.voice_processing}
			Voice processing (echo cancellation) {echo.active ? 'on' : 'off'}.
		{:else if echo.active}
			Virtual microphone on: pick “{name}” below and in other apps{echo.default_mic.active ? ' (it is the default microphone)' : ''}.
		{:else}
			Virtual microphone off: no echo cancellation for recording without headphones.
		{/if}
		<button type="button" onclick={openVirtualMic} class="text-blue-400 hover:text-blue-300 underline">Virtual microphone settings</button>
	</p>
{:else if echo && !echo.supported}
	<p class="text-[11px] text-gray-600">Echo cancellation unavailable: {echo.reason}</p>
{/if}

<div class="space-y-4">
	{#if audioState.loading}
		<p class="text-gray-400 text-sm">Loading devices...</p>
	{:else if audioState.error}
		<p class="text-red-400 text-sm">{audioState.error}</p>
	{:else}
		{#if audioState.inputDevices.length > 0}
			<div>
				<h3 class="text-sm font-medium text-gray-300 mb-2">Input Devices</h3>
				<div class="space-y-1">
					{#each audioState.inputDevices as device}
						<label
							class="flex items-center gap-2 px-3 py-2 rounded-lg hover:bg-gray-800 cursor-pointer transition-colors"
						>
							<input
								type="checkbox"
								checked={audioState.selectedDeviceIds.has(device.id)}
								onchange={() => audioState.toggleDevice(device.id)}
								disabled={audioState.isRecording}
								class="rounded border-gray-600 bg-gray-800 text-blue-500 focus:ring-blue-500"
							/>
							<span class="text-sm text-gray-200 flex-1">{device.description}</span>
							{#if device.is_echo_cancelled}
								<span class="text-xs px-1.5 py-0.5 rounded bg-green-900 text-green-300">Echo-cancelled</span>
							{/if}
							{#if device.is_monitor}
								<span class="text-xs px-1.5 py-0.5 rounded bg-purple-900 text-purple-300"
									>Monitor</span
								>
							{/if}
							{#if meterFor(device.id) || audioState.isRecording}<LevelMeter level={meterFor(device.id)} />{/if}
							{#if !audioState.isRecording}
								<button
									type="button"
									onclick={(e) => { e.preventDefault(); checkLevel(device.id); }}
									disabled={checking !== null}
									class="text-[11px] text-gray-500 hover:text-gray-200 disabled:opacity-50"
									title="Record 1.5 s and show the level"
								>{checking === device.id ? 'listening…' : 'check'}</button>
							{/if}
						</label>
					{/each}
				</div>
			</div>
		{/if}

		{#if audioState.outputDevices.length > 0}
			<div>
				<h3 class="text-sm font-medium text-gray-300 mb-2">
					Output Devices <span class="text-gray-500">(system audio capture)</span>
				</h3>
				<div class="space-y-1">
					{#each audioState.outputDevices as device}
						<label
							class="flex items-center gap-2 px-3 py-2 rounded-lg hover:bg-gray-800 cursor-pointer transition-colors"
						>
							<input
								type="checkbox"
								checked={audioState.selectedDeviceIds.has(device.id)}
								onchange={() => audioState.toggleDevice(device.id)}
								disabled={audioState.isRecording}
								class="rounded border-gray-600 bg-gray-800 text-blue-500 focus:ring-blue-500"
							/>
							<span class="text-sm text-gray-200 flex-1">{device.description}</span>
							{#if audioState.isRecording && audioState.selectedDeviceIds.has(device.id)}<LevelMeter level={meterFor(device.id)} />{/if}
							{#if !audioState.isRecording}
								<button
									type="button"
									onclick={(e) => { e.preventDefault(); selfTest(device.id); }}
									disabled={testing !== null}
									class="text-[11px] text-gray-500 hover:text-gray-200 disabled:opacity-50"
									title="Plays a short quiet tone through this output and checks that recording captures it"
								>{testing === device.id ? 'testing…' : 'test capture'}</button>
							{/if}
						</label>
						{#if testResult[device.id]}
							{@const r = testResult[device.id]}
							<p class="ml-8 -mt-0.5 mb-1 text-xs {r.passed ? 'text-green-400' : 'text-red-400'}">
								{r.passed ? '✓' : '✗'} {r.message}
							</p>
						{/if}
					{/each}
				</div>
			</div>
		{/if}
	{/if}
</div>
