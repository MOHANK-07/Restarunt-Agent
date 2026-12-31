import { beforeEach, describe, expect, it } from "vitest";
import { createApiServices } from "@/services/api/client";
import {
  apiError,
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
} from "@/services/api/testing/fakeBackend";
import { initialSessionState, useRestaurantStore } from "@/store/restaurantStore";
import type { AssistantMessage, ConfirmationMessage, DecisionMessage } from "@/types/assistant";
import { createLiveApp, type LiveApp } from "./liveApp";
import { useLiveFlowStore } from "./orderFlow";
import { useQuoteStore } from "./quotes";
import { useVisitStore } from "./visit";

const TIMEOUTS = { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 1000, streamConnectMs: 1000, streamIdleMs: 1000 };
const store = () => useRestaurantStore.getState();

let keyCounter = 0;
function newApp(fake: FakeFetch): LiveApp {
  const services = createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS });
  return createLiveApp(services, { newKey: (purpose) => `${purpose}-${String(++keyCounter).padStart(16, "0")}` });
}

function quoteFor(items: { foodId: string; quantity: number; unitPricePaise?: number }[]) {
  const lines = items.map(({ foodId, quantity, unitPricePaise = 3000 }) => ({
    foodId,
    name: foodId,
    thumbnail: `/food/thumb/${foodId}.webp`,
    foodType: "veg",
    servingUnit: "Plate of 2",
    piecesPerServing: 2,
    pieceName: { one: "piece", many: "pieces" },
    quantity,
    pieces: quantity * 2,
    unitPricePaise,
    subtotalPaise: unitPricePaise * quantity,
  }));
  return {
    catalogVersion: "v1",
    currency: "INR",
    lines,
    totalServings: lines.reduce((sum, line) => sum + line.quantity, 0),
    totalPaise: lines.reduce((sum, line) => sum + line.subtotalPaise, 0),
  };
}

const resultFrame = (review: ReturnType<typeof wireReview> | null, overrides: Record<string, unknown> = {}) =>
  sseFrame("result", { type: "result", ...wireEnvelope(review, overrides) }, 9);

const STEP_FRAMES = [
  sseFrame("step_started", { type: "step_started", step: { id: "review", label: "Reviewing your order" } }, 1),
  sseFrame("step_completed", { type: "step_completed", stepId: "review", detail: {} }, 2),
];

/** Seats Table 3 · 2 guests with 2 masala dosa and a note, and answers session and quote requests. */
function setup(cart = [{ foodId: "masala-dosa", quantity: 2 }], note = "Less  spicy\nplease") {
  const fake = createFakeFetch();
  fake.on("GET /api/sessions/current", () => json(200, wireSession()));
  fake.on("POST /api/cart/quote", (call) => json(200, quoteFor((call.body as { items: { foodId: string; quantity: number }[] }).items.map((item) => ({ ...item, unitPricePaise: 7000 })))));
  useRestaurantStore.setState({ ...initialSessionState, tableId: "T3", guestCount: 2, cart, specialInstructions: note });
  const app = newApp(fake);
  return { fake, app };
}

const messages = () => store().messages;
const lastOf = <K extends AssistantMessage["kind"]>(kind: K) =>
  [...messages()].reverse().find((message) => message.kind === kind) as Extract<AssistantMessage, { kind: K }> | undefined;
const texts = () => messages().flatMap((message) => (message.kind === "text" ? [message.text] : []));

async function readyReview(context: ReturnType<typeof setup>, review = wireReview({ specialInstructions: "Less spicy please" })) {
  context.fake.on("POST /api/orders/review", () => sseStream([...STEP_FRAMES, resultFrame(review)]).response);
  await context.app.flow.runReview("greeting");
  return lastOf("confirmation")!;
}

beforeEach(() => {
  useQuoteStore.setState({ key: null, status: "idle", quote: null, error: null }, true);
  useVisitStore.setState({ startError: null, recovering: false, notice: null });
  useLiveFlowStore.setState({ savingMessageId: null, confirming: false, cancelling: false });
});

describe("live review", () => {
  it("shows server prices, adopts the server's dishes and note, and offers one versioned confirmation", async () => {
    const context = setup();
    const confirmation = await readyReview(context);

    expect(texts()[0]).toContain("I've got your order for Table 3 · 2 Guests.");
    const order = lastOf("order")!;
    expect(order.snapshot).toMatchObject({ total: 140, lines: [{ foodId: "masala-dosa", unitPrice: 70, subtotal: 140 }] });
    expect(lastOf("progress")?.state).toBe("done");
    expect(texts()).toContain("Great news! All your selected dishes are available. Your order should be ready in approximately 12 minutes.");
    expect(confirmation).toMatchObject({ version: 1, estimatedMinutes: 12, snapshot: { total: 140 } });

    expect(store()).toMatchObject({
      orderStatus: "ready_to_confirm",
      cart: [{ foodId: "masala-dosa", quantity: 2 }],
      specialInstructions: "Less spicy please",
      serverSessionId: "s-public-0001",
      liveReview: { reviewId: REVIEW_ID, version: 1 },
    });
    expect(context.app.flow.confirmationIsLive(confirmation)).toBe(true);
    // Only dishes, servings, the note and seating are sent.
    expect(context.fake.bodies("POST /api/orders/review")).toEqual([
      { requestKey: expect.stringMatching(/^review-\d{16}$/), items: [{ foodId: "masala-dosa", quantity: 2 }], specialInstructions: "Less  spicy\nplease", tableId: "T3", guestCount: 2 },
    ]);
  });

  it("never starts a review without a fresh quote for exactly this cart", async () => {
    const context = setup();
    context.fake.on(
      "POST /api/cart/quote",
      () => apiError(422, "validation_error", "The request is invalid.", { error: { code: "validation_error", message: "The request is invalid.", requestId: "r1", details: [{ location: ["body", "items", 0, "foodId"], message: "Not on the menu.", type: "unknown_menu_item" }] } }),
    );
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireReview())]).response);
    await context.app.flow.runReview("greeting");
    expect(context.fake.count("POST /api/orders/review")).toBe(0);
    expect(store().orderStatus).toBe("error");
    expect(lastOf("decision")?.result).toEqual({ outcome: "error", message: "A dish in your order is no longer on the menu. Please remove it." });
  });

  it("start() on every page show reviews once and then resumes", async () => {
    const context = setup();
    const stream = sseStream(STEP_FRAMES, "hang");
    context.fake.on("POST /api/orders/review", () => stream.response);
    context.app.flow.start();
    await new Promise((resolve) => setTimeout(resolve, 10));
    context.app.flow.start();
    context.app.flow.start();
    expect(context.fake.count("POST /api/orders/review")).toBe(1);
    context.app.flow.abort();

    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireReview({ specialInstructions: "Less spicy please" }))]).response);
    await context.app.flow.runReview("greeting");
    context.app.flow.start();
    expect(context.fake.count("POST /api/orders/review")).toBe(2);
  });

  it("retries a dropped stream with the same request key, so the server replays the review", async () => {
    const context = setup();
    context.fake.on(
      "POST /api/orders/review",
      () => sseStream(STEP_FRAMES, "close").response,
      () => sseStream([resultFrame(wireReview({ specialInstructions: "Less spicy please" }), { outcome: "replayed", replayed: true })]).response,
    );
    await context.app.flow.runReview("greeting");
    const failed = lastOf("decision")!;
    expect(failed.result.outcome).toBe("error");
    expect(context.app.flow.decisionIsLive(failed)).toBe(true);
    await context.app.flow.retry(failed);
    expect(store().orderStatus).toBe("ready_to_confirm");
    const keys = (context.fake.bodies("POST /api/orders/review") as { requestKey: string }[]).map((body) => body.requestKey);
    expect(keys[0]).toBe(keys[1]);
  });
});

/** v2 after replacing the vada: the idli question and the busy kitchen remain. */
function afterReplace(version: number, serving: "split" | null, busyAccepted: boolean) {
  const idli = wireMultiIssueReview().lines[0];
  const pending = [
    ...(serving ? [] : [{ kind: "serving", foodId: "idli" }]),
    ...(busyAccepted ? [] : [{ kind: "busy", foodId: null }]),
  ];
  return wireReview({
    version,
    status: pending.length ? "awaiting_customer" : "ready_to_confirm",
    outcome: "partial",
    lines: [{ ...idli, serving }, wireLine("masala-vada", { quantity: 2, unitPricePaise: 4000 })],
    estimatedMinutes: 27,
    normalMinutes: 17,
    busy: true,
    busyAccepted,
    options: [{ kind: "continue", minutes: 27, normalMinutes: 17 }],
    pending,
    actions: pending.length ? ["serve", "continue", "edit", "cancel"] : ["edit", "cancel", "confirm"],
  });
}

describe("live decisions", () => {
  it("asks several questions one at a time, each answered at the newest version, keeping every choice", async () => {
    const context = setup([{ foodId: "idli", quantity: 3 }, { foodId: "medu-vada", quantity: 2 }], "");
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireMultiIssueReview(1))]).response);
    await context.app.flow.runReview("greeting");

    const first = lastOf("decision")!;
    expect(first.live).toMatchObject({ version: 1, kind: "unavailable", foodId: "medu-vada", remaining: 2 });
    expect(texts().at(-1)).toBe("Sorry, medu vada is sold out for today. Would you like to replace it with another dish?");
    expect(store().unavailableItemIds).toEqual(["medu-vada"]);

    context.fake.on(
      "POST /api/orders/decision",
      () => json(200, wireEnvelope(afterReplace(2, null, false), { outcome: "applied" })),
      () => json(200, wireEnvelope(afterReplace(3, "split", false), { outcome: "applied" })),
      () => json(200, wireEnvelope(afterReplace(4, "split", true), { outcome: "applied" })),
    );
    await context.app.flow.replace(first, "masala-vada");
    expect((messages().find((m) => m.id === first.id) as DecisionMessage).resolution).toEqual({ type: "replace", replacementName: "Masala Vada" });
    // The cart follows the server's review.
    expect(store().cart).toEqual([{ foodId: "idli", quantity: 3 }, { foodId: "masala-vada", quantity: 2 }]);
    expect(lastOf("order")).toMatchObject({ title: "Updated Order", snapshot: { total: 170 } });

    const serving = lastOf("decision")!;
    expect(serving.live).toMatchObject({ version: 2, kind: "serving", together: { minutes: 17 }, remaining: 1 });
    expect(context.app.flow.decisionIsLive(first)).toBe(false);
    await context.app.flow.chooseServing(serving, "split");

    const busy = lastOf("decision")!;
    expect(busy.live).toMatchObject({ version: 3, kind: "busy", remaining: 0 });
    await context.app.flow.continueBusy(busy);

    expect(context.fake.bodies("POST /api/orders/decision")).toEqual([
      { reviewId: REVIEW_ID, version: 1, decision: { kind: "replace", foodId: "medu-vada", replacementId: "masala-vada" } },
      { reviewId: REVIEW_ID, version: 2, decision: { kind: "serve", foodId: "idli", mode: "split" } },
      { reviewId: REVIEW_ID, version: 3, decision: { kind: "continue" } },
    ]);
    const confirmation = lastOf("confirmation")!;
    expect(confirmation).toMatchObject({ version: 4, estimatedMinutes: 27, servingNotes: [{ foodId: "idli", text: "5 idlis now, 1 more in ~17 min" }] });
    expect(store().orderStatus).toBe("ready_to_confirm");
  });

  it("a stale answer adopts the server's newer review and asks again", async () => {
    const context = setup([{ foodId: "idli", quantity: 3 }, { foodId: "medu-vada", quantity: 2 }], "");
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireMultiIssueReview(1))]).response);
    await context.app.flow.runReview("greeting");
    context.fake.on("POST /api/orders/decision", () => apiError(409, "review_stale", "Please check the updated order.", { review: afterReplace(5, null, false) }));
    await context.app.flow.remove(lastOf("decision")!);
    expect(store().liveReview?.version).toBe(5);
    expect(lastOf("decision")?.live).toMatchObject({ version: 5, kind: "serving" });
    expect(texts()).toContain("Your order was updated in the meantime, so here is the latest version.");
  });

  it("an expired review is checked again with a new request key", async () => {
    const context = setup([{ foodId: "idli", quantity: 3 }, { foodId: "medu-vada", quantity: 2 }], "");
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireMultiIssueReview(1))]).response);
    await context.app.flow.runReview("greeting");
    context.fake.on("POST /api/orders/decision", () => apiError(410, "review_expired", "This review timed out."));
    await context.app.flow.remove(lastOf("decision")!);
    const keys = (context.fake.bodies("POST /api/orders/review") as { requestKey: string }[]).map((body) => body.requestKey);
    expect(keys).toHaveLength(2);
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("removing the last dish ends the review with an empty order", async () => {
    const context = setup([{ foodId: "medu-vada", quantity: 2 }], "");
    const soldOut = wireMultiIssueReview(1);
    const review = wireReview({ ...soldOut, lines: [soldOut.lines[1]], pending: [{ kind: "unavailable", foodId: "medu-vada" }], options: [], busy: false });
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(review)]).response);
    await context.app.flow.runReview("greeting");
    context.fake.on("POST /api/orders/decision", () => json(200, wireEnvelope(wireReview({ status: "editing", lines: [] }), { outcome: "editing", reason: "empty", result: null })));
    await context.app.flow.remove(lastOf("decision")!);
    expect(store()).toMatchObject({ cart: [], orderStatus: "draft", liveReview: null });
    expect(texts().at(-1)).toContain("Your order is empty now.");
  });
});

describe("live confirmation and cancellation", () => {
  const placed = () => ({ orderId: "BR0123456789", placedAt: "2026-12-30T09:05:00Z", simulated: true, replayed: true, order: wirePlacedOrder({ specialInstructions: "Less spicy please" }), review: wireReview({ status: "confirmed" }) });

  it("stores the key before sending; after a lost answer and a reload the retry reuses it", async () => {
    const context = setup();
    await readyReview(context);
    context.fake.on("POST /api/orders/confirm", () => {
      throw new TypeError("connection reset");
    });
    await context.app.flow.confirm();
    const pending = store().pendingConfirm!;
    expect(pending).toMatchObject({ sessionId: "s-public-0001", reviewId: REVIEW_ID, version: 1, idempotencyKey: expect.stringMatching(/^confirm-/) });
    expect(store().orderStatus).toBe("ready_to_confirm");
    expect(texts().at(-1)).toContain("I don't know yet whether your order went through");
    expect(messages().some((m) => m.kind === "outcome")).toBe(false);

    // A reload: new page, new adapters and session manager; the store comes back from sessionStorage.
    const reloaded = newApp(context.fake);
    context.fake.on("POST /api/orders/confirm", () => json(200, placed()));
    await reloaded.flow.confirm();
    const keys = (context.fake.bodies("POST /api/orders/confirm") as { idempotencyKey: string }[]).map((body) => body.idempotencyKey);
    expect(keys).toEqual([pending.idempotencyKey, pending.idempotencyKey]);
    expect(store()).toMatchObject({ orderStatus: "confirmed", pendingConfirm: null, cart: [], placedOrder: { orderId: "BR0123456789" } });
    expect(store().placedOrder).toMatchObject({ estimatedMinutes: 12, sessionId: "s-public-0001", snapshot: { total: 140 } });
    expect(lastOf("outcome")).toMatchObject({ outcome: "confirmed" });
  });

  it("an order placed while the dishes were being edited is recorded, and the edits are kept", async () => {
    const context = setup();
    await readyReview(context);
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    context.fake.on("POST /api/orders/confirm", async () => {
      await gate;
      return json(201, { ...placed(), replayed: false });
    });
    const confirming = context.app.flow.confirm();
    await new Promise((resolve) => setTimeout(resolve, 5));
    store().addItem("idli");
    release();
    await confirming;
    expect(store().placedOrder).toMatchObject({ orderId: "BR0123456789", sessionId: "s-public-0001" });
    expect(store().cart).toEqual([{ foodId: "masala-dosa", quantity: 2 }, { foodId: "idli", quantity: 1 }]);
    expect(store().pendingConfirm).toBeNull();
    expect(useVisitStore.getState().notice?.text).toContain("#BR0123456789 was placed");
  });

  it("does not report confirmation or cancellation without the server's answer", async () => {
    const context = setup();
    await readyReview(context);
    context.fake.on("POST /api/orders/confirm", () => apiError(503, "order_unavailable", "We couldn't update your order just now. Nothing was ordered; please try again.", { review: wireReview() }, { "retry-after": "1" }));
    await context.app.flow.confirm();
    expect(store().orderStatus).toBe("ready_to_confirm");
    expect(store().pendingConfirm).not.toBeNull();

    context.fake.on("POST /api/orders/cancel", () => {
      throw new TypeError("offline");
    });
    expect(context.app.flow.canCancel()).toBe(true);
    await context.app.flow.cancel();
    expect(store().cart).toHaveLength(1);
    expect(messages().some((m) => m.kind === "outcome")).toBe(false);
    expect(texts().at(-1)).toContain("I couldn't cancel just now.");

    context.fake.on("POST /api/orders/cancel", () => json(200, { cancelled: true, replayed: false, review: wireReview({ status: "cancelled" }) }));
    await context.app.flow.cancel();
    expect(lastOf("outcome")).toMatchObject({ outcome: "cancelled" });
    expect(store()).toMatchObject({ orderStatus: "cancelled", cart: [], liveReview: null, pendingConfirm: null });
    expect(context.fake.bodies("POST /api/orders/cancel").at(-1)).toEqual({ reviewId: REVIEW_ID, version: 1 });
  });

  it("a changed review needs a new confirmation of the new version", async () => {
    const context = setup();
    await readyReview(context);
    context.fake.on("POST /api/orders/confirm", () =>
      apiError(409, "review_changed", "Your order changed since you saw it.", { review: wireReview({ version: 2, specialInstructions: "Less spicy please", estimatedMinutes: 20 }) }),
    );
    await context.app.flow.confirm();
    expect(store().pendingConfirm).toBeNull();
    const confirmation = lastOf("confirmation") as ConfirmationMessage;
    expect(confirmation).toMatchObject({ version: 2, estimatedMinutes: 20 });
    expect(messages().some((m) => m.kind === "outcome")).toBe(false);
  });

  it("a cancel that loses the race to a confirmation shows the placed order", async () => {
    const context = setup();
    await readyReview(context);
    context.fake.on("POST /api/orders/cancel", () => apiError(409, "review_closed", "That order review is already confirmed.", { order: wirePlacedOrder() }));
    await context.app.flow.cancel();
    expect(lastOf("outcome")).toMatchObject({ outcome: "confirmed", placedOrder: { orderId: "BR0123456789" } });
    expect(store().orderStatus).toBe("confirmed");
  });
});

describe("live session", () => {
  it("expiry stops all work; recovery keeps table, guests and dishes and clears everything server-bound", async () => {
    const context = setup();
    await readyReview(context);
    context.fake.on("POST /api/orders/confirm", () => apiError(401, "session_expired", "This demo session has ended."));
    await context.app.flow.confirm();
    expect(context.app.services.session.snapshot().status).toBe("expired");
    expect(messages().some((m) => m.kind === "outcome")).toBe(false);
    await context.app.flow.confirm();
    expect(context.fake.count("POST /api/orders/confirm")).toBe(1);

    context.fake.on("GET /api/sessions/current", () => apiError(401, "session_required", "No demo session."));
    context.fake.on("POST /api/sessions", () => json(201, wireSession({ sessionId: "s-public-0002" })));
    await context.app.visit.recover();
    expect(context.fake.bodies("POST /api/sessions")).toEqual([{ tableId: "T3", guestCount: 2 }]);
    expect(store()).toMatchObject({
      tableId: "T3",
      guestCount: 2,
      cart: [{ foodId: "masala-dosa", quantity: 2 }],
      specialInstructions: "Less spicy please",
      liveReview: null,
      pendingConfirm: null,
      reviewRequest: null,
      messages: [],
      serverSessionId: null,
      orderStatus: "draft",
    });
    expect(useVisitStore.getState().notice?.text).toContain("kept your table, guests and dishes");
    // Nothing old is replayed: the old review cannot be confirmed in the new session.
    await context.app.flow.confirm();
    expect(context.fake.count("POST /api/orders/confirm")).toBe(1);
  });

  it("starts a session only once a table is chosen, and sends the latest seating", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => apiError(401, "session_required", "No demo session."));
    fake.on("POST /api/sessions", (call) => json(201, wireSession(call.body as Record<string, unknown>)));
    fake.on("PATCH /api/sessions/current", (call) => json(200, wireSession({ tableId: "T6", guestCount: 4, ...(call.body as Record<string, unknown>) })));
    useRestaurantStore.setState({ ...initialSessionState });
    const app = newApp(fake);
    await app.visit.syncSeating();
    expect(fake.calls).toHaveLength(0);

    store().selectTable("T2");
    await app.visit.syncSeating();
    store().selectTable("T6");
    store().setGuestCount(4);
    await app.visit.syncSeating();
    expect(fake.bodies("POST /api/sessions")).toEqual([{ tableId: "T2", guestCount: 1 }]);
    expect(fake.bodies("PATCH /api/sessions/current")).toEqual([{ tableId: "T6", guestCount: 4 }]);
  });

  it("a different session after a reload clears the old visit's server state with a notice", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => apiError(401, "session_expired", "Ended."));
    fake.on("POST /api/sessions", () => json(201, wireSession({ sessionId: "s-new" })));
    useRestaurantStore.setState({
      ...initialSessionState,
      tableId: "T3",
      guestCount: 2,
      cart: [{ foodId: "idli", quantity: 1 }],
      serverSessionId: "s-old",
      unavailableItemIds: ["medu-vada"],
      orderStatus: "ready_to_confirm",
    });
    const app = newApp(fake);
    await app.visit.syncSeating();
    expect(store()).toMatchObject({ serverSessionId: null, unavailableItemIds: [], orderStatus: "draft", cart: [{ foodId: "idli", quantity: 1 }] });
    expect(useVisitStore.getState().notice?.text).toContain("Your earlier visit had ended");
  });

  it("a start failure is shown with its Retry-After and cleared once a session is active", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => apiError(401, "session_required", "No demo session."));
    fake.on(
      "POST /api/sessions",
      () => apiError(503, "session_limit_reached", "The demo is at capacity. Please try again in a few minutes.", {}, { "retry-after": "120" }),
      () => json(201, wireSession()),
    );
    useRestaurantStore.setState({ ...initialSessionState, tableId: "T3", guestCount: 2 });
    const app = newApp(fake);
    await app.visit.syncSeating();
    expect(useVisitStore.getState().startError).toMatchObject({ code: "session_limit_reached", retryAfterSeconds: 120 });
    await app.visit.syncSeating();
    expect(useVisitStore.getState().startError).toBeNull();
  });
});

describe("live order safety: lost answers, cancel and edit", () => {
  const LOOKUP = `GET /api/orders/reviews/${REVIEW_ID}`;
  const lookupAnswer = (state: string, order: unknown = null, sessionId = "s-public-0001") =>
    json(200, { sessionId, reviewId: REVIEW_ID, state, review: null, order });
  const lostConfirm = async (context: ReturnType<typeof setup>) => {
    await readyReview(context);
    context.fake.on("POST /api/orders/confirm", () => {
      throw new TypeError("connection reset");
    });
    await context.app.flow.confirm();
    expect(context.fake.count("POST /api/orders/confirm")).toBe(1);
    return store().pendingConfirm!;
  };
  /** Only the guest's own taps on Confirm Order may reach /orders/confirm. */
  const confirmCalls = (fake: FakeFetch) => fake.count("POST /api/orders/confirm");
  const outcomes = () => messages().filter((m) => m.kind === "outcome");

  describe("cancel", () => {
    it("a lost checkpoint (404) is not proof: Cancelled only once the lookup says final without an order", async () => {
      const context = setup();
      await readyReview(context);
      context.fake.on("POST /api/orders/cancel", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(LOOKUP, () => lookupAnswer("gone"));
      await context.app.flow.cancel();
      expect(context.fake.count(LOOKUP)).toBe(1);
      expect(confirmCalls(context.fake)).toBe(0);
      expect(texts()).toContain("That order review had already ended in the kitchen, and no order was placed from it.");
      expect(lastOf("outcome")).toMatchObject({ outcome: "cancelled" });
      expect(store()).toMatchObject({ orderStatus: "cancelled", cart: [] });
    });

    it.each(["expired", "cancelled", "editing"])("a review reported %s without an order counts as not placed", async (state) => {
      const context = setup();
      await readyReview(context);
      context.fake.on("POST /api/orders/cancel", () =>
        state === "expired" ? apiError(410, "review_expired", "This review timed out.") : apiError(409, "review_closed", "That order review is already closed."),
      );
      context.fake.on(LOOKUP, () => lookupAnswer(state));
      await context.app.flow.cancel();
      expect(confirmCalls(context.fake)).toBe(0);
      expect(lastOf("outcome")).toMatchObject({ outcome: "cancelled" });
    });

    it("after a lost confirmation and a restart, finds the placed order instead of claiming a cancellation", async () => {
      const context = setup();
      await lostConfirm(context);
      context.fake.on("POST /api/orders/cancel", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(LOOKUP, () => lookupAnswer("confirmed", wirePlacedOrder()));
      await context.app.flow.cancel();
      expect(confirmCalls(context.fake)).toBe(1);
      expect(outcomes()).toEqual([expect.objectContaining({ outcome: "confirmed", placedOrder: expect.objectContaining({ orderId: "BR0123456789" }) })]);
      expect(texts()).toContain("This order had already been placed, so it can't be cancelled.");
      expect(store()).toMatchObject({ orderStatus: "confirmed", pendingConfirm: null });
    });

    it("an uncertain lookup keeps the cart, shows no outcome and never claims nothing was ordered", async () => {
      const context = setup();
      await readyReview(context);
      context.fake.on("POST /api/orders/cancel", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(
        LOOKUP,
        () => {
          throw new TypeError("offline");
        },
        () => apiError(409, "review_busy", "Another request is being handled.", {}, { "retry-after": "1" }),
        () => lookupAnswer("open"),
      );
      for (let attempt = 0; attempt < 3; attempt++) {
        await context.app.flow.cancel();
        expect(texts().at(-1)).toBe("I couldn't confirm the cancellation with the kitchen. Your order is unchanged here; please try again.");
      }
      context.fake.on("POST /api/orders/cancel", () => apiError(503, "service_unavailable", "Ordering is starting or temporarily unavailable."));
      await context.app.flow.cancel();
      expect(texts().at(-1)).toContain("Your order is unchanged here");
      expect(store()).toMatchObject({ orderStatus: "ready_to_confirm", cart: [{ foodId: "masala-dosa", quantity: 2 }] });
      expect(outcomes()).toHaveLength(0);
      expect(texts().some((text) => /nothing (has been|was) ordered/i.test(text))).toBe(false);
      expect(confirmCalls(context.fake)).toBe(0);
    });

    it("a lookup answered by another session (restarted elsewhere) proves nothing; the newer session takes over", async () => {
      const context = setup();
      await readyReview(context);
      context.fake.on("POST /api/orders/cancel", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(LOOKUP, () => lookupAnswer("gone", null, "s-restarted"));
      context.fake.on("GET /api/sessions/current", () => json(200, wireSession({ sessionId: "s-restarted" })));
      await context.app.flow.cancel();
      expect(outcomes()).toHaveLength(0);
      expect(context.app.services.session.snapshot().session?.sessionId).toBe("s-restarted");
      // The old visit's server-bound state is gone; the dishes are kept.
      expect(store()).toMatchObject({ liveReview: null, serverSessionId: null, cart: [{ foodId: "masala-dosa", quantity: 2 }] });
      expect(confirmCalls(context.fake)).toBe(0);
    });

    it("a timed-out session during the lookup asks for recovery and changes nothing", async () => {
      const context = setup();
      await readyReview(context);
      context.fake.on("POST /api/orders/cancel", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(LOOKUP, () => apiError(401, "session_expired", "This demo session has ended."));
      await context.app.flow.cancel();
      expect(texts().at(-1)).toContain("Your visit timed out, so I couldn't cancel.");
      expect(outcomes()).toHaveLength(0);
      expect(store().cart).toHaveLength(1);
    });

    it("a stale cancel shows the newer version and cancels nothing", async () => {
      const context = setup();
      await readyReview(context);
      context.fake.on("POST /api/orders/cancel", () => apiError(409, "review_stale", "Please check the updated order.", { review: wireReview({ version: 3, specialInstructions: "Less spicy please" }) }));
      await context.app.flow.cancel();
      expect(outcomes()).toHaveLength(0);
      expect(lastOf("confirmation")).toMatchObject({ version: 3 });
      expect(store().cart).toHaveLength(1);
      expect(context.fake.count(LOOKUP)).toBe(0);
    });
  });

  describe("edit and re-review after a lost confirmation", () => {
    it("Edit order closes the review on the server, so the lost confirmation can never place it later", async () => {
      const context = setup();
      const pending = await lostConfirm(context);
      context.fake.on("POST /api/orders/decision", () => json(200, wireEnvelope(wireReview({ status: "editing" }), { outcome: "editing", result: null })));
      await context.app.flow.editOrder();
      expect(context.fake.bodies("POST /api/orders/decision")).toEqual([{ reviewId: REVIEW_ID, version: pending.version, decision: { kind: "edit" } }]);
      expect(store()).toMatchObject({ pendingConfirm: null, liveReview: null, placedOrder: null, orderStatus: "draft", cart: [{ foodId: "masala-dosa", quantity: 2 }] });
      expect(confirmCalls(context.fake)).toBe(1);
      expect(context.fake.count(LOOKUP)).toBe(0);
    });

    it("Edit order reveals an order the lost confirmation had placed (409 with the order)", async () => {
      const context = setup();
      await lostConfirm(context);
      context.fake.on("POST /api/orders/decision", () => apiError(409, "review_closed", "That order review is already confirmed.", { order: wirePlacedOrder() }));
      await context.app.flow.editOrder();
      expect(store()).toMatchObject({ placedOrder: { orderId: "BR0123456789" }, pendingConfirm: null, cart: [{ foodId: "masala-dosa", quantity: 2 }] });
      expect(useVisitStore.getState().notice?.text).toContain("#BR0123456789");
      expect(confirmCalls(context.fake)).toBe(1);
    });

    it("after a restart (404 on edit), the lookup finds the stored order; the edited dishes are offered as a new order", async () => {
      const context = setup();
      const before = await lostConfirm(context);
      store().addItem("idli");
      context.fake.on("POST /api/orders/decision", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(LOOKUP, () => lookupAnswer("confirmed", wirePlacedOrder()));
      await context.app.flow.runReview("greeting");
      expect(before.idempotencyKey).toMatch(/^confirm-/);
      expect(confirmCalls(context.fake)).toBe(1);
      expect(context.fake.count("POST /api/orders/review")).toBe(1);
      expect(store().placedOrder).toMatchObject({ orderId: "BR0123456789" });
      expect(texts()).toContain("Your earlier confirmation went through: order #BR0123456789 is with the kitchen.");
      expect([...messages()].reverse().find((m) => m.kind === "text" && m.actions?.length)).toMatchObject({ actions: [{ type: "review_order" }] });
      expect(store()).toMatchObject({ orderStatus: "draft", pendingConfirm: null, cart: [{ foodId: "masala-dosa", quantity: 2 }, { foodId: "idli", quantity: 1 }] });
    });

    it("after a restart (404 on edit), a lookup that says gone settles it as not placed and the new order is reviewed", async () => {
      const context = setup();
      await lostConfirm(context);
      store().addItem("idli");
      context.fake.on("POST /api/orders/decision", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(LOOKUP, () => lookupAnswer("gone"));
      context.fake.on("POST /api/orders/review", () =>
        sseStream([resultFrame(wireReview({ lines: [wireLine("masala-dosa", { quantity: 2, unitPricePaise: 7000 }), wireLine("idli", { quantity: 1 })], specialInstructions: "Less spicy please" }))]).response,
      );
      await context.app.flow.runReview("greeting");
      expect(store()).toMatchObject({ orderStatus: "ready_to_confirm", pendingConfirm: null, placedOrder: null });
      expect(context.fake.count("POST /api/orders/review")).toBe(2);
      expect(confirmCalls(context.fake)).toBe(1);
    });

    it("a stale edit (open at a newer version) is proof the lost version was never placed", async () => {
      const context = setup();
      await lostConfirm(context);
      context.fake.on("POST /api/orders/decision", () =>
        apiError(409, "review_stale", "Please check the updated order.", { review: wireReview({ version: 2, status: "awaiting_customer" }) }),
      );
      await context.app.flow.editOrder();
      expect(store()).toMatchObject({ pendingConfirm: null, placedOrder: null });
      expect(context.fake.count(LOOKUP)).toBe(0);
      expect(confirmCalls(context.fake)).toBe(1);
    });

    it.each([
      ["a busy session (conflict)", () => apiError(409, "review_busy", "Another request is being handled.", {}, { "retry-after": "1" })],
      ["a dropped connection", () => {
        throw new TypeError("offline");
      }],
    ])("%s on edit leaves the confirmation unsettled and blocks the new review", async (_label, answer) => {
      const context = setup();
      await lostConfirm(context);
      store().addItem("idli");
      context.fake.on("POST /api/orders/decision", answer);
      await context.app.flow.runReview("greeting");
      expect(context.fake.count("POST /api/orders/review")).toBe(1);
      expect(store().orderStatus).toBe("error");
      expect(store().pendingConfirm).not.toBeNull();
      expect(texts().at(-1)).toContain("couldn't check whether your earlier confirmation went through");
      expect(confirmCalls(context.fake)).toBe(1);
    });

    it("an uncertain lookup after a 404 also blocks the new review", async () => {
      const context = setup();
      await lostConfirm(context);
      store().addItem("idli");
      context.fake.on("POST /api/orders/decision", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on(LOOKUP, () => {
        throw new TypeError("offline");
      });
      await context.app.flow.runReview("greeting");
      expect(context.fake.count("POST /api/orders/review")).toBe(1);
      expect(store().pendingConfirm).not.toBeNull();
      expect(confirmCalls(context.fake)).toBe(1);
    });
  });

  describe("explicit confirm retry", () => {
    it("after a restart, the same key returns the stored order", async () => {
      const context = setup();
      const pending = await lostConfirm(context);
      context.fake.on("POST /api/orders/confirm", () => json(200, { orderId: "BR0123456789", placedAt: "2026-12-30T09:05:00Z", simulated: true, replayed: true, order: wirePlacedOrder(), review: null }));
      await newApp(context.fake).flow.confirm();
      const keys = (context.fake.bodies("POST /api/orders/confirm") as { idempotencyKey: string }[]).map((body) => body.idempotencyKey);
      expect(keys).toEqual([pending.idempotencyKey, pending.idempotencyKey]);
      expect(store()).toMatchObject({ orderStatus: "confirmed", placedOrder: { orderId: "BR0123456789" } });
    });

    it("a 404 to the guest's own retry is proof it was not placed (the server looks for the order first)", async () => {
      const context = setup();
      await lostConfirm(context);
      context.fake.on("POST /api/orders/confirm", () => apiError(404, "review_not_found", "That order review is no longer available."));
      context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireReview({ specialInstructions: "Less spicy please" }))]).response);
      await context.app.flow.confirm();
      expect(texts()).toContain("That kitchen check had ended before your order could be placed, so it wasn't placed. Let me check your order again.");
      expect(store()).toMatchObject({ pendingConfirm: null, orderStatus: "ready_to_confirm" });
      expect(confirmCalls(context.fake)).toBe(2);
    });

    it("a key conflict is not treated as proof that nothing was ordered", async () => {
      const context = setup();
      await readyReview(context);
      context.fake.on("POST /api/orders/confirm", () => apiError(409, "order_key_conflict", "This idempotency key was already used for a different order."));
      context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireReview({ specialInstructions: "Less spicy please" }))]).response);
      await context.app.flow.confirm();
      expect(texts().some((text) => /nothing was ordered|wasn't placed/i.test(text))).toBe(false);
      expect(texts()).toContain("I couldn't place the order with that confirmation. Let me check your order with the kitchen again.");
    });
  });

  it("opened to chat, the page does not review the order until asked", async () => {
    const context = setup();
    useRestaurantStore.setState({ assistantIntent: "chat" });
    context.app.flow.start();
    expect(context.fake.calls).toHaveLength(0);
    context.fake.on("POST /api/orders/review", () => sseStream([resultFrame(wireReview({ specialInstructions: "Less spicy please" }))]).response);
    await context.app.flow.reviewOrder();
    expect(store()).toMatchObject({ assistantIntent: "review", orderStatus: "ready_to_confirm" });
  });
});
