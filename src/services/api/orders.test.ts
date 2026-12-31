import { describe, expect, it } from "vitest";
import type { OrderDraft } from "@/types/order";
import type { OrderReview, ReviewStreamEvent } from "@/types/orderReview";
import { createApiServices } from "./client";
import { ApiError, isAbortError } from "./errors";
import { reviewToSnapshot } from "./orders";
import {
  apiError,
  byteChunks,
  createFakeFetch,
  json,
  REVIEW_ID,
  sseFrame,
  sseStream,
  wireEnvelope,
  wireLine,
  wireMultiIssueReview,
  wirePlacedOrder,
  wireReview,
  wireSession,
  type FakeFetch,
} from "./testing/fakeBackend";

const TIMEOUTS = { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 1000, streamConnectMs: 1000, streamIdleMs: 1000 };

function setup(timeouts: Partial<typeof TIMEOUTS> = {}) {
  const fake = createFakeFetch();
  let counter = 0;
  const services = createApiServices({
    fetch: fake.fetch,
    timeouts: { ...TIMEOUTS, ...timeouts },
    newKey: (purpose) => `${purpose}-${String(++counter).padStart(16, "0")}`,
  });
  fake.on("GET /api/sessions/current", () => json(200, wireSession()));
  return { fake, ...services };
}

const draft = (overrides: Partial<OrderDraft> = {}): OrderDraft => ({
  tableId: "T3",
  guestCount: 2,
  items: [{ foodId: "masala-dosa", quantity: 2 }],
  specialInstructions: "Less spicy, please.\nNo onions.",
  ...overrides,
});

const STEPS = [
  sseFrame("step_started", { type: "step_started", step: { id: "review", label: "Reviewing your order" } }, 1),
  sseFrame("step_completed", { type: "step_completed", stepId: "review", detail: { dishes: 1, draftRevision: 1, draftChanged: true } }, 2),
  sseFrame("step_started", { type: "step_started", step: { id: "availability", label: "Checking food availability" } }, 3),
  sseFrame("step_completed", { type: "step_completed", stepId: "availability", detail: { dishes: 1, partlyReady: 0, unavailable: 0 } }, 4),
];

const resultFrame = (review = wireReview(), overrides: Record<string, unknown> = {}) =>
  sseFrame("result", { type: "result", ...wireEnvelope(review, overrides) }, 9);

async function collect(stream: AsyncIterable<ReviewStreamEvent>): Promise<ReviewStreamEvent[]> {
  const events: ReviewStreamEvent[] = [];
  for await (const event of stream) events.push(event);
  return events;
}

async function failure(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error("expected a failure");
}

async function reviewed(context: ReturnType<typeof setup>, review = wireReview()): Promise<OrderReview> {
  context.fake.on("POST /api/orders/review", () => sseStream([...STEPS, resultFrame(review)]).response);
  const events = await collect(context.orders.review(draft()));
  const last = events[events.length - 1];
  if (last.type !== "result" || !last.review) throw new Error("no review");
  return last.review;
}

function reviewRequests(fake: FakeFetch) {
  return fake.bodies("POST /api/orders/review") as { requestKey: string }[];
}

describe("order review stream", () => {
  it("syncs the session, posts only dishes, servings, the note and seating, and streams to one result", async () => {
    const context = setup();
    const text = [...STEPS, resultFrame()].join("");
    context.fake.on("POST /api/orders/review", () => sseStream(byteChunks(text, 7)).response);
    const events = await collect(context.orders.review(draft()));

    expect(context.fake.calls.map((call) => `${call.method} ${call.url}`)).toEqual(["GET /api/sessions/current", "POST /api/orders/review"]);
    const call = context.fake.calls[1];
    expect(call.headers.accept).toBe("text/event-stream");
    expect(call.body).toEqual({
      requestKey: "review-0000000000000001",
      items: [{ foodId: "masala-dosa", quantity: 2 }],
      specialInstructions: "Less spicy, please.\nNo onions.",
      tableId: "T3",
      guestCount: 2,
    });

    expect(events.map((event) => event.type)).toEqual(["step_started", "step_completed", "step_started", "step_completed", "result"]);
    expect(events[1]).toEqual({ type: "step_completed", stepId: "review", detail: { dishes: 1, draftRevision: 1, draftChanged: true } });
    const result = events[4];
    if (result.type !== "result" || !result.review) throw new Error("no result");
    expect(result).toMatchObject({ outcome: "started", requestKey: "review-0000000000000001", kitchen: { outcome: "available", estimatedMinutes: 12 } });
    expect(result.review).toMatchObject({ sessionId: "s-public-0001", reviewId: REVIEW_ID, version: 1, total: 140, status: "ready_to_confirm" });
    expect(result.review.lines[0]).toMatchObject({ unitPrice: 70, subtotal: 140, quantity: 2 });
  });

  it("converts the server's sold-out result and replacement prices from paise", async () => {
    const context = setup();
    const review = wireMultiIssueReview();
    const kitchen = {
      outcome: "sold_out",
      estimatedMinutes: null,
      normalMinutes: null,
      partial: null,
      soldOut: {
        foodId: "medu-vada",
        itemName: "Medu Vada",
        quantity: 2,
        replacements: [{ foodId: "masala-vada", name: "Masala Vada", pricePaise: 4000, thumbnail: "/t.webp", foodType: "veg" }],
      },
      message: null,
    };
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(review, { result: kitchen })]).response);
    const [result] = await collect(context.orders.review(draft()));
    if (result.type !== "result" || !result.review) throw new Error("no result");
    expect(result.kitchen).toEqual({
      outcome: "sold_out",
      estimatedMinutes: null,
      soldOut: { foodId: "medu-vada", itemName: "Medu Vada", quantity: 2, replacements: [{ foodId: "masala-vada", name: "Masala Vada", price: 40, thumbnail: "/t.webp", foodType: "veg" }] },
    });
    // Every open question is kept, not only the first one.
    expect(result.review.pending).toHaveLength(3);
    const replace = result.review.lines[1].options[0];
    expect(replace.kind === "replace" && replace.replacements[0].price).toBe(40);
  });

  it("stops at the first result: later events are ignored and the stream is cancelled", async () => {
    const context = setup();
    const stream = sseStream([...STEPS, resultFrame(), resultFrame(wireReview({ version: 7 })), sseFrame("step_started", { type: "step_started", step: { id: "timing", label: "x" } })], "hang");
    context.fake.on("POST /api/orders/review", () => stream.response);
    const events = await collect(context.orders.review(draft()));
    expect(events.filter((event) => event.type === "result")).toHaveLength(1);
    expect(events[events.length - 1]).toMatchObject({ type: "result", review: { version: 1 } });
    await stream.cancelled;
  });

  it("turns an error result after streaming began into an ApiError with its status", async () => {
    const context = setup();
    const errorResult = {
      type: "result",
      result: { outcome: "error", message: "Your order is empty. Add a dish first." },
      status: 409,
      error: { code: "order_empty", message: "Your order is empty. Add a dish first.", requestId: "req-stream-1" },
      review: wireReview({ version: 2, status: "awaiting_customer" }),
    };
    context.fake.on("POST /api/orders/review", () => sseStream([STEPS[0], sseFrame("result", errorResult, 2)]).response);
    const events: ReviewStreamEvent[] = [];
    const error = await failure(
      (async () => {
        for await (const event of context.orders.review(draft())) events.push(event);
      })(),
    );
    expect(events.map((event) => event.type)).toEqual(["step_started"]);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ kind: "http", status: 409, code: "order_empty", requestId: "req-stream-1", retryable: false, review: { version: 2, sessionId: "s-public-0001" } });
  });

  it("a dropped stream is retryable, and the retry reuses the request key to get the same review", async () => {
    const context = setup();
    context.fake.on(
      "POST /api/orders/review",
      () => sseStream(STEPS.slice(0, 2), "close").response,
      () => sseStream(STEPS.slice(0, 1), "error").response,
      () => sseStream([resultFrame(wireReview(), { outcome: "replayed", replayed: true })]).response,
    );
    const dropped = await failure(collect(context.orders.review(draft())));
    expect(dropped).toMatchObject({ kind: "network", code: "stream_interrupted", retryable: true, requestKey: "review-0000000000000001" });
    const broken = await failure(collect(context.orders.review(draft())));
    expect(broken).toMatchObject({ kind: "network", retryable: true });
    const [result] = await collect(context.orders.review(draft()));
    expect(result).toMatchObject({ type: "result", outcome: "replayed", replayed: true });
    expect(new Set(reviewRequests(context.fake).map((body) => body.requestKey))).toEqual(new Set(["review-0000000000000001"]));
  });

  it("a changed order gets a new key; an expired review is reviewed afresh with a new key", async () => {
    const context = setup();
    context.fake.on(
      "POST /api/orders/review",
      () => apiError(410, "review_expired", "This review timed out."),
      () => sseStream([resultFrame()]).response,
    );
    expect(await failure(collect(context.orders.review(draft())))).toMatchObject({ status: 410, code: "review_expired" });
    await collect(context.orders.review(draft()));
    await collect(context.orders.review(draft({ items: [{ foodId: "masala-dosa", quantity: 3 }] })));
    expect(reviewRequests(context.fake).map((body) => body.requestKey)).toEqual([
      "review-0000000000000001",
      "review-0000000000000002",
      "review-0000000000000003",
    ]);
  });

  it("a closed review is not replayed by the next review of the same order", async () => {
    const context = setup();
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireReview({ status: "editing" }), { outcome: "replayed", replayed: true })]).response);
    await collect(context.orders.review(draft()));
    await collect(context.orders.review(draft()));
    const keys = reviewRequests(context.fake).map((body) => body.requestKey);
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("the caller's abort stops the stream and cancels the body", async () => {
    const context = setup();
    const stream = sseStream(STEPS.slice(0, 1), "hang");
    context.fake.on("POST /api/orders/review", () => stream.response);
    const controller = new AbortController();
    const events: ReviewStreamEvent[] = [];
    const error = await failure(
      (async () => {
        for await (const event of context.orders.review(draft(), { signal: controller.signal })) {
          events.push(event);
          controller.abort();
        }
      })(),
    );
    expect(isAbortError(error)).toBe(true);
    expect(events).toHaveLength(1);
    await stream.cancelled;
  });

  it("a silent stream times out as retryable, keeping the key", async () => {
    const context = setup({ streamIdleMs: 20 });
    context.fake.on("POST /api/orders/review", () => sseStream(STEPS.slice(0, 1), "hang").response);
    const error = await failure(collect(context.orders.review(draft())));
    expect(error).toMatchObject({ kind: "timeout", retryable: true, requestKey: "review-0000000000000001" });
  });

  it("accepts a JSON envelope when no stream comes back", async () => {
    const context = setup();
    context.fake.on("POST /api/orders/review", () => json(200, wireEnvelope(wireReview(), { outcome: "replayed", replayed: true })));
    const events = await collect(context.orders.review(draft()));
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ type: "result", replayed: true });
  });

  it("refuses an invalid order in the browser, before any request", async () => {
    const context = setup();
    const bad: Partial<OrderDraft>[] = [
      { items: [] },
      { items: [{ foodId: "idli", quantity: 0 }] },
      { items: [{ foodId: "idli", quantity: 21 }] },
      { items: [{ foodId: "idli", quantity: 1.5 }] },
      { items: [{ foodId: "idli", quantity: 1 }, { foodId: "idli", quantity: 2 }] },
      { items: [{ foodId: "Idli!", quantity: 1 }] },
      { specialInstructions: "no\u0000nuts" },
      { specialInstructions: "zero\u200bwidth" },
      { specialInstructions: "x".repeat(301) },
    ];
    for (const overrides of bad) {
      expect(await failure(collect(context.orders.review(draft(overrides))))).toMatchObject({ kind: "local", code: "invalid_request" });
    }
    expect(context.fake.calls).toHaveLength(0);
  });

  it("reports a pre-stream 401 as a lost session", async () => {
    const context = setup();
    context.fake.on("POST /api/orders/review", () => apiError(401, "session_expired", "This demo session has ended."));
    expect(await failure(collect(context.orders.review(draft())))).toMatchObject({ code: "session_expired" });
    expect(context.session.snapshot().status).toBe("expired");
  });

  it("a double tap reviews once: concurrent reviews of the same order share one key", async () => {
    const context = setup();
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame()]).response);
    const [a, b] = await Promise.all([collect(context.orders.review(draft())), collect(context.orders.review(draft()))]);
    expect(a).toHaveLength(1);
    expect(b).toHaveLength(1);
    expect(context.fake.count("GET /api/sessions/current")).toBe(1);
    const keys = reviewRequests(context.fake).map((body) => body.requestKey);
    expect(keys).toEqual(["review-0000000000000001", "review-0000000000000001"]);
  });

  it("moves the session to the order's table and guests before reviewing", async () => {
    const context = setup();
    context.fake.on("PATCH /api/sessions/current", () => json(200, wireSession({ tableId: "T5", guestCount: 4 })));
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireReview({ tableId: "T5", guestCount: 4 }))]).response);
    await collect(context.orders.review(draft({ tableId: "T5", guestCount: 4 })));
    expect(context.fake.calls.map((call) => `${call.method} ${call.url}`)).toEqual([
      "GET /api/sessions/current",
      "PATCH /api/sessions/current",
      "POST /api/orders/review",
    ]);
    expect(context.fake.bodies("PATCH /api/sessions/current")).toEqual([{ tableId: "T5", guestCount: 4 }]);
  });
});

describe("decisions", () => {
  const decisionEcho = (version: number) => json(200, wireEnvelope(wireMultiIssueReview(version), { outcome: "applied" }));

  it("sends the decision with the version the guest saw, nothing else", async () => {
    const context = setup();
    const review = await reviewed(context, wireMultiIssueReview(1));
    context.fake.on("POST /api/orders/decision", () => decisionEcho(2));
    const update = await context.orders.decide(review, { kind: "serve", foodId: "idli", mode: "split" });
    expect(context.fake.bodies("POST /api/orders/decision")).toEqual([{ reviewId: REVIEW_ID, version: 1, decision: { kind: "serve", foodId: "idli", mode: "split" } }]);
    expect(update.review).toMatchObject({ version: 2, sessionId: "s-public-0001" });
  });

  it("refuses a decision the review does not offer, without a request", async () => {
    const context = setup();
    const review = await reviewed(context, wireMultiIssueReview(1));
    const before = context.fake.calls.length;
    for (const decision of [
      { kind: "reduce", foodId: "idli" },
      { kind: "replace", foodId: "medu-vada", replacementId: "mutton-biryani" },
      { kind: "serve", foodId: "medu-vada", mode: "split" },
      { kind: "remove", foodId: "filter-coffee" },
    ] as const) {
      expect(await failure(context.orders.decide(review, decision))).toMatchObject({ kind: "local", code: "decision_not_offered" });
    }
    expect(context.fake.calls.length).toBe(before);
  });

  it("a stale version returns the current authoritative review", async () => {
    const context = setup();
    const review = await reviewed(context, wireMultiIssueReview(1));
    context.fake.on("POST /api/orders/decision", () => apiError(409, "review_stale", "Please check the updated order.", { review: wireMultiIssueReview(4) }));
    const error = (await failure(context.orders.decide(review, { kind: "continue" }))) as ApiError;
    expect(error).toMatchObject({ code: "review_stale", retryable: false });
    expect(error.review).toMatchObject({ version: 4, sessionId: "s-public-0001", total: 180 });
  });

  it("applies every choice of a multi-issue review in a safe order, each at the newest version", async () => {
    const context = setup();
    const review = await reviewed(context, wireMultiIssueReview(1));
    let version = 1;
    context.fake.on("POST /api/orders/decision", () => decisionEcho(++version));
    const result = await context.orders.applyDecisions(review, [
      { kind: "serve", foodId: "idli", mode: "together" },
      { kind: "continue" },
      { kind: "replace", foodId: "medu-vada", replacementId: "masala-vada" },
    ]);
    expect(context.fake.bodies("POST /api/orders/decision")).toEqual([
      { reviewId: REVIEW_ID, version: 1, decision: { kind: "replace", foodId: "medu-vada", replacementId: "masala-vada" } },
      { reviewId: REVIEW_ID, version: 2, decision: { kind: "serve", foodId: "idli", mode: "together" } },
      { reviewId: REVIEW_ID, version: 3, decision: { kind: "continue" } },
    ]);
    expect(result).toMatchObject({ error: null, skipped: [], remaining: [], review: { version: 4 } });
    expect(result.applied).toHaveLength(3);
  });

  it("stops when the order changed underneath and reports what was not sent", async () => {
    const context = setup();
    const review = await reviewed(context, wireMultiIssueReview(1));
    context.fake.on("POST /api/orders/decision", () => json(200, wireEnvelope(wireMultiIssueReview(2), { outcome: "changed", reason: "draft_changed" })));
    const result = await context.orders.applyDecisions(review, [
      { kind: "remove", foodId: "medu-vada" },
      { kind: "serve", foodId: "idli", mode: "split" },
    ]);
    expect(context.fake.count("POST /api/orders/decision")).toBe(1);
    expect(result).toMatchObject({ applied: [], last: { outcome: "changed", reason: "draft_changed" }, review: { version: 2 }, error: null });
    expect(result.remaining).toHaveLength(2);
  });

  it("stops at a failure with the server's review, and skips choices no longer offered", async () => {
    const context = setup();
    const review = await reviewed(context, wireMultiIssueReview(1));
    const resolved = wireReview({ version: 2, status: "awaiting_customer", outcome: "busy", busy: true, options: [{ kind: "continue", minutes: 27, normalMinutes: 17 }], actions: ["continue", "edit", "cancel"] });
    context.fake.on(
      "POST /api/orders/decision",
      () => json(200, wireEnvelope(resolved, { outcome: "applied" })),
      () => apiError(503, "order_unavailable", "We couldn't update your order just now.", { review: resolved }, { "retry-after": "1" }),
    );
    const result = await context.orders.applyDecisions(review, [
      { kind: "remove", foodId: "medu-vada" },
      { kind: "serve", foodId: "idli", mode: "split" },
      { kind: "continue" },
    ]);
    expect(result.applied).toEqual([{ kind: "remove", foodId: "medu-vada" }]);
    expect(result.skipped).toEqual([{ kind: "serve", foodId: "idli", mode: "split" }]);
    expect(result.remaining).toEqual([{ kind: "continue" }]);
    expect(result.error).toMatchObject({ code: "order_unavailable", retryable: true, retryAfterSeconds: 1 });
    expect(result.review.version).toBe(2);
  });
});

describe("confirmation and cancellation", () => {
  it("confirms with only review ID, version and a key that stays the same across retries", async () => {
    const context = setup();
    const review = await reviewed(context);
    const confirmed = { orderId: "BR0123456789", placedAt: "2026-12-30T09:05:00.250000Z", simulated: true, replayed: true, order: wirePlacedOrder(), review: wireReview({ status: "confirmed" }) };
    context.fake.on(
      "POST /api/orders/confirm",
      () => {
        throw new TypeError("connection reset");
      },
      () => json(200, confirmed),
    );
    const error = (await failure(context.orders.confirm(review))) as ApiError;
    expect(error).toMatchObject({ kind: "network", retryable: true });
    const key = error.requestKey;
    expect(key).toBe(context.orders.confirmationKey(review));
    const order = await context.orders.confirm(review);
    const bodies = context.fake.bodies("POST /api/orders/confirm");
    expect(bodies).toEqual([
      { reviewId: REVIEW_ID, version: 1, idempotencyKey: key },
      { reviewId: REVIEW_ID, version: 1, idempotencyKey: key },
    ]);
    expect(order).toMatchObject({ orderId: "BR0123456789", replayed: true, placedAt: Date.UTC(2026, 11, 30, 9, 5, 0, 250), order: { total: 140, estimatedMinutes: 12 } });
    expect(order.order.lines[0]).toMatchObject({ unitPrice: 70, subtotal: 140 });
  });

  it("refuses to confirm a review that still has open questions", async () => {
    const context = setup();
    const review = await reviewed(context, wireMultiIssueReview(1));
    expect(await failure(context.orders.confirm(review))).toMatchObject({ kind: "local", code: "review_not_ready" });
    expect(context.fake.count("POST /api/orders/confirm")).toBe(0);
  });

  it("never confirms a review against a new session after expiry and recovery", async () => {
    const context = setup();
    const review = await reviewed(context);
    context.fake.on("POST /api/orders/confirm", () => apiError(401, "session_expired", "This demo session has ended."));
    expect(await failure(context.orders.confirm(review))).toMatchObject({ code: "session_expired" });
    expect(await failure(context.orders.confirm(review))).toMatchObject({ kind: "local", code: "session_expired" });

    context.fake.on("GET /api/sessions/current", () => apiError(401, "session_required", "No demo session."));
    context.fake.on("POST /api/sessions", () => json(201, wireSession({ sessionId: "s-public-0002" })));
    await context.session.recover();
    expect(await failure(context.orders.confirm(review))).toMatchObject({ kind: "local", code: "session_changed" });
    expect(await failure(context.orders.cancel(review))).toMatchObject({ code: "session_changed" });
    expect(context.fake.count("POST /api/orders/confirm")).toBe(1);

    // The kept choices are reviewed again in the new session, with a new key.
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame()]).response);
    const [result] = await collect(context.orders.review(draft()));
    expect(result).toMatchObject({ type: "result", review: { sessionId: "s-public-0002" } });
    const keys = reviewRequests(context.fake).map((body) => body.requestKey);
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("a changed review needs a new confirmation with a new key", async () => {
    const context = setup();
    const review = await reviewed(context);
    const changed = wireReview({ version: 2 });
    context.fake.on(
      "POST /api/orders/confirm",
      () =>
        apiError(409, "review_changed", "Your order changed since you saw it.", {
          review: changed,
        }),
      () => json(201, { orderId: "BR0123456789", placedAt: "2026-12-30T09:05:00Z", simulated: true, replayed: false, order: wirePlacedOrder({ reviewVersion: 2 }), review: null }),
    );
    const error = (await failure(context.orders.confirm(review))) as ApiError;
    expect(error).toMatchObject({ code: "review_changed", review: { version: 2 } });
    await context.orders.confirm(error.review!);
    const [first, second] = context.fake.bodies("POST /api/orders/confirm") as { version: number; idempotencyKey: string }[];
    expect([first.version, second.version]).toEqual([1, 2]);
    expect(first.idempotencyKey).not.toBe(second.idempotencyKey);
  });

  it("a review already confirmed elsewhere reports that order", async () => {
    const context = setup();
    const review = await reviewed(context);
    context.fake.on("POST /api/orders/confirm", () =>
      apiError(409, "review_closed", "That order review is already confirmed.", { order: wirePlacedOrder(), review: wireReview({ status: "confirmed" }) }),
    );
    const order = await context.orders.confirm(review, { idempotencyKey: "confirm-from-reload-0001" });
    expect(order).toMatchObject({ orderId: "BR0123456789", replayed: true, review: { status: "confirmed" } });
    expect(context.fake.bodies("POST /api/orders/confirm")).toEqual([{ reviewId: REVIEW_ID, version: 1, idempotencyKey: "confirm-from-reload-0001" }]);
  });

  it("cancels the version the guest saw; a confirmed review cannot be cancelled", async () => {
    const context = setup();
    const review = await reviewed(context);
    context.fake.on(
      "POST /api/orders/cancel",
      () => json(200, { cancelled: true, replayed: false, review: wireReview({ status: "cancelled" }) }),
      () => apiError(409, "review_closed", "That order review is already confirmed.", { order: wirePlacedOrder() }),
    );
    const cancelled = await context.orders.cancel(review);
    expect(cancelled).toMatchObject({ cancelled: true, review: { status: "cancelled" } });
    expect(context.fake.bodies("POST /api/orders/cancel")).toEqual([{ reviewId: REVIEW_ID, version: 1 }]);
    const error = (await failure(context.orders.cancel(review))) as ApiError;
    expect(error).toMatchObject({ code: "review_closed", order: { orderId: "BR0123456789" } });
  });

  it("reads order status with server times and totals", async () => {
    const context = setup();
    await context.session.ensure();
    context.fake.on("GET /api/orders/BR0123456789", () =>
      json(200, {
        orderId: "BR0123456789",
        stage: "preparing",
        minutesRemaining: 9,
        estimatedMinutes: 12,
        placedAt: "2026-12-30T09:05:00Z",
        totalServings: 2,
        totalPaise: 14000,
        simulated: true,
        order: wirePlacedOrder(),
      }),
    );
    const status = await context.orders.getOrderStatus("BR0123456789");
    expect(status).toMatchObject({ stage: "preparing", minutesRemaining: 9, total: 140, placedAt: Date.UTC(2026, 11, 30, 9, 5), order: { orderId: "BR0123456789" } });
    expect(await failure(context.orders.getOrderStatus("../sessions"))).toMatchObject({ kind: "local", code: "invalid_request" });
  });

  it("builds the order card from the server's prices and totals", async () => {
    const context = setup();
    const review = await reviewed(context, wireReview({ lines: [wireLine("idli", { quantity: 3, unitPricePaise: 3050 })] }));
    expect(reviewToSnapshot(review)).toMatchObject({ total: 91.5, totalItems: 3, lines: [{ foodId: "idli", unitPrice: 30.5, subtotal: 91.5 }], fingerprint: "T3|2|idli:3" });
  });
});

describe("closing and checking a review without placing anything", () => {
  const ref = { sessionId: "s-public-0001", reviewId: REVIEW_ID, version: 2, requestKey: "review-0000000000000001" };

  it("closes a review for editing by its IDs and the version the guest saw", async () => {
    const context = setup();
    context.fake.on("POST /api/orders/decision", () => json(200, wireEnvelope(wireReview({ status: "editing" }), { outcome: "editing", result: null })));
    const update = await context.orders.closeForEdit(ref);
    expect(update).toMatchObject({ outcome: "editing", review: { status: "editing" }, kitchen: null });
    expect(context.fake.bodies("POST /api/orders/decision")).toEqual([{ reviewId: REVIEW_ID, version: 2, decision: { kind: "edit" } }]);
    const other = { ...ref, sessionId: "s-old" };
    expect(await failure(context.orders.closeForEdit(other))).toMatchObject({ code: "session_changed" });
    expect(context.fake.count("POST /api/orders/decision")).toBe(1);
  });

  it("lookupReview reads what became of a review, never confirming, and checks whose session answered", async () => {
    const context = setup();
    const path = `GET /api/orders/reviews/${REVIEW_ID}`;
    const answer = (state: string, order: unknown = null, sessionId = "s-public-0001", review: unknown = null) =>
      json(200, { sessionId, reviewId: REVIEW_ID, state, review, order });
    context.fake.on(
      path,
      () => answer("confirmed", wirePlacedOrder()),
      () => answer("gone"),
      () => answer("expired", null, "s-public-0001", wireReview({ version: 2 })),
      () => answer("open", null, "s-public-0001", wireReview({ version: 2, status: "awaiting_customer" })),
      () => answer("gone", null, "s-other-session"),
      () => answer("confirmed", null),
      () => answer("cancelled", wirePlacedOrder()),
      () => apiError(409, "review_busy", "Another request is being handled.", {}, { "retry-after": "1" }),
    );
    expect(await context.orders.lookupReview(ref)).toMatchObject({ state: "confirmed", order: { orderId: "BR0123456789", total: 140 } });
    expect(await context.orders.lookupReview(ref)).toMatchObject({ state: "gone", order: null, review: null });
    expect(await context.orders.lookupReview(ref)).toMatchObject({ state: "expired", order: null, review: { version: 2, sessionId: "s-public-0001" } });
    expect(await context.orders.lookupReview(ref)).toMatchObject({ state: "open", review: { status: "awaiting_customer" } });
    // Another session answered (the visit was restarted elsewhere): it says nothing about this review.
    expect(await failure(context.orders.lookupReview(ref))).toMatchObject({ kind: "local", code: "session_changed" });
    // An order exactly when confirmed, or the answer is not trusted.
    expect(await failure(context.orders.lookupReview(ref))).toMatchObject({ kind: "protocol" });
    expect(await failure(context.orders.lookupReview(ref))).toMatchObject({ kind: "protocol" });
    expect(await failure(context.orders.lookupReview(ref))).toMatchObject({ code: "review_busy", retryable: true });
    expect(await failure(context.orders.lookupReview({ ...ref, reviewId: "../sessions" }))).toMatchObject({ kind: "local" });
    expect(await failure(context.orders.lookupReview({ ...ref, sessionId: "s-old" }))).toMatchObject({ code: "session_changed" });
    expect(context.fake.count(path)).toBe(8);
    expect(context.fake.count("POST /api/orders/confirm")).toBe(0);
  });
});
