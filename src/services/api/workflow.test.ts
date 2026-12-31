import { describe, expect, it } from "vitest";
import type { WorkflowStreamMessage } from "@/types/workflow";
import { createApiServices } from "./client";
import { ApiError, isAbortError } from "./errors";
import { apiError, createFakeFetch, json, sseFrame, sseStream, wireSession } from "./testing/fakeBackend";
import {
  EPOCH,
  ORDER_ID,
  readyFrame,
  runId,
  SESSION,
  wireClockTurn,
  wireConfirmRun,
  wireEvent,
  wirePage,
  wireReviewRun,
  wireRun,
  wireTurn,
} from "./testing/workflowFixtures";
import { parseStreamFrame } from "./workflow";

const TIMEOUTS = { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 1000, streamConnectMs: 1000, streamIdleMs: 1000 };

async function setup() {
  const fake = createFakeFetch();
  const services = createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS });
  fake.on("GET /api/sessions/current", () => json(200, wireSession()));
  await services.session.ensure();
  return { fake, ...services };
}

async function collect(stream: AsyncIterable<WorkflowStreamMessage>): Promise<WorkflowStreamMessage[]> {
  const out: WorkflowStreamMessage[] = [];
  for await (const message of stream) out.push(message);
  return out;
}

const REVIEW_RUN = runId("review");
const CONFIRM_RUN = runId("confirm");

describe("workflow runs", () => {
  it("lists one order's runs read-only, with the session cookie and nothing else", async () => {
    const { fake, workflow } = await setup();
    const review = wireReviewRun(REVIEW_RUN, 41);
    const confirm = wireConfirmRun(CONFIRM_RUN, 92);
    fake.on(`GET /api/workflow/runs?orderId=${ORDER_ID}`, () => json(200, wirePage([review.summary, confirm.summary], 101)));
    const page = await workflow.listRuns({ orderId: ORDER_ID }, { sessionId: SESSION });
    expect(page.cursor).toBe(`${EPOCH}-101`);
    expect(page.runs.map((run) => [run.kind, run.status, run.correlation.orderId])).toEqual([
      ["order_review", "waiting_for_customer", null],
      ["order_confirm", "completed", ORDER_ID],
    ]);
    expect(page.runs[1].startedAt).toBe(Date.UTC(2026, 11, 31, 9, 37, 9, 23));
    expect(page.limits.runsPerSession).toBe(30);
    const call = fake.calls.find((candidate) => candidate.url.startsWith("/api/workflow/"))!;
    expect([call.method, call.credentials, call.mode, call.body]).toEqual(["GET", "same-origin", "same-origin", undefined]);
  });

  it("refuses an answer from another session, a malformed order number and another session as the caller's", async () => {
    const { fake, workflow } = await setup();
    fake.on("GET /api/workflow/runs", () => json(200, wirePage([], 3, { sessionId: "s-public-0002" })));
    await expect(workflow.listRuns({}, { sessionId: SESSION })).rejects.toMatchObject({ code: "session_changed" });
    await expect(workflow.listRuns({ orderId: "BR123" }, { sessionId: SESSION })).rejects.toMatchObject({ code: "invalid_request" });
    await expect(workflow.listRuns({}, { sessionId: "s-public-0009" })).rejects.toMatchObject({ code: "session_changed" });
    expect(fake.count("GET /api/workflow/runs")).toBe(1);
  });

  it("marks the session expired on 401, as other calls do", async () => {
    const { fake, workflow, session } = await setup();
    fake.on("GET /api/workflow/runs", () => apiError(401, "session_expired", "Your visit timed out."));
    await expect(workflow.listRuns({}, { sessionId: SESSION })).rejects.toMatchObject({ code: "session_expired" });
    expect(session.snapshot().status).toBe("expired");
  });

  it("reads one run's events, drops summaries the allowlist refuses and skips unknown event types", async () => {
    const { fake, workflow } = await setup();
    const turn = wireTurn(REVIEW_RUN, 1);
    const events = [...turn.events];
    (events[2] as unknown as { step: { summary: string } }).step.summary = 'guest said "hello?" at me@example.com';
    events.splice(3, 0, wireEvent(REVIEW_RUN, 99, "future_event", { secret: "x" }));
    fake.on(`GET /api/workflow/runs/${REVIEW_RUN}`, () => json(200, { source: "recorded", run: turn.summary, events }));
    const record = await workflow.getRun(REVIEW_RUN, { sessionId: SESSION });
    expect(record.events).toHaveLength(15);
    const supervisor = record.events.find((event) => event.type === "step_completed" && event.step.node === "supervisor");
    expect(supervisor?.type === "step_completed" && supervisor.step.summary).toBe("");
    const respond = record.events.find((event) => event.type === "step_completed" && event.step.node === "respond");
    expect(respond?.type === "step_completed" && respond.step.summary).toBe("completed");
  });

  it("refuses events of another run, a cursor that names another event and a malformed run ID", async () => {
    const { fake, workflow } = await setup();
    const turn = wireTurn(REVIEW_RUN, 1);
    fake.on(`GET /api/workflow/runs/${REVIEW_RUN}`, () =>
      json(200, { source: "recorded", run: turn.summary, events: [...turn.events, wireEvent(CONFIRM_RUN, 20, "replay", { replayOf: null })] }),
    );
    await expect(workflow.getRun(REVIEW_RUN, { sessionId: SESSION })).rejects.toMatchObject({ kind: "protocol", code: "invalid_response" });
    const bad = { ...turn.events[0], cursor: `${EPOCH}-77` };
    fake.on(`GET /api/workflow/runs/${CONFIRM_RUN}`, () => json(200, { source: "recorded", run: wireRun(CONFIRM_RUN), events: [{ ...bad, runId: CONFIRM_RUN }] }));
    await expect(workflow.getRun(CONFIRM_RUN, { sessionId: SESSION })).rejects.toMatchObject({ code: "invalid_response" });
    await expect(workflow.getRun("../orders", { sessionId: SESSION })).rejects.toMatchObject({ code: "invalid_request" });
  });

  it("refuses unknown node names, model IDs with spaces and negative counts", async () => {
    const { fake, workflow } = await setup();
    const cases = [
      wireRun(REVIEW_RUN, { metrics: { tools: ["shell"] } }),
      wireRun(REVIEW_RUN, { metrics: { models: ["gpt 4 <script>"] } }),
      wireRun(REVIEW_RUN, { metrics: { llmCalls: -1 } }),
    ];
    for (const run of cases) {
      fake.on("GET /api/workflow/runs", () => json(200, wirePage([run], 3)));
      await expect(workflow.listRuns({}, { sessionId: SESSION })).rejects.toMatchObject({ code: "invalid_response" });
    }
  });

  it("decodes the restaurant clock step of an order-related turn, and still refuses a near miss", async () => {
    const { fake, workflow } = await setup();
    const turn = wireClockTurn(REVIEW_RUN, 1);
    fake.on(`GET /api/workflow/runs/${REVIEW_RUN}`, () => json(200, { source: "recorded", run: turn.summary, events: turn.events }));
    const record = await workflow.getRun(REVIEW_RUN, { sessionId: SESSION });
    const clock = record.events.find((event) => event.type === "step_completed" && event.step.node === "clock");
    expect(clock?.type === "step_completed" && [clock.step.kind, clock.step.summary]).toEqual([
      "tool",
      "server clock 14:30 Asia/Kolkata: afternoon, ordering open",
    ]);
    expect(record.run.metrics.tools).toEqual(["clock", "draft"]);
    for (const name of ["Clock", "clocks", "time"]) {
      fake.on("GET /api/workflow/runs", () => json(200, wirePage([wireRun(REVIEW_RUN, { metrics: { tools: [name] } })], 3)));
      await expect(workflow.listRuns({}, { sessionId: SESSION })).rejects.toMatchObject({ code: "invalid_response" });
    }
  });

  it("reports a missing run as workflow_run_not_found", async () => {
    const { fake, workflow } = await setup();
    fake.on(`GET /api/workflow/runs/${REVIEW_RUN}`, () => apiError(404, "workflow_run_not_found", "No recorded run with this ID in this session."));
    await expect(workflow.getRun(REVIEW_RUN, { sessionId: SESSION })).rejects.toMatchObject({ status: 404, code: "workflow_run_not_found" });
  });
});

describe("workflow stream", () => {
  it("streams from a cursor: ready, history events, reset and end", async () => {
    const { fake, workflow } = await setup();
    const confirm = wireConfirmRun(CONFIRM_RUN, 92);
    const stream = sseStream([
      `retry: 2000\n${sseFrame("ready", readyFrame(91))}`.replace("event: ready", `id: ${EPOCH}-91\nevent: ready`),
      ": keep-alive\n\n",
      ...confirm.events.map((event) => sseFrame(event.type, event)),
      sseFrame("reset", { type: "reset", reason: "evicted" }),
      sseFrame("end", { type: "end", reason: "timeout" }),
    ]);
    fake.on(`GET /api/workflow/events?after=${EPOCH}-91`, () => stream.response);
    const messages = await collect(workflow.stream({ sessionId: SESSION, after: `${EPOCH}-91`, signal: new AbortController().signal }));
    expect(messages.map((message) => (message.type === "event" ? message.event.type : message.type))).toEqual([
      "ready",
      "run_started",
      "step_started",
      "human_input",
      "step_completed",
      "step_started",
      "step_completed",
      "run_completed",
      "reset",
      "end",
    ]);
    expect(fake.calls.at(-1)!.headers.accept).toBe("text/event-stream");
  });

  it("refuses a stream of another session and reports a stream that stops without end", async () => {
    const { fake, workflow } = await setup();
    fake.on("GET /api/workflow/events", () => sseStream([sseFrame("ready", readyFrame(0, EPOCH, "s-public-0002"))]).response);
    await expect(collect(workflow.stream({ sessionId: SESSION, after: null, signal: new AbortController().signal }))).rejects.toMatchObject({ code: "session_changed" });
    fake.on("GET /api/workflow/events", () => sseStream([sseFrame("ready", readyFrame(0))]).response);
    await expect(collect(workflow.stream({ sessionId: SESSION, after: null, signal: new AbortController().signal }))).rejects.toMatchObject({
      kind: "network",
      code: "stream_interrupted",
      retryable: true,
    });
  });

  it("passes the stream limits with their Retry-After, and stops on abort", async () => {
    const { fake, workflow } = await setup();
    fake.on("GET /api/workflow/events", () => apiError(429, "workflow_stream_limit", "Too many streams.", {}, { "retry-after": "5" }));
    const error = await collect(workflow.stream({ sessionId: SESSION, after: null, signal: new AbortController().signal })).catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 429, code: "workflow_stream_limit", retryAfterSeconds: 5 });

    const hanging = sseStream([sseFrame("ready", readyFrame(0))], "hang");
    fake.on("GET /api/workflow/events", () => hanging.response);
    const controller = new AbortController();
    const iterator = workflow.stream({ sessionId: SESSION, after: null, signal: controller.signal });
    expect((await iterator.next()).value).toMatchObject({ type: "ready" });
    const next = iterator.next();
    controller.abort();
    const aborted = await next.catch((caught: unknown) => caught);
    expect(isAbortError(aborted)).toBe(true);
    await hanging.cancelled;
  });

  it("parses frames strictly and ignores frames it does not use", () => {
    expect(parseStreamFrame("message", "{}")).toBeNull();
    expect(() => parseStreamFrame("ready", "{not json")).toThrow(ApiError);
    expect(() => parseStreamFrame("run_started", JSON.stringify({ ...wireEvent(REVIEW_RUN, 1, "replay", { replayOf: null }) }))).toThrow(ApiError);
    expect(() => parseStreamFrame("end", JSON.stringify({ type: "end", reason: "later" }))).toThrow(ApiError);
    expect(parseStreamFrame("end", JSON.stringify({ type: "end", reason: "session_ended" }))).toEqual({ type: "end", reason: "session_ended" });
  });
});
