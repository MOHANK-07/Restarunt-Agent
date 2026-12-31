import { describe, expect, it, vi } from "vitest";
import { abortError, ApiError, localError } from "@/services/api/errors";
import {
  EPOCH,
  ORDER_ID,
  runId,
  SESSION,
  toEvents,
  toSummary,
  wireConfirmRun,
  wireDecisionRun,
  wirePage,
  wireReplayRun,
  wireReviewRun,
  wireTurn,
} from "@/services/api/testing/workflowFixtures";
import { decode } from "@/services/api/decode";
import type { RunFilter, StreamOptions, WorkflowSource } from "@/services/api/workflow";
import type { WorkflowEvent, WorkflowRunRecord, WorkflowRunsPage, WorkflowStreamMessage } from "@/types/workflow";
import { MAX_RUNS, WorkflowFeed, type TimerPort, type VisibilityPort } from "./feed";
import { runSummary } from "@/services/api/workflow";

const REVIEW = runId("review");
const DECISION = runId("decision");
const CONFIRM = runId("confirm");
const REPEAT = runId("repeat");
const TURN = runId("turn-1");
const TURN2 = runId("turn-2");

const review = wireReviewRun(REVIEW, 41);
const decision = wireDecisionRun(DECISION, 56);
const confirm = wireConfirmRun(CONFIRM, 92);
const repeat = wireReplayRun(REPEAT, 99, CONFIRM);
const turn = wireTurn(TURN, 1);

function page(runs: unknown[], seq: number, overrides: Record<string, unknown> = {}): WorkflowRunsPage {
  const wire = wirePage(runs, seq, overrides) as ReturnType<typeof wirePage> & { runs: unknown[] };
  return { ...(wire as unknown as WorkflowRunsPage), runs: wire.runs.map((run) => decode(runSummary, run)) };
}

/** A stream the test feeds message by message. */
class Channel {
  private queue: (WorkflowStreamMessage | { error: unknown } | { done: true })[] = [];
  private notify: (() => void) | null = null;
  readonly options: StreamOptions;
  constructor(options: StreamOptions) {
    this.options = options;
  }
  push(...messages: WorkflowStreamMessage[]) {
    this.queue.push(...messages);
    this.notify?.();
  }
  events(events: WorkflowEvent[]) {
    this.push(...events.map((event): WorkflowStreamMessage => ({ type: "event", event })));
  }
  ready(seq: number, epoch = EPOCH) {
    this.push({ type: "ready", sessionId: SESSION, cursor: `${epoch}-${seq}`, streamSeconds: 300, heartbeatSeconds: 15 });
  }
  fail(error: unknown) {
    this.queue.push({ error });
    this.notify?.();
  }
  close() {
    this.queue.push({ done: true });
    this.notify?.();
  }
  get aborted() {
    return this.options.signal.aborted;
  }
  async *run(): AsyncGenerator<WorkflowStreamMessage> {
    const signal = this.options.signal;
    while (true) {
      if (signal.aborted) throw abortError();
      const next = this.queue.shift();
      if (!next) {
        await new Promise<void>((resolve, reject) => {
          this.notify = resolve;
          signal.addEventListener("abort", () => reject(abortError()), { once: true });
        });
        this.notify = null;
        continue;
      }
      if ("error" in next) throw next.error;
      if ("done" in next) return;
      yield next;
    }
  }
}

interface Pending<T> {
  resolve: (value: T) => void;
  reject: (error: unknown) => void;
  signal: AbortSignal | undefined;
}

function fakeSource() {
  const lists: (Pending<WorkflowRunsPage> & { filter: RunFilter })[] = [];
  const details: (Pending<WorkflowRunRecord> & { runId: string })[] = [];
  const streams: Channel[] = [];
  const source: WorkflowSource = {
    listRuns: (filter, options) => new Promise((resolve, reject) => lists.push({ filter, resolve, reject, signal: options.signal })),
    getRun: (id, options) => new Promise((resolve, reject) => details.push({ runId: id, resolve, reject, signal: options.signal })),
    stream: (options) => {
      const channel = new Channel(options);
      streams.push(channel);
      return channel.run();
    },
  };
  const list = (which: "order" | "session") => {
    const found = lists.filter((call) => (which === "order" ? call.filter.orderId === ORDER_ID : call.filter.orderId === undefined));
    return found[found.length - 1];
  };
  return { source, lists, details, streams, list, stream: () => streams[streams.length - 1] };
}

function fakeTimers() {
  let next = 1;
  const pending = new Map<number, { callback: () => void; ms: number }>();
  const port: TimerPort = {
    set: (callback, ms) => {
      const id = next++;
      pending.set(id, { callback, ms });
      return id;
    },
    clear: (handle) => pending.delete(handle as number),
  };
  return {
    port,
    delays: () => [...pending.values()].map((timer) => timer.ms),
    runAll: () => {
      const due = [...pending.entries()];
      pending.clear();
      for (const [, timer] of due) timer.callback();
    },
  };
}

function fakeVisibility() {
  let hidden = false;
  const listeners = new Set<() => void>();
  const port: VisibilityPort = { hidden: () => hidden, subscribe: (fn) => (listeners.add(fn), () => listeners.delete(fn)) };
  return {
    port,
    set(value: boolean) {
      hidden = value;
      for (const listener of listeners) listener();
    },
  };
}

const flush = async () => {
  for (let i = 0; i < 6; i++) await new Promise((resolve) => setTimeout(resolve, 0));
};

const record = (run: { summary: unknown; events: unknown[] }): WorkflowRunRecord => ({ run: toSummary(run.summary), events: toEvents(run.events) });

async function setup(options: { onSessionEnded?: () => void; onSessionChanged?: () => void } = {}) {
  const fake = fakeSource();
  const timers = fakeTimers();
  const visibility = fakeVisibility();
  const feed = new WorkflowFeed({ source: fake.source, sessionId: SESSION, orderId: ORDER_ID, timers: timers.port, visibility: visibility.port, ...options });
  return { fake, timers, visibility, feed };
}

/** Acquired, both lists read at cursor 101, the stream connected. */
async function started(options: Parameters<typeof setup>[0] = {}) {
  const ctx = await setup(options);
  ctx.feed.acquire();
  await flush();
  ctx.fake.list("order").resolve(page([review.summary, decision.summary, confirm.summary, repeat.summary], 101));
  ctx.fake.list("session").resolve(page([turn.summary, review.summary, decision.summary, confirm.summary, repeat.summary], 101));
  await flush();
  ctx.fake.stream().ready(101);
  await flush();
  return ctx;
}

describe("workflow feed", () => {
  it("reads the order's runs and the visit's, selects the confirmation that placed the order and follows live from the list's cursor", async () => {
    const { fake, feed } = await started();
    expect(fake.lists.map((call) => call.filter)).toEqual([{ orderId: ORDER_ID }, {}]);
    expect(fake.streams).toHaveLength(1);
    expect(fake.stream().options.after).toBe(`${EPOCH}-101`);
    const snap = feed.getSnapshot();
    expect(snap.live.status).toBe("live");
    expect(snap.orderRuns.map((run) => run.runId)).toEqual([REVIEW, DECISION, CONFIRM, REPEAT]);
    expect(snap.turns.map((run) => run.runId)).toEqual([TURN]);
    expect(snap.selected).toEqual({ order: CONFIRM, conversation: TURN });
    expect(snap.orderTotals).toMatchObject({ runs: 4, durationMs: 11 + 10 + 15 + 2, llmCalls: 0, tokens: { input: null, output: null } });
    // The selected run's events are read once.
    expect(fake.details.map((call) => call.runId)).toEqual([CONFIRM]);
  });

  it("merges a run's recorded events with its live events by seq, each once", async () => {
    const { fake, feed } = await started();
    const events = toEvents(confirm.events);
    fake.stream().events(events.slice(4));
    await flush();
    fake.details[0].resolve({ run: toSummary(confirm.summary), events });
    await flush();
    fake.stream().events(events.slice(5));
    await flush();
    const entry = feed.getSnapshot().runs.get(CONFIRM)!;
    expect(entry.events.map((event) => event.seq)).toEqual([92, 93, 94, 95, 96, 97, 98]);
    expect(entry).toMatchObject({ complete: true, detail: "ready" });
  });

  it("adds a new turn live, selects it while following, and only replaces a summary with a newer one", async () => {
    const { fake, feed } = await started();
    feed.setView("conversation");
    const next = wireTurn(TURN2, 102);
    const events = toEvents(next.events);
    fake.stream().events(events.slice(0, 5));
    await flush();
    let snap = feed.getSnapshot();
    expect(snap.turns.map((run) => run.runId)).toEqual([TURN, TURN2]);
    expect(snap.selected.conversation).toBe(TURN2);
    expect(snap.runs.get(TURN2)).toMatchObject({ complete: true, summary: { status: "running" } });
    // Its own start came live, so its detail is not read.
    expect(fake.details.some((call) => call.runId === TURN2)).toBe(false);
    fake.stream().events(events.slice(5));
    await flush();
    expect(feed.getSnapshot().runs.get(TURN2)!.summary!.status).toBe("completed");
    // A list read before the run ended does not undo it.
    feed.retry();
    (feed as unknown as { applyList: (which: string, page: WorkflowRunsPage) => void }).applyList("session", page([{ ...next.summary, status: "running", endedAt: null, metrics: { ...next.summary.metrics, durationMs: null } }], 103));
    await flush();
    snap = feed.getSnapshot();
    expect(snap.runs.get(TURN2)!.summary!.status).toBe("completed");
    // Selecting an older turn stops following; a newer turn then does not move the selection.
    feed.select(TURN);
    await flush();
    expect(feed.getSnapshot().follow).toBe(false);
    fake.stream().events(toEvents(wireTurn(runId("turn-3"), 120).events.slice(0, 1)));
    await flush();
    expect(feed.getSnapshot().selected.conversation).toBe(TURN);
    feed.setFollow(true);
    await flush();
    expect(feed.getSnapshot().selected.conversation).toBe(runId("turn-3"));
  });

  it("reconnects after the stream's timeout from the last event received, at once", async () => {
    const { fake, feed } = await started();
    fake.stream().events(toEvents(wireTurn(TURN2, 102).events.slice(0, 3)));
    fake.stream().push({ type: "end", reason: "timeout" });
    await flush();
    expect(fake.streams).toHaveLength(2);
    expect(fake.stream().options.after).toBe(`${EPOCH}-104`);
    expect(feed.getSnapshot().live.status).toBe("reconnecting");
    fake.stream().ready(104);
    await flush();
    expect(feed.getSnapshot().live.status).toBe("live");
  });

  it("backs off after a dropped stream and gives up after repeated failures", async () => {
    const { fake, feed, timers } = await started();
    const dropped = () => new ApiError({ kind: "network", code: "stream_interrupted", message: "dropped", retryable: true });
    fake.stream().fail(dropped());
    await flush();
    expect(feed.getSnapshot().live).toEqual({ status: "reconnecting", seconds: 1 });
    expect(timers.delays()).toEqual([1000]);
    timers.runAll();
    await flush();
    expect(fake.streams).toHaveLength(2);
    expect(fake.stream().options.after).toBe(`${EPOCH}-101`);
    for (let attempt = 0; attempt < 5; attempt++) {
      fake.stream().fail(dropped());
      await flush();
      timers.runAll();
      await flush();
    }
    expect(feed.getSnapshot().live.status).toBe("failed");
    const count = fake.streams.length;
    timers.runAll();
    await flush();
    expect(fake.streams).toHaveLength(count);
    // Retry starts again.
    feed.retry();
    await flush();
    expect(fake.streams).toHaveLength(count + 1);
  });

  it("waits out the stream limit's Retry-After", async () => {
    const { fake, feed, timers } = await started();
    fake.stream().fail(new ApiError({ kind: "http", code: "workflow_stream_limit", message: "limit", status: 429, retryAfterSeconds: 5 }));
    await flush();
    expect(feed.getSnapshot().live).toEqual({ status: "limited", seconds: 5, scope: "session" });
    expect(timers.delays()).toEqual([5000]);
    timers.runAll();
    await flush();
    expect(fake.streams).toHaveLength(2);
  });

  it("rebuilds after a reset: drops what is held, reads the lists again and keeps what still exists selected", async () => {
    const { fake, feed } = await started();
    fake.stream().push({ type: "reset", reason: "evicted" });
    await flush();
    let snap = feed.getSnapshot();
    expect(snap.resets).toBe(1);
    expect(snap.runs.size).toBe(0);
    expect(fake.lists).toHaveLength(4);
    fake.stream().events(toEvents(confirm.events));
    fake.list("order").resolve(page([confirm.summary], 110));
    fake.list("session").resolve(page([confirm.summary], 110));
    await flush();
    snap = feed.getSnapshot();
    expect(snap.orderRuns.map((run) => run.runId)).toEqual([CONFIRM]);
    expect(snap.selected.order).toBe(CONFIRM);
    expect(snap.runs.get(CONFIRM)!.complete).toBe(true);
  });

  it("drops everything held when a list comes from another history (a restarted backend)", async () => {
    const { fake, feed } = await started();
    feed.retry();
    (feed as unknown as { applyList: (which: string, page: WorkflowRunsPage) => void }).applyList("session", page([turn.summary], 4, { cursor: "aaaaaaaa-4" }));
    await flush();
    const snap = feed.getSnapshot();
    expect([...snap.runs.keys()]).toEqual([TURN]);
    expect(snap.orderRuns).toEqual([]);
    expect(fake.stream().options.after).toBe("aaaaaaaa-4");
  });

  it("stops for good when the visit ended, and asks the page to check its session", async () => {
    const ended = vi.fn();
    const { fake, feed, timers } = await started({ onSessionEnded: ended });
    fake.stream().push({ type: "end", reason: "session_ended" });
    await flush();
    expect(feed.getSnapshot().live).toEqual({ status: "ended", reason: "session_ended" });
    expect(ended).toHaveBeenCalledTimes(1);
    timers.runAll();
    feed.retry();
    feed.release();
    feed.acquire();
    await flush();
    expect(fake.streams).toHaveLength(1);
  });

  it("shows nothing of another visit: a list for another session ends the view", async () => {
    const changed = vi.fn();
    const { fake, feed } = await setup({ onSessionChanged: changed });
    feed.acquire();
    await flush();
    fake.list("order").reject(localError("session_changed", "Your visit was restarted."));
    fake.list("session").resolve(page([turn.summary], 5));
    await flush();
    const snap = feed.getSnapshot();
    expect(snap.live).toEqual({ status: "ended", reason: "session_changed" });
    expect(snap.runs.size).toBe(0);
    expect(changed).toHaveBeenCalledTimes(1);
    expect(fake.streams).toHaveLength(0);
  });

  it("a lost session (401) ends the view without retrying", async () => {
    const ended = vi.fn();
    const { fake, feed, timers } = await started({ onSessionEnded: ended });
    fake.stream().fail(new ApiError({ kind: "http", code: "session_expired", message: "expired", status: 401 }));
    await flush();
    timers.runAll();
    await flush();
    expect(feed.getSnapshot().live).toEqual({ status: "ended", reason: "session_ended" });
    expect(ended).toHaveBeenCalledTimes(1);
    expect(fake.streams).toHaveLength(1);
  });

  it("closes the stream while the browser tab is hidden and continues from the last event when visible", async () => {
    const { fake, feed, visibility } = await started();
    fake.stream().events(toEvents(wireTurn(TURN2, 102).events.slice(0, 2)));
    await flush();
    const first = fake.stream();
    visibility.set(true);
    await flush();
    expect(first.aborted).toBe(true);
    expect(feed.getSnapshot().live.status).toBe("paused");
    visibility.set(false);
    await flush();
    expect(fake.streams).toHaveLength(2);
    expect(fake.stream().options.after).toBe(`${EPOCH}-103`);
  });

  it("closes the stream and drops reads in flight when the view is hidden; showing it again reads nothing twice", async () => {
    const { fake, feed } = await started();
    const detail = fake.details[0];
    feed.release();
    await flush();
    expect(fake.stream().aborted).toBe(true);
    expect(detail.signal?.aborted).toBe(true);
    expect(feed.getSnapshot().live.status).toBe("off");
    // A late answer to an abandoned read changes nothing.
    detail.resolve(record(confirm));
    await flush();
    expect(feed.getSnapshot().runs.get(CONFIRM)!.complete).toBe(false);
    feed.acquire();
    await flush();
    expect(fake.lists).toHaveLength(2);
    expect(fake.streams).toHaveLength(2);
    expect(fake.stream().options.after).toBe(`${EPOCH}-101`);
    expect(fake.details).toHaveLength(2);
  });

  it("keeps the stream open across a release and acquire in the same task (Strict Mode, Activity)", async () => {
    const { fake, feed } = await started();
    feed.release();
    feed.acquire();
    await flush();
    expect(fake.stream().aborted).toBe(false);
    expect(fake.streams).toHaveLength(1);
  });

  it("marks a run that is no longer held as missing and does not read it again", async () => {
    const { fake, feed } = await started();
    fake.details[0].reject(new ApiError({ kind: "http", code: "workflow_run_not_found", message: "gone", status: 404 }));
    await flush();
    expect(feed.getSnapshot().runs.get(CONFIRM)!.detail).toBe("missing");
    feed.ensureDetail(CONFIRM);
    feed.select(REVIEW);
    feed.select(CONFIRM);
    await flush();
    expect(fake.details.filter((call) => call.runId === CONFIRM)).toHaveLength(1);
  });

  it("reads every run of the order for a whole-order replay, once each", async () => {
    const { fake, feed } = await started();
    const done = feed.loadRuns([REVIEW, DECISION, CONFIRM, REPEAT]);
    await flush();
    expect(fake.details.map((call) => call.runId).sort()).toEqual([CONFIRM, DECISION, REPEAT, REVIEW].sort());
    for (const call of fake.details) {
      const run = { [REVIEW]: review, [DECISION]: decision, [CONFIRM]: confirm, [REPEAT]: repeat }[call.runId]!;
      call.resolve(record(run));
    }
    await done;
    expect([REVIEW, DECISION, CONFIRM, REPEAT].map((id) => feed.entry(id)!.complete)).toEqual([true, true, true, true]);
  });

  /** Records the largest number of runs any published snapshot held. */
  function watchSize(feed: WorkflowFeed) {
    let largest = feed.getSnapshot().runs.size;
    feed.subscribe(() => {
      largest = Math.max(largest, feed.getSnapshot().runs.size);
    });
    return () => largest;
  }

  it("keeps at most MAX_RUNS runs when 250 repeated confirmations of the same order stream in, keeping what matters", async () => {
    const { fake, feed } = await started();
    const largest = watchSize(feed);
    feed.select(DECISION);
    await flush();
    const retries = Array.from({ length: 250 }, (_, index) => runId(`retry-${index}`));
    retries.forEach((id, index) => fake.stream().events(toEvents(wireReplayRun(id, 200 + index * 3, CONFIRM).events)));
    await flush();
    const snap = feed.getSnapshot();
    expect(snap.runs.size).toBe(MAX_RUNS);
    expect(largest()).toBeLessThanOrEqual(MAX_RUNS);
    // The selected run, the run that placed the order, the review it came from and the newest run stay.
    for (const id of [DECISION, CONFIRM, REVIEW, retries[249]]) expect(snap.runs.has(id), id).toBe(true);
    expect(snap.selected.order).toBe(DECISION);
    expect(snap.trimmed).toEqual({ order: 4 + 250 + 1 - MAX_RUNS, conversation: 0, other: 0 });
    // What is shown is consistent: every listed run is held, and the totals sum those.
    expect(snap.orderRuns.every((run) => snap.runs.has(run.runId))).toBe(true);
    expect(snap.orderTotals.runs).toBe(snap.orderRuns.length);
    expect(snap.turns.map((run) => run.runId)).toEqual([TURN]);
  });

  it("keeps at most MAX_RUNS runs when every run is still running, newest and selected first", async () => {
    const { fake, feed } = await started();
    const largest = watchSize(feed);
    const running = Array.from({ length: 260 }, (_, index) => runId(`run-${index}`));
    // Starts only: none of them ends. They share the order's review, so they belong to it.
    running.forEach((id, index) => fake.stream().events(toEvents(wireConfirmRun(id, 200 + index * 7).events.slice(0, 1))));
    await flush();
    const snap = feed.getSnapshot();
    expect(snap.runs.size).toBe(MAX_RUNS);
    expect(largest()).toBeLessThanOrEqual(MAX_RUNS);
    expect([...snap.runs.values()].filter((entry) => entry.summary?.status === "running").length).toBeGreaterThan(190);
    // Following: the newest run is selected and held; the placing run and review stay.
    expect(snap.selected.order).toBe(running[259]);
    for (const id of [running[259], running[258], CONFIRM, REVIEW]) expect(snap.runs.has(id), id).toBe(true);
    expect(snap.runs.has(running[0])).toBe(false);
  });

  it("ignores later events of a run it dropped; its end brings it back only when it earns a place", async () => {
    const ctx = await setup();
    const { fake, feed } = ctx;
    feed.acquire();
    await flush();
    // The order's list holds only its review: the confirmation is still running.
    fake.list("order").resolve(page([review.summary], 101));
    fake.list("session").resolve(page([review.summary], 101));
    await flush();
    fake.stream().ready(101);
    await flush();
    const placing = wireConfirmRun(CONFIRM, 200);
    const events = toEvents(placing.events);
    fake.stream().events(events.slice(0, 1));
    // 210 newer runs of the same review, all running, push it out while it runs.
    Array.from({ length: 210 }, (_, index) => runId(`busy-${index}`)).forEach((id, index) =>
      fake.stream().events(toEvents(wireConfirmRun(id, 300 + index * 7).events.slice(0, 1))),
    );
    await flush();
    expect(feed.getSnapshot().runs.has(CONFIRM)).toBe(false);
    const trimmed = feed.getSnapshot().trimmed.order;
    // Its steps are ignored: it would come back half-built.
    fake.stream().events(events.slice(1, -1));
    await flush();
    expect(feed.getSnapshot().runs.has(CONFIRM)).toBe(false);
    // Its end says it placed this order: it comes back and stays, within the cap.
    fake.stream().events(events.slice(-1));
    await flush();
    const snap = feed.getSnapshot();
    expect(snap.runs.size).toBe(MAX_RUNS);
    expect(snap.runs.get(CONFIRM)).toMatchObject({ complete: false, summary: { status: "completed", correlation: { orderId: ORDER_ID } } });
    expect(snap.runs.get(CONFIRM)!.events.map((event) => event.type)).toEqual(["run_completed"]);
    expect(snap.runs.has(REVIEW)).toBe(true);
    expect(snap.trimmed.order).toBe(trimmed);
    // A run that earns no place is not brought back by its end.
    const oldest = runId("busy-0");
    expect(snap.runs.has(oldest)).toBe(false);
    fake.stream().events(toEvents(wireConfirmRun(oldest, 300).events).slice(-1).map((event) => ({ ...event, seq: 9000, cursor: `${EPOCH}-9000` })));
    await flush();
    expect(feed.getSnapshot().runs.size).toBe(MAX_RUNS);
  });

  it("keeps the cap when a list read adds runs to a full view, and keeps the runs a replay shows", async () => {
    const { fake, feed } = await started();
    const turns = Array.from({ length: 196 }, (_, index) => runId(`live-${index}`));
    turns.forEach((id, index) => fake.stream().events(toEvents(wireTurn(id, 200 + index * 20).events)));
    await flush();
    expect(feed.getSnapshot().runs.size).toBe(MAX_RUNS);
    feed.setReplayRuns([REVIEW, DECISION, REPEAT]);
    feed.retry();
    const listed = Array.from({ length: 30 }, (_, index) => wireTurn(runId(`listed-${index}`), 5000 + index * 20).summary);
    (feed as unknown as { applyList: (which: string, page: WorkflowRunsPage) => void }).applyList("session", page([turn.summary, ...listed], 6000));
    await flush();
    const snap = feed.getSnapshot();
    expect(snap.runs.size).toBe(MAX_RUNS);
    for (const id of [REVIEW, DECISION, REPEAT, CONFIRM]) expect(snap.runs.has(id), id).toBe(true);
    expect(snap.trimmed.conversation).toBeGreaterThan(0);
    expect(snap.trimmed.order).toBe(0);
  });

  it("forgets what it dropped after a reset", async () => {
    const { fake, feed } = await started();
    Array.from({ length: 210 }, (_, index) => runId(`gone-${index}`)).forEach((id, index) => fake.stream().events(toEvents(wireTurn(id, 200 + index * 20).events.slice(0, 1))));
    await flush();
    expect(feed.getSnapshot().trimmed.conversation).toBeGreaterThan(0);
    fake.stream().push({ type: "reset", reason: "evicted" });
    await flush();
    expect(feed.getSnapshot().trimmed).toEqual({ order: 0, conversation: 0, other: 0 });
    // A run dropped before the reset is accepted again from the new history.
    const first = runId("gone-0");
    fake.stream().events(toEvents(wireTurn(first, 9000).events.slice(0, 1)));
    await flush();
    expect(feed.getSnapshot().runs.has(first)).toBe(true);
  });
});
