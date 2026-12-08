// Opening a meeting's resources (components/ResourcesCard.svelte) and the summary's links to
// them (backend services/assets.py): a link opens its address, a file Mnemosyne keeps opens
// through the API. The summary links a file as `#resource-<id>`.
import { assetFileUrl } from '$lib/api/backend.js';
import type { Asset } from '$lib/types/index.js';

export const RESOURCE_ANCHOR = 'resource-';

export async function openHref(href: string) {
	try {
		const { invoke } = await import('@tauri-apps/api/core');
		await invoke('plugin:shell|open', { path: href });
	} catch {
		window.open(href, '_blank', 'noopener,noreferrer');
	}
}

export function resourceHref(asset: Asset): string {
	return asset.kind === 'link' && asset.url ? asset.url : assetFileUrl(asset.id);
}

export function openResource(asset: Asset) {
	return openHref(resourceHref(asset));
}

/** The asset a summary anchor (`resource-<id>`, without the #) names, if it is attached. */
export function resourceForAnchor(anchor: string, assets: Asset[]): Asset | undefined {
	if (!anchor.startsWith(RESOURCE_ANCHOR)) return undefined;
	const id = anchor.slice(RESOURCE_ANCHOR.length);
	return assets.find((a) => a.id === id);
}

/** 1:05, or 1:02:05 past an hour (as the summary's item times). */
export function fmtTime(sec: number): string {
	const m = Math.floor(sec / 60);
	const s = Math.floor(sec % 60);
	return m >= 60
		? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}:${String(s).padStart(2, '0')}`
		: `${m}:${String(s).padStart(2, '0')}`;
}
