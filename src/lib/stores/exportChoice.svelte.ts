import type { MarkdownPart } from '$lib/types/index.js';

/** The parts of a markdown export in the note's own order (backend export/templates.py PARTS). */
export const MARKDOWN_PARTS: { key: MarkdownPart; label: string }[] = [
	{ key: 'properties', label: 'Properties (date, people, tags)' },
	{ key: 'participants', label: 'Participants' },
	{ key: 'summary', label: 'Summary' },
	{ key: 'decisions', label: 'Decisions' },
	{ key: 'action_items', label: 'Tasks' },
	{ key: 'open_questions', label: 'Open questions' },
	{ key: 'agenda', label: 'Agenda' },
	{ key: 'resources', label: 'Resources' },
	{ key: 'bookmarks', label: 'Bookmarks' },
	{ key: 'notes', label: 'Notes' },
	{ key: 'other_notes', label: "Other assistants' notes" },
	{ key: 'transcript', label: 'Transcript' }
];

const DEFAULT: MarkdownPart[] = ['summary', 'decisions', 'action_items', 'open_questions', 'notes'];
const STORE = 'mnemosyne.export.markdownParts';

type Saved = { parts: MarkdownPart[]; obsidian: boolean; timestamps: boolean; merge: boolean };

function load(): Saved {
	const fallback: Saved = { parts: DEFAULT, obsidian: false, timestamps: true, merge: false };
	try {
		const saved = JSON.parse(localStorage.getItem(STORE) ?? 'null');
		if (saved && Array.isArray(saved.parts)) {
			const known = new Set(MARKDOWN_PARTS.map((p) => p.key));
			return {
				parts: saved.parts.filter((p: MarkdownPart) => known.has(p)),
				obsidian: !!saved.obsidian,
				timestamps: saved.timestamps !== false,
				merge: !!saved.merge
			};
		}
	} catch {
		// no storage or a broken entry: the defaults
	}
	return fallback;
}

/** What the person last chose for a markdown export, remembered across meetings and the
 * one-meeting and many-meetings exports alike. */
class ExportChoice {
	chosen = $state(new Set<MarkdownPart>());
	obsidian = $state(false);
	timestamps = $state(true);
	merge = $state(false);

	constructor() {
		const s = load();
		this.chosen = new Set(s.parts);
		this.obsidian = s.obsidian;
		this.timestamps = s.timestamps;
		this.merge = s.merge;
	}

	toggle(key: MarkdownPart) {
		const next = new Set(this.chosen);
		if (next.has(key)) next.delete(key);
		else next.add(key);
		this.chosen = next;
		this.save();
	}

	/** The chosen parts in the note's order, only those `has` accepts. */
	parts(has: (key: MarkdownPart) => boolean = () => true): MarkdownPart[] {
		return MARKDOWN_PARTS.map((p) => p.key).filter((k) => this.chosen.has(k) && has(k));
	}

	save() {
		try {
			const saved: Saved = {
				parts: [...this.chosen],
				obsidian: this.obsidian,
				timestamps: this.timestamps,
				merge: this.merge
			};
			localStorage.setItem(STORE, JSON.stringify(saved));
		} catch {
			// storage refused: the choice lasts this run only
		}
	}
}

export const exportChoice = new ExportChoice();
