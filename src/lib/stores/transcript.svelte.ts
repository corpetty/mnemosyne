import type { BackendEvent, Job, LiveEdit, LiveFlag, TranscriptSegment } from '$lib/types/index.js';
import * as api from '$lib/api/backend.js';
import { wsState } from './websocket.svelte.js';

/** A live line: the segment as shown, plus which source it came from and the seconds the
 *  backend gave it (`start`/`end` here include `liveOffset`). Both are what a "Not said" flag
 *  is keyed by. */
export type LiveLine = TranscriptSegment & { source?: string; rawStart?: number; rawEnd?: number };

const SPEAKER_COLORS = [
  'text-blue-400',
  'text-green-400',
  'text-purple-400',
  'text-orange-400',
  'text-pink-400',
  'text-cyan-400',
  'text-yellow-400',
  'text-red-400'
];
const SPEAKER_BGS = [
  'bg-blue-400',
  'bg-green-400',
  'bg-purple-400',
  'bg-orange-400',
  'bg-pink-400',
  'bg-cyan-400',
  'bg-yellow-400',
  'bg-red-400'
];

/**
 * Transcript for the session currently shown in the UI.
 *
 * Segments arrive over the WebSocket as the backend transcription job runs.
 * Only events for `sessionId` are applied, so jobs for other sessions do not
 * bleed into the view.
 */
class TranscriptState {
  segments = $state<TranscriptSegment[]>([]);
  status = $state<string>('');
  isProcessing = $state(false);
  error = $state<string | null>(null);
  sessionId = $state<string | null>(null);
  activeJob = $state<Job | null>(null);

  /** The meeting the live transcript belongs to: the one being recorded, which need not be
   *  the one on screen (opening another meeting while recording keeps it going). */
  liveSessionId = $state<string | null>(null);
  /** Set by the controller: is the live meeting still being recorded? */
  isRecordingLive: () => boolean = () => false;
  /** Provisional segments streamed while recording; replaced by the final job. */
  liveSegments = $state<LiveLine[]>([]);
  /** Live lines marked "Not said", by `flagKey` (survives speaker relabels: it is not on the line). */
  liveFlags = $state<Record<string, LiveFlag>>({});
  /** Live lines corrected by hand, by `flagKey` like the flags. */
  liveEdits = $state<Record<string, LiveEdit>>({});
  /** Added to live times after a restarted capture (continueLive). */
  liveOffset = 0;
  /** Start times of live lines where a mention keyword was heard. */
  mentionStarts = $state<number[]>([]);
  livePartials = $state<Record<string, { speaker: string; text: string }>>({});
  liveStatus = $state<string>('');
  /** Segment index to scroll to and flash (set by search). */
  highlightIndex = $state<number | null>(null);

  private speakerColorMap = new Map<string, string>();
  private unsubscribe: (() => void) | null = null;
  private _onCompleteCallback: ((sessionId: string) => void) | null = null;

  /** Background class matching getSpeakerColor (full names so Tailwind sees them). */
  getSpeakerBg(speaker: string): string {
    const text = this.getSpeakerColor(speaker);
    return SPEAKER_BGS[SPEAKER_COLORS.indexOf(text)] ?? 'bg-gray-500';
  }

  getSpeakerColor(speaker: string): string {
    if (!this.speakerColorMap.has(speaker)) {
      const idx = this.speakerColorMap.size % SPEAKER_COLORS.length;
      this.speakerColorMap.set(speaker, SPEAKER_COLORS[idx]);
    }
    return this.speakerColorMap.get(speaker)!;
  }

  init() {
    this.unsubscribe = wsState.onMessage((raw) => this.handle(raw as BackendEvent));
  }

  destroy() {
    this.unsubscribe?.();
    this.unsubscribe = null;
  }

  onComplete(callback: (sessionId: string) => void) {
    this._onCompleteCallback = callback;
  }

  private handle(msg: BackendEvent) {
    switch (msg.type) {
      case 'hello': {
        const mine = (kind: string) => msg.jobs.find((j) => j.kind === kind && j.session_id === this.sessionId);
        const job = mine('transcribe');
        if (job) this.applyJob(job);
        else if (this.isProcessing && !mine('finish')) void this.catchUp();
        break;
      }
      case 'job':
        if (msg.job.kind === 'transcribe' && msg.job.session_id === this.sessionId) {
          this.applyJob(msg.job);
        } else if (msg.job.kind === 'finish' && msg.job.session_id === this.sessionId && this.isProcessing) {
          // Encoding and mixing before the transcription job exists.
          if (msg.job.status === 'failed') {
            this.isProcessing = false;
            this.error = msg.job.error ?? 'Could not save the recording';
          } else if (msg.job.message && msg.job.status !== 'completed') {
            this.status = `${msg.job.message}…`;
          }
        }
        break;
      case 'transcription':
        if (msg.session_id === this.sessionId) {
          this.segments = [...this.segments, msg.segment];
          this.getSpeakerColor(msg.segment.speaker);
        }
        break;
      case 'status':
        if (msg.session_id === this.sessionId) this.status = msg.message;
        break;
      case 'error':
        if (msg.session_id === this.sessionId) {
          this.error = msg.message;
          this.isProcessing = false;
        }
        break;
      case 'live_segment':
        if (msg.session_id === this.liveSessionId) {
          const off = this.liveOffset;
          const seg: LiveLine = {
            ...msg.segment,
            start: msg.segment.start + off,
            end: msg.segment.end + off,
            source: msg.source,
            rawStart: msg.segment.start,
            rawEnd: msg.segment.end
          };
          const last = this.liveSegments.at(-1);
          // Lines come in order per source; the sources interleave, so sort only when needed.
          this.liveSegments =
            !last || last.start <= seg.start
              ? [...this.liveSegments, seg]
              : [...this.liveSegments, seg].sort((a, b) => a.start - b.start);
          this.getSpeakerColor(msg.segment.speaker);
        }
        break;
      case 'live_partial':
        if (msg.session_id === this.liveSessionId) {
          this.livePartials = { ...this.livePartials, [msg.source]: { speaker: msg.speaker, text: msg.text } };
          this.getSpeakerColor(msg.speaker);
        }
        break;
      case 'mention':
        if (msg.session_id === this.liveSessionId) this.mentionStarts = [...this.mentionStarts, msg.start + this.liveOffset];
        break;
      case 'live_status':
        if (msg.session_id === this.liveSessionId) this.liveStatus = msg.message;
        break;
      case 'live_edits':
        // Corrected here or in another window: the corrections are read again.
        if (msg.session_id === this.liveSessionId) void this.loadEdits(msg.session_id).catch(() => {});
        break;
      case 'live_labels':
        // The recording so far was re-diarized: these lines have a better speaker now.
        if (msg.session_id === this.liveSessionId) {
          const changed = new Map(msg.labels.map((l) => [`${l.start + this.liveOffset}|${l.old}`, l.new]));
          this.liveSegments = this.liveSegments.map((s) => {
            const next = changed.get(`${s.start}|${s.speaker}`);
            return next ? { ...s, speaker: next } : s;
          });
          for (const l of msg.labels) this.getSpeakerColor(l.new);
        }
        break;
      case 'live_relabel':
        // A live speaker was recognised or two speakers turned out to be one.
        if (msg.session_id === this.liveSessionId) {
          this.liveSegments = this.liveSegments.map((s) =>
            s.speaker === msg.old ? { ...s, speaker: msg.new } : s
          );
          const partials: Record<string, { speaker: string; text: string }> = {};
          for (const [k, v] of Object.entries(this.livePartials)) {
            partials[k] = v.speaker === msg.old ? { ...v, speaker: msg.new } : v;
          }
          this.livePartials = partials;
          this.getSpeakerColor(msg.new);
        }
        break;
    }
  }

  /** Recording started for `sessionId`: reset live state and follow its events. */
  startLive(sessionId: string) {
    this.sessionId = sessionId;
    this.liveSessionId = sessionId;
    this.liveOffset = 0;
    this.liveSegments = [];
    this.liveFlags = {};
    this.liveEdits = {};
    this.livePartials = {};
    this.mentionStarts = [];
    this.liveStatus = 'Starting...';
  }

  /** Pick up a live transcript already under way (see audioState.resume). */
  resumeLive(sessionId: string, segments: (TranscriptSegment & { source?: string })[], running: boolean) {
    this.startLive(sessionId);
    this.liveSegments = segments
      .map((s): LiveLine => ({ ...s, rawStart: s.start, rawEnd: s.end }))
      .sort((a, b) => a.start - b.start);
    for (const s of segments) this.getSpeakerColor(s.speaker);
    this.liveStatus = running ? 'Live' : '';
  }

  /** The capture restarted as a new part: its live times start at 0 again, `seconds` into
   *  the recording. The lines so far stay. */
  continueLive(seconds: number) {
    this.liveOffset = seconds;
    this.livePartials = {};
  }

  /** Key of a live line's "Not said" flag: its source and the seconds the backend gave it. */
  flagKey(source: string, start: number, end: number): string {
    return `${source}|${start}|${end}`;
  }

  /** The flag on a live line, if it was marked "Not said". */
  flagOf(line: LiveLine): LiveFlag | undefined {
    if (line.source === undefined) return undefined;
    return this.liveFlags[this.flagKey(line.source, line.rawStart ?? line.start, line.rawEnd ?? line.end)];
  }

  /** Mark a live line as not said; the final transcription leaves it out. Throws on failure. */
  async flagLine(line: LiveLine): Promise<void> {
    const sessionId = this.liveSessionId;
    if (!sessionId || line.source === undefined || this.flagOf(line)) return;
    const start = line.rawStart ?? line.start;
    const end = line.rawEnd ?? line.end;
    const flag = await api.addLiveFlag(sessionId, { source: line.source, start, end, text: line.text });
    if (this.liveSessionId === sessionId) {
      this.liveFlags = { ...this.liveFlags, [this.flagKey(flag.source, flag.start, flag.end)]: flag };
    }
  }

  /** Take the mark back. Throws on failure. */
  async unflagLine(line: LiveLine): Promise<void> {
    const sessionId = this.liveSessionId;
    const flag = this.flagOf(line);
    if (!sessionId || !flag) return;
    await api.deleteLiveFlag(sessionId, flag.id);
    const rest = { ...this.liveFlags };
    delete rest[this.flagKey(flag.source, flag.start, flag.end)];
    if (this.liveSessionId === sessionId) this.liveFlags = rest;
  }

  /** Is the line from the part being recorded now? Only those can be corrected: an earlier
   *  part's lines would be stored under the wrong part. */
  inCurrentPart(line: LiveLine): boolean {
    return Math.abs(line.start - (line.rawStart ?? line.start) - this.liveOffset) < 1e-6;
  }

  /** A live line's text as shown: corrected by hand, else as it was heard. */
  textOf(line: LiveLine): string {
    if (line.source === undefined) return line.text;
    const key = this.flagKey(line.source, line.rawStart ?? line.start, line.rawEnd ?? line.end);
    return this.liveEdits[key]?.text ?? line.text;
  }

  /** Was this live line corrected by hand? (The correction, with what was heard.) */
  editOf(line: LiveLine): LiveEdit | undefined {
    if (line.source === undefined) return undefined;
    return this.liveEdits[this.flagKey(line.source, line.rawStart ?? line.start, line.rawEnd ?? line.end)];
  }

  /** Correct a live line; the final transcript makes the same correction. Text set back to what
   *  was heard takes the correction back. Throws on failure. */
  async editLine(line: LiveLine, text: string): Promise<void> {
    const sessionId = this.liveSessionId;
    if (!sessionId || line.source === undefined) return;
    const start = line.rawStart ?? line.start;
    const end = line.rawEnd ?? line.end;
    const heard = this.editOf(line)?.heard ?? line.text;
    const edit = await api.setLiveEdit(sessionId, { source: line.source, start, end, heard, text });
    if (this.liveSessionId !== sessionId) return;
    const key = this.flagKey(line.source, start, end);
    const rest = { ...this.liveEdits };
    if (edit) rest[key] = edit;
    else delete rest[key];
    this.liveEdits = rest;
  }

  /** Load the meeting's corrections (after a reconnect, another window's edit). */
  async loadEdits(sessionId: string): Promise<void> {
    const edits = await api.getLiveEdits(sessionId);
    if (this.liveSessionId !== sessionId) return;
    this.liveEdits = Object.fromEntries(edits.map((e) => [this.flagKey(e.source, e.start, e.end), e]));
  }

  /** Load the meeting's flags (after a reconnect, or opening the recording screen again). */
  async loadFlags(sessionId: string): Promise<void> {
    const flags = await api.getLiveFlags(sessionId);
    if (this.liveSessionId !== sessionId) return;
    this.liveFlags = Object.fromEntries(flags.map((f) => [this.flagKey(f.source, f.start, f.end), f]));
  }

  clearLive() {
    this.liveSessionId = null;
    this.mentionStarts = [];
    this.liveSegments = [];
    this.liveFlags = {};
    this.liveEdits = {};
    this.livePartials = {};
    this.liveStatus = '';
  }

  private applyJob(job: Job) {
    const previous = this.activeJob;
    this.activeJob = job;
    if (previous?.id === job.id && previous.status === job.status && job.status !== 'running') return;
    switch (job.status) {
      case 'queued':
        this.isProcessing = true;
        this.status = 'Queued...';
        this.error = null;
        break;
      case 'running':
        this.isProcessing = true;
        if (job.message) this.status = job.message;
        break;
      case 'completed':
        this.isProcessing = false;
        this.status = 'Transcription complete';
        this._onCompleteCallback?.(job.session_id!);
        break;
      case 'failed':
        this.isProcessing = false;
        this.error = job.error ?? 'Transcription failed';
        break;
      case 'cancelled':
        this.isProcessing = false;
        this.status = 'Cancelled';
        break;
    }
  }

  /** Reconnected while "transcribing", and nothing is running for this meeting any more:
   *  it ended while we were away (or the backend restarted). Show how it ended. */
  private async catchUp() {
    const job = this.activeJob;
    const sessionId = this.sessionId;
    try {
      if (job) {
        this.applyJob(await api.getJob(job.id));
        return;
      }
      // Still saving when we lost touch, so no job id: the meeting says whether it finished.
      if (sessionId && (await api.getSession(sessionId)).transcript.length) {
        this.isProcessing = false;
        this.status = 'Transcription complete';
        this._onCompleteCallback?.(sessionId);
        return;
      }
    } catch {
      /* unknown to a restarted backend */
    }
    if (sessionId !== this.sessionId) return;
    this.isProcessing = false;
    this.status = '';
    this.error = 'The transcription was interrupted; transcribe again to finish it';
  }

  /** Switch the view to a session, loading its stored transcript. `running`: its
   *  transcription job still going on (the view was on another meeting meanwhile), followed
   *  again so its progress shows and its transcript loads when it is done. */
  showSession(sessionId: string, segments: TranscriptSegment[], running?: Job) {
    if (sessionId === this.sessionId && this.isProcessing) return;
    const switching = sessionId !== this.sessionId;
    // A recording's live lines survive a look at another meeting; a finished one's go.
    if (switching && sessionId !== this.liveSessionId && !this.isRecordingLive()) this.clearLive();
    this.sessionId = sessionId;
    this.segments = segments;
    if (switching) {
      // The same meeting again (a refresh) keeps its speaker colours and any message shown.
      this.speakerColorMap.clear();
      this.status = '';
      this.error = null;
      this.isProcessing = false;
      this.activeJob = null;
      if (running) this.applyJob(running);
    }
    for (const seg of segments) this.getSpeakerColor(seg.speaker);
  }

  clear() {
    this.sessionId = null;
    this.clearLive();
    this.segments = [];
    this.speakerColorMap.clear();
    this.status = '';
    this.error = null;
    this.isProcessing = false;
    this.activeJob = null;
  }

  /** Called when a transcription job has been queued for `sessionId`. */
  expectJob(sessionId: string, status = 'Queued...') {
    this.sessionId = sessionId;
    this.liveStatus = '';
    this.livePartials = {};
    this.segments = [];
    this.speakerColorMap.clear();
    this.error = null;
    this.isProcessing = true;
    this.status = status;
  }

  /** Ask the backend to (re)transcribe the session's stored audio. */
  async transcribe(sessionId: string) {
    this.expectJob(sessionId);
    try {
      const job = await api.transcribeSession(sessionId);
      this.applyJob(job);
    } catch (e) {
      this.isProcessing = false;
      this.error = e instanceof Error ? e.message : 'Failed to start transcription';
    }
  }
}

export const transcriptState = new TranscriptState();
