/**
 * The backend's recorded workflow runs (`/api/workflow`), as decoded at the
 * trust boundary (src/services/api/workflow.ts). Every value is typed and
 * allowlisted by the backend (backend/app/schemas.py, "Workflow history") and
 * checked again here: fixed node names and codes, counts, measured durations,
 * provider and model IDs, reported tokens and short code-written summaries.
 * Nothing carries a prompt, message, reply, reasoning or another visitor's data.
 * Times are epoch milliseconds.
 */

export const WORKFLOW_RUN_KINDS = ["assistant_turn", "order_review", "order_decision", "order_confirm", "order_cancel"] as const;
export type WorkflowRunKind = (typeof WORKFLOW_RUN_KINDS)[number];

export const WORKFLOW_RUN_STATUSES = ["running", "completed", "waiting_for_customer", "rejected", "failed"] as const;
export type WorkflowRunStatus = (typeof WORKFLOW_RUN_STATUSES)[number];

export const WORKFLOW_STEP_KINDS = ["node", "tool", "model", "check"] as const;
export type WorkflowStepKind = (typeof WORKFLOW_STEP_KINDS)[number];

export const WORKFLOW_STEP_STATUSES = ["completed", "failed", "skipped", "fallback", "waiting"] as const;
export type WorkflowStepStatus = (typeof WORKFLOW_STEP_STATUSES)[number];

/** Nodes of the assistant graph, of the order graph and the order checks reported inside it. */
export const WORKFLOW_NODES = [
  "supervisor",
  "interpret",
  "availability",
  "menu",
  "knowledge",
  "weather",
  "kitchen",
  "recommend",
  "draft",
  "service",
  "orders",
  "respond",
  "clock",
  "review",
  "evaluate",
  "await_customer",
  "record",
  "change",
  "execute",
  "cancel",
  "edit",
  "timing",
] as const;
export type WorkflowNodeName = (typeof WORKFLOW_NODES)[number];

export const RETRIEVAL_STEP_NAMES = [
  "query_analysis",
  "retrieval_decision",
  "query_rewrite",
  "metadata_filter",
  "bm25",
  "semantic",
  "rrf",
  "rerank",
  "relevance",
  "corrective_retrieval",
  "generation",
  "grounding_validation",
  "quoted_answer",
  "extractive_answer",
] as const;
export type RetrievalStepName = (typeof RETRIEVAL_STEP_NAMES)[number];

export const ORDER_CHECK_DETAILS = [
  "dishes",
  "draftRevision",
  "draftChanged",
  "partlyReady",
  "unavailable",
  "freshDishes",
  "stations",
  "busy",
  "estimatedMinutes",
  "normalMinutes",
] as const;
export type OrderCheckDetail = (typeof ORDER_CHECK_DETAILS)[number];

export const DECISION_KINDS = ["serve", "continue", "reduce", "replace", "remove", "confirm", "cancel", "edit"] as const;
export type WorkflowDecisionKind = (typeof DECISION_KINDS)[number];

export type WorkflowProvider = "cerebras" | "gemini";
export type RetrievalMethod = "hybrid" | "keyword" | "semantic" | "none";

/** Tokens as the providers reported them; null: no call reported that count. */
export interface WorkflowTokens {
  input: number | null;
  output: number | null;
  reasoning: number | null;
  cachedInput: number | null;
}

export interface WorkflowCorrelation {
  turnId: string | null;
  reviewId: string | null;
  reviewVersion: number | null;
  orderId: string | null;
}

export interface WorkflowRetrievalMetrics {
  method: RetrievalMethod;
  semantic: string;
  documents: number;
  durationMs: number;
}

/** Measured for one run. Counts of operations that did not run are 0; unmeasured values are null. */
export interface WorkflowMetrics {
  /** null while the run is running. */
  durationMs: number | null;
  steps: number;
  toolCalls: number;
  llmCalls: number;
  embeddingCalls: number;
  providerCalls: number;
  fallbacks: number;
  tokens: WorkflowTokens;
  providers: WorkflowProvider[];
  /** As the providers reported them. */
  models: string[];
  /** Tools that ran, in order. */
  tools: WorkflowNodeName[];
  retrieval: WorkflowRetrievalMetrics | null;
  /** Error categories (codes). */
  errors: string[];
}

export interface WorkflowRunSummary {
  runId: string;
  kind: WorkflowRunKind;
  status: WorkflowRunStatus;
  outcome: string | null;
  error: string | null;
  /** message, action:<type>, review, decision:<kind>, confirm or cancel. */
  trigger: string;
  /** An idempotent retry: a stored result, no new work. */
  replayed: boolean;
  replayOf: string | null;
  correlation: WorkflowCorrelation;
  intent: string | null;
  intents: string[];
  route: "action" | "rules" | "model" | null;
  aiUnavailable: string | null;
  humanApproval: "waiting" | "received" | null;
  startedAt: number;
  endedAt: number | null;
  metrics: WorkflowMetrics;
  eventCount: number;
  /** Events past the per-run limit were not kept. */
  truncated: boolean;
}

export interface WorkflowStepRef {
  node: WorkflowNodeName;
  kind: WorkflowStepKind;
}

export interface WorkflowStep extends WorkflowStepRef {
  status: WorkflowStepStatus;
  durationMs: number | null;
  /** Short code-written text; "" when absent or refused by the allowlist. */
  summary: string;
  details: Partial<Record<OrderCheckDetail, number | boolean>> | null;
}

export interface WorkflowProviderCall {
  provider: WorkflowProvider;
  model: string;
  purpose: "generation" | "embedding";
  /** ok, or the classified error kind. */
  outcome: string;
  fallback: boolean;
  durationMs: number;
  tokens: WorkflowTokens;
}

export interface WorkflowRetrievalStep {
  name: RetrievalStepName;
  status: "completed" | "skipped" | "fallback" | "failed";
  durationMs: number;
  cycle: number;
  summary: string;
}

export interface WorkflowRetrieval {
  decision: "retrieve" | "not_needed" | "tools_only";
  method: RetrievalMethod;
  semantic: string;
  grade: "sufficient" | "insufficient" | "not_needed";
  cycles: number;
  corrected: boolean;
  documents: number;
  durationMs: number;
  answer: "answered" | "abstained" | "needs_tools" | "not_needed";
  generation: "llm" | "quoted" | "extractive" | "none";
  citations: number;
  problems: string[];
  steps: WorkflowRetrievalStep[];
}

export interface WorkflowHumanInput {
  state: "waiting" | "received";
  decision: WorkflowDecisionKind | null;
  reviewVersion: number | null;
  /** Open questions while waiting. */
  pending: number | null;
}

interface WorkflowEventBase {
  seq: number;
  cursor: string;
  runId: string;
  at: number;
}

export type WorkflowEvent = WorkflowEventBase &
  (
    | { type: "run_started"; run: WorkflowRunSummary }
    | { type: "step_started"; step: WorkflowStepRef }
    | { type: "step_completed"; step: WorkflowStep }
    | { type: "provider_call"; call: WorkflowProviderCall }
    | { type: "retrieval"; retrieval: WorkflowRetrieval }
    | { type: "human_input"; human: WorkflowHumanInput }
    | { type: "replay"; replayOf: string | null }
    | { type: "run_completed"; run: WorkflowRunSummary }
  );

export type WorkflowEventType = WorkflowEvent["type"];

export interface WorkflowTotals {
  runs: number;
  toolCalls: number;
  llmCalls: number;
  embeddingCalls: number;
  providerCalls: number;
  fallbacks: number;
  tokens: WorkflowTokens;
  errors: Record<string, number>;
}

export interface WorkflowHistoryLimits {
  runsPerSession: number;
  eventsPerRun: number;
  bytesPerSession: number;
  retentionMinutes: number;
  streamSeconds: number;
  streamsPerSession: number;
}

/** `GET /api/workflow/runs`: the caller's runs, oldest first. */
export interface WorkflowRunsPage {
  sessionId: string;
  /** Where a live stream continues from. */
  cursor: string;
  runs: WorkflowRunSummary[];
  totals: WorkflowTotals;
  /** Older runs of this session were dropped (limits). */
  evicted: boolean;
  limits: WorkflowHistoryLimits;
}

/** `GET /api/workflow/runs/{runId}`: one run with every event kept for it, in order. */
export interface WorkflowRunRecord {
  run: WorkflowRunSummary;
  events: WorkflowEvent[];
}

export type WorkflowResetReason = "unknown_cursor" | "evicted";
export type WorkflowEndReason = "timeout" | "session_ended" | "evicted" | "shutdown";

/** One message of `GET /api/workflow/events`. */
export type WorkflowStreamMessage =
  | { type: "ready"; sessionId: string; cursor: string; streamSeconds: number; heartbeatSeconds: number }
  | { type: "reset"; reason: WorkflowResetReason }
  | { type: "end"; reason: WorkflowEndReason }
  | { type: "event"; event: WorkflowEvent };

/** `{epoch}-{seq}`. */
export function parseCursor(cursor: string): { epoch: string; seq: number } | null {
  const match = /^([0-9a-f]{8})-([0-9]{1,9})$/.exec(cursor);
  return match ? { epoch: match[1], seq: Number(match[2]) } : null;
}
