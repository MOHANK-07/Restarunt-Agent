import { beforeEach, describe, expect, it } from "vitest";
import { createApiServices } from "@/services/api/client";
import { apiError, createFakeFetch, json, wireSession, wireTurn, type FakeFetch } from "@/services/api/testing/fakeBackend";
import { initialSessionState, useRestaurantStore } from "@/store/restaurantStore";
import type { AssistantMessage, ChatReplyMessage } from "@/types/assistant";
import { LiveChat, useChatStore } from "./chat";
import { createLiveApp, type LiveApp } from "./liveApp";
import { useVisitStore } from "./visit";

const TIMEOUTS = { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 1000, streamConnectMs: 1000, streamIdleMs: 1000 };
const store = () => useRestaurantStore.getState();
let keyCounter = 0;

function newApp(fake: FakeFetch): LiveApp {
  return createLiveApp(createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS }), {
    newKey: (purpose) => `${purpose}-${String(++keyCounter).padStart(16, "0")}`,
  });
}

/** The server draft as `GET/PUT /api/assistant/draft` and turns return it. */
function wireDraft(items: [string, number][], revision: number, note = "") {
  const lines = items.map(([foodId, quantity]) => ({ foodId, name: foodId, servingUnit: "Plate", quantity, unitPricePaise: 3000, subtotalPaise: 3000 * quantity }));
  return {
    revision,
    currency: "INR",
    lines,
    totalServings: lines.reduce((sum, line) => sum + line.quantity, 0),
    totalPaise: lines.reduce((sum, line) => sum + line.subtotalPaise, 0),
    specialInstructions: note,
    reviewed: false,
  };
}

/** Echoes a PUT as the server would (revision 1, then +1 per change). */
function draftServer(fake: FakeFetch) {
  let revision = 0;
  let last = "";
  fake.on("PUT /api/assistant/draft", (call) => {
    const body = call.body as { items: { foodId: string; quantity: number }[]; specialInstructions: string };
    const note = body.specialInstructions.split(/\s+/).filter(Boolean).join(" ");
    const content = JSON.stringify([body.items, note]);
    if (content !== last) revision++;
    last = content;
    return json(200, wireDraft(body.items.map((item) => [item.foodId, item.quantity]), revision, note));
  });
}

function setup(cart = [{ foodId: "masala-dosa", quantity: 1 }], note = "No onions") {
  const fake = createFakeFetch();
  fake.on("GET /api/sessions/current", () => json(200, wireSession()));
  draftServer(fake);
  useRestaurantStore.setState({ ...initialSessionState, tableId: "T3", guestCount: 2, cart, specialInstructions: note, assistantIntent: "chat" });
  return { fake, app: newApp(fake) };
}

const messages = () => store().messages;
const replies = () => messages().filter((m): m is ChatReplyMessage => m.kind === "reply");
const lastText = () => [...messages()].reverse().find((m): m is Extract<AssistantMessage, { kind: "text" }> => m.kind === "text")?.text;
const turnBodies = (fake: FakeFetch) => fake.bodies("POST /api/assistant/message") as { requestKey: string; message?: string; action?: Record<string, unknown>; cart?: unknown }[];

function deferred() {
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { gate, release };
}

beforeEach(() => {
  useChatStore.setState({ busy: false, selecting: null, retryAfterSeconds: null, canRetry: false, services: {} });
  useVisitStore.setState({ startError: null, recovering: false, notice: null });
});

describe("live chat turns", () => {
  it("syncs the server draft to the cart and note first, sends the cart as context, and shows the answer", async () => {
    const { fake, app } = setup();
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null, suggestedActions: [] })));
    await app.chat.sendMessage("  Something spicy?  ");

    expect(fake.calls.map((call) => `${call.method} ${call.url}`)).toEqual([
      "GET /api/sessions/current",
      "PUT /api/assistant/draft",
      "POST /api/assistant/message",
    ]);
    expect(fake.bodies("PUT /api/assistant/draft")[0]).toMatchObject({ items: [{ foodId: "masala-dosa", quantity: 1 }], specialInstructions: "No onions" });
    expect(turnBodies(fake)[0]).toMatchObject({ message: "Something spicy?", cart: [{ foodId: "masala-dosa", quantity: 1 }] });
    expect(messages().map((m) => m.kind)).toEqual(["text", "reply"]);
    const [reply] = replies();
    expect(reply).toMatchObject({ text: "Try the idli.", citations: [{ id: "menu", label: "Menu" }], aiNotice: expect.stringContaining("built-in rules") });
    expect(reply.recommendation?.choices[0]).toMatchObject({ total: 30 });
    expect(store().pendingTurn).toBeNull();
    expect(store().draftSync).toMatchObject({ sessionId: "s-public-0001", revision: 1, dishes: "masala-dosa:1", note: "No onions" });

    // In sync: the next turn sends no PUT, and the AI notice is not repeated.
    await app.chat.sendMessage("And something sweet?");
    expect(fake.count("PUT /api/assistant/draft")).toBe(1);
    expect(replies()[1].aiNotice).toBeUndefined();
  });

  it("adopts the assistant's new draft when the dishes did not change meanwhile; the note and conversation stay", async () => {
    const { fake, app } = setup();
    useRestaurantStore.setState({ orderStatus: "ready_to_confirm", review: { reviewId: "local", fingerprint: "f", result: null } });
    fake.on("POST /api/assistant/message", () =>
      json(200, wireTurn({ recommendation: null, suggestedActions: [], draft: wireDraft([["masala-dosa", 1], ["idli", 2]], 2, "") })),
    );
    await app.chat.sendMessage("please add 2 idli");
    expect(store()).toMatchObject({
      cart: [{ foodId: "masala-dosa", quantity: 1 }, { foodId: "idli", quantity: 2 }],
      specialInstructions: "No onions",
      orderStatus: "draft",
      review: null,
      draftSync: { revision: 2, dishes: "idli:2,masala-dosa:1", note: "" },
    });
    expect(messages().map((m) => m.kind)).toEqual(["text", "reply"]);
    // The server's note was cleared by the chat; the guest's note is synced back next time.
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null })));
    await app.chat.sendMessage("thanks");
    expect(fake.bodies("PUT /api/assistant/draft").at(-1)).toMatchObject({ specialInstructions: "No onions" });
  });

  it("never overwrites dishes the guest changed while the turn was answered", async () => {
    const { fake, app } = setup();
    const { gate, release } = deferred();
    fake.on("POST /api/assistant/message", async () => {
      await gate;
      return json(200, wireTurn({ draft: wireDraft([["masala-dosa", 1], ["idli", 2]], 2) }));
    });
    const sending = app.chat.sendMessage("add 2 idli");
    await new Promise((resolve) => setTimeout(resolve, 5));
    store().addItem("filter-coffee");
    release();
    await sending;
    expect(store().cart).toEqual([{ foodId: "masala-dosa", quantity: 1 }, { foodId: "filter-coffee", quantity: 1 }]);
    expect(store().draftSync).toBeNull();
    expect(replies()[0].draftNotice).toContain("kept it as you have it now");
    // The next turn makes the server draft the guest's order again.
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null })));
    await app.chat.sendMessage("ok");
    expect(fake.bodies("PUT /api/assistant/draft").at(-1)).toMatchObject({
      items: [{ foodId: "masala-dosa", quantity: 1 }, { foodId: "filter-coffee", quantity: 1 }],
    });
  });

  it("runs one turn at a time", async () => {
    const { fake, app } = setup();
    const { gate, release } = deferred();
    fake.on("POST /api/assistant/message", async () => {
      await gate;
      return json(200, wireTurn({ draft: null }));
    });
    const first = app.chat.sendMessage("one");
    await new Promise((resolve) => setTimeout(resolve, 5));
    await app.chat.sendMessage("two");
    release();
    await first;
    expect(fake.count("POST /api/assistant/message")).toBe(1);
  });
});

describe("live chat retries", () => {
  it("retries a lost answer with the same key and cart, so its effect is applied once", async () => {
    const { fake, app } = setup();
    fake.on(
      "POST /api/assistant/message",
      () => {
        throw new TypeError("connection reset");
      },
      () => json(200, wireTurn({ replayed: true, draft: wireDraft([["masala-dosa", 1], ["idli", 2]], 2) })),
    );
    await app.chat.sendMessage("add 2 idli");
    const pending = store().pendingTurn!;
    expect(pending).toMatchObject({ basis: "masala-dosa:1", content: { kind: "message", text: "add 2 idli" } });
    expect(useChatStore.getState().canRetry).toBe(true);
    expect(lastText()).toContain("couldn't reach Baratie");

    await app.chat.retry();
    const [first, second] = turnBodies(fake);
    expect(second).toEqual(first);
    expect(store().cart).toEqual([{ foodId: "masala-dosa", quantity: 1 }, { foodId: "idli", quantity: 2 }]);
    expect(store().pendingTurn).toBeNull();
    // The guest's message is shown once.
    expect(messages().filter((m) => m.kind === "text" && m.role === "customer")).toHaveLength(1);
  });

  it("after a reload the unanswered turn is retried with its key", async () => {
    const { fake, app } = setup();
    fake.on("POST /api/assistant/message", () => {
      throw new TypeError("connection reset");
    });
    await app.chat.sendMessage("add 2 idli");
    const key = store().pendingTurn!.requestKey;
    useChatStore.setState({ busy: false, canRetry: false });
    const reloaded = newApp(fake);
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ replayed: true, draft: null })));
    await reloaded.chat.retry();
    expect(turnBodies(fake).map((body) => body.requestKey)).toEqual([key, key]);
  });

  it("asks again as a new turn when the dishes changed since", async () => {
    const { fake, app } = setup();
    fake.on("POST /api/assistant/message", () => {
      throw new TypeError("connection reset");
    });
    await app.chat.sendMessage("add 2 idli");
    store().addItem("filter-coffee");
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null })));
    await app.chat.retry();
    const [first, second] = turnBodies(fake);
    expect(second.requestKey).not.toBe(first.requestKey);
    expect(second.cart).toEqual([{ foodId: "masala-dosa", quantity: 1 }, { foodId: "filter-coffee", quantity: 1 }]);
    expect(fake.bodies("PUT /api/assistant/draft")).toHaveLength(2);
  });

  it("explains busy, rate-limited, refused and failed turns honestly", async () => {
    const { fake, app } = setup();
    fake.on(
      "POST /api/assistant/message",
      () => apiError(409, "turn_in_progress", "Your previous message is still being answered.", {}, { "retry-after": "2" }),
      () => apiError(422, "ai_message_invalid", "That message is too long. The menu, your cart and ordering still work."),
      () => apiError(409, "ai_request_failed", "That message could not be answered. Send it again as a new message."),
    );
    await app.chat.sendMessage("hi");
    expect(useChatStore.getState()).toMatchObject({ canRetry: true, retryAfterSeconds: 2 });
    expect(lastText()).toBe("I'm still answering your previous message. Please try again in a moment.");
    await app.chat.retry();
    expect(useChatStore.getState().canRetry).toBe(false);
    expect(store().pendingTurn).toBeNull();
    expect(lastText()).toBe("That message is too long. The menu, your cart and ordering still work.");
    await app.chat.sendMessage("again");
    expect(lastText()).toBe("I couldn't answer that message. Please send it again.");
    expect(store().pendingTurn).toBeNull();
  });

  it("refuses to send once the session ended, until recovery", async () => {
    const { fake, app } = setup();
    fake.on("POST /api/assistant/message", () => apiError(401, "session_expired", "This demo session has ended."));
    await app.chat.sendMessage("hi");
    expect(app.services.session.snapshot().status).toBe("expired");
    expect(lastText()).toContain("Your visit timed out");
    await app.chat.sendMessage("hello?");
    expect(fake.count("POST /api/assistant/message")).toBe(1);
  });

  it("an invalid kitchen note is refused before anything is sent", async () => {
    const { fake, app } = setup(undefined, "no\u0000nuts");
    await app.chat.sendMessage("hi");
    expect(fake.count("PUT /api/assistant/draft")).toBe(0);
    expect(fake.count("POST /api/assistant/message")).toBe(0);
    expect(lastText()).toBe("Kitchen notes cannot contain hidden or control characters.");
  });
});

describe("recommendations and suggested actions", () => {
  it("adds the latest recommendation's choice through the server, once", async () => {
    const { fake, app } = setup([], "");
    fake.on(
      "POST /api/assistant/message",
      () => json(200, wireTurn({ draft: null })),
      () => json(200, wireTurn({ recommendation: null, suggestedActions: [], operations: { draft: "completed" }, draft: wireDraft([["idli", 1]], 2) })),
    );
    await app.chat.sendMessage("breakfast ideas?");
    const reply = replies()[0];
    expect(app.chat.latestRecommendationId()).toBe("abc123");
    await app.chat.selectChoice(reply.id, "1");
    await app.chat.selectChoice(reply.id, "1");
    expect(turnBodies(fake)[1]).toMatchObject({ action: { type: "select_choice", recommendationId: "abc123", choiceId: "1" } });
    expect(fake.count("POST /api/assistant/message")).toBe(2);
    expect(store().cart).toEqual([{ foodId: "idli", quantity: 1 }]);
    expect(replies()[0].chosenChoiceId).toBe("1");
    expect(messages().find((m) => m.kind === "text" && m.role === "customer" && m.text === "Add Idli to my order.")).toBeDefined();
  });

  describe("a choice is shown as added only after the server added it here", () => {
    const added = (replayed = false) =>
      json(200, wireTurn({ replayed, recommendation: null, suggestedActions: [], operations: { draft: "completed" }, draft: wireDraft([["idli", 1]], 2) }));
    const stale = () =>
      json(200, wireTurn({ status: "rejected", recommendation: null, suggestedActions: [], operations: { draft: "rejected" }, draft: null, reply: { text: "Those suggestions were made before you told me about your allergy.", citations: [] } }));
    const lost = () => {
      throw new TypeError("connection reset");
    };
    const suggest = async (app: LiveApp) => {
      await app.chat.sendMessage("breakfast ideas?");
      return replies()[0].id;
    };

    it("while the answer is pending: not added, the choice is marked as being added, and a second tap sends nothing", async () => {
      const { fake, app } = setup([], "");
      const { gate, release } = deferred();
      fake.on(
        "POST /api/assistant/message",
        () => json(200, wireTurn({ draft: null })),
        async () => {
          await gate;
          return added();
        },
      );
      const id = await suggest(app);
      const sending = app.chat.selectChoice(id, "1");
      expect(useChatStore.getState().selecting).toEqual({ recommendationId: "abc123", choiceId: "1" });
      await new Promise((resolve) => setTimeout(resolve, 5));
      await app.chat.selectChoice(id, "1");
      expect(replies()[0].chosenChoiceId).toBeUndefined();
      expect(store().cart).toEqual([]);
      release();
      await sending;
      expect(fake.count("POST /api/assistant/message")).toBe(2);
      expect(replies()[0]).toMatchObject({ chosenChoiceId: "1", notAddedChoiceId: undefined });
      expect(useChatStore.getState().selecting).toBeNull();
    });

    it("a refusal (a stale choice) is not added, and says so on the card", async () => {
      const { fake, app } = setup([], "");
      fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null })), stale);
      const id = await suggest(app);
      await app.chat.selectChoice(id, "1");
      expect(replies()[0]).toMatchObject({ chosenChoiceId: undefined, notAddedChoiceId: "1" });
      expect(store().cart).toEqual([]);
      expect(replies()[1].text).toContain("Those suggestions were made before");
    });

    it("a completed draft without the choice's dishes, or one the guest's newer dishes replaced, is not added", async () => {
      const { fake, app } = setup([], "");
      const { gate, release } = deferred();
      fake.on(
        "POST /api/assistant/message",
        () => json(200, wireTurn({ draft: null })),
        () => json(200, wireTurn({ recommendation: null, operations: { draft: "completed" }, draft: wireDraft([["vada", 1]], 2) })),
        async () => {
          await gate;
          return added();
        },
      );
      const id = await suggest(app);
      await app.chat.selectChoice(id, "1");
      expect(replies()[0]).toMatchObject({ chosenChoiceId: undefined, notAddedChoiceId: "1" });

      const sending = app.chat.selectChoice(id, "1");
      await new Promise((resolve) => setTimeout(resolve, 5));
      store().addItem("filter-coffee");
      release();
      await sending;
      expect(store().cart).toEqual([{ foodId: "vada", quantity: 1 }, { foodId: "filter-coffee", quantity: 1 }]);
      expect(replies()[0].chosenChoiceId).toBeUndefined();
      expect(replies()[0].notAddedChoiceId).toBe("1");
      expect(replies().at(-1)?.draftNotice).toContain("kept it as you have it now");
    });

    it("a lost answer: not added and no other choice is sent until Retry, which resends the same key and then shows it added", async () => {
      const { fake, app } = setup([], "");
      fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null })), lost, () => added(true));
      const id = await suggest(app);
      await app.chat.selectChoice(id, "1");
      expect(replies()[0].chosenChoiceId).toBeUndefined();
      expect(replies()[0].notAddedChoiceId).toBeUndefined();
      expect(store().pendingTurn?.content).toMatchObject({ kind: "action", action: { type: "select_choice", choiceId: "1" } });
      // Another tap (also after a reload) does not send a second selection.
      await app.chat.selectChoice(id, "1");
      await newApp(fake).chat.selectChoice(id, "1");
      expect(fake.count("POST /api/assistant/message")).toBe(2);

      useChatStore.setState({ busy: false, canRetry: false });
      await newApp(fake).chat.retry();
      const [, first, again] = turnBodies(fake);
      expect(again.requestKey).toBe(first.requestKey);
      expect(replies()[0].chosenChoiceId).toBe("1");
      expect(store().cart).toEqual([{ foodId: "idli", quantity: 1 }]);
    });

    it("a failure that cannot be retried is not added, and the choice can be tried again", async () => {
      const { fake, app } = setup([], "");
      fake.on(
        "POST /api/assistant/message",
        () => json(200, wireTurn({ draft: null })),
        () => apiError(409, "ai_request_failed", "That message could not be answered."),
        () => added(),
      );
      const id = await suggest(app);
      await app.chat.selectChoice(id, "1");
      expect(replies()[0].chosenChoiceId).toBeUndefined();
      expect(replies()[0].notAddedChoiceId).toBe("1");
      expect(store().pendingTurn).toBeNull();
      await app.chat.selectChoice(id, "1");
      expect(replies()[0]).toMatchObject({ chosenChoiceId: "1", notAddedChoiceId: undefined });
    });

    it("an answer that arrives after the visit changed marks nothing", async () => {
      const context = setup([], "");
      const { gate, release } = deferred();
      context.fake.on(
        "POST /api/assistant/message",
        () => json(200, wireTurn({ draft: null })),
        async () => {
          await gate;
          return added();
        },
      );
      const id = await suggest(context.app);
      const sending = context.app.chat.selectChoice(id, "1");
      await new Promise((resolve) => setTimeout(resolve, 5));
      context.fake.on("POST /api/sessions/reset", () => json(200, wireSession({ sessionId: "s-public-0003" })));
      await context.app.services.session.reset();
      release();
      await sending;
      expect(store().cart).toEqual([]);
      expect(replies().some((reply) => reply.chosenChoiceId)).toBe(false);
      expect(useChatStore.getState()).toMatchObject({ busy: false, selecting: null });
    });
  });

  it("an older recommendation cannot be added", async () => {
    const { fake, app } = setup([], "");
    fake.on(
      "POST /api/assistant/message",
      () => json(200, wireTurn({ draft: null })),
      () => json(200, wireTurn({ draft: null, recommendation: { ...wireTurn().recommendation, recommendationId: "def456" } })),
    );
    await app.chat.sendMessage("ideas?");
    await app.chat.sendMessage("other ideas?");
    await app.chat.selectChoice(replies()[0].id, "1");
    expect(fake.count("POST /api/assistant/message")).toBe(2);
  });

  it("sends a suggested action as is, once", async () => {
    const { fake, app } = setup([], "");
    fake.on(
      "POST /api/assistant/message",
      () => json(200, wireTurn({ draft: null })),
      () => json(200, wireTurn({ draft: wireDraft([["idli", 1]], 2), suggestedActions: [] })),
    );
    await app.chat.sendMessage("idli?");
    const reply = replies()[0];
    await app.chat.runSuggestion(reply.id, 0);
    await app.chat.runSuggestion(reply.id, 0);
    expect(turnBodies(fake)[1].action).toEqual({ type: "add_to_draft", items: [{ foodId: "idli", quantity: 1 }] });
    expect(fake.count("POST /api/assistant/message")).toBe(2);
    expect(replies()[0].usedSuggestions).toEqual([0]);
  });
});

describe("table service", () => {
  const record = (overrides: Record<string, unknown> = {}) => ({
    requestId: "sr1",
    kind: "water",
    tableId: "T3",
    status: "requested",
    simulated: true,
    createdAt: "2026-12-30T09:10:00Z",
    replayed: false,
    alreadyRequested: false,
    ...overrides,
  });

  it("records a request with an acknowledgement; a lost one is retried with its key", async () => {
    const { fake, app } = setup();
    fake.on(
      "POST /api/services/request",
      () => {
        throw new TypeError("offline");
      },
      () => json(201, record()),
      () => json(200, record({ alreadyRequested: true })),
    );
    await app.chat.requestService("water");
    expect(useChatStore.getState().services.water).toMatchObject({ state: "failed" });
    expect(lastText()).toContain("I couldn't ask for water.");
    await app.chat.requestService("water");
    const [first, second] = fake.bodies("POST /api/services/request") as { requestKey: string }[];
    expect(second.requestKey).toBe(first.requestKey);
    expect(useChatStore.getState().services.water).toMatchObject({ state: "requested", alreadyRequested: false });
    expect(messages().at(-1)).toMatchObject({ kind: "service", service: "water", tableId: "T3", alreadyRequested: false });

    await app.chat.requestService("water");
    const third = fake.bodies("POST /api/services/request")[2] as { requestKey: string };
    expect(third.requestKey).not.toBe(first.requestKey);
    expect(messages().at(-1)).toMatchObject({ kind: "service", alreadyRequested: true });
    // Buttons never go through the chat, and never cost an AI message.
    expect(fake.count("POST /api/assistant/message")).toBe(0);
  });

  it("explains a refused request", async () => {
    const { fake, app } = setup();
    fake.on("POST /api/services/request", () => apiError(429, "service_request_limit", "This session has sent as many service requests as the demo allows. Please ask a staff member."));
    await app.chat.requestService("bill");
    expect(useChatStore.getState().services.bill).toBeUndefined();
    expect(lastText()).toBe("I couldn't ask for the bill. This session has sent as many service requests as the demo allows. Please ask a staff member.");
  });
});

describe("chat turns never cross sessions", () => {
  /** A turn whose answer was lost in session A, left in sessionStorage. */
  async function lostTurnInSessionA() {
    const context = setup();
    context.fake.on("POST /api/assistant/message", () => {
      throw new TypeError("connection reset");
    });
    await context.app.chat.sendMessage("add 2 idli");
    expect(store().pendingTurn).toMatchObject({ sessionId: "s-public-0001" });
    expect(store().serverSessionId).toBe("s-public-0001");
    return context;
  }

  it("after a reload into another session, an old turn is dropped: nothing is replayed and its cart is not synced", async () => {
    const { fake } = await lostTurnInSessionA();
    const sentBefore = fake.count("POST /api/assistant/message");
    const syncsBefore = fake.count("PUT /api/assistant/draft");
    // Reload: the cookie now resolves to session B (restarted in another tab).
    fake.on("GET /api/sessions/current", () => json(200, wireSession({ sessionId: "s-public-0002" })));
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: wireDraft([["idli", 2]], 1) })));
    const reloaded = newApp(fake);
    expect(reloaded.services.session.snapshot().status).toBe("idle");
    await reloaded.chat.retry();
    expect(fake.count("POST /api/assistant/message")).toBe(sentBefore);
    expect(fake.count("PUT /api/assistant/draft")).toBe(syncsBefore);
    expect(store().pendingTurn).toBeNull();
    expect(store().cart).toEqual([{ foodId: "masala-dosa", quantity: 1 }]);
    expect(replies()).toHaveLength(0);
  });

  it("the run itself refuses a turn of another session, even when retry is reached with an idle session", async () => {
    const { fake } = await lostTurnInSessionA();
    // The visit's server state still names session A, but the cookie now holds B.
    useRestaurantStore.setState({ serverSessionId: null });
    fake.on("GET /api/sessions/current", () => json(200, wireSession({ sessionId: "s-public-0002" })));
    const reloaded = newApp(fake);
    const sent = fake.count("POST /api/assistant/message");
    await reloaded.chat.retry();
    expect(fake.count("POST /api/assistant/message")).toBe(sent);
    expect(fake.count("PUT /api/assistant/draft")).toBe(1);
    expect(store().pendingTurn).toBeNull();
    expect(lastText()).toBe("Your earlier message was from a visit that has ended, so I didn't send it again. Please ask again if you still need it.");
  });

  it("after a reload into the same session, the old turn is retried with its key", async () => {
    const { fake } = await lostTurnInSessionA();
    const key = store().pendingTurn!.requestKey;
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ replayed: true, draft: null })));
    await newApp(fake).chat.retry();
    expect(turnBodies(fake).map((body) => body.requestKey)).toEqual([key, key]);
  });

  it("changed dishes + reload (idle) + a cookie of another session: the old turn is neither sent nor synced", async () => {
    const { fake } = await lostTurnInSessionA();
    const sent = fake.count("POST /api/assistant/message");
    const syncs = fake.count("PUT /api/assistant/draft");
    store().addItem("filter-coffee");
    fake.on("GET /api/sessions/current", () => json(200, wireSession({ sessionId: "s-public-0002" })));
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: wireDraft([["idli", 2]], 1) })));
    const reloaded = newApp(fake);
    expect(reloaded.services.session.snapshot().status).toBe("idle");
    await reloaded.chat.retry();
    expect(fake.count("POST /api/assistant/message")).toBe(sent);
    expect(fake.count("PUT /api/assistant/draft")).toBe(syncs);
    expect(store().pendingTurn).toBeNull();
    expect(store().cart).toEqual([{ foodId: "masala-dosa", quantity: 1 }, { foodId: "filter-coffee", quantity: 1 }]);
    expect(replies()).toHaveLength(0);
  });

  it("changed dishes + reload (idle) + the same session: sent once as a new turn with the current dishes", async () => {
    const { fake } = await lostTurnInSessionA();
    const firstKey = store().pendingTurn!.requestKey;
    store().addItem("filter-coffee");
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null })));
    await newApp(fake).chat.retry();
    const bodies = turnBodies(fake);
    expect(bodies).toHaveLength(2);
    expect(bodies[1].requestKey).not.toBe(firstKey);
    expect(bodies[1]).toMatchObject({ message: "add 2 idli", cart: [{ foodId: "masala-dosa", quantity: 1 }, { foodId: "filter-coffee", quantity: 1 }] });
    expect(fake.bodies("PUT /api/assistant/draft").at(-1)).toMatchObject({ items: [{ foodId: "masala-dosa", quantity: 1 }, { foodId: "filter-coffee", quantity: 1 }] });
    expect(messages().filter((m) => m.kind === "text" && m.role === "customer")).toHaveLength(1);
    expect(replies()).toHaveLength(1);
  });

  it("a new message after a reload into another session goes to that session with the current cart", async () => {
    const { fake } = await lostTurnInSessionA();
    fake.on("GET /api/sessions/current", () => json(200, wireSession({ sessionId: "s-public-0002" })));
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ draft: null })));
    const reloaded = newApp(fake);
    await reloaded.chat.sendMessage("what's quick?");
    const last = turnBodies(fake).at(-1)!;
    expect(last).toMatchObject({ message: "what's quick?", cart: [{ foodId: "masala-dosa", quantity: 1 }] });
    expect(last.requestKey).not.toBe(turnBodies(fake)[0].requestKey);
    expect(store().pendingTurn).toBeNull();
    // The old visit's conversation was cleared; the guest's new message is shown with its answer.
    expect(messages().map((m) => (m.kind === "text" ? `${m.role}:${m.text}` : m.kind))).toEqual(["customer:what's quick?", "reply"]);
    expect(useVisitStore.getState().notice?.text).toBeDefined();
  });

  it("a late reply after recovery into a new session is never applied", async () => {
    const context = setup();
    const { gate, release } = deferred();
    context.fake.on("POST /api/assistant/message", async () => {
      await gate;
      return json(200, wireTurn({ draft: wireDraft([["masala-dosa", 1], ["idli", 2]], 2) }));
    });
    const sending = context.app.chat.sendMessage("add 2 idli");
    await new Promise((resolve) => setTimeout(resolve, 5));
    context.fake.on("POST /api/sessions/reset", () => json(200, wireSession({ sessionId: "s-public-0003" })));
    await context.app.services.session.reset();
    release();
    await sending;
    expect(store().cart).toEqual([{ foodId: "masala-dosa", quantity: 1 }]);
    expect(replies()).toHaveLength(0);
    expect(store().pendingTurn).toBeNull();
    expect(useChatStore.getState().busy).toBe(false);
  });

  it("without the app's abort, a late reply or failure of the old session is still ignored", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    draftServer(fake);
    useRestaurantStore.setState({ ...initialSessionState, tableId: "T3", guestCount: 2, cart: [{ foodId: "masala-dosa", quantity: 1 }], assistantIntent: "chat" });
    const services = createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS });
    let n = 0;
    const chat = new LiveChat({ assistant: services.assistant, session: services.session, newKey: (p) => `${p}-${String(++n).padStart(16, "0")}` });

    for (const late of ["reply", "failure"] as const) {
      const { gate, release } = deferred();
      fake.on("POST /api/assistant/message", async () => {
        await gate;
        if (late === "failure") throw new TypeError("connection reset");
        return json(200, wireTurn({ draft: wireDraft([["masala-dosa", 1], ["idli", 2]], 2) }));
      });
      const sending = chat.sendMessage(`add 2 idli (${late})`);
      await new Promise((resolve) => setTimeout(resolve, 5));
      fake.on("POST /api/sessions/reset", () => json(200, wireSession({ sessionId: `s-after-${late}` })));
      await services.session.reset();
      const said = messages().length;
      release();
      await sending;
      expect(store().cart).toEqual([{ foodId: "masala-dosa", quantity: 1 }]);
      expect(replies()).toHaveLength(0);
      expect(messages()).toHaveLength(said);
      // Whatever was left of the old session's turn is dropped by a retry, never sent.
      const sent = fake.count("POST /api/assistant/message");
      await chat.retry();
      expect(fake.count("POST /api/assistant/message")).toBe(sent);
      expect(store().pendingTurn).toBeNull();
    }
  });
});
