import { beforeEach, describe, expect, it } from "vitest";
import { createApiServices } from "@/services/api/client";
import { apiError, createFakeFetch, json, wireSession } from "@/services/api/testing/fakeBackend";
import { mockTableService, MOCK_SERVICE_REPEAT_MS, resetMockKitchen } from "@/services/mockRestaurantService";
import { initialSessionState, useRestaurantStore } from "@/store/restaurantStore";
import type { ServiceKind, ServiceOutcome, ServiceRequestRecord } from "@/types/assistantTurn";
import type { TableId } from "@/types/restaurant";
import { createLiveApp } from "@/features/live/liveApp";
import { useChatStore } from "@/features/live/chat";
import { ServiceDesk, type ServicePort, type ServiceWaiter } from "./serviceDesk";
import type { EnqueueResult } from "./WaiterDirector";

const record = (overrides: Partial<ServiceRequestRecord> = {}): ServiceRequestRecord => ({
  requestId: "sr-1",
  kind: "water",
  tableId: "T3",
  status: "requested",
  simulated: true,
  createdAt: 0,
  replayed: false,
  alreadyRequested: false,
  ...overrides,
});

function gate<T>() {
  let release: (value: T) => void = () => undefined;
  const promise = new Promise<T>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

/** A waiter that records what it was asked to play. */
function fakeWaiter(result: EnqueueResult = "started") {
  const played: [ServiceKind, string, TableId][] = [];
  const active = new Set<ServiceKind>();
  const waiter: ServiceWaiter = {
    enqueueService: (kind, requestId, tableId) => {
      played.push([kind, requestId, tableId]);
      if (result === "started" || result === "queued") active.add(kind);
      return result;
    },
    isActive: (kind) => active.has(kind),
  };
  return { waiter, played, active };
}

describe("ServiceDesk", () => {
  it("confirms only what the port recorded, then hands it to the waiter", async () => {
    const calls: ServiceKind[] = [];
    const port: ServicePort = { request: async (kind) => (calls.push(kind), { type: "recorded", record: record({ kind }) }) };
    const { waiter, played } = fakeWaiter("started");
    const desk = new ServiceDesk(port, waiter, "T3");
    await desk.request("water");
    expect(calls).toEqual(["water"]);
    expect(played).toEqual([["water", "sr-1", "T3"]]);
    expect(desk.getState().notice).toMatchObject({ kind: "water", tone: "success", title: "Water requested for Table 3", detail: "Your waiter is on the way." });
  });

  it("ignores a second tap while the same service is being sent, waits or is brought", async () => {
    const answer = gate<ServiceOutcome>();
    let sent = 0;
    const port: ServicePort = { request: () => (sent++, answer.promise) };
    const { waiter } = fakeWaiter("started");
    const desk = new ServiceDesk(port, waiter, "T3");
    const first = desk.request("bill");
    expect(desk.getState().sending).toEqual({ bill: true });
    expect(desk.isBusy("bill")).toBe(true);
    await desk.request("bill");
    expect(sent).toBe(1);
    answer.release({ type: "recorded", record: record({ kind: "bill" }) });
    await first;
    // Now the waiter has it: still busy, nothing is sent.
    expect(desk.isBusy("bill")).toBe(true);
    await desk.request("bill");
    expect(sent).toBe(1);
  });

  it("an already-open request is not confirmed as new, and is not played twice", async () => {
    const port: ServicePort = { request: async () => ({ type: "recorded", record: record({ alreadyRequested: true }) }) };
    const { waiter, played } = fakeWaiter("duplicate");
    const desk = new ServiceDesk(port, waiter, "T3");
    await desk.request("water");
    expect(played).toHaveLength(1);
    expect(desk.getState().notice).toMatchObject({ tone: "info", title: "Water was already requested for Table 3", detail: "It wasn't requested again. Your waiter has it in hand." });
  });

  it("a failure is never shown as success; a retryable one offers a retry", async () => {
    const outcomes: ServiceOutcome[] = [
      { type: "failed", message: "Please check your connection and try again.", retryable: true, sessionLost: false },
      { type: "failed", message: "This session has sent as many service requests as the demo allows. Please ask a staff member.", retryable: false, sessionLost: false },
    ];
    const port: ServicePort = { request: async () => outcomes.shift()! };
    const { waiter, played } = fakeWaiter();
    const desk = new ServiceDesk(port, waiter, "T3");
    await desk.request("tissues");
    expect(played).toEqual([]);
    expect(desk.getState()).toMatchObject({ retry: { tissues: true }, notice: { tone: "error", title: "Tissues weren't requested", detail: "Please check your connection and try again. Tap it again to retry." } });
    await desk.request("tissues");
    expect(desk.getState().retry).toEqual({});
    expect(desk.getState().notice).toMatchObject({ tone: "error", detail: "This session has sent as many service requests as the demo allows. Please ask a staff member." });
    // A port that throws is a failure too.
    const broken = new ServiceDesk({ request: () => Promise.reject(new Error("boom")) }, waiter, "T3");
    await broken.request("cutlery");
    expect(broken.getState().notice).toMatchObject({ tone: "error" });
    expect(played).toEqual([]);
  });

  it("an answer from a changed visit is ignored", async () => {
    const { waiter, played } = fakeWaiter();
    const desk = new ServiceDesk({ request: async () => ({ type: "stale" }) }, waiter, "T3");
    await desk.request("cleaning");
    expect(played).toEqual([]);
    expect(desk.getState().notice).toMatchObject({ tone: "error", title: "Table cleaning wasn't requested here" });
  });

  it("a request recorded for another table is confirmed honestly and not animated at this one", async () => {
    const { waiter } = fakeWaiter("elsewhere");
    const desk = new ServiceDesk({ request: async () => ({ type: "recorded", record: record({ tableId: "T5" }) }) }, waiter, "T3");
    await desk.request("water");
    expect(desk.getState().notice).toMatchObject({ tone: "info", title: "Water requested for Table 5", detail: "That is where your visit is seated now. This scene shows Table 3, where your order was served." });
  });
});

describe("live service requests from the experience page", () => {
  beforeEach(() => {
    useChatStore.setState({ busy: false, retryAfterSeconds: null, canRetry: false, services: {} });
    useRestaurantStore.setState({ ...initialSessionState, tableId: "T3", guestCount: 2 });
  });

  const wire = (overrides: Record<string, unknown> = {}) => ({ ...record(), createdAt: "2026-12-30T09:10:00Z", ...overrides });

  function app(fake: ReturnType<typeof createFakeFetch>) {
    let n = 0;
    return createLiveApp(createApiServices({ fetch: fake.fetch, timeouts: { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 1000, streamConnectMs: 1000, streamIdleMs: 1000 } }), {
      newKey: (purpose) => `${purpose}-${String(++n).padStart(16, "0")}`,
    });
  }

  it("records once, logs it for the visit, and says nothing in the chat on failure (quiet)", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    fake.on(
      "POST /api/services/request",
      () => {
        throw new TypeError("offline");
      },
      () => json(201, wire()),
    );
    const live = app(fake);
    const failed = await live.chat.requestService("water", { quiet: true });
    expect(failed).toMatchObject({ type: "failed", retryable: true, sessionLost: false });
    expect(useRestaurantStore.getState().messages).toEqual([]);
    const ok = await live.chat.requestService("water", { quiet: true });
    expect(ok).toMatchObject({ type: "recorded", record: { requestId: "sr-1", tableId: "T3" } });
    const [first, second] = fake.bodies("POST /api/services/request") as { requestKey: string }[];
    expect(second.requestKey).toBe(first.requestKey);
    expect(useRestaurantStore.getState().serviceLog).toEqual([{ requestId: "sr-1", kind: "water", tableId: "T3", at: Date.parse("2026-12-30T09:10:00Z"), alreadyRequested: false }]);
    // The conversation keeps its record of the request.
    expect(useRestaurantStore.getState().messages.at(-1)).toMatchObject({ kind: "service", service: "water" });
  });

  it("an ended visit is a failure that says so, and nothing is recorded", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    fake.on("POST /api/services/request", () => apiError(401, "session_expired", "Your visit timed out."));
    const live = app(fake);
    const outcome = await live.chat.requestService("bill", { quiet: true });
    expect(outcome).toMatchObject({ type: "failed", sessionLost: true, retryable: false });
    expect(useRestaurantStore.getState().serviceLog).toEqual([]);
  });

  it("an answer that arrives after another session became current is dropped", async () => {
    const fake = createFakeFetch();
    const answer = gate<void>();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    fake.on("POST /api/services/request", async () => {
      await answer.promise;
      return json(201, wire());
    });
    fake.on("POST /api/sessions/reset", () => json(200, wireSession({ sessionId: "s-public-0002" })));
    const live = app(fake);
    await live.services.session.ensure({ tableId: "T3", guestCount: 2 });
    const pending = live.chat.requestService("water", { quiet: true });
    await new Promise((resolve) => setTimeout(resolve, 10));
    await live.services.session.reset();
    answer.release();
    expect(await pending).toEqual({ type: "stale" });
    expect(useRestaurantStore.getState().serviceLog).toEqual([]);
  });
});

describe("mock table service", () => {
  beforeEach(() => resetMockKitchen());

  it("records in the tab only and answers a repeat within the window with the open request", async () => {
    const first = await mockTableService.requestService("water", "T3");
    expect(first).toMatchObject({ requestId: "mock-sr-1", kind: "water", tableId: "T3", simulated: true, alreadyRequested: false });
    const again = await mockTableService.requestService("water", "T3");
    expect(again).toMatchObject({ requestId: "mock-sr-1", alreadyRequested: true });
    const other = await mockTableService.requestService("bill", "T3");
    expect(other).toMatchObject({ requestId: "mock-sr-2", alreadyRequested: false });
    expect(mockTableService.recorded().map((r) => r.kind)).toEqual(["water", "bill"]);
    expect(MOCK_SERVICE_REPEAT_MS).toBe(60_000);
  });
});

describe("the visit's service log", () => {
  it("keeps each request once, newest first, and is cleared with the backend session or a new visit", () => {
    useRestaurantStore.setState({ ...initialSessionState, tableId: "T3" });
    const s = () => useRestaurantStore.getState();
    s().logService({ requestId: "a", kind: "water", tableId: "T3", at: 1, alreadyRequested: false });
    s().logService({ requestId: "b", kind: "bill", tableId: "T3", at: 2, alreadyRequested: false });
    s().logService({ requestId: "a", kind: "water", tableId: "T3", at: 3, alreadyRequested: true });
    expect(s().serviceLog.map((e) => e.requestId)).toEqual(["b", "a"]);
    // Changing the order does not drop it; a new session does.
    s().addItem("idli");
    expect(s().serviceLog).toHaveLength(2);
    s().clearServerState();
    expect(s().serviceLog).toEqual([]);
    s().logService({ requestId: "c", kind: "water", tableId: "T3", at: 4, alreadyRequested: false });
    s().startNewSession();
    expect(s().serviceLog).toEqual([]);
  });
});
