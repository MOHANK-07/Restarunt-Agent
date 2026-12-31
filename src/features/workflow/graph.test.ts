import { describe, expect, it } from "vitest";
import {
  runId,
  toEvents,
  toSummary,
  wireConfirmRun,
  wireDecisionRun,
  wireEvent,
  wireReplayRun,
  wireReviewRun,
  wireRun,
  wireClockTurn,
  wireTurn,
} from "@/services/api/testing/workflowFixtures";
import { buildRunGraph, describeEvent, type RunGraph } from "./graph";

const RUN = runId("graph");

function shape(graph: RunGraph) {
  return graph.layers.map((layer) => layer.map((node) => `${node.label}:${node.state}`));
}

describe("workflow graph", () => {
  it("draws an assistant turn by stage, with parallel tools side by side and measured durations", () => {
    const turn = wireTurn(RUN, 1);
    const graph = buildRunGraph(toEvents(turn.events));
    expect(shape(graph)).toEqual([
      ["Guest message:completed"],
      ["Supervisor:completed"],
      ["Inventory tool:completed", "Knowledge retrieval:completed"],
      ["Response:completed"],
    ]);
    const inventory = graph.nodes.find((node) => node.node === "availability")!;
    // The node and its tool call are one node; its duration is the node step's.
    expect(inventory.steps.map((step) => [step.kind, step.status, step.durationMs])).toEqual([
      ["node", "completed", 5],
      ["tool", "completed", 5],
    ]);
    expect(inventory.durationMs).toBe(5);
    expect(graph.nodes[0].durationMs).toBeNull();
    const knowledge = graph.nodes.find((node) => node.node === "knowledge")!;
    expect(knowledge.retrieval?.steps.map((step) => step.name)).toEqual(["query_analysis", "bm25", "semantic", "rrf", "rerank"]);
    expect(graph.finished).toBe(true);
    expect(graph.run?.status).toBe("completed");
    // Only tools that did not run are listed as not run; nothing is invented for them.
    expect(graph.notRun).toEqual(["clock", "interpret", "menu", "weather", "kitchen", "recommend", "draft", "service", "orders"]);
  });

  it("draws the restaurant clock read right after the supervisor, before the tools", () => {
    const turn = wireClockTurn(RUN, 1);
    const graph = buildRunGraph(toEvents(turn.events));
    expect(shape(graph)).toEqual([
      ["Guest message:completed"],
      ["Supervisor:completed"],
      ["Restaurant clock:completed"],
      ["Draft order:completed"],
      ["Response:completed"],
    ]);
    const clock = graph.nodes.find((node) => node.node === "clock")!;
    expect(clock.role).toBe("Tool");
    expect(clock.steps.map((step) => [step.kind, step.status, step.summary])).toEqual([
      ["tool", "completed", "server clock 14:30 Asia/Kolkata: afternoon, ordering open"],
    ]);
    expect(graph.notRun).not.toContain("clock");
    expect(toSummary(turn.summary).metrics.tools).toEqual(["clock", "draft"]);
  });

  it("draws an order review in the order it ran: the kitchen checks before the decision engine, then the pause", () => {
    const review = wireReviewRun(RUN, 41);
    const graph = buildRunGraph(toEvents(review.events));
    expect(shape(graph)).toEqual([
      ["Order review request:completed"],
      ["Order request check:completed"],
      ["Inventory check:completed", "Kitchen load check:completed", "Timing check:completed"],
      ["Decision engine:completed"],
      ["Human approval:waiting"],
    ]);
    const approval = graph.nodes.find((node) => node.node === "await_customer")!;
    expect(approval.human).toEqual([{ state: "waiting", decision: null, reviewVersion: 1, pending: 2 }]);
    const check = graph.nodes.find((node) => node.node === "availability")!;
    expect(check.steps[0].details).toEqual({ dishes: 2, partlyReady: 1, unavailable: 1 });
    expect(graph.notRun).toEqual([]);
  });

  it("keeps a node that runs twice in one run as two nodes (a decision resumes and pauses again)", () => {
    const decision = wireDecisionRun(RUN, 56);
    const graph = buildRunGraph(toEvents(decision.events));
    expect(shape(graph)).toEqual([
      ["Decision: Replace a dish:completed"],
      ["Human approval:completed"],
      ["Apply change:completed"],
      ["Inventory check:completed", "Kitchen load check:completed", "Timing check:completed"],
      ["Decision engine:completed"],
      ["Human approval:waiting"],
    ]);
    const approvals = graph.nodes.filter((node) => node.node === "await_customer");
    expect(approvals.map((node) => [node.id, node.human.map((human) => human.state)])).toEqual([
      ["await_customer:1", ["received"]],
      ["await_customer:2", ["waiting"]],
    ]);
  });

  it("draws the confirmation and a repeated confirmation that ran nothing", () => {
    const confirm = buildRunGraph(toEvents(wireConfirmRun(RUN, 92).events));
    expect(shape(confirm)).toEqual([["Confirmation request:completed"], ["Human approval:completed"], ["Order execution:completed"]]);
    expect(confirm.nodes.find((node) => node.node === "execute")?.durationMs).toBe(8);
    const repeat = buildRunGraph(toEvents(wireReplayRun(runId("repeat"), 99, RUN).events));
    expect(shape(repeat)).toEqual([["Confirmation request:completed"], ["Stored result:completed"]]);
    expect(repeat.nodes[1].replayOf).toBe(RUN);
  });

  it("shows a replay frame: the whole run's layout, reached steps as they stood, the rest not reached", () => {
    const events = toEvents(wireReviewRun(RUN, 41).events);
    const frame = buildRunGraph(events, { upto: 5 });
    expect(shape(frame)).toEqual([
      ["Order review request:completed"],
      ["Order request check:completed"],
      ["Inventory check:running", "Kitchen load check:not_run", "Timing check:not_run"],
      ["Decision engine:running"],
      ["Human approval:not_run"],
    ]);
    expect(frame.finished).toBe(false);
    // The recorded summary is the final one; the frame itself is not finished.
    expect(frame.run?.status).toBe("waiting_for_customer");
    expect(describeEvent(events[4])).toBe("Inventory check started");
    expect(buildRunGraph(events, { upto: events.length })).toEqual(buildRunGraph(events));
  });

  it("marks steps without a recorded end: running while the run runs, unknown after it ended", () => {
    const events = toEvents(wireTurn(RUN, 1).events);
    const live = buildRunGraph(events.slice(0, 7));
    expect(live.nodes.filter((node) => node.state === "running").map((node) => node.label)).toEqual(["Inventory tool", "Knowledge retrieval"]);
    // A run cut at the backend's limit keeps its final event: the open steps are unknown.
    const cut = buildRunGraph([...events.slice(0, 7), events[events.length - 1]]);
    expect(cut.nodes.filter((node) => node.state === "unknown").map((node) => node.label)).toEqual(["Inventory tool", "Knowledge retrieval"]);
  });

  it("joins a run late: the request comes from the summary and the missing start is reported", () => {
    const turn = wireTurn(RUN, 1);
    const graph = buildRunGraph(toEvents(turn.events.slice(3)), { summary: toSummary(turn.summary) });
    expect(graph.missingStart).toBe(true);
    expect(graph.nodes[0]).toMatchObject({ type: "request", label: "Guest message" });
    expect(graph.nodes.some((node) => node.node === "supervisor")).toBe(false);
  });

  it("ties provider calls to model routing or the knowledge tool only when unambiguous, and shows a fallback in purple", () => {
    const id = runId("model");
    const call = (seq: number, fallback: boolean, outcome = "ok") =>
      wireEvent(id, seq, "provider_call", {
        call: { provider: fallback ? "gemini" : "cerebras", model: fallback ? "gemini-2.5-flash" : "llama-3.3-70b", purpose: "generation", outcome, fallback, durationMs: 420, tokens: { input: 120, output: 9, reasoning: null, cachedInput: null } },
      });
    const events = toEvents([
      wireEvent(id, 1, "run_started", { run: wireRun(id, { status: "running", route: "model", endedAt: null, metrics: { durationMs: null } }) }),
      wireEvent(id, 2, "step_started", { step: { node: "supervisor", kind: "node" } }),
      wireEvent(id, 3, "step_completed", { step: { node: "supervisor", kind: "node", status: "completed", durationMs: 1, summary: "", details: null } }),
      wireEvent(id, 4, "step_started", { step: { node: "interpret", kind: "node" } }),
      wireEvent(id, 5, "step_started", { step: { node: "interpret", kind: "model" } }),
      call(6, false, "timeout"),
      call(7, true),
      wireEvent(id, 8, "step_completed", { step: { node: "interpret", kind: "model", status: "completed", durationMs: 900, summary: "gemini gemini-2.5-flash", details: null } }),
      wireEvent(id, 9, "step_completed", { step: { node: "interpret", kind: "node", status: "completed", durationMs: 901, summary: "model: suggest_dishes -> kitchen", details: null } }),
      // Two branches that may call providers run at once: the call cannot be tied to one.
      wireEvent(id, 10, "step_started", { step: { node: "knowledge", kind: "node" } }),
      wireEvent(id, 11, "step_started", { step: { node: "interpret", kind: "node" } }),
      call(12, false),
      wireEvent(id, 13, "step_completed", { step: { node: "interpret", kind: "node", status: "completed", durationMs: 1, summary: "", details: null } }),
      wireEvent(id, 14, "step_completed", { step: { node: "knowledge", kind: "node", status: "completed", durationMs: 2, summary: "", details: null } }),
    ]);
    const graph = buildRunGraph(events);
    const routing = graph.nodes.find((node) => node.id === "interpret:1")!;
    expect(routing.calls.map((c) => [c.provider, c.fallback])).toEqual([
      ["cerebras", false],
      ["gemini", true],
    ]);
    expect(routing.state).toBe("fallback");
    expect(routing.durationMs).toBe(901);
    expect(graph.unattributedCalls).toHaveLength(1);
    expect(graph.calls).toHaveLength(3);
    // Still running: no run_completed, so nothing is listed as not run.
    expect(graph.finished).toBe(false);
    expect(graph.notRun).toEqual([]);
  });

  it("shows a model step that sent no request as skipped, and a failed step as failed", () => {
    const id = runId("skip");
    const events = toEvents([
      wireEvent(id, 1, "run_started", { run: wireRun(id, { status: "running", endedAt: null, metrics: { durationMs: null } }) }),
      wireEvent(id, 2, "step_started", { step: { node: "interpret", kind: "model" } }),
      wireEvent(id, 3, "step_completed", { step: { node: "interpret", kind: "model", status: "skipped", durationMs: 0, summary: "no call sent", details: null } }),
      wireEvent(id, 4, "step_started", { step: { node: "weather", kind: "tool" } }),
      wireEvent(id, 5, "step_completed", { step: { node: "weather", kind: "tool", status: "failed", durationMs: 3000, summary: "", details: null } }),
    ]);
    const graph = buildRunGraph(events);
    expect(graph.nodes.map((node) => [node.label, node.state, node.durationMs])).toEqual([
      ["Guest message", "completed", null],
      ["Model routing", "skipped", null],
      ["Weather tool", "failed", 3000],
    ]);
  });

  it("orders events by seq and keeps each once", () => {
    const events = toEvents(wireConfirmRun(RUN, 92).events);
    const shuffled = [events[3], ...events, events[0], events[6]].reverse();
    expect(buildRunGraph(shuffled)).toEqual(buildRunGraph(events));
  });
});
