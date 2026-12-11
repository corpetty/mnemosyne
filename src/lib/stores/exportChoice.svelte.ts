import { getSettings, listTemplateStarters } from '$lib/api/backend.js';
import type { ExportTemplate, MarkdownPart } from '$lib/types/index.js';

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

type Saved = { parts: MarkdownPart[]; obsidian: boolean; timestamps: boolean; merge: boolean; template: string };

function load(): Saved {
	const fallback: Saved = { parts: DEFAULT, obsidian: false, timestamps: true, merge: false, template: '' };
	try {
		const saved = JSON.parse(localStorage.getItem(STORE) ?? 'null');
		if (saved && Array.isArray(saved.parts)) {
			const known = new Set(MARKDOWN_PARTS.map((p) => p.key));
			return {
				parts: saved.parts.filter((p: MarkdownPart) => known.has(p)),
				obsidian: !!saved.obsidian,
				timestamps: saved.timestamps !== false,
				merge: !!saved.merge,
				template: typeof saved.template === 'string' ? saved.template : ''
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
	/** An export template's id ("" = the parts chosen here). */
	template = $state('');
	/** The person's templates and the starters, loaded on first use (`load`). */
	templates = $state<ExportTemplate[]>([]);
	starters = $state<ExportTemplate[]>([]);
	/** A Notion token and page or database are set (Settings): "Send to Notion" is offered. */
	notionReady = $state(false);
	/** A Google account is connected (Settings): "Send to Google Docs" is offered. */
	googleReady = $state(false);
	#loaded = false;

	constructor() {
		const s = load();
		this.chosen = new Set(s.parts);
		this.obsidian = s.obsidian;
		this.timestamps = s.timestamps;
		this.merge = s.merge;
		this.template = s.template;
	}

	/** Read the templates (again with `force`, after Settings changed them). A template that is
	 * gone falls back to the parts. */
	async load(force = false) {
		if (this.#loaded && !force) return;
		this.#loaded = true;
		try {
			const [settings, starters] = await Promise.all([getSettings(), listTemplateStarters()]);
			this.templates = settings.values.export_templates;
			this.starters = starters;
			this.notionReady = !!settings.secrets_set.notion_token && !!settings.values.notion_parent;
			this.googleReady = !!settings.secrets_set.google_refresh_token;
		} catch {
			this.#loaded = false;
			return;
		}
		const ids = new Set([...this.templates, ...this.starters].map((t) => t.id));
		if (this.template && !ids.has(this.template)) {
			this.template = '';
			this.save();
		}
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
				merge: this.merge,
				template: this.template
			};
			localStorage.setItem(STORE, JSON.stringify(saved));
		} catch {
			// storage refused: the choice lasts this run only
		}
	}
}

export const exportChoice = new ExportChoice();
