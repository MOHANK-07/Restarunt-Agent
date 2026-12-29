import { beforeEach, describe, expect, it, vi } from "vitest";
import type { KitchenScenario } from "@/config/mockConfig";
import type { OrderDraft, ReviewEvent } from "@/types/order";

let scenario: KitchenScenario = "auto";
vi.mock("@/config/mockConfig", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/config/mockConfig")>();
  return {
    ...actual,
    MOCK_CONFIG: { ...actual.MOCK_CONFIG, reviewStepDelays: [1, 1, 1, 1], recheckStepDelays: [1, 1, 1, 1], confirmDelayMs: 1, cancelDelayMs: 1, menuLatencyMs: 1, assistantReplyDelayMs: 1 },
    readActiveScenario: () => scenario,
  };
});

const { estimatePreparationMinutes, mockAssistantService, mockOrderService, resetMockKitchen } = await import("./mockRestaurantService");

const order = (items: [string, number][]): OrderDraft => ({
  tableId: "T3",
  guestCount: 4,
  items: items.map(([foodId, quantity]) => ({ foodId, quantity })),
  specialInstructions: "",
});

async function review(draft: OrderDraft) {
  const events: ReviewEvent[] = [];
  for await (const event of mockOrderService.reviewOrder(draft)) events.push(event);
  const last = events[events.length - 1];
  if (last.type !== "result") throw new Error("no result");
  return { events, result: last.result };
}

const base = order([["masala-dosa", 2], ["medu-vada", 2], ["filter-coffee", 1]]);

describe("mock kitchen", () => {
  beforeEach(() => {
    scenario = "auto";
    resetMockKitchen();
  });

  it("streams four steps then a result", async () => {
    const { events, result } = await review(base);
    expect(events.filter((e) => e.type === "step_started")).toHaveLength(4);
    expect(result).toEqual({ outcome: "available", estimatedMinutes: estimatePreparationMinutes(base) });
  });

  it("is deterministic for the same order", async () => {
    const a = await review(base);
    const b = await review(base);
    expect(a.result).toEqual(b.result);
  });

  it("scenario B: 3 plates of idli (6 pieces) with 5 ready", async () => {
    const { result } = await review(order([["idli", 3]]));
    expect(result.outcome).toBe("partial");
    if (result.outcome !== "partial") return;
    expect(result.partial).toMatchObject({ foodId: "idli", orderedPieces: 6, readyPieces: 5, freshBatchMinutes: 15 });
  });

  it("scenario C: sold out offers replacements not already ordered", async () => {
    scenario = "sold_out";
    const { result } = await review(base);
    expect(result.outcome).toBe("sold_out");
    if (result.outcome !== "sold_out") return;
    expect(result.soldOut.foodId).toBe("medu-vada");
    expect(result.soldOut.replacements.length).toBeGreaterThan(0);
    const ids = result.soldOut.replacements.map((r) => r.foodId);
    expect(ids).not.toContain("masala-dosa");
    expect(ids).not.toContain("medu-vada");
  });

  it("scenario D: busy kitchen gives a longer estimate", async () => {
    scenario = "busy";
    const { result } = await review(base);
    expect(result.outcome).toBe("busy");
    if (result.outcome === "busy") expect(result.estimatedMinutes).toBeGreaterThanOrEqual(25);
  });

  it("scenario E: first attempt fails, retry succeeds", async () => {
    scenario = "error";
    expect((await review(base)).result.outcome).toBe("error");
    expect((await review(base)).result.outcome).toBe("available");
  });

  it("an aborted review produces no result", async () => {
    const controller = new AbortController();
    const iterator = mockOrderService.reviewOrder(base, { signal: controller.signal })[Symbol.asyncIterator]();
    await iterator.next();
    controller.abort();
    await expect(iterator.next()).rejects.toMatchObject({ name: "AbortError" });
  });

  it("confirms with sequential mock order numbers", async () => {
    const a = await mockOrderService.confirmOrder({ ...base, estimatedMinutes: 15 });
    const b = await mockOrderService.confirmOrder({ ...base, estimatedMinutes: 15 });
    expect(a.orderId).toBe("BR1042");
    expect(b.orderId).toBe("BR1043");
    expect(a.simulated).toBe(true);
    expect((await mockOrderService.getOrderStatus(a.orderId)).stage).toBe("received");
  });

  it("answers common questions without claiming to reach the kitchen", async () => {
    const context = { snapshot: null, estimatedMinutes: 15, specialInstructions: "" };
    expect((await mockAssistantService.sendAssistantMessage("How long will my order take?", context)).text).toContain("15 minutes");
    const spicy = await mockAssistantService.sendAssistantMessage("Can you make it less spicy?", context);
    expect(spicy.actions?.[0]).toMatchObject({ type: "add_note" });
    expect((await mockAssistantService.sendAssistantMessage("Is chicken biryani vegetarian?", context)).text).toMatch(/non-vegetarian/);
    expect((await mockAssistantService.sendAssistantMessage("Tell me a joke", context)).text).toMatch(/staff/);
  });
});
