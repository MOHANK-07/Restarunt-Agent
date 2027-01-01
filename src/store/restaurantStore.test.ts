import { beforeEach, describe, expect, it } from "vitest";
import { initialSessionState, useRestaurantStore } from "./restaurantStore";

const store = () => useRestaurantStore.getState();

describe("restaurant session store", () => {
  beforeEach(() => {
    useRestaurantStore.setState({ ...initialSessionState });
  });

  it("starts with one guest and no table", () => {
    expect(store().tableId).toBeNull();
    expect(store().guestCount).toBe(1);
  });

  it("remembers the Try asking guide for the visit only: kept through table, order and server changes, cleared by a new visit", () => {
    expect(store().guideSeen).toBe(false);
    store().markGuideSeen();
    store().selectTable("T3");
    store().addItem("idli");
    store().selectTable("T6");
    store().setGuestCount(4);
    store().cancelOrder();
    store().clearServerState();
    expect(store().guideSeen).toBe(true);
    store().startNewSession();
    expect(store().guideSeen).toBe(false);
  });

  it("reads only a real guideSeen flag from storage", () => {
    const merge = useRestaurantStore.persist.getOptions().merge!;
    expect(merge({ guideSeen: true }, store()).guideSeen).toBe(true);
    expect(merge({ guideSeen: "yes" }, store()).guideSeen).toBe(false);
    expect(merge({}, store()).guideSeen).toBe(false);
    expect(useRestaurantStore.persist.getOptions().partialize!(store())).toHaveProperty("guideSeen");
  });

  it("keeps the cart when the table or guests change", () => {
    store().selectTable("T3");
    store().addItem("idli");
    store().selectTable("T6");
    store().setGuestCount(4);
    expect(store().cart).toEqual([{ foodId: "idli", quantity: 1 }]);
  });

  it("invalidates a kitchen review when the order changes", () => {
    store().selectTable("T3");
    store().addItem("idli");
    store().setReview({ reviewId: "r1", fingerprint: "x", result: { outcome: "available", estimatedMinutes: 15 } });
    store().setOrderStatus("ready_to_confirm");
    store().pushMessage({ id: "m1", createdAt: 1, kind: "text", role: "assistant", text: "hi" });
    store().addItem("idli");
    expect(store().orderStatus).toBe("draft");
    expect(store().review).toBeNull();
    expect(store().messages).toEqual([]);
  });

  it("invalidates a review when the guest count changes", () => {
    store().selectTable("T3");
    store().addItem("tea");
    store().setOrderStatus("awaiting_customer");
    store().setReview({ reviewId: "r", fingerprint: "f", result: null });
    store().setGuestCount(3);
    expect(store().orderStatus).toBe("draft");
    expect(store().review).toBeNull();
  });

  it("selecting the same table again changes nothing", () => {
    store().selectTable("T2");
    store().addItem("tea");
    store().setOrderStatus("ready_to_confirm");
    store().selectTable("T2");
    expect(store().orderStatus).toBe("ready_to_confirm");
  });

  it("replaces a sold-out dish in place, carrying its quantity", () => {
    store().selectTable("T1");
    store().addItem("masala-dosa");
    store().addItem("medu-vada");
    store().changeQuantity("medu-vada", 1);
    store().addItem("filter-coffee");
    store().replaceItem("medu-vada", "idli");
    expect(store().cart).toEqual([
      { foodId: "masala-dosa", quantity: 1 },
      { foodId: "idli", quantity: 2 },
      { foodId: "filter-coffee", quantity: 1 },
    ]);
  });

  it("cancelling clears the cart but keeps the table and guests", () => {
    store().selectTable("T4");
    store().setGuestCount(2);
    store().addItem("tea");
    store().setSpecialInstructions("less sugar");
    store().cancelOrder();
    expect(store().cart).toEqual([]);
    expect(store().specialInstructions).toBe("");
    expect(store().tableId).toBe("T4");
    expect(store().guestCount).toBe(2);
    expect(store().orderStatus).toBe("cancelled");
  });

  it("adding a dish after a finished order starts a fresh draft", () => {
    store().selectTable("T4");
    store().addItem("tea");
    store().cancelOrder();
    store().addItem("idli");
    expect(store().orderStatus).toBe("draft");
  });

  it("does not duplicate kitchen notes", () => {
    store().appendSpecialInstruction("Please make it less spicy.");
    store().appendSpecialInstruction("Please make it less spicy.");
    expect(store().specialInstructions).toBe("Please make it less spicy.");
  });

  it("live: a changed order drops the server review but keeps a pending confirmation key", () => {
    store().selectTable("T3");
    store().addItem("idli");
    useRestaurantStore.setState({
      orderStatus: "ready_to_confirm",
      review: { reviewId: "local", fingerprint: "f", result: null },
      liveReview: { reviewId: "r" } as never,
      pendingConfirm: { sessionId: "s", reviewId: "r", version: 1, idempotencyKey: "confirm-0000000000000001" },
    });
    store().addItem("idli");
    expect(store()).toMatchObject({ orderStatus: "draft", review: null, liveReview: null, pendingConfirm: { idempotencyKey: "confirm-0000000000000001" } });
  });

  it("live: adopting the server's review sets dishes and note without invalidating it", () => {
    store().selectTable("T3");
    store().addItem("idli");
    store().setSpecialInstructions("less  spicy");
    store().setReview({ reviewId: "local", fingerprint: "old", result: null });
    store().setOrderStatus("awaiting_customer");
    const review = { sessionId: "s1", specialInstructions: "less spicy" } as never;
    store().adoptServerReview(review, [{ foodId: "masala-vada", quantity: 2 }], "new");
    expect(store()).toMatchObject({
      cart: [{ foodId: "masala-vada", quantity: 2 }],
      specialInstructions: "less spicy",
      serverSessionId: "s1",
      orderStatus: "awaiting_customer",
      review: { reviewId: "local", fingerprint: "new" },
    });
  });

  it("live: clearing server state keeps table, guests, dishes and notes", () => {
    store().selectTable("T5");
    store().setGuestCount(3);
    store().addItem("idli");
    store().setSpecialInstructions("no onions");
    useRestaurantStore.setState({
      serverSessionId: "s1",
      unavailableItemIds: ["vada"],
      reviewRequest: { fingerprint: "f", key: "review-0000000000000001" },
      messages: [{ id: "m1", createdAt: 1, kind: "text", role: "assistant", text: "hi" }],
      orderStatus: "ready_to_confirm",
    });
    store().clearServerState();
    expect(store()).toMatchObject({
      tableId: "T5",
      guestCount: 3,
      cart: [{ foodId: "idli", quantity: 1 }],
      specialInstructions: "no onions",
      serverSessionId: null,
      unavailableItemIds: [],
      reviewRequest: null,
      messages: [],
      orderStatus: "draft",
    });
  });

  it("live: dishes changed by the assistant keep the conversation, also after a finished order", () => {
    store().selectTable("T3");
    useRestaurantStore.setState({
      orderStatus: "confirmed",
      messages: [{ id: "m1", createdAt: 1, kind: "text", role: "assistant", text: "Order placed" }],
    });
    const sync = { sessionId: "s1", revision: 2, dishes: "idli:1", note: "" };
    store().applyChatDraft([{ foodId: "idli", quantity: 1 }], sync);
    expect(store()).toMatchObject({ cart: [{ foodId: "idli", quantity: 1 }], orderStatus: "draft", draftSync: sync, serverSessionId: "s1" });
    expect(store().messages).toHaveLength(1);
  });

  it("starting a new session resets everything", () => {
    store().selectTable("T7");
    store().addItem("tea");
    store().startNewSession();
    expect(store().tableId).toBeNull();
    expect(store().cart).toEqual([]);
  });
});
