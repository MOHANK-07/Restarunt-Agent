/**
 * Test support only: backend-shaped `/api/workflow` JSON (camelCase, ISO
 * times), modelled on runs recorded by the real backend, and helpers that
 * decode them into domain objects. Nothing here is imported by the app.
 */
import type { WorkflowEvent, WorkflowRunSummary } from "@/types/workflow";
import { decode } from "../decode";
import { runSummary, workflowEvent } from "../workflow";

export const EPOCH = "02c40d01";
export const SESSION = "s-public-0001";
export const ORDER_ID = "BR4809C94FDA";
export const REVIEW = "4c0a2c53c0d84e8f82a889f14d0ec9a5";

/** A 32-hex run ID from a short label. */
export function runId(label: string): string {
  const hex = Array.from(label, (char) => char.charCodeAt(0).toString(16).padStart(2, "0")).join("");
  return (hex + "0".repeat(32)).slice(0, 32);
}

const at = (seq: number) => `2026-12-31T09:37:${String(10 + (seq % 50)).padStart(2, "0")}.${String(seq).padStart(6, "0")}Z`;

export function wireMetrics(overrides: Record<string, unknown> = {}) {
  return {
    durationMs: 10,
    steps: 0,
    toolCalls: 0,
    llmCalls: 0,
    embeddingCalls: 0,
    providerCalls: 0,
    fallbacks: 0,
    tokens: { input: null, output: null, reasoning: null, cachedInput: null },
    providers: [],
    models: [],
    tools: [],
    retrieval: null,
    errors: [],
    ...overrides,
  };
}

export function wireRun(id: string, overrides: Record<string, unknown> = {}) {
  const { metrics, correlation, ...rest } = overrides as { metrics?: Record<string, unknown>; correlation?: Record<string, unknown> };
  return {
    runId: id,
    kind: "assistant_turn",
    status: "completed",
    outcome: "completed",
    error: null,
    trigger: "message",
    replayed: false,
    replayOf: null,
    correlation: { turnId: null, reviewId: null, reviewVersion: null, orderId: null, ...correlation },
    intent: "AVAILABILITY_QUERY",
    intents: ["AVAILABILITY_QUERY"],
    route: "rules",
    aiUnavailable: null,
    humanApproval: null,
    startedAt: "2026-12-31T09:37:09.023006Z",
    endedAt: "2026-12-31T09:37:09.032886Z",
    metrics: wireMetrics(metrics),
    eventCount: 0,
    truncated: false,
    ...rest,
  };
}

export function wireEvent(id: string, seq: number, type: string, body: Record<string, unknown> = {}, epoch = EPOCH) {
  return { seq, cursor: `${epoch}-${seq}`, runId: id, at: at(seq), type, ...body };
}

const started = (node: string, kind: string) => ({ step: { node, kind } });
const done = (node: string, kind: string, status = "completed", durationMs: number | null = 1, summary = "", details: Record<string, unknown> | null = null) => ({
  step: { node, kind, status, durationMs, summary, details },
});

/** An availability question that also searched the knowledge base (two parallel branches). */
export function wireTurn(id: string, first: number, run: Record<string, unknown> = {}) {
  const summary = wireRun(id, { metrics: { steps: 5, toolCalls: 2, tools: ["knowledge", "availability"], retrieval: { method: "keyword", semantic: "off", documents: 0, durationMs: 0 } }, ...run });
  const s = (n: number) => first + n;
  const events = [
    wireEvent(id, s(0), "run_started", { run: { ...summary, status: "running", outcome: null, endedAt: null, metrics: wireMetrics({ durationMs: null }) } }),
    wireEvent(id, s(1), "step_started", started("supervisor", "node")),
    wireEvent(id, s(2), "step_completed", done("supervisor", "node", "completed", 1, "rules: AVAILABILITY_QUERY -> availability, knowledge")),
    wireEvent(id, s(3), "step_started", started("availability", "node")),
    wireEvent(id, s(4), "step_started", started("availability", "tool")),
    wireEvent(id, s(5), "step_started", started("knowledge", "node")),
    wireEvent(id, s(6), "step_started", started("knowledge", "tool")),
    wireEvent(id, s(7), "retrieval", {
      retrieval: {
        decision: "retrieve",
        method: "keyword",
        semantic: "off",
        grade: "insufficient",
        cycles: 1,
        corrected: false,
        documents: 0,
        durationMs: 0,
        answer: "abstained",
        generation: "none",
        citations: 0,
        problems: [],
        steps: [
          { name: "query_analysis", status: "completed", durationMs: 0, cycle: 1, summary: "retrieve" },
          { name: "bm25", status: "completed", durationMs: 0, cycle: 1, summary: "0 matches" },
          { name: "semantic", status: "skipped", durationMs: 0, cycle: 1, summary: "off; keyword only" },
          { name: "rrf", status: "skipped", durationMs: 0, cycle: 1, summary: "one ranking" },
          { name: "rerank", status: "skipped", durationMs: 0, cycle: 1, summary: "no candidates" },
        ],
      },
    }),
    wireEvent(id, s(8), "step_completed", done("knowledge", "tool", "completed", 1)),
    wireEvent(id, s(9), "step_completed", done("knowledge", "node", "completed", 1)),
    wireEvent(id, s(10), "step_completed", done("availability", "tool", "completed", 5)),
    wireEvent(id, s(11), "step_completed", done("availability", "node", "completed", 5)),
    wireEvent(id, s(12), "step_started", started("respond", "node")),
    wireEvent(id, s(13), "step_completed", done("respond", "node", "completed", 0, "completed")),
    wireEvent(id, s(14), "run_completed", { run: { ...summary, eventCount: 15 } }),
  ];
  return { summary: { ...summary, eventCount: 15 }, events };
}

/** An order-related turn: the supervisor, the server's clock (a tool step), a draft change. */
export function wireClockTurn(id: string, first: number) {
  const summary = wireRun(id, { intent: "FOOD_ORDER", intents: ["FOOD_ORDER"], metrics: { steps: 3, toolCalls: 2, tools: ["clock", "draft"] } });
  const s = (n: number) => first + n;
  const events = [
    wireEvent(id, s(0), "run_started", { run: { ...summary, status: "running", outcome: null, endedAt: null, metrics: wireMetrics({ durationMs: null }) } }),
    wireEvent(id, s(1), "step_started", started("supervisor", "node")),
    wireEvent(id, s(2), "step_completed", done("supervisor", "node", "completed", 1, "rules: FOOD_ORDER -> draft")),
    wireEvent(id, s(3), "step_started", started("clock", "tool")),
    wireEvent(id, s(4), "step_completed", done("clock", "tool", "completed", 0, "server clock 14:30 Asia/Kolkata: afternoon, ordering open")),
    wireEvent(id, s(5), "step_started", started("draft", "node")),
    wireEvent(id, s(6), "step_started", started("draft", "tool")),
    wireEvent(id, s(7), "step_completed", done("draft", "tool", "completed", 2, "refused: not_served_now")),
    wireEvent(id, s(8), "step_completed", done("draft", "node", "completed", 2)),
    wireEvent(id, s(9), "step_started", started("respond", "node")),
    wireEvent(id, s(10), "step_completed", done("respond", "node", "completed", 0, "rejected")),
    wireEvent(id, s(11), "run_completed", { run: { ...summary, outcome: "rejected", eventCount: 12 } }),
  ];
  return { summary: { ...summary, eventCount: 12 }, events };
}

/** The first run of a review: checks, the decision engine and the pause for the guest. */
export function wireReviewRun(id: string, first: number) {
  const summary = wireRun(id, {
    kind: "order_review",
    status: "waiting_for_customer",
    outcome: "started",
    trigger: "review",
    intent: null,
    intents: [],
    route: null,
    humanApproval: "waiting",
    correlation: { reviewId: REVIEW, reviewVersion: 1 },
    metrics: { durationMs: 11, steps: 5 },
  });
  const s = (n: number) => first + n;
  const events = [
    wireEvent(id, s(0), "run_started", { run: { ...summary, status: "running", humanApproval: null, endedAt: null, metrics: wireMetrics({ durationMs: null }) } }),
    wireEvent(id, s(1), "step_started", started("review", "check")),
    wireEvent(id, s(2), "step_completed", done("review", "check", "completed", 5, "2 dish(es), revision 1, draft updated", { dishes: 2, draftRevision: 1, draftChanged: true })),
    wireEvent(id, s(3), "step_started", started("evaluate", "node")),
    wireEvent(id, s(4), "step_started", started("availability", "check")),
    wireEvent(id, s(5), "step_started", started("kitchen", "check")),
    wireEvent(id, s(6), "step_started", started("timing", "check")),
    wireEvent(id, s(7), "step_completed", done("availability", "check", "completed", 2, "2 dish(es): 1 partly ready, 1 unavailable", { dishes: 2, partlyReady: 1, unavailable: 1 })),
    wireEvent(id, s(8), "step_completed", done("kitchen", "check", "completed", 2, "1 fresh dish(es) on 3 station(s), normal load", { freshDishes: 1, stations: 3, busy: false })),
    wireEvent(id, s(9), "step_completed", done("timing", "check", "completed", 2, "about 17 min (normal 17 min)", { estimatedMinutes: 17, normalMinutes: 17 })),
    wireEvent(id, s(10), "step_completed", done("evaluate", "node", "completed", 3, "version 1: unavailable, awaiting_customer, 2 open decision(s)")),
    wireEvent(id, s(11), "step_started", started("await_customer", "node")),
    wireEvent(id, s(12), "step_completed", done("await_customer", "node", "waiting", 0, "version 1: waiting for the guest, 2 open decision(s)")),
    wireEvent(id, s(13), "human_input", { human: { state: "waiting", decision: null, reviewVersion: 1, pending: 2 } }),
    wireEvent(id, s(14), "run_completed", { run: { ...summary, eventCount: 15 } }),
  ];
  return { summary: { ...summary, eventCount: 15 }, events };
}

/** A guest decision: received, applied, evaluated again and paused again. */
export function wireDecisionRun(id: string, first: number) {
  const summary = wireRun(id, {
    kind: "order_decision",
    status: "waiting_for_customer",
    outcome: "applied",
    trigger: "decision:replace",
    intent: null,
    intents: [],
    route: null,
    humanApproval: "waiting",
    correlation: { reviewId: REVIEW, reviewVersion: 2 },
    metrics: { durationMs: 10, steps: 6 },
  });
  const s = (n: number) => first + n;
  const events = [
    wireEvent(id, s(0), "run_started", { run: { ...summary, status: "running", endedAt: null, metrics: wireMetrics({ durationMs: null }) } }),
    wireEvent(id, s(1), "step_started", started("await_customer", "node")),
    wireEvent(id, s(2), "human_input", { human: { state: "received", decision: "replace", reviewVersion: 1, pending: null } }),
    wireEvent(id, s(3), "step_completed", done("await_customer", "node", "completed", 0, "decision: replace")),
    wireEvent(id, s(4), "step_started", started("change", "node")),
    wireEvent(id, s(5), "step_completed", done("change", "node", "completed", 3, "draft changed (replace)")),
    wireEvent(id, s(6), "step_started", started("evaluate", "node")),
    wireEvent(id, s(7), "step_started", started("availability", "check")),
    wireEvent(id, s(8), "step_started", started("kitchen", "check")),
    wireEvent(id, s(9), "step_started", started("timing", "check")),
    wireEvent(id, s(10), "step_completed", done("availability", "check", "completed", 2, "", { dishes: 2, partlyReady: 1, unavailable: 0 })),
    wireEvent(id, s(11), "step_completed", done("kitchen", "check", "completed", 2)),
    wireEvent(id, s(12), "step_completed", done("timing", "check", "completed", 2)),
    wireEvent(id, s(13), "step_completed", done("evaluate", "node", "completed", 3)),
    wireEvent(id, s(14), "step_started", started("await_customer", "node")),
    wireEvent(id, s(15), "step_completed", done("await_customer", "node", "waiting", 0)),
    wireEvent(id, s(16), "human_input", { human: { state: "waiting", decision: null, reviewVersion: 2, pending: 1 } }),
    wireEvent(id, s(17), "run_completed", { run: { ...summary, eventCount: 18 } }),
  ];
  return { summary: { ...summary, eventCount: 18 }, events };
}

/** The confirmation that placed the order. */
export function wireConfirmRun(id: string, first: number) {
  const summary = wireRun(id, {
    kind: "order_confirm",
    status: "completed",
    outcome: "confirmed",
    trigger: "confirm",
    intent: null,
    intents: [],
    route: null,
    humanApproval: "received",
    correlation: { reviewId: REVIEW, reviewVersion: 3, orderId: ORDER_ID },
    metrics: { durationMs: 15, steps: 2 },
  });
  const s = (n: number) => first + n;
  const events = [
    wireEvent(id, s(0), "run_started", { run: { ...summary, status: "running", humanApproval: null, correlation: { ...summary.correlation, orderId: null }, endedAt: null, metrics: wireMetrics({ durationMs: null }) } }),
    wireEvent(id, s(1), "step_started", started("await_customer", "node")),
    wireEvent(id, s(2), "human_input", { human: { state: "received", decision: "confirm", reviewVersion: 3, pending: null } }),
    wireEvent(id, s(3), "step_completed", done("await_customer", "node", "completed", 0, "decision: confirm")),
    wireEvent(id, s(4), "step_started", started("execute", "node")),
    wireEvent(id, s(5), "step_completed", done("execute", "node", "completed", 8, "order placed")),
    wireEvent(id, s(6), "run_completed", { run: { ...summary, eventCount: 7 } }),
  ];
  return { summary: { ...summary, eventCount: 7 }, events };
}

/** A repeated confirmation answered from the stored result. */
export function wireReplayRun(id: string, first: number, of: string) {
  const summary = wireRun(id, {
    kind: "order_confirm",
    status: "completed",
    outcome: "confirmed",
    trigger: "confirm",
    intent: null,
    intents: [],
    route: null,
    replayed: true,
    replayOf: of,
    correlation: { reviewId: REVIEW, reviewVersion: 3, orderId: ORDER_ID },
    metrics: { durationMs: 2 },
  });
  const events = [
    wireEvent(id, first, "run_started", { run: { ...summary, status: "running", endedAt: null, metrics: wireMetrics({ durationMs: null }) } }),
    wireEvent(id, first + 1, "replay", { replayOf: of }),
    wireEvent(id, first + 2, "run_completed", { run: { ...summary, eventCount: 3 } }),
  ];
  return { summary: { ...summary, eventCount: 3 }, events };
}

export function wirePage(runs: unknown[], seq: number, overrides: Record<string, unknown> = {}) {
  return {
    source: "recorded",
    sessionId: SESSION,
    cursor: `${EPOCH}-${seq}`,
    runs,
    totals: { runs: runs.length, toolCalls: 0, llmCalls: 0, embeddingCalls: 0, providerCalls: 0, fallbacks: 0, tokens: { input: null, output: null, reasoning: null, cachedInput: null }, errors: {} },
    evicted: false,
    limits: { runsPerSession: 30, eventsPerRun: 200, bytesPerSession: 262144, retentionMinutes: 30, streamSeconds: 300, streamsPerSession: 2 },
    ...overrides,
  };
}

export function toSummary(wire: unknown): WorkflowRunSummary {
  return decode(runSummary, wire);
}

export function toEvents(wire: readonly unknown[]): WorkflowEvent[] {
  return wire.map((item) => decode(workflowEvent, item));
}

export function readyFrame(seq: number, epoch = EPOCH, sessionId = SESSION) {
  return { type: "ready", source: "live", sessionId, cursor: `${epoch}-${seq}`, streamSeconds: 300, heartbeatSeconds: 15 };
}
