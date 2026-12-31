/**
 * Builds the drawn workflow graph of one run from its recorded events.
 *
 * Only what the events say is drawn: a node exists because a step of it was
 * recorded, its state comes from the recorded step statuses, and its duration
 * is the measured one. The single exception is the request node, which stands
 * for the request that started the run (its `run_started` event or summary);
 * it has no duration. A step without its end (still running, or not kept when
 * a run was cut at the backend's limit) is "running" while the run runs and
 * "unknown" after it ended.
 *
 * Steps of one node (the node itself and its tool or model step) are one
 * occurrence; a node that runs again later in the same run (the order graph's
 * pause for the guest) is a new occurrence. Provider calls are attached to a
 * node only when it is unambiguous: the backend sends them from model routing
 * (`interpret`) and from the knowledge tool only, so a call made while exactly
 * one of those was running belongs to it; otherwise it is listed for the run.
 *
 * Layout: assistant turns use the graph's fixed stages (supervisor, model
 * routing, the tools that ran in parallel, recommendation, response); order
 * runs are drawn in the order the steps ran, with the kitchen engine's checks
 * side by side before the decision engine that ran them.
 */
import type {
  OrderCheckDetail,
  WorkflowEvent,
  WorkflowHumanInput,
  WorkflowNodeName,
  WorkflowProviderCall,
  WorkflowRetrieval,
  WorkflowRunSummary,
  WorkflowStepKind,
  WorkflowStepStatus,
} from "@/types/workflow";
import { nodeLabel, REPLAY_ABOUT, REQUEST_ABOUT, triggerLabel } from "./labels";

export type NodeState = "not_run" | "running" | "completed" | "waiting" | "failed" | "fallback" | "skipped" | "unknown";

export interface StepRecord {
  kind: WorkflowStepKind;
  /** null when the step's start was not kept. */
  startedSeq: number | null;
  endedSeq: number | null;
  /** null while it runs. */
  status: WorkflowStepStatus | null;
  durationMs: number | null;
  summary: string;
  details: Partial<Record<OrderCheckDetail, number | boolean>> | null;
}

export interface GraphNode {
  /** Stable for one run: `request`, `replay` or `{node}:{occurrence}`. */
  id: string;
  type: "request" | "step" | "replay";
  node: WorkflowNodeName | null;
  label: string;
  role: string;
  about: string;
  state: NodeState;
  steps: StepRecord[];
  calls: WorkflowProviderCall[];
  retrieval: WorkflowRetrieval | null;
  human: WorkflowHumanInput[];
  /** Measured: the node step's duration, else the longest of its steps. */
  durationMs: number | null;
  startSeq: number;
  endSeq: number | null;
  layer: number;
  /** Replay nodes: the run whose stored result was returned. */
  replayOf: string | null;
}

export interface RunGraph {
  /** The newest summary known: from `run_completed`, `run_started`, or the one given. */
  run: WorkflowRunSummary | null;
  nodes: GraphNode[];
  layers: GraphNode[][];
  /** Provider calls that could not be tied to one node. */
  unattributedCalls: WorkflowProviderCall[];
  /** Every provider call, in order. */
  calls: WorkflowProviderCall[];
  started: boolean;
  finished: boolean;
  /** The events begin after the run started (the start was not received). */
  missingStart: boolean;
  /** The node the last event was about. */
  activeNodeId: string | null;
  /** Assistant tools that did not run (shown grey), once the run has finished. */
  notRun: WorkflowNodeName[];
  eventCount: number;
}

const PROVIDER_NODES = new Set<WorkflowNodeName>(["interpret", "knowledge"]);
const ENGINE_CHECKS = new Set<WorkflowNodeName>(["availability", "kitchen", "timing"]);
const ASSISTANT_TOOLS: WorkflowNodeName[] = ["clock", "interpret", "availability", "menu", "knowledge", "weather", "kitchen", "recommend", "draft", "service", "orders"];
// The clock is read right after the supervisor, before any branch (and before model routing).
const ASSISTANT_STAGE: Partial<Record<WorkflowNodeName, number>> = {
  supervisor: 1,
  clock: 2,
  interpret: 3,
  availability: 4,
  menu: 4,
  knowledge: 4,
  weather: 4,
  kitchen: 4,
  draft: 4,
  service: 4,
  orders: 4,
  recommend: 5,
  respond: 6,
};

function newNode(id: string, type: GraphNode["type"], node: WorkflowNodeName | null, startSeq: number): GraphNode {
  const label = node ? nodeLabel(node) : { label: type === "replay" ? "Stored result" : "Customer request", role: type === "replay" ? "Repeat" : "Request", about: type === "replay" ? REPLAY_ABOUT : REQUEST_ABOUT };
  return {
    id,
    type,
    node,
    ...label,
    state: "completed",
    steps: [],
    calls: [],
    retrieval: null,
    human: [],
    durationMs: null,
    startSeq,
    endSeq: null,
    layer: 0,
    replayOf: null,
  };
}

function stateOf(node: GraphNode, finished: boolean): NodeState {
  if (node.type !== "step") return "completed";
  if (node.steps.some((step) => step.status === null)) return finished ? "unknown" : "running";
  const statuses = node.steps.map((step) => step.status);
  if (statuses.length === 0) return "unknown";
  if (statuses.includes("failed")) return "failed";
  if (statuses.includes("waiting")) return "waiting";
  if (statuses.every((status) => status === "skipped")) return "skipped";
  const fallback =
    statuses.includes("fallback") || node.calls.some((call) => call.fallback) || (node.retrieval?.steps.some((step) => step.status === "fallback") ?? false);
  return fallback ? "fallback" : "completed";
}

function durationOf(node: GraphNode): number | null {
  const own = node.steps.find((step) => step.kind === "node" && step.durationMs !== null && step.status !== "skipped");
  if (own) return own.durationMs;
  const measured = node.steps.filter((step) => step.durationMs !== null && step.status !== "skipped").map((step) => step.durationMs as number);
  return measured.length > 0 ? Math.max(...measured) : null;
}

/** Sorted by seq, each event once. */
export function orderedEvents(events: readonly WorkflowEvent[]): WorkflowEvent[] {
  const bySeq = new Map<number, WorkflowEvent>();
  for (const event of events) bySeq.set(event.seq, event);
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

function build(events: readonly WorkflowEvent[], summary: WorkflowRunSummary | null, summaryCounts: boolean): RunGraph {
  const nodes: GraphNode[] = [];
  const open = new Map<WorkflowNodeName, GraphNode>();
  const latest = new Map<WorkflowNodeName, GraphNode>();
  const occurrences = new Map<WorkflowNodeName, number>();
  const calls: WorkflowProviderCall[] = [];
  const unattributed: WorkflowProviderCall[] = [];
  let run = summary;
  let started = false;
  let finished = false;
  let request: GraphNode | null = null;
  let active: string | null = null;

  const occurrence = (name: WorkflowNodeName, seq: number): GraphNode => {
    const index = (occurrences.get(name) ?? 0) + 1;
    occurrences.set(name, index);
    const node = newNode(`${name}:${index}`, "step", name, seq);
    nodes.push(node);
    open.set(name, node);
    latest.set(name, node);
    return node;
  };

  for (const event of events) {
    switch (event.type) {
      case "run_started":
        started = true;
        if (!run || run.status === "running" || run.runId !== event.run.runId) run = event.run;
        request = newNode("request", "request", null, event.seq);
        request.endSeq = event.seq;
        nodes.unshift(request);
        active = request.id;
        break;
      case "step_started": {
        const node = open.get(event.step.node) ?? occurrence(event.step.node, event.seq);
        node.steps.push({ kind: event.step.kind, startedSeq: event.seq, endedSeq: null, status: null, durationMs: null, summary: "", details: null });
        active = node.id;
        break;
      }
      case "step_completed": {
        const { step } = event;
        const node = open.get(step.node) ?? occurrence(step.node, event.seq);
        let record = [...node.steps].reverse().find((candidate) => candidate.kind === step.kind && candidate.status === null);
        if (!record) {
          record = { kind: step.kind, startedSeq: null, endedSeq: null, status: null, durationMs: null, summary: "", details: null };
          node.steps.push(record);
        }
        record.endedSeq = event.seq;
        record.status = step.status;
        record.durationMs = step.durationMs;
        record.summary = step.summary;
        record.details = step.details;
        if (node.steps.every((candidate) => candidate.status !== null)) {
          open.delete(step.node);
          node.endSeq = event.seq;
        }
        active = node.id;
        break;
      }
      case "provider_call": {
        calls.push(event.call);
        const candidates = [...open.values()].filter((node) => node.node !== null && PROVIDER_NODES.has(node.node));
        const withModel = candidates.filter((node) => node.steps.some((step) => step.kind === "model" && step.status === null));
        const owner = withModel.length === 1 ? withModel[0] : candidates.length === 1 ? candidates[0] : null;
        if (owner) {
          owner.calls.push(event.call);
          active = owner.id;
        } else unattributed.push(event.call);
        break;
      }
      case "retrieval": {
        const owner = open.get("knowledge") ?? latest.get("knowledge");
        if (owner) {
          owner.retrieval = event.retrieval;
          active = owner.id;
        }
        break;
      }
      case "human_input": {
        const owner = open.get("await_customer") ?? latest.get("await_customer");
        if (owner) {
          owner.human.push(event.human);
          active = owner.id;
        }
        break;
      }
      case "replay": {
        const node = newNode("replay", "replay", null, event.seq);
        node.endSeq = event.seq;
        node.replayOf = event.replayOf;
        nodes.push(node);
        active = node.id;
        break;
      }
      case "run_completed":
        finished = true;
        run = event.run;
        break;
    }
  }

  // A summary newer than the events (a list read) also tells that the run ended.
  if (summaryCounts && run && run.status !== "running") finished = true;
  const missingStart = !started && events.length > 0;
  if (!request && run) {
    // The start was not received (joined a running run late): the request is known from the summary.
    request = newNode("request", "request", null, 0);
    nodes.unshift(request);
  }
  if (request && run) {
    request.label = triggerLabel(run);
    request.role = "Request";
  }
  for (const node of nodes) {
    node.state = stateOf(node, finished);
    node.durationMs = node.type === "step" ? durationOf(node) : null;
    if (node.node) {
      const label = nodeLabel(node.node, node.steps.map((step) => step.kind));
      node.label = label.label;
      node.role = label.role;
      node.about = label.about;
    }
  }
  const layers = layout(nodes, run?.kind ?? null);
  const ran = new Set(nodes.filter((node) => node.state !== "skipped" && node.node).map((node) => node.node as WorkflowNodeName));
  const notRun = finished && run?.kind === "assistant_turn" && !run.replayed ? ASSISTANT_TOOLS.filter((tool) => !ran.has(tool)) : [];
  return {
    run,
    nodes,
    layers,
    unattributedCalls: unattributed,
    calls,
    started,
    finished,
    missingStart,
    activeNodeId: active,
    notRun,
    eventCount: events.length,
  };
}

function layout(nodes: GraphNode[], kind: WorkflowRunSummary["kind"] | null): GraphNode[][] {
  const layers: GraphNode[][] = [];
  const request = nodes.filter((node) => node.type === "request");
  const replay = nodes.filter((node) => node.type === "replay");
  const steps = nodes.filter((node) => node.type === "step");
  if (request.length) layers.push(request);
  if (replay.length) layers.push(replay);
  if (kind === "assistant_turn") {
    const stages = new Map<number, GraphNode[]>();
    for (const node of steps) {
      const stage = (node.node && ASSISTANT_STAGE[node.node]) ?? 4;
      stages.set(stage, [...(stages.get(stage) ?? []), node]);
    }
    for (const stage of [...stages.keys()].sort((a, b) => a - b)) layers.push(stages.get(stage)!.sort((a, b) => a.startSeq - b.startSeq));
  } else {
    // The decision engine is drawn after the checks it ran.
    const key = (node: GraphNode) => (node.node === "evaluate" ? (node.endSeq ?? Number.MAX_SAFE_INTEGER) : node.startSeq);
    const sorted = [...steps].sort((a, b) => key(a) - key(b) || a.startSeq - b.startSeq);
    let checks: GraphNode[] | null = null;
    for (const node of sorted) {
      const isCheck = node.node !== null && ENGINE_CHECKS.has(node.node) && node.steps.some((step) => step.kind === "check");
      if (isCheck) {
        if (!checks) {
          checks = [];
          layers.push(checks);
        }
        checks.push(node);
        continue;
      }
      checks = null;
      layers.push([node]);
    }
  }
  layers.forEach((layer, index) => {
    for (const node of layer) node.layer = index;
  });
  return layers;
}

/**
 * The graph of a run's events. With `upto`, the graph as it stood after the
 * first `upto` events (a replay frame): the layout is the whole run's, nodes
 * not reached yet are "not_run".
 */
export function buildRunGraph(events: readonly WorkflowEvent[], options: { summary?: WorkflowRunSummary | null; upto?: number } = {}): RunGraph {
  const ordered = orderedEvents(events);
  const full = build(ordered, options.summary ?? null, true);
  if (options.upto === undefined || options.upto >= ordered.length) return full;
  const prefix = build(ordered.slice(0, Math.max(0, options.upto)), options.summary ?? null, false);
  const reached = new Map(prefix.nodes.map((node) => [node.id, node]));
  const nodes = full.nodes.map((node): GraphNode => {
    const seen = reached.get(node.id);
    if (seen) return { ...seen, layer: node.layer };
    return { ...node, state: "not_run", steps: [], calls: [], retrieval: null, human: [], durationMs: null, endSeq: null };
  });
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return {
    ...prefix,
    run: full.run,
    nodes,
    layers: full.layers.map((layer) => layer.map((node) => byId.get(node.id)!)),
    notRun: [],
  };
}

/** A one-line description of an event, for replay progress and announcements. */
export function describeEvent(event: WorkflowEvent): string {
  switch (event.type) {
    case "run_started":
      return "Request received";
    case "run_completed":
      return "Run finished";
    case "replay":
      return "Stored result returned; nothing ran again";
    case "step_started":
    case "step_completed": {
      const label = nodeLabel(event.step.node, [event.step.kind]).label;
      const kind = event.step.kind === "tool" ? " (tool call)" : event.step.kind === "model" ? " (model call)" : "";
      if (event.type === "step_started") return `${label}${kind} started`;
      const status = event.step.status;
      const verb = status === "completed" ? "completed" : status === "waiting" ? "is waiting for the guest" : status === "skipped" ? "skipped" : status === "fallback" ? "used a fallback" : "failed";
      return `${label}${kind} ${verb}`;
    }
    case "provider_call":
      return `${event.call.purpose === "embedding" ? "Embedding" : "Model"} call${event.call.fallback ? " (fallback)" : ""} ${event.call.outcome === "ok" ? "answered" : "failed"}`;
    case "retrieval":
      return `Retrieval kept ${event.retrieval.documents} section${event.retrieval.documents === 1 ? "" : "s"}`;
    case "human_input":
      return event.human.state === "waiting" ? "Waiting for the guest's decision" : "Guest decision received";
  }
}
