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

  it("starting a new session resets everything", () => {
    store().selectTable("T7");
    store().addItem("tea");
    store().startNewSession();
    expect(store().tableId).toBeNull();
    expect(store().cart).toEqual([]);
  });
});
