/**
 * The workflow view's data for one confirmed order of one visit: the recorded
 * runs (`GET /api/workflow/runs`, by order and for the whole visit), the events
 * of the runs looked at (`GET /api/workflow/runs/{runId}`) and the live stream
 * (`GET /api/workflow/events`) while the view is on screen. Read-only: nothing
 * here starts, repeats or changes a workflow.
 *
 * - **Consistency.** The stream continues from the cursor of the first list
 *   read, and a reconnect from the last event received, so every event after
 *   it arrives exactly once; events are kept by `seq`, so a run's detail and
 *   its live events merge without duplicates. A summary is replaced only by a
 *   newer one (`asOf`, the event number it reflects).
 * - **Resets.** A `reset` from the stream, or a list from another history (a
 *   restarted backend), drops everything held and rebuilds from what follows;
 *   the lists are read again for totals and limits.
 * - **Lifetime.** The stream runs only while the view is acquired (its tab is
 *   shown) and the browser tab is visible; otherwise it is closed, which frees
 *   one of the visit's two stream slots. It reconnects after `timeout`, drops
 *   and server restarts with a bounded backoff, waits out `Retry-After` on the
 *   stream limits, and stops for good when the visit ended or was replaced.
 * - **Bounds.** At most MAX_RUNS runs, however they arrive (lists, live events,
 *   details), and MAX_EVENTS events per run. Past the cap the view keeps, in order:
 *   the selected and replayed runs, this order's placing confirmation and original
 *   review, the newest run of each view, the order's other runs that did work (not
 *   repeats), then the newest of the rest.
 *   Dropped runs are counted per view (`trimmed`) and remembered (bounded), so later
 *   events of one do not bring it back half-built; only its `run_completed` may, and
 *   then it competes for a place like any other run.
 */
import { ApiError, isAbortError, SAFE_MESSAGES } from "@/services/api/errors";
import type { WorkflowSource } from "@/services/api/workflow";
import {
  parseCursor,
  type WorkflowEvent,
  type WorkflowHistoryLimits,
  type WorkflowRunsPage,
  type WorkflowRunSummary,
  type WorkflowStreamMessage,
  type WorkflowTokens,
} from "@/types/workflow";

export type ViewId = "order" | "conversation";

export type LoadState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready" }
  | { status: "error"; message: string };

export type LiveStatus =
  | { status: "off" }
  | { status: "paused" }
  | { status: "connecting" }
  | { status: "live" }
  | { status: "reconnecting"; seconds: number }
  | { status: "limited"; seconds: number; scope: "session" | "global" }
  | { status: "ended"; reason: "session_ended" | "session_changed" }
  | { status: "failed"; message: string };

export type DetailState = "idle" | "loading" | "ready" | "missing" | "error";

export interface RunEntry {
  runId: string;
  summary: WorkflowRunSummary | null;
  /** The event number the summary reflects. */
  asOf: number;
  /** Ordered by seq, each once. */
  events: readonly WorkflowEvent[];
  /** Every event from the run's start is here (its detail was read, or the stream saw it start). */
  complete: boolean;
  detail: DetailState;
}

export interface OrderTotals {
  runs: number;
  durationMs: number;
  toolCalls: number;
  llmCalls: number;
  embeddingCalls: number;
  providerCalls: number;
  fallbacks: number;
  tokens: WorkflowTokens;
}

/** Runs this view dropped to stay within MAX_RUNS, by the view they belonged to. */
export interface Trimmed {
  order: number;
  conversation: number;
  other: number;
}

export interface FeedSnapshot {
  orderId: string;
  view: ViewId;
  /** The run selected in each view. */
  selected: Record<ViewId, string | null>;
  /** New runs of the shown view are selected as they start. */
  follow: boolean;
  /** Runs of the review this order was placed from, oldest first. */
  orderRuns: readonly WorkflowRunSummary[];
  /** Other order reviews of this visit (edited, cancelled or replaced). */
  otherOrderRuns: readonly WorkflowRunSummary[];
  /** Assistant turns, oldest first. */
  turns: readonly WorkflowRunSummary[];
  runs: ReadonlyMap<string, RunEntry>;
  orderTotals: OrderTotals;
  orderList: LoadState;
  sessionList: LoadState;
  /** Older runs of this visit were dropped by the backend's limits. */
  evicted: boolean;
  limits: WorkflowHistoryLimits | null;
  live: LiveStatus;
  /** How many times the view was rebuilt after a reset. */
  resets: number;
  /** Runs dropped by this view's own bound (MAX_RUNS), not by the backend. */
  trimmed: Trimmed;
}

export interface VisibilityPort {
  hidden(): boolean;
  subscribe(onChange: () => void): () => void;
}

export interface TimerPort {
  set(callback: () => void, ms: number): unknown;
  clear(handle: unknown): void;
}

export interface FeedOptions {
  source: WorkflowSource;
  sessionId: string;
  orderId: string;
  /** The visit ended (expired or reset); the page should re-check its session. */
  onSessionEnded?: () => void;
  /** The cookie now belongs to another visit; nothing of it is shown. */
  onSessionChanged?: () => void;
  visibility?: VisibilityPort;
  timers?: TimerPort;
}

export const MAX_RUNS = 200;
export const MAX_EVENTS = 400;
/** IDs of dropped runs remembered, so their later events are ignored. */
const MAX_DROPPED_IDS = 2000;
/** Delays before reconnecting after a dropped stream or a server restart. */
export const RECONNECT_DELAYS_MS = [1000, 2000, 5000, 10_000, 20_000];
const MAX_FAILURES = 6;
const MAX_LIMITED = 12;
const LIMIT_RETRY_MS = 5000;

const documentVisibility: VisibilityPort = {
  hidden: () => typeof document !== "undefined" && document.visibilityState === "hidden",
  subscribe: (onChange) => {
    if (typeof document === "undefined") return () => undefined;
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  },
};

const realTimers: TimerPort = {
  set: (callback, ms) => setTimeout(callback, ms),
  clear: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

function seqOf(cursor: string): number {
  return parseCursor(cursor)?.seq ?? 0;
}

function epochOf(cursor: string): string | null {
  return parseCursor(cursor)?.epoch ?? null;
}

function addTokens(a: WorkflowTokens, b: WorkflowTokens): WorkflowTokens {
  const sum = (x: number | null, y: number | null) => (x === null && y === null ? null : (x ?? 0) + (y ?? 0));
  return { input: sum(a.input, b.input), output: sum(a.output, b.output), reasoning: sum(a.reasoning, b.reasoning), cachedInput: sum(a.cachedInput, b.cachedInput) };
}

const NO_TOKENS: WorkflowTokens = { input: null, output: null, reasoning: null, cachedInput: null };

/** Sums the listed runs as the backend's `totals` does; a token count stays null if no run reported it. */
export function totalsOf(runs: readonly WorkflowRunSummary[]): OrderTotals {
  const out: OrderTotals = { runs: 0, durationMs: 0, toolCalls: 0, llmCalls: 0, embeddingCalls: 0, providerCalls: 0, fallbacks: 0, tokens: NO_TOKENS };
  for (const run of runs) {
    const m = run.metrics;
    out.runs++;
    out.durationMs += m.durationMs ?? 0;
    out.toolCalls += m.toolCalls;
    out.llmCalls += m.llmCalls;
    out.embeddingCalls += m.embeddingCalls;
    out.providerCalls += m.providerCalls;
    out.fallbacks += m.fallbacks;
    out.tokens = addTokens(out.tokens, m.tokens);
  }
  return out;
}

function insertEvent(events: readonly WorkflowEvent[], event: WorkflowEvent): readonly WorkflowEvent[] | null {
  const last = events[events.length - 1];
  if (!last || last.seq < event.seq) return [...events, event];
  if (events.some((candidate) => candidate.seq === event.seq)) return null;
  return [...events, event].sort((a, b) => a.seq - b.seq);
}

function safeMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return SAFE_MESSAGES.protocol;
}

class Cancelled extends Error {}

export class WorkflowFeed {
  readonly sessionId: string;
  readonly orderId: string;
  private readonly source: WorkflowSource;
  private readonly visibility: VisibilityPort;
  private readonly timers: TimerPort;
  private readonly onSessionEnded: () => void;
  private readonly onSessionChanged: () => void;

  private runs = new Map<string, RunEntry>();
  private reviewIds = new Set<string>();
  private orderRunIds = new Set<string>();
  private epoch: string | null = null;
  private cursor: string | null = null;
  private view: ViewId = "order";
  private selected: Record<ViewId, string | null> = { order: null, conversation: null };
  private follow = true;
  private orderList: LoadState = { status: "idle" };
  private sessionList: LoadState = { status: "idle" };
  private evicted = false;
  private limits: WorkflowHistoryLimits | null = null;
  private live: LiveStatus = { status: "off" };
  private resets = 0;
  /** Runs shown by a replay; kept like the selected ones. */
  private pinned: readonly string[] = [];
  private dropped = new Map<string, keyof Trimmed>();
  private trimmed: Trimmed = { order: 0, conversation: 0, other: 0 };

  private refs = 0;
  private wanted = false;
  private disposed = false;
  private stopped = false;
  private unsubscribeVisibility: (() => void) | null = null;
  /** Bumped whenever the stream must stop; a loop with an older token exits. */
  private streamToken = 0;
  private streaming = false;
  private streamAbort: AbortController | null = null;
  private wake: (() => void) | null = null;
  /** Bumped when reads in flight must be dropped (pause, reset, dispose). */
  private readToken = 0;
  private readAborts = new Set<AbortController>();
  private detailReads = new Map<string, Promise<void>>();

  private readonly listeners = new Set<() => void>();
  private snapshot: FeedSnapshot;
  private scheduled = false;

  constructor(options: FeedOptions) {
    this.source = options.source;
    this.sessionId = options.sessionId;
    this.orderId = options.orderId;
    this.visibility = options.visibility ?? documentVisibility;
    this.timers = options.timers ?? realTimers;
    this.onSessionEnded = options.onSessionEnded ?? (() => undefined);
    this.onSessionChanged = options.onSessionChanged ?? (() => undefined);
    this.snapshot = this.build();
  }

  // React external store

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): FeedSnapshot => this.snapshot;

  /** The current entry of a run (not waiting for the next snapshot). */
  entry(runId: string): RunEntry | undefined {
    return this.runs.get(runId);
  }

  // Lifetime

  /** The view is on screen. Safe to call repeatedly (Strict Mode, Activity). */
  acquire(): void {
    if (this.disposed) return;
    this.refs++;
    if (this.refs === 1) {
      this.wanted = true;
      this.resume();
    }
  }

  /** The view left the screen; the stream closes unless it is acquired again at once. */
  release(): void {
    if (this.refs === 0) return;
    this.refs--;
    queueMicrotask(() => {
      if (this.refs === 0 && this.wanted) {
        this.wanted = false;
        this.pause();
      }
    });
  }

  /** Stops everything for good (the visit or order changed). */
  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.wanted = false;
    this.pause();
    this.listeners.clear();
  }

  get isDisposed(): boolean {
    return this.disposed;
  }

  /** Reads again what failed and restarts live updates. */
  retry(): void {
    if (this.disposed || this.stopped) return;
    if (this.orderList.status === "error") this.orderList = { status: "idle" };
    if (this.sessionList.status === "error") this.sessionList = { status: "idle" };
    for (const entry of this.runs.values()) if (entry.detail === "error") this.patch(entry.runId, { detail: "idle" });
    if (this.live.status === "failed") this.live = { status: "off" };
    this.changed();
    if (this.wanted) this.resume();
  }

  // Selection

  setView(view: ViewId): void {
    if (this.view === view) return;
    this.view = view;
    if (this.selected[view] === null) this.selected[view] = this.defaultSelection(view);
    this.changed();
  }

  /** Selects a run of the shown view; following stays on only for the newest run. */
  select(runId: string): void {
    const ids = this.idsOf(this.view);
    if (!ids.includes(runId)) return;
    this.selected[this.view] = runId;
    this.follow = ids[ids.length - 1] === runId;
    this.changed();
  }

  setFollow(follow: boolean): void {
    this.follow = follow;
    if (follow) {
      const ids = this.idsOf(this.view);
      if (ids.length > 0) this.selected[this.view] = ids[ids.length - 1];
    }
    this.changed();
  }

  /** The runs a replay shows: kept past the cap as long as possible (selected runs come first). */
  setReplayRuns(runIds: readonly string[]): void {
    this.pinned = [...runIds];
  }

  /** Reads a run's recorded events unless all of them are already here. */
  ensureDetail(runId: string): void {
    const entry = this.runs.get(runId);
    // Only once per run: a failed read waits for retry(), a dropped run stays missing.
    if (this.disposed || this.stopped || !this.wanted || !entry || entry.complete || entry.detail !== "idle") return;
    void this.loadDetail(runId);
  }

  /**
   * Reads the events of `runIds` that are not all here yet (for a replay of
   * several runs); resolves once each is complete or could not be read.
   */
  async loadRuns(runIds: readonly string[]): Promise<void> {
    if (this.disposed || this.stopped || !this.wanted) return;
    await Promise.all(
      runIds.map((runId) => {
        const entry = this.runs.get(runId);
        if (!entry || entry.complete || entry.detail === "missing") return undefined;
        const pending = this.detailReads.get(runId);
        if (pending) return pending;
        return this.loadDetail(runId);
      }),
    );
  }

  // Internals: reads

  private resume(): void {
    if (this.disposed || this.stopped) return;
    this.unsubscribeVisibility ??= this.visibility.subscribe(() => this.onVisibility());
    if (this.orderList.status === "idle") void this.loadList("order");
    if (this.sessionList.status === "idle") void this.loadList("session");
    const shown = this.selected[this.view];
    if (shown) this.ensureDetail(shown);
    this.startStream();
  }

  private pause(): void {
    this.unsubscribeVisibility?.();
    this.unsubscribeVisibility = null;
    this.stopStream();
    this.readToken++;
    for (const controller of this.readAborts) controller.abort();
    this.readAborts.clear();
    this.detailReads.clear();
    // Reads cut short are read again next time.
    if (this.orderList.status === "loading") this.orderList = { status: "idle" };
    if (this.sessionList.status === "loading") this.sessionList = { status: "idle" };
    for (const entry of this.runs.values()) if (entry.detail === "loading") this.runs.set(entry.runId, { ...entry, detail: "idle" });
    if (!this.stopped && this.live.status !== "failed") this.live = { status: "off" };
    this.changed();
  }

  private onVisibility(): void {
    if (!this.wanted || this.disposed) return;
    if (this.visibility.hidden()) {
      this.stopStream();
      if (!this.stopped && this.live.status !== "failed") this.live = { status: "paused" };
      this.changed();
    } else this.startStream();
  }

  private readController(): { token: number; controller: AbortController } {
    const controller = new AbortController();
    this.readAborts.add(controller);
    return { token: this.readToken, controller };
  }

  private async loadList(which: "order" | "session"): Promise<void> {
    const { token, controller } = this.readController();
    this.setList(which, { status: "loading" });
    try {
      const page = await this.source.listRuns(which === "order" ? { orderId: this.orderId } : {}, { sessionId: this.sessionId, signal: controller.signal });
      if (token !== this.readToken || this.disposed) return;
      this.applyList(which, page);
    } catch (error) {
      if (token !== this.readToken || this.disposed) return;
      if (isAbortError(error)) {
        this.setList(which, { status: "idle" });
        return;
      }
      if (this.handleSessionError(error)) return;
      this.setList(which, { status: "error", message: safeMessage(error) });
    } finally {
      this.readAborts.delete(controller);
    }
  }

  private applyList(which: "order" | "session", page: WorkflowRunsPage): void {
    const epoch = epochOf(page.cursor);
    if (this.epoch !== null && epoch !== this.epoch) {
      // Another history (the backend restarted): what is held belongs to the old one.
      this.clear();
      this.cursor = null;
      this.restartStream();
    }
    this.epoch = epoch;
    if (this.cursor === null) this.cursor = page.cursor;
    const asOf = seqOf(page.cursor);
    if (which === "order") {
      this.orderRunIds = new Set(page.runs.map((run) => run.runId));
      for (const run of page.runs) if (run.correlation.reviewId) this.reviewIds.add(run.correlation.reviewId);
    }
    // A run this view dropped stays dropped; the rest compete for the places left.
    for (const run of page.runs) if (!this.dropped.has(run.runId)) this.upsertSummary(run, asOf);
    this.bound();
    this.evicted = page.evicted;
    this.limits = page.limits;
    this.setList(which, { status: "ready" });
    for (const view of ["order", "conversation"] as const) {
      if (this.selected[view] === null || !this.idsOf(view).includes(this.selected[view])) this.selected[view] = this.defaultSelection(view);
    }
    this.changed();
    this.startStream();
  }

  private loadDetail(runId: string): Promise<void> {
    const pending = this.detailReads.get(runId);
    if (pending) return pending;
    const read = this.readDetail(runId).finally(() => {
      if (this.detailReads.get(runId) === read) this.detailReads.delete(runId);
    });
    this.detailReads.set(runId, read);
    return read;
  }

  private async readDetail(runId: string): Promise<void> {
    const entry = this.runs.get(runId);
    if (!entry) return;
    const { token, controller } = this.readController();
    this.patch(runId, { detail: "loading" });
    try {
      const record = await this.source.getRun(runId, { sessionId: this.sessionId, signal: controller.signal });
      if (token !== this.readToken || this.disposed) return;
      const current = this.runs.get(runId);
      if (!current) return;
      const epochs = new Set(record.events.map((event) => epochOf(event.cursor)));
      if (this.epoch !== null && [...epochs].some((epoch) => epoch !== this.epoch)) {
        // Read across a reset: drop it; the stream rebuilds the view.
        this.patch(runId, { detail: "idle" });
        return;
      }
      let events = current.events;
      for (const event of record.events) events = insertEvent(events, event) ?? events;
      const last = record.events[record.events.length - 1];
      this.runs.set(runId, { ...current, events: events.slice(0, MAX_EVENTS), complete: true, detail: "ready" });
      this.upsertSummary(record.run, last ? last.seq : current.asOf);
      this.bound();
      this.changed();
    } catch (error) {
      if (token !== this.readToken || this.disposed) return;
      if (isAbortError(error)) {
        this.patch(runId, { detail: "idle" });
        return;
      }
      if (this.handleSessionError(error)) return;
      const gone = error instanceof ApiError && error.code === "workflow_run_not_found";
      this.patch(runId, { detail: gone ? "missing" : "error" });
    } finally {
      this.readAborts.delete(controller);
    }
  }

  // Internals: the live stream

  private startStream(): void {
    if (this.streaming || !this.wanted || this.disposed || this.stopped || this.cursor === null) return;
    if (this.live.status === "failed") return;
    if (this.visibility.hidden()) {
      this.live = { status: "paused" };
      this.changed();
      return;
    }
    this.streaming = true;
    const token = ++this.streamToken;
    void this.streamLoop(token).finally(() => {
      if (token === this.streamToken) this.streaming = false;
    });
  }

  private stopStream(): void {
    this.streamToken++;
    this.streaming = false;
    this.streamAbort?.abort();
    this.streamAbort = null;
    this.wake?.();
  }

  private restartStream(): void {
    const was = this.streaming;
    this.stopStream();
    if (was) this.startStream();
  }

  private sleep(ms: number, token: number): Promise<void> {
    return new Promise((resolve, reject) => {
      const handle = this.timers.set(() => {
        this.wake = null;
        resolve();
      }, ms);
      this.wake = () => {
        this.timers.clear(handle);
        this.wake = null;
        reject(new Cancelled());
      };
      if (token !== this.streamToken) this.wake();
    });
  }

  private async streamLoop(token: number): Promise<void> {
    let failures = 0;
    let limited = 0;
    let connected = false;
    while (token === this.streamToken) {
      const controller = new AbortController();
      this.streamAbort = controller;
      this.setLive(connected || failures > 0 ? { status: "reconnecting", seconds: 0 } : { status: "connecting" });
      let delay = 0;
      try {
        let end: WorkflowStreamMessage | null = null;
        for await (const message of this.source.stream({ sessionId: this.sessionId, after: this.cursor, signal: controller.signal })) {
          if (token !== this.streamToken) return;
          if (message.type === "ready") {
            connected = true;
            failures = 0;
            limited = 0;
            this.setLive({ status: "live" });
            continue;
          }
          if (message.type === "end") {
            end = message;
            break;
          }
          this.onMessage(message);
        }
        if (token !== this.streamToken) return;
        const reason = end?.type === "end" ? end.reason : "timeout";
        if (reason === "session_ended") {
          this.stop({ status: "ended", reason: "session_ended" });
          this.onSessionEnded();
          return;
        }
        if (reason === "shutdown") {
          delay = RECONNECT_DELAYS_MS[Math.min(failures, RECONNECT_DELAYS_MS.length - 1)];
          failures++;
        }
        // timeout and evicted: reconnect at once (an evicted history answers with a reset).
      } catch (error) {
        if (token !== this.streamToken || isAbortError(error)) return;
        if (this.handleSessionError(error)) return;
        if (error instanceof ApiError && (error.code === "workflow_stream_limit" || error.code === "workflow_stream_busy")) {
          limited++;
          if (limited > MAX_LIMITED) {
            this.setLive({ status: "failed", message: "Live updates are not available right now." });
            return;
          }
          delay = Math.max(LIMIT_RETRY_MS, (error.retryAfterSeconds ?? 0) * 1000);
          this.setLive({ status: "limited", seconds: Math.round(delay / 1000), scope: error.code === "workflow_stream_limit" ? "session" : "global" });
        } else if (error instanceof ApiError && error.code === "validation_error") {
          // The cursor was refused: start from everything held (merged by seq).
          this.cursor = null;
          failures++;
        } else if (error instanceof ApiError && (error.retryable || error.kind === "network" || error.kind === "timeout")) {
          delay = RECONNECT_DELAYS_MS[Math.min(failures, RECONNECT_DELAYS_MS.length - 1)];
          failures++;
          this.setLive({ status: "reconnecting", seconds: Math.round(delay / 1000) });
        } else {
          this.setLive({ status: "failed", message: safeMessage(error) });
          return;
        }
        if (failures >= MAX_FAILURES) {
          this.setLive({ status: "failed", message: "Live updates stopped after several failed attempts." });
          return;
        }
      } finally {
        if (this.streamAbort === controller) this.streamAbort = null;
      }
      if (delay > 0) {
        try {
          await this.sleep(delay, token);
        } catch {
          return;
        }
      }
    }
  }

  private onMessage(message: Exclude<WorkflowStreamMessage, { type: "ready" } | { type: "end" }>): void {
    if (message.type === "reset") {
      this.clear();
      this.resets++;
      // Totals, limits and the order's reviews are read again; events keep arriving meanwhile.
      this.orderList = { status: "idle" };
      this.sessionList = { status: "idle" };
      void this.loadList("order");
      void this.loadList("session");
      this.changed();
      return;
    }
    this.applyEvent(message.event);
  }

  private applyEvent(event: WorkflowEvent): void {
    const epoch = epochOf(event.cursor);
    if (this.epoch !== null && epoch !== this.epoch) this.clear();
    this.epoch = epoch;
    this.cursor = event.cursor;
    const wasDropped = this.dropped.get(event.runId);
    if (wasDropped !== undefined) {
      // Dropped by the bound: only its end may bring it back (it may now be this order's placing run).
      if (event.type !== "run_completed") return;
      this.dropped.delete(event.runId);
      this.trimmed = { ...this.trimmed, [wasDropped]: this.trimmed[wasDropped] - 1 };
    }
    const entry = this.runs.get(event.runId) ?? { runId: event.runId, summary: null, asOf: 0, events: [], complete: false, detail: "idle" as DetailState };
    let events = entry.events;
    if (events.length < MAX_EVENTS - 1 || event.type === "run_completed") events = insertEvent(events, event) ?? events;
    const complete = entry.complete || events[0]?.type === "run_started";
    this.runs.set(event.runId, { ...entry, events, complete });
    if (event.type === "run_started" || event.type === "run_completed") {
      const isNew = !entry.summary;
      this.upsertSummary(event.run, event.seq);
      if (event.type === "run_started" && isNew) {
        const view = this.viewOf(event.run);
        if (view && (this.follow || this.selected[view] === null)) this.selected[view] = event.runId;
      }
    }
    this.bound();
    this.changed();
  }

  private upsertSummary(run: WorkflowRunSummary, asOf: number): void {
    const entry = this.runs.get(run.runId);
    if (run.correlation.orderId === this.orderId && run.correlation.reviewId) this.reviewIds.add(run.correlation.reviewId);
    if (!entry) {
      this.runs.set(run.runId, { runId: run.runId, summary: run, asOf, events: [], complete: false, detail: "idle" });
      return;
    }
    if (entry.summary && entry.asOf > asOf) return;
    this.runs.set(run.runId, { ...entry, summary: run, asOf });
  }

  private patch(runId: string, patch: Partial<RunEntry>): void {
    const entry = this.runs.get(runId);
    if (!entry) return;
    this.runs.set(runId, { ...entry, ...patch });
    this.changed();
  }

  /** Drops what is held (a reset or another history). Reads in flight are dropped too. */
  private clear(): void {
    this.runs = new Map();
    this.reviewIds = new Set();
    this.orderRunIds = new Set();
    this.epoch = null;
    this.readToken++;
    for (const controller of this.readAborts) controller.abort();
    this.readAborts.clear();
    this.detailReads.clear();
    // Another history: what was dropped from the old one says nothing about the new one.
    this.dropped = new Map();
    this.trimmed = { order: 0, conversation: 0, other: 0 };
    // The selection is kept: a run still held after the rebuild stays selected.
  }

  /** Keeps at most MAX_RUNS runs, whatever they are (also all of one order, or all running). */
  private bound(): void {
    if (this.runs.size <= MAX_RUNS) return;
    const keep = new Set<string>();
    const take = (runIds: Iterable<string | null>) => {
      for (const runId of runIds) {
        if (keep.size >= MAX_RUNS) return;
        if (runId !== null && this.runs.has(runId)) keep.add(runId);
      }
    };
    const entries = [...this.runs.values()];
    const index = new Map(entries.map((entry, position) => [entry.runId, position]));
    const started = (entry: RunEntry) => entry.summary?.startedAt ?? entry.events[0]?.at ?? 0;
    const newestFirst = entries.sort(
      (a, b) => started(b) - started(a) || (b.events[0]?.seq ?? 0) - (a.events[0]?.seq ?? 0) || index.get(b.runId)! - index.get(a.runId)!,
    );
    const order = newestFirst.filter((entry) => this.inOrder(entry.summary));
    const oldestFirst = [...order].reverse();
    const did = (entry: RunEntry) => !entry.summary!.replayed;
    // 1. What the guest is looking at: the selected runs and the runs a replay shows.
    take([this.selected.order, this.selected.conversation, ...this.pinned]);
    // 2. The run that placed this order (the first confirmation that did work, as the
    //    default selection) and the review it started from.
    const placing = oldestFirst.find((entry) => entry.summary!.kind === "order_confirm" && did(entry) && entry.summary!.correlation.orderId === this.orderId);
    const review = oldestFirst.find((entry) => entry.summary!.kind === "order_review" && did(entry));
    take([placing?.runId ?? null, review?.runId ?? null]);
    // 3. The newest run of each view, 4. this order's other runs that did work, newest
    //    first, then 5. the newest of everything else.
    take([order[0]?.runId ?? null, newestFirst.find((entry) => entry.summary?.kind === "assistant_turn")?.runId ?? null]);
    take(order.filter(did).map((entry) => entry.runId));
    take(newestFirst.map((entry) => entry.runId));
    for (const entry of newestFirst) {
      if (keep.has(entry.runId)) continue;
      this.runs.delete(entry.runId);
      const view: keyof Trimmed = entry.summary ? (this.viewOf(entry.summary) ?? "other") : "other";
      this.trimmed = { ...this.trimmed, [view]: this.trimmed[view] + 1 };
      this.dropped.set(entry.runId, view);
      if (this.dropped.size > MAX_DROPPED_IDS) this.dropped.delete(this.dropped.keys().next().value!);
    }
  }

  private stop(live: LiveStatus): void {
    this.stopped = true;
    this.setLive(live);
    this.stopStream();
  }

  /** True when the error ended the view (the visit is gone or changed). */
  private handleSessionError(error: unknown): boolean {
    if (!(error instanceof ApiError)) return false;
    if (error.code === "session_changed") {
      this.clear();
      this.stop({ status: "ended", reason: "session_changed" });
      this.onSessionChanged();
      return true;
    }
    if (error.sessionLost) {
      this.stop({ status: "ended", reason: "session_ended" });
      this.onSessionEnded();
      return true;
    }
    return false;
  }

  // Internals: views

  private inOrder(run: WorkflowRunSummary | null): boolean {
    if (!run) return false;
    if (this.orderRunIds.has(run.runId) || run.correlation.orderId === this.orderId) return true;
    return run.kind !== "assistant_turn" && run.correlation.reviewId !== null && this.reviewIds.has(run.correlation.reviewId);
  }

  private viewOf(run: WorkflowRunSummary): ViewId | null {
    if (run.kind === "assistant_turn") return "conversation";
    return this.inOrder(run) ? "order" : null;
  }

  private summaries(): WorkflowRunSummary[] {
    const out: WorkflowRunSummary[] = [];
    for (const entry of this.runs.values()) if (entry.summary) out.push(entry.summary);
    return out.sort((a, b) => a.startedAt - b.startedAt || (this.runs.get(a.runId)!.events[0]?.seq ?? 0) - (this.runs.get(b.runId)!.events[0]?.seq ?? 0));
  }

  private idsOf(view: ViewId): string[] {
    const all = this.summaries();
    return (view === "order" ? all.filter((run) => this.inOrder(run)) : all.filter((run) => run.kind === "assistant_turn")).map((run) => run.runId);
  }

  private defaultSelection(view: ViewId): string | null {
    const all = this.summaries();
    if (view === "conversation") {
      const turns = all.filter((run) => run.kind === "assistant_turn");
      return turns[turns.length - 1]?.runId ?? null;
    }
    const order = all.filter((run) => this.inOrder(run));
    // The confirmation that placed this order, else the newest run of its review.
    const placing = order.find((run) => run.kind === "order_confirm" && !run.replayed && run.correlation.orderId === this.orderId);
    return placing?.runId ?? order[order.length - 1]?.runId ?? null;
  }

  private setList(which: "order" | "session", state: LoadState): void {
    if (which === "order") this.orderList = state;
    else this.sessionList = state;
    this.changed();
  }

  private setLive(live: LiveStatus): void {
    if (this.stopped && live.status !== "ended") return;
    this.live = live;
    this.changed();
  }

  private build(): FeedSnapshot {
    const all = this.summaries();
    const orderRuns = all.filter((run) => this.inOrder(run));
    return {
      orderId: this.orderId,
      view: this.view,
      selected: { ...this.selected },
      follow: this.follow,
      orderRuns,
      otherOrderRuns: all.filter((run) => run.kind !== "assistant_turn" && !this.inOrder(run)),
      turns: all.filter((run) => run.kind === "assistant_turn"),
      runs: new Map(this.runs),
      orderTotals: totalsOf(orderRuns),
      orderList: this.orderList,
      sessionList: this.sessionList,
      evicted: this.evicted,
      limits: this.limits,
      live: this.live,
      resets: this.resets,
      trimmed: this.trimmed,
    };
  }

  /** Coalesces the changes of one task into one snapshot, published in a microtask. */
  private changed(): void {
    if (this.scheduled) return;
    this.scheduled = true;
    queueMicrotask(() => {
      this.scheduled = false;
      if (this.disposed && this.listeners.size === 0) return;
      // Every snapshot is within the cap, whichever path added runs.
      this.bound();
      this.snapshot = this.build();
      // The shown run is read (once) when its events are not all here yet.
      const shown = this.selected[this.view];
      if (shown) this.ensureDetail(shown);
      for (const listener of this.listeners) listener();
    });
  }
}
