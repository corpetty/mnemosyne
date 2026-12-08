// Meeting type playbooks (backend services/meeting_types.py): what a type does, in words, and
// a summary section as markdown.
import type { MeetingType as ApiType, SummarySection } from '$lib/types/index.js';

/** A type with its lists filled in (the API leaves defaulted lists optional). */
export type MeetingType = Required<ApiType>;

export function fullType(kind: ApiType): MeetingType {
	return {
		...kind,
		match_series: kind.match_series ?? [],
		resources: kind.resources ?? [],
		sections: kind.sections ?? [],
		watch_for: kind.watch_for ?? [],
		board_sections: kind.board_sections ?? []
	};
}

const words = (v: string) =>
	v
		.split(',')
		.map((w) => w.trim())
		.filter(Boolean);

const lines = (v: string) =>
	v
		.split('\n')
		.map((l) => l.replace(/^[\s*-]+/, '').trim())
		.filter(Boolean);

/** What a type does, one short line per effect, for the editor's preview and the picker. */
export function typeEffects(kind: MeetingType, assetTitle: (id: string) => string = (id) => id): string[] {
	const out: string[] = [];
	const recognize: string[] = [];
	if (words(kind.match).length) recognize.push(`titles with ${words(kind.match).map((w) => `"${w}"`).join(', ')}`);
	if (words(kind.match_people).length) recognize.push(`meetings with ${words(kind.match_people).join(', ')}`);
	if (words(kind.match_organizations).length) recognize.push(`meetings with ${words(kind.match_organizations).join(', ')}`);
	if (kind.match_series.length)
		recognize.push(kind.match_series.length === 1 ? 'one calendar series' : `${kind.match_series.length} calendar series`);
	out.push(recognize.length ? `Recognizes ${recognize.join('; ')}` : 'Only when you choose it');
	const agenda = lines(kind.agenda_template);
	if (agenda.length) out.push(`Agenda: ${agenda.join(' · ')}`);
	if (kind.carry_open_items) out.push('Carries the open items of the last meeting of the series onto the agenda');
	if (kind.resources.length) out.push(`Attaches ${kind.resources.map((r) => assetTitle(r.asset_id)).join(', ')}`);
	if (kind.summary_style) out.push(`Summary style: ${kind.summary_style}`);
	if (kind.instructions.trim()) out.push('Extra summary instructions');
	if (kind.sections.length) out.push(`Summary sections: ${kind.sections.map((s) => s.title).join(', ')}`);
	if (kind.series_memory) out.push('The summary says what changed since the last meeting of the series');
	if (kind.followup_style.trim()) out.push(`Follow-up: ${kind.followup_style.trim()}`);
	if (kind.obsidian_folder) out.push(`Obsidian folder: ${kind.obsidian_folder}`);
	if (kind.local_only) out.push('Local only: never a cloud model');
	if (kind.auto_record) out.push('Recorded when such a calendar meeting starts');
	return out;
}

/** A blank type with every field the backend expects. */
export function blankType(): MeetingType {
	return {
		name: '',
		match: '',
		summary_style: '',
		instructions: '',
		obsidian_folder: '',
		local_only: false,
		auto_record: false,
		match_people: '',
		match_series: [],
		match_organizations: '',
		agenda_template: '',
		carry_open_items: true,
		resources: [],
		sections: [],
		followup_style: '',
		series_memory: true,
		watch_for: [],
		board_sections: [],
		preset: ''
	};
}

/** A summary section as markdown ("" when it is empty). */
export function sectionMarkdown(sec: SummarySection): string {
	if (sec.kind === 'text') return sec.text.trim();
	if (sec.kind === 'per_person')
		return sec.entries.map((e) => `**${e.label || 'Everyone'}**\n` + e.items.map((i) => `- ${i}`).join('\n')).join('\n\n');
	if (sec.kind === 'scorecard')
		return sec.entries.map((e) => `- ${e.label}: ${e.score}${e.text ? ` (${e.text})` : ''}`).join('\n');
	return sec.entries.map((e) => `- ${e.text}`).join('\n');
}

export const sectionEmpty = (sec: SummarySection) => !sec.text.trim() && sec.entries.length === 0;

export const SECTION_KINDS: { id: TypeSectionKind; label: string }[] = [
	{ id: 'list', label: 'List' },
	{ id: 'per_person', label: 'Per person' },
	{ id: 'scorecard', label: 'Scorecard' },
	{ id: 'text', label: 'Text' }
];
type TypeSectionKind = SummarySection['kind'];
