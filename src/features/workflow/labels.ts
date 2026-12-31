/**
 * Names and short descriptions for the workflow view. Everything here is
 * written in this code: the backend sends only fixed node names, codes and
 * counts. A code without a label is shown as the code itself (it matched the
 * backend's code pattern at the trust boundary).
 */
import type { RetrievalStepName, WorkflowNodeName, WorkflowRunKind, WorkflowRunSummary, WorkflowStepKind } from "@/types/workflow";

export interface NodeLabel {
  label: string;
  role: string;
  /** What this component does in Baratie, independent of any run. */
  about: string;
}

/** Nodes of the assistant graph (app.orchestration) and of the order graph (app.ordering). */
export const NODE_LABELS: Record<WorkflowNodeName, NodeLabel> = {
  supervisor: { label: "Supervisor", role: "Router", about: "Reads the request, decides its category and picks the tools to run, using fixed rules first." },
  interpret: { label: "Model routing", role: "LLM router", about: "Asks a language model to pick one routing choice when the rules cannot place a message. Its choice is checked before anything runs." },
  availability: { label: "Inventory tool", role: "Tool", about: "Checks this visit's kitchen stock for the dishes asked about." },
  menu: { label: "Menu lookup", role: "Tool", about: "Looks up dishes, sections and prices in the menu." },
  knowledge: { label: "Knowledge retrieval", role: "RAG tool", about: "Searches Baratie's curated menu and policy notes and answers only from what it finds, with citations." },
  weather: { label: "Weather tool", role: "Tool", about: "Reads the weather used for weather-based suggestions (scripted in the demo unless live weather is on)." },
  kitchen: { label: "Kitchen load tool", role: "Tool", about: "Reads this visit's kitchen: ready stock, stations and waiting times." },
  recommend: { label: "Recommendation agent", role: "Agent", about: "Ranks dishes from the kitchen's answer against the guest's limits (diet, spice, price, time)." },
  draft: { label: "Draft order", role: "Tool", about: "Applies an explicit change to the guest's draft order." },
  service: { label: "Table service", role: "Tool", about: "Records a simulated table service request (water, tissues, cleaning, cutlery, bill)." },
  orders: { label: "Order status", role: "Tool", about: "Reads the status of orders placed in this visit. Read-only." },
  respond: { label: "Response", role: "Composer", about: "Writes the reply from the tools' results." },
  clock: {
    label: "Restaurant clock",
    role: "Tool",
    about: "Reads the server's clock in India Standard Time for an order-related turn: the menu being served, and when orders start again. The browser's clock is never used.",
  },
  review: { label: "Order request check", role: "Check", about: "Validates the order request and syncs the draft before the kitchen review." },
  evaluate: { label: "Decision engine", role: "Agent", about: "Combines the kitchen checks into the order review and the questions the guest must answer." },
  await_customer: { label: "Human approval", role: "Human in the loop", about: "Pauses the order workflow until the guest decides. Nothing is ordered without the guest's explicit confirmation." },
  record: { label: "Record decision", role: "Step", about: "Records the guest's choice for one open question." },
  change: { label: "Apply change", role: "Step", about: "Changes the order as the guest chose (replace, reduce or remove a dish)." },
  execute: { label: "Order execution", role: "Step", about: "Places the order and deducts kitchen stock exactly once." },
  cancel: { label: "Cancel order", role: "Step", about: "Closes the review without ordering." },
  edit: { label: "Edit order", role: "Step", about: "Closes the review so the guest can change the dishes." },
  timing: { label: "Timing check", role: "Check", about: "Estimates when the dishes will be ready." },
};

/** In order runs the inventory and kitchen steps are the kitchen engine's checks. */
const CHECK_LABELS: Partial<Record<WorkflowNodeName, NodeLabel>> = {
  availability: { label: "Inventory check", role: "Check", about: "Checks each dish of the order against this visit's ready stock." },
  kitchen: { label: "Kitchen load check", role: "Check", about: "Checks which stations cook fresh dishes and how busy they are." },
};

export function nodeLabel(node: WorkflowNodeName, kinds: readonly WorkflowStepKind[] = []): NodeLabel {
  if (kinds.includes("check")) return CHECK_LABELS[node] ?? NODE_LABELS[node];
  return NODE_LABELS[node];
}

export const REQUEST_ABOUT = "The request that started this run.";
export const REPLAY_ABOUT = "An identical repeat of an earlier request. The stored result was returned; nothing ran again.";

export const RETRIEVAL_LABELS: Record<RetrievalStepName, string> = {
  query_analysis: "Query analysis",
  retrieval_decision: "Retrieval decision",
  query_rewrite: "Query rewrite",
  metadata_filter: "Metadata filter",
  bm25: "BM25 keyword search",
  semantic: "Semantic search",
  rrf: "RRF fusion",
  rerank: "Reranking",
  relevance: "Relevance grading",
  corrective_retrieval: "Corrective retrieval",
  generation: "Answer generation",
  grounding_validation: "Grounding check",
  quoted_answer: "Quoted answer",
  extractive_answer: "Extractive answer",
};

/** The retrieval steps drawn on the knowledge node itself. */
export const PIPELINE_STEPS: { name: RetrievalStepName; short: string }[] = [
  { name: "bm25", short: "BM25" },
  { name: "semantic", short: "Semantic" },
  { name: "rrf", short: "RRF" },
  { name: "rerank", short: "Rerank" },
];

export const INTENT_LABELS: Record<string, string> = {
  FOOD_ORDER: "Food order",
  FOOD_RECOMMENDATION: "Recommendation",
  MENU_QUERY: "Menu question",
  AVAILABILITY_QUERY: "Availability question",
  RESTAURANT_POLICY: "Restaurant question",
  SERVICE_REQUEST: "Table service",
  ORDER_STATUS: "Order status",
  ORDER_MODIFICATION: "Order change",
  GENERAL_CONVERSATION: "Conversation",
  CLARIFICATION_REQUIRED: "Needs clarification",
};

export function intentLabel(intent: string | null): string | null {
  if (!intent) return null;
  return INTENT_LABELS[intent] ?? intent;
}

const ACTION_LABELS: Record<string, string> = {
  check_availability: "Check availability",
  browse_menu: "Browse the menu",
  recommend: "Recommend",
  set_constraints: "Set preferences",
  service_request: "Table service",
  place_order: "Place order",
  order_status: "Order status",
  modify_order: "Change order",
};

const DECISION_LABELS: Record<string, string> = {
  serve: "Serving choice",
  continue: "Accept the wait",
  reduce: "Reduce",
  replace: "Replace a dish",
  remove: "Remove a dish",
  confirm: "Confirm",
  cancel: "Cancel",
  edit: "Edit",
};

export function decisionLabel(decision: string | null): string | null {
  if (!decision) return null;
  return DECISION_LABELS[decision] ?? decision;
}

const RUN_KIND_LABELS: Record<WorkflowRunKind, string> = {
  assistant_turn: "Assistant turn",
  order_review: "Order review",
  order_decision: "Guest decision",
  order_confirm: "Confirmation",
  order_cancel: "Cancellation",
};

export function runKindLabel(kind: WorkflowRunKind): string {
  return RUN_KIND_LABELS[kind];
}

/** What started the run, e.g. "Guest message", "Action: Recommend", "Decision: Replace a dish". */
export function triggerLabel(run: Pick<WorkflowRunSummary, "kind" | "trigger">): string {
  const [head, rest] = run.trigger.split(":", 2);
  if (run.kind === "assistant_turn") {
    if (head === "message") return "Guest message";
    if (head === "action" && rest) return `Action: ${ACTION_LABELS[rest] ?? rest}`;
    return run.trigger;
  }
  if (head === "decision" && rest) return `Decision: ${decisionLabel(rest)}`;
  if (head === "review") return "Order review request";
  if (head === "confirm") return "Confirmation request";
  if (head === "cancel") return "Cancellation request";
  return run.trigger;
}

/** A short title for the run lists: the category, then what happened. */
export function runTitle(run: WorkflowRunSummary): string {
  if (run.replayed) return `${runKindLabel(run.kind)} (repeat)`;
  if (run.kind === "assistant_turn") return intentLabel(run.intent) ?? triggerLabel(run);
  if (run.kind === "order_decision") return triggerLabel(run);
  return runKindLabel(run.kind);
}

export const RUN_STATUS_LABELS: Record<WorkflowRunSummary["status"], string> = {
  running: "Running",
  completed: "Completed",
  waiting_for_customer: "Waiting for the guest",
  rejected: "Refused",
  failed: "Failed",
};

const OUTCOME_LABELS: Record<string, string> = {
  started: "review started",
  applied: "decision applied",
  changed: "order changed",
  confirmed: "order placed",
  cancelled: "cancelled",
  editing: "closed for editing",
  completed: "answered",
  partial: "partly answered",
  needs_clarification: "asked a question",
  not_supported: "not supported",
};

export function outcomeLabel(outcome: string | null): string | null {
  if (!outcome) return null;
  return OUTCOME_LABELS[outcome] ?? outcome.replaceAll("_", " ");
}

export const PROVIDER_LABELS: Record<string, string> = { cerebras: "Cerebras", gemini: "Gemini" };

export const RETRIEVAL_METHOD_LABELS: Record<string, string> = {
  hybrid: "Hybrid (BM25 + semantic)",
  keyword: "Keyword (BM25)",
  semantic: "Semantic",
  none: "None",
};

export const CHECK_DETAIL_LABELS: Record<string, string> = {
  dishes: "Dishes",
  draftRevision: "Draft revision",
  draftChanged: "Draft updated",
  partlyReady: "Partly ready",
  unavailable: "Unavailable",
  freshDishes: "Cooked fresh",
  stations: "Stations",
  busy: "Kitchen busy",
  estimatedMinutes: "Estimate (min)",
  normalMinutes: "Normal (min)",
};

/** "12 ms", "1.4 s". Durations are measured by the backend; null means not measured. */
export function formatDuration(ms: number | null): string | null {
  if (ms === null) return null;
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

/** The first 8 characters of a run ID, as shown; the full ID is kept for the title. */
export function shortRunId(runId: string): string {
  return runId.slice(0, 8);
}
