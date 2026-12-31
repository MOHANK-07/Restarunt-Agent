/**
 * Read-only adapter for the visitor's recorded workflow runs (`/api/workflow`).
 *
 * - `listRuns` (`GET /workflow/runs`, optionally `?orderId=` or `?reviewId=`),
 *   `getRun` (`GET /workflow/runs/{runId}`) and `stream` (`GET /workflow/events`,
 *   Server-Sent Events from a cursor). Nothing here starts, repeats or changes a
 *   workflow, and nothing creates a session: every call needs the active session
 *   the caller names, and is refused in the browser when it is another one.
 * - Every answer is checked at this boundary: fixed vocabularies, ID and code
 *   patterns, counts. A summary the backend's allowlist pattern would refuse is
 *   dropped whole (never shown); unknown event types from a newer backend are
 *   skipped. An answer for another session is refused (`session_changed`).
 * - A lost session (401) marks the session manager expired, as other calls do.
 */
import type { RequestOptions } from "@/services/contracts";
import {
  DECISION_KINDS,
  ORDER_CHECK_DETAILS,
  RETRIEVAL_STEP_NAMES,
  WORKFLOW_NODES,
  WORKFLOW_RUN_KINDS,
  WORKFLOW_RUN_STATUSES,
  WORKFLOW_STEP_KINDS,
  WORKFLOW_STEP_STATUSES,
  type OrderCheckDetail,
  type WorkflowEvent,
  type WorkflowRunRecord,
  type WorkflowRunsPage,
  type WorkflowRunSummary,
  type WorkflowStreamMessage,
  type WorkflowTokens,
} from "@/types/workflow";
import { timestamp } from "./convert";
import {
  array,
  boolean,
  count,
  DecodeError,
  decode,
  integer,
  isRecord,
  literal,
  nullable,
  object,
  optionalNullable,
  pattern,
  record,
  withDefault,
  type Decoder,
} from "./decode";
import { ApiError, localError, SAFE_MESSAGES } from "./errors";
import { translateFailure, type HttpClient } from "./http";
import type { SessionManager } from "./session";
import { readEventStream } from "./sse";

export interface WorkflowTimeouts {
  requestMs: number;
  /** Until the stream's headers arrive. */
  streamConnectMs: number;
  /** Longest silence between two stream chunks (the backend sends a heartbeat every 15 s). */
  streamIdleMs: number;
}

export interface RunFilter {
  orderId?: string;
  reviewId?: string;
}

export interface SessionScoped extends RequestOptions {
  /** The session the caller expects; another active session is refused before anything is sent. */
  sessionId: string;
}

export interface StreamOptions extends SessionScoped {
  /** A cursor from `listRuns` or the last event received; null sends everything held. */
  after: string | null;
  signal: AbortSignal;
}

/** What the workflow view reads. `ApiWorkflowService` is the live one; tests pass fakes. */
export interface WorkflowSource {
  listRuns(filter: RunFilter, options: SessionScoped): Promise<WorkflowRunsPage>;
  getRun(runId: string, options: SessionScoped): Promise<WorkflowRunRecord>;
  stream(options: StreamOptions): AsyncGenerator<WorkflowStreamMessage>;
}

// Patterns of backend/app/schemas.py ("Workflow history").
export const HEX_ID = /^[0-9a-f]{32}$/;
export const ORDER_ID = /^BR[0-9A-F]{10}$/;
export const CURSOR = /^[0-9a-f]{8}-[0-9]{1,9}$/;
const CODE = /^[a-z][a-z0-9_.:-]{0,63}$/;
const INTENT = /^[A-Z][A-Z_]{0,63}$/;
const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;
const SESSION_ID = /^[A-Za-z0-9_-]{1,128}$/;
export const SAFE_SUMMARY = /^[A-Za-z0-9 _.,:;()+=/>%#-]*$/;
export const MAX_SUMMARY_CHARS = 160;
/** Bounds well above the backend's own (200 events per run, runs per session at most 200). */
const MAX_EVENTS = 400;
const MAX_RUNS = 400;

const hexId = pattern(HEX_ID, "32 hex digits");
const code = pattern(CODE, "code");
const intent = pattern(INTENT, "intent");
const cursor = pattern(CURSOR, "cursor");
const modelId = pattern(MODEL_ID, "model ID");
const sessionId = pattern(SESSION_ID, "session ID");
const duration = integer(0, 86_400_000);

/** A code-written summary, or "" when it is missing or the allowlist would refuse it. */
export const safeSummary: Decoder<string> = (input) =>
  typeof input === "string" && input.length <= MAX_SUMMARY_CHARS && SAFE_SUMMARY.test(input) ? input : "";

const tokens: Decoder<WorkflowTokens> = object({
  input: optionalNullable(count),
  output: optionalNullable(count),
  reasoning: optionalNullable(count),
  cachedInput: optionalNullable(count),
});

const correlation = object({
  turnId: optionalNullable(hexId),
  reviewId: optionalNullable(hexId),
  reviewVersion: optionalNullable(count),
  orderId: optionalNullable(pattern(ORDER_ID, "order ID")),
});

const retrievalMetrics = object({
  method: literal("hybrid", "keyword", "semantic", "none"),
  semantic: code,
  documents: count,
  durationMs: duration,
});

const node = literal(...WORKFLOW_NODES);

const metrics = object({
  durationMs: nullable(duration),
  steps: count,
  toolCalls: count,
  llmCalls: count,
  embeddingCalls: count,
  providerCalls: count,
  fallbacks: count,
  tokens,
  providers: array(literal("cerebras", "gemini"), 8),
  models: array(modelId, 16),
  tools: array(node, 64),
  retrieval: optionalNullable(retrievalMetrics),
  errors: array(code, 32),
});

export const runSummary: Decoder<WorkflowRunSummary> = object({
  runId: hexId,
  kind: literal(...WORKFLOW_RUN_KINDS),
  status: literal(...WORKFLOW_RUN_STATUSES),
  outcome: optionalNullable(code),
  error: optionalNullable(code),
  trigger: code,
  replayed: boolean,
  replayOf: optionalNullable(hexId),
  correlation,
  intent: optionalNullable(intent),
  intents: withDefault(array(intent, 16), []),
  route: optionalNullable(literal("action", "rules", "model")),
  aiUnavailable: optionalNullable(code),
  humanApproval: optionalNullable(literal("waiting", "received")),
  startedAt: timestamp,
  endedAt: optionalNullable(timestamp),
  metrics,
  eventCount: count,
  truncated: boolean,
});

const KNOWN_DETAILS = new Set<string>(ORDER_CHECK_DETAILS);

/** Allowlisted integer or boolean details; anything else is left out. */
const stepDetails: Decoder<Partial<Record<OrderCheckDetail, number | boolean>> | null> = (input, path) => {
  if (input === null || input === undefined) return null;
  if (!isRecord(input)) throw new DecodeError(path, "object");
  const out: Partial<Record<OrderCheckDetail, number | boolean>> = {};
  for (const [key, value] of Object.entries(input)) {
    if (!KNOWN_DETAILS.has(key)) continue;
    if (typeof value === "boolean" || (typeof value === "number" && Number.isSafeInteger(value) && Math.abs(value) < 1_000_000)) {
      out[key as OrderCheckDetail] = value;
    }
  }
  return out;
};

const stepRef = object({ node, kind: literal(...WORKFLOW_STEP_KINDS) });

const step = object({
  node,
  kind: literal(...WORKFLOW_STEP_KINDS),
  status: literal(...WORKFLOW_STEP_STATUSES),
  durationMs: optionalNullable(duration),
  summary: safeSummary,
  details: stepDetails,
});

const providerCall = object({
  provider: literal("cerebras", "gemini"),
  model: modelId,
  purpose: literal("generation", "embedding"),
  outcome: code,
  fallback: boolean,
  durationMs: duration,
  tokens,
});

const retrievalStep = object({
  name: literal(...RETRIEVAL_STEP_NAMES),
  status: literal("completed", "skipped", "fallback", "failed"),
  durationMs: duration,
  cycle: integer(1, 3),
  summary: safeSummary,
});

const retrieval = object({
  decision: literal("retrieve", "not_needed", "tools_only"),
  method: literal("hybrid", "keyword", "semantic", "none"),
  semantic: code,
  grade: literal("sufficient", "insufficient", "not_needed"),
  cycles: integer(0, 3),
  corrected: boolean,
  documents: count,
  durationMs: duration,
  answer: literal("answered", "abstained", "needs_tools", "not_needed"),
  generation: literal("llm", "quoted", "extractive", "none"),
  citations: count,
  problems: array(code, 16),
  steps: array(retrievalStep, 32),
});

const humanInput = object({
  state: literal("waiting", "received"),
  decision: optionalNullable(literal(...DECISION_KINDS)),
  reviewVersion: optionalNullable(count),
  pending: optionalNullable(count),
});

const eventBase = object({ seq: integer(1, 999_999_999), cursor, runId: hexId, at: timestamp });

const EVENT_BODIES = {
  run_started: object({ run: runSummary }),
  step_started: object({ step: stepRef }),
  step_completed: object({ step }),
  provider_call: object({ call: providerCall }),
  retrieval: object({ retrieval }),
  human_input: object({ human: humanInput }),
  replay: object({ replayOf: optionalNullable(hexId) }),
  run_completed: object({ run: runSummary }),
} as const;

export const EVENT_TYPES = new Set<string>(Object.keys(EVENT_BODIES));

/** One history event. The caller skips unknown types before calling this. */
export const workflowEvent: Decoder<WorkflowEvent> = (input, path) => {
  if (!isRecord(input)) throw new DecodeError(path, "object");
  const type = input.type;
  if (typeof type !== "string" || !EVENT_TYPES.has(type)) throw new DecodeError(`${path}.type`, "event type");
  const base = eventBase(input, path);
  const body = EVENT_BODIES[type as keyof typeof EVENT_BODIES](input, path);
  const event = { ...base, type, ...body } as WorkflowEvent;
  // The cursor is {epoch}-{seq}: both must name the same event.
  if (!event.cursor.endsWith(`-${event.seq}`)) throw new DecodeError(`${path}.cursor`, "cursor of this event");
  return event;
};

/** Known event types only (a newer backend may add some), at most MAX_EVENTS. */
const events: Decoder<WorkflowEvent[]> = (input, path) => {
  if (!Array.isArray(input) || input.length > MAX_EVENTS) throw new DecodeError(path, "array");
  const out: WorkflowEvent[] = [];
  input.forEach((item, index) => {
    if (isRecord(item) && typeof item.type === "string" && !EVENT_TYPES.has(item.type)) return;
    out.push(workflowEvent(item, `${path}[${index}]`));
  });
  return out;
};

const totals = object({
  runs: count,
  toolCalls: count,
  llmCalls: count,
  embeddingCalls: count,
  providerCalls: count,
  fallbacks: count,
  tokens,
  errors: record(count, 64),
});

const limits = object({
  runsPerSession: count,
  eventsPerRun: count,
  bytesPerSession: count,
  retentionMinutes: count,
  streamSeconds: count,
  streamsPerSession: count,
});

const runsPage: Decoder<WorkflowRunsPage> = (input, path) => {
  const page = object({
    source: literal("recorded"),
    sessionId,
    cursor,
    runs: array(runSummary, MAX_RUNS),
    totals,
    evicted: boolean,
    limits,
  })(input, path);
  return { sessionId: page.sessionId, cursor: page.cursor, runs: page.runs, totals: page.totals, evicted: page.evicted, limits: page.limits };
};

const runRecord: Decoder<WorkflowRunRecord> = (input, path) => {
  const value = object({ source: literal("recorded"), run: runSummary, events })(input, path);
  if (value.events.some((event) => event.runId !== value.run.runId)) throw new DecodeError(`${path}.events`, "events of this run");
  return { run: value.run, events: value.events };
};

const ready = object({
  type: literal("ready"),
  source: literal("live"),
  sessionId,
  cursor,
  streamSeconds: count,
  heartbeatSeconds: integer(1, 3600),
});
const reset = object({ type: literal("reset"), reason: literal("unknown_cursor", "evicted") });
const end = object({ type: literal("end"), reason: literal("timeout", "session_ended", "evicted", "shutdown") });

function protocolError(path?: string): ApiError {
  return new ApiError({
    kind: "protocol",
    code: "invalid_response",
    message: SAFE_MESSAGES.protocol,
    details: path ? [{ location: path.split("."), message: "Unexpected value", type: "invalid_response" }] : [],
  });
}

function sessionChanged(): ApiError {
  return localError("session_changed", "Your visit was restarted, so its recorded workflow isn't shown here.");
}

/** Parses one stream frame; null for frames this client does not use. */
export function parseStreamFrame(name: string, data: string): WorkflowStreamMessage | null {
  if (name !== "ready" && name !== "reset" && name !== "end" && !EVENT_TYPES.has(name)) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(data);
  } catch {
    throw protocolError();
  }
  try {
    if (name === "ready") {
      const value = decode(ready, raw, "ready");
      return { type: "ready", sessionId: value.sessionId, cursor: value.cursor, streamSeconds: value.streamSeconds, heartbeatSeconds: value.heartbeatSeconds };
    }
    if (name === "reset") return { type: "reset", reason: decode(reset, raw, "reset").reason };
    if (name === "end") return { type: "end", reason: decode(end, raw, "end").reason };
    const event = decode(workflowEvent, raw, "event");
    if (event.type !== name) throw new DecodeError("event.type", name);
    return { type: "event", event };
  } catch (error) {
    if (error instanceof DecodeError) throw protocolError(error.path);
    throw error;
  }
}

export class ApiWorkflowService implements WorkflowSource {
  constructor(
    private readonly http: HttpClient,
    private readonly session: SessionManager,
    private readonly timeouts: WorkflowTimeouts,
  ) {}

  async listRuns(filter: RunFilter, options: SessionScoped): Promise<WorkflowRunsPage> {
    const query = new URLSearchParams();
    if (filter.orderId !== undefined) {
      if (!ORDER_ID.test(filter.orderId)) throw localError("invalid_request", "That order number is not valid.");
      query.set("orderId", filter.orderId);
    }
    if (filter.reviewId !== undefined) {
      if (!HEX_ID.test(filter.reviewId)) throw localError("invalid_request", "That review is not valid.");
      query.set("reviewId", filter.reviewId);
    }
    const search = query.toString();
    const page = await this.read(options, (signal) =>
      this.http.json({
        method: "GET",
        path: `/workflow/runs${search ? `?${search}` : ""}`,
        okStatuses: [200],
        decode: runsPage,
        timeoutMs: this.timeouts.requestMs,
        signal,
      }),
    );
    if (page.sessionId !== options.sessionId) throw sessionChanged();
    return page;
  }

  async getRun(runId: string, options: SessionScoped): Promise<WorkflowRunRecord> {
    if (!HEX_ID.test(runId)) throw localError("invalid_request", "That workflow run is not valid.");
    const found = await this.read(options, (signal) =>
      this.http.json({ method: "GET", path: `/workflow/runs/${runId}`, okStatuses: [200], decode: runRecord, timeoutMs: this.timeouts.requestMs, signal }),
    );
    if (found.run.runId !== runId) throw protocolError("run.runId");
    return found;
  }

  /**
   * The live stream: `ready` first, then events, `reset` and finally `end`.
   * A stream that stops without `end` (dropped, idle past the limit) throws a
   * retryable `stream_interrupted`; the caller decides whether to reconnect.
   */
  async *stream(options: StreamOptions): AsyncGenerator<WorkflowStreamMessage> {
    if (options.after !== null && !CURSOR.test(options.after)) throw localError("invalid_request", "That stream position is not valid.");
    this.session.assertCurrent(options.sessionId);
    const generation = this.session.currentGeneration;
    const path = `/workflow/events${options.after ? `?after=${encodeURIComponent(options.after)}` : ""}`;
    let opened;
    try {
      opened = await this.http.open({ method: "GET", path, accept: "text/event-stream", okStatuses: [200], timeoutMs: this.timeouts.streamConnectMs, signal: options.signal });
    } catch (error) {
      this.session.noteFailure(error, generation);
      throw error;
    }
    const { response, deadline } = opened;
    try {
      const contentType = response.headers.get("content-type") ?? "";
      if (!/^text\/event-stream\b/i.test(contentType.trim()) || !response.body) {
        response.body?.cancel().catch(() => undefined);
        throw protocolError();
      }
      let idleMs = this.timeouts.streamIdleMs;
      deadline.restart(idleMs);
      const frames = readEventStream(response.body, { signal: deadline.signal, onChunk: () => deadline.restart(idleMs) });
      for await (const frame of frames) {
        const message = parseStreamFrame(frame.event, frame.data);
        if (!message) continue;
        if (message.type === "ready") {
          if (message.sessionId !== options.sessionId) throw sessionChanged();
          // Two missed heartbeats (and some slack) before the stream counts as dropped.
          idleMs = Math.max(this.timeouts.streamIdleMs, (message.heartbeatSeconds * 2 + 5) * 1000);
        }
        // The consumer's own pace does not count as silence.
        deadline.restart(0);
        yield message;
        if (message.type === "end") return;
        deadline.restart(idleMs);
      }
      throw new ApiError({ kind: "network", code: "stream_interrupted", message: SAFE_MESSAGES.network, retryable: true });
    } catch (error) {
      throw translateFailure(error, deadline);
    } finally {
      deadline.clear();
    }
  }

  private async read<T>(options: SessionScoped, send: (signal: AbortSignal | undefined) => Promise<{ data: T }>): Promise<T> {
    this.session.assertCurrent(options.sessionId);
    const generation = this.session.currentGeneration;
    try {
      return (await send(options.signal)).data;
    } catch (error) {
      this.session.noteFailure(error, generation);
      throw error;
    }
  }
}
