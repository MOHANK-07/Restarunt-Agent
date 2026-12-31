import { describe, expect, it } from "vitest";
import type { AssistantAction } from "@/types/assistantTurn";
import { createApiServices } from "./client";
import type { ApiError } from "./errors";
import { apiError, createFakeFetch, json, wireSession, wireTurn } from "./testing/fakeBackend";

const TIMEOUTS = { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 30, streamConnectMs: 1000, streamIdleMs: 1000 };

async function setup() {
  const fake = createFakeFetch();
  let counter = 0;
  const services = createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS, newKey: (purpose) => `${purpose}-${String(++counter).padStart(16, "0")}` });
  fake.on("GET /api/sessions/current", () => json(200, wireSession()));
  await services.session.ensure();
  return { fake, ...services };
}

async function failure(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    return error as ApiError;
  }
  throw new Error("expected a failure");
}

describe("assistant turns", () => {
  it("sends the message with a request key and the cart as context, and converts the answer", async () => {
    const { fake, assistant } = await setup();
    fake.on("POST /api/assistant/message", () => json(200, wireTurn()));
    const turn = await assistant.sendMessage("  Something spicy under ₹300?  ", { cart: [{ foodId: "idli", quantity: 2 }] });
    expect(fake.bodies("POST /api/assistant/message")).toEqual([
      { requestKey: "turn-0000000000000001", message: "Something spicy under ₹300?", cart: [{ foodId: "idli", quantity: 2 }] },
    ]);
    expect(turn.reply.text).toBe("Try the idli.");
    expect(turn.recommendation?.choices[0]).toMatchObject({ total: 30, estimatedMinutes: 8, lines: [{ unitPrice: 30, subtotal: 30 }] });
    // A suggestion this client cannot send back is left out.
    expect(turn.suggestedActions).toEqual([{ label: "Add idli", action: { type: "add_to_draft", items: [{ foodId: "idli", quantity: 1 }] } }]);
    expect(turn.execution.ai).toEqual({ available: false, reason: "disabled" });
  });

  it("retries a timed-out turn with the same key, so effects are not repeated", async () => {
    const { fake, assistant } = await setup();
    fake.on(
      "POST /api/assistant/message",
      () => new Promise<Response>(() => undefined),
      () => json(200, wireTurn({ replayed: true })),
    );
    const error = await failure(assistant.sendAction({ type: "add_to_draft", items: [{ foodId: "idli", quantity: 2 }] }));
    expect(error).toMatchObject({ kind: "timeout", retryable: true, requestKey: "turn-0000000000000001" });
    const turn = await assistant.sendAction({ type: "add_to_draft", items: [{ foodId: "idli", quantity: 2 }] }, { requestKey: error.requestKey! });
    expect(turn.replayed).toBe(true);
    const keys = (fake.bodies("POST /api/assistant/message") as { requestKey: string }[]).map((body) => body.requestKey);
    expect(keys).toEqual(["turn-0000000000000001", "turn-0000000000000001"]);
  });

  it("sends only the fields an action accepts, and refuses invalid ones locally", async () => {
    const { fake, assistant } = await setup();
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ route: "action" })));
    const withExtras = { type: "recommend", maxPricePaise: 30000, quick: true, total: 1, estimatedMinutes: 5 } as unknown as AssistantAction;
    await assistant.sendAction(withExtras);
    const [body] = fake.bodies("POST /api/assistant/message") as { action: Record<string, unknown> }[];
    expect(body.action).toEqual({
      type: "recommend",
      courses: [],
      foodType: null,
      spice: null,
      maxPricePaise: 30000,
      priceInclusive: true,
      maxMinutes: null,
      timeInclusive: true,
      quick: true,
      weather: false,
    });
    for (const bad of [
      { type: "teleport" },
      { type: "update_draft_item", foodId: "idli", quantity: 0 },
      { type: "update_draft_item", foodId: "idli", quantity: 2.5 },
      { type: "recommend", maxPricePaise: 12.5 },
    ]) {
      expect(await failure(assistant.sendAction(bad as unknown as AssistantAction))).toMatchObject({ kind: "local", code: "invalid_request" });
    }
    expect(await failure(assistant.sendMessage("   "))).toMatchObject({ kind: "local" });
    expect(await failure(assistant.sendMessage("x".repeat(4001)))).toMatchObject({ kind: "local" });
    expect(fake.count("POST /api/assistant/message")).toBe(1);
  });

  it("reports busy and rate limits with Retry-After as retryable", async () => {
    const { fake, assistant } = await setup();
    fake.on(
      "POST /api/assistant/message",
      () => apiError(409, "turn_in_progress", "Your previous message is still being answered.", {}, { "retry-after": "2" }),
      () => apiError(429, "ai_rate_limited", "Too many messages.", {}, { "retry-after": "30" }),
    );
    expect(await failure(assistant.sendMessage("hello"))).toMatchObject({ code: "turn_in_progress", retryable: true, retryAfterSeconds: 2 });
    expect(await failure(assistant.sendMessage("hello"))).toMatchObject({ code: "ai_rate_limited", retryable: true, retryAfterSeconds: 30 });
  });

  it("reads the draft and order status from server prices", async () => {
    const { fake, assistant } = await setup();
    const draft = {
      revision: 3,
      currency: "INR",
      lines: [{ foodId: "idli", name: "Idli", servingUnit: "Plate of 2", quantity: 2, unitPricePaise: 3000, subtotalPaise: 6000 }],
      totalServings: 2,
      totalPaise: 6000,
      specialInstructions: "Less spicy",
      reviewed: false,
    };
    fake.on("GET /api/assistant/draft", () => json(200, draft));
    fake.on("POST /api/assistant/message", () =>
      json(
        200,
        wireTurn({
          draft,
          recommendation: null,
          suggestedActions: [],
          orderStatus: {
            orders: [{ orderId: "BR0123456789", stage: "ready", minutesRemaining: 0, estimatedMinutes: 12, placedAt: "2026-12-30T09:05:00Z", totalServings: 2, totalPaise: 14000, simulated: true }],
            pendingReview: { reviewId: "0123456789abcdef0123456789abcdef", version: 2, status: "ready_to_confirm", totalPaise: 6000 },
            unknownOrder: false,
            simulated: true,
          },
        }),
      ),
    );
    expect(await assistant.getDraft()).toEqual({
      revision: 3,
      lines: [{ foodId: "idli", name: "Idli", servingUnit: "Plate of 2", quantity: 2, unitPrice: 30, subtotal: 60 }],
      totalServings: 2,
      total: 60,
      specialInstructions: "Less spicy",
      reviewed: false,
    });
    const turn = await assistant.sendAction({ type: "order_status" });
    expect(turn.draft?.total).toBe(60);
    expect(turn.orderStatus).toMatchObject({ orders: [{ total: 140, placedAt: Date.UTC(2026, 11, 30, 9, 5) }], pendingReview: { version: 2, total: 60 } });
  });

  it("refuses a turn after the session ended, until recovery", async () => {
    const { fake, assistant, session } = await setup();
    fake.on("POST /api/assistant/message", () => apiError(401, "session_expired", "This demo session has ended."));
    expect(await failure(assistant.sendMessage("hi"))).toMatchObject({ code: "session_expired", kind: "http" });
    expect(await failure(assistant.sendMessage("hi"))).toMatchObject({ code: "session_expired", kind: "local" });
    expect(fake.count("POST /api/assistant/message")).toBe(1);
    expect(session.snapshot().status).toBe("expired");
  });
});

describe("draft sync", () => {
  it("puts the cart and note as the server draft, and refuses invalid ones before sending", async () => {
    const { fake, assistant } = await setup();
    fake.on("PUT /api/assistant/draft", () =>
      json(200, {
        revision: 4,
        currency: "INR",
        lines: [{ foodId: "idli", name: "Idli", servingUnit: "Plate of 2", quantity: 2, unitPricePaise: 3000, subtotalPaise: 6000 }],
        totalServings: 2,
        totalPaise: 6000,
        specialInstructions: "Less spicy",
        reviewed: false,
      }),
    );
    const draft = await assistant.syncDraft([{ foodId: "idli", quantity: 2 }], "Less  spicy");
    expect(fake.bodies("PUT /api/assistant/draft")).toEqual([
      { requestKey: "draft-0000000000000001", items: [{ foodId: "idli", quantity: 2 }], specialInstructions: "Less  spicy" },
    ]);
    expect(draft).toMatchObject({ revision: 4, total: 60, specialInstructions: "Less spicy" });
    await assistant.syncDraft([], "");
    expect(fake.bodies("PUT /api/assistant/draft")[1]).toMatchObject({ items: [], specialInstructions: "" });
    expect(await failure(assistant.syncDraft([{ foodId: "idli", quantity: 0 }], ""))).toMatchObject({ kind: "local" });
    expect(await failure(assistant.syncDraft([], "x\u200by"))).toMatchObject({ kind: "local" });
    expect(fake.count("PUT /api/assistant/draft")).toBe(2);
  });
});

describe("service requests", () => {
  it("waits for a session start and a table change in flight, so the request goes to the new table", async () => {
    const fake = createFakeFetch();
    const services = createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS });
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    fake.on("GET /api/sessions/current", async () => {
      await gate;
      return json(200, wireSession({ tableId: "T3" }));
    });
    fake.on("PATCH /api/sessions/current", () => json(200, wireSession({ tableId: "T5" })));
    fake.on("POST /api/services/request", () =>
      json(201, { requestId: "sr1", kind: "water", tableId: "T5", status: "requested", simulated: true, createdAt: "2026-12-30T09:10:00Z", replayed: false, alreadyRequested: false }),
    );
    const seated = services.session.ensure({ tableId: "T5", guestCount: 2 });
    const requested = services.assistant.requestService("water");
    release();
    await seated;
    expect((await requested).tableId).toBe("T5");
    expect(fake.calls.map((call) => `${call.method} ${call.url}`)).toEqual([
      "GET /api/sessions/current",
      "PATCH /api/sessions/current",
      "POST /api/services/request",
    ]);
  });
  it("records a request for the session's table with a request key", async () => {
    const { fake, assistant } = await setup();
    fake.on(
      "POST /api/services/request",
      () =>
        json(201, {
          requestId: "sr1",
          kind: "water",
          tableId: "T3",
          status: "requested",
          simulated: true,
          createdAt: "2026-12-30T09:10:00Z",
          replayed: false,
          alreadyRequested: false,
        }),
      () => apiError(409, "table_required", "Choose your table first."),
    );
    const record = await assistant.requestService("water");
    expect(fake.bodies("POST /api/services/request")).toEqual([{ requestKey: "service-0000000000000001", request: "water" }]);
    expect(record).toMatchObject({ kind: "water", tableId: "T3", createdAt: Date.UTC(2026, 11, 30, 9, 10) });
    expect(await failure(assistant.requestService("bill"))).toMatchObject({ code: "table_required", retryable: false });
    expect(await failure(assistant.requestService("champagne" as never))).toMatchObject({ kind: "local" });
  });
});
