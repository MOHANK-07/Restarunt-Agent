/**
 * MOCK implementation of the restaurant backend.
 *
 * Simulates the future FastAPI + LangGraph services with deterministic,
 * configurable responses (see src/config/mockConfig.ts). Nothing here talks to
 * a real kitchen. Replace the exports in menuService / orderService /
 * assistantService with HTTP-backed implementations to go live.
 */
import {
  MOCK_CONFIG,
  MOCK_KITCHEN_INVENTORY,
  readActiveScenario,
  type KitchenScenario,
} from "@/config/mockConfig";
import { MENU, MENU_BY_ID } from "@/data/menu";
import { CHAT_INTENTS, FALLBACK_REPLY, REVIEW_STEPS } from "@/data/mockResponses";
import type { AssistantContext, AssistantReply } from "@/types/assistant";
import type { ServiceKind, ServiceRequestRecord } from "@/types/assistantTurn";
import type { FoodItem } from "@/types/menu";
import type {
  KitchenReviewResult,
  OrderDraft,
  OrderStatusUpdate,
  ReviewEvent,
  SoldOutItem,
} from "@/types/order";
import type { TableId } from "@/types/restaurant";
import type { AssistantService, MenuService, OrderService, ConfirmOrderRequest } from "./contracts";

const STATE_KEY = "baratie:mock-kitchen";

interface MockKitchenState {
  /** Dishes the simulated kitchen has reported as sold out this session. */
  soldOut: string[];
  /** The forced sold-out scenario only marks one dish per session. */
  forcedSoldOutUsed: boolean;
  orderSequence: number;
  placedOrders: Record<string, { placedAt: number; estimatedMinutes: number }>;
  /** Simulated table service requests, as the backend records them. */
  serviceRequests: { requestId: string; kind: ServiceKind; tableId: TableId; createdAt: number }[];
}

const memoryState: { current: MockKitchenState | null; attempts: Map<string, number> } = {
  current: null,
  attempts: new Map(),
};

function defaultState(): MockKitchenState {
  return { soldOut: [], forcedSoldOutUsed: false, orderSequence: 0, placedOrders: {}, serviceRequests: [] };
}

function loadState(): MockKitchenState {
  if (memoryState.current) return memoryState.current;
  let state = defaultState();
  if (typeof window !== "undefined") {
    try {
      const raw = window.sessionStorage.getItem(STATE_KEY);
      if (raw) state = { ...state, ...(JSON.parse(raw) as Partial<MockKitchenState>) };
    } catch {
      // ignore corrupt or unavailable storage
    }
  }
  memoryState.current = state;
  return state;
}

function saveState(state: MockKitchenState): void {
  memoryState.current = state;
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(STATE_KEY, JSON.stringify(state));
  } catch {
    // ignore
  }
}

/** Test helper and "new visit" reset. */
export function resetMockKitchen(): void {
  memoryState.current = defaultState();
  memoryState.attempts.clear();
  saveState(memoryState.current);
}

function abortError(): DOMException {
  return new DOMException("The operation was aborted.", "AbortError");
}

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(abortError());
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function draftFingerprint(order: OrderDraft): string {
  const items = [...order.items]
    .sort((a, b) => a.foodId.localeCompare(b.foodId))
    .map((item) => `${item.foodId}:${item.quantity}`)
    .join(",");
  return `${order.tableId}|${order.guestCount}|${items}`;
}

function roundUpTo5(value: number): number {
  return Math.ceil(value / 5) * 5;
}

/** Longest dish preparation plus a little time for every extra serving. */
export function estimatePreparationMinutes(order: OrderDraft): number {
  let longest = 0;
  let servings = 0;
  for (const item of order.items) {
    const food = MENU_BY_ID.get(item.foodId);
    if (!food) continue;
    longest = Math.max(longest, food.preparationTime);
    servings += item.quantity;
  }
  const extra = Math.ceil(Math.max(0, servings - 1) / 2);
  return Math.max(10, roundUpTo5(longest + extra));
}

function suggestReplacements(food: FoodItem, order: OrderDraft, soldOut: readonly string[]): SoldOutItem["replacements"] {
  const inOrder = new Set(order.items.map((item) => item.foodId));
  const candidates = MENU.filter(
    (item) => item.id !== food.id && item.isAvailable && !soldOut.includes(item.id) && !inOrder.has(item.id),
  );
  const score = (item: FoodItem) =>
    (item.category === food.category ? 0 : 1000) +
    (item.foodType === food.foodType ? 0 : 400) +
    Math.abs(item.price - food.price);
  return [...candidates]
    .sort((a, b) => score(a) - score(b))
    .slice(0, 3)
    .map((item) => ({ foodId: item.id, name: item.name, price: item.price, thumbnail: item.thumbnail, foodType: item.foodType }));
}

function soldOutResult(food: FoodItem, order: OrderDraft, state: MockKitchenState): KitchenReviewResult {
  const quantity = order.items.find((item) => item.foodId === food.id)?.quantity ?? 1;
  return {
    outcome: "sold_out",
    estimatedMinutes: estimatePreparationMinutes(order),
    soldOut: { foodId: food.id, itemName: food.name, quantity, replacements: suggestReplacements(food, order, state.soldOut) },
  };
}

/** Rules for the "auto" scenario, driven by MOCK_KITCHEN_INVENTORY. */
function evaluateInventory(order: OrderDraft, state: MockKitchenState): KitchenReviewResult {
  const estimatedMinutes = estimatePreparationMinutes(order);

  for (const item of order.items) {
    const food = MENU_BY_ID.get(item.foodId);
    if (food && (state.soldOut.includes(food.id) || MOCK_KITCHEN_INVENTORY.soldOutAtKitchen.includes(food.id))) {
      if (!state.soldOut.includes(food.id)) saveState({ ...state, soldOut: [...state.soldOut, food.id] });
      return soldOutResult(food, order, loadState());
    }
  }

  for (const item of order.items) {
    const food = MENU_BY_ID.get(item.foodId);
    const ready = MOCK_KITCHEN_INVENTORY.readyPieces[item.foodId];
    if (!food || ready === undefined) continue;
    const ordered = item.quantity * food.piecesPerServing;
    if (ordered > ready) {
      return {
        outcome: "partial",
        estimatedMinutes,
        partial: {
          foodId: food.id,
          itemName: food.name,
          pieceName: food.pieceName,
          orderedPieces: ordered,
          readyPieces: ready,
          freshBatchMinutes: MOCK_KITCHEN_INVENTORY.freshBatchMinutes[food.id] ?? 15,
        },
      };
    }
  }

  const servings = order.items.reduce((sum, item) => sum + item.quantity, 0);
  if (servings >= MOCK_KITCHEN_INVENTORY.busyThresholdServings) {
    return {
      outcome: "busy",
      normalMinutes: estimatedMinutes,
      estimatedMinutes: roundUpTo5(estimatedMinutes + MOCK_KITCHEN_INVENTORY.busyExtraMinutes),
    };
  }

  return { outcome: "available", estimatedMinutes };
}

function evaluateScenario(scenario: KitchenScenario, order: OrderDraft): KitchenReviewResult {
  const state = loadState();
  const estimatedMinutes = estimatePreparationMinutes(order);
  const fingerprint = draftFingerprint(order);

  switch (scenario) {
    case "available":
      return { outcome: "available", estimatedMinutes };

    case "partial": {
      // The dish with the most individual pieces is the one short on stock.
      let pick: { food: FoodItem; pieces: number } | null = null;
      for (const item of order.items) {
        const food = MENU_BY_ID.get(item.foodId);
        if (!food) continue;
        const pieces = item.quantity * food.piecesPerServing;
        if (!pick || pieces > pick.pieces) pick = { food, pieces };
      }
      if (!pick) return { outcome: "available", estimatedMinutes };
      return {
        outcome: "partial",
        estimatedMinutes,
        partial: {
          foodId: pick.food.id,
          itemName: pick.food.name,
          pieceName: pick.food.pieceName,
          orderedPieces: pick.pieces,
          readyPieces: Math.max(0, pick.pieces - 1),
          freshBatchMinutes: 15,
        },
      };
    }

    case "sold_out": {
      const alreadySoldOut = order.items.find((item) => state.soldOut.includes(item.foodId));
      if (alreadySoldOut) return soldOutResult(MENU_BY_ID.get(alreadySoldOut.foodId)!, order, state);
      if (!state.forcedSoldOutUsed && order.items.length > 0) {
        const preferred = order.items.find((item) => item.foodId === "medu-vada") ?? order.items[0];
        const food = MENU_BY_ID.get(preferred.foodId)!;
        saveState({ ...state, forcedSoldOutUsed: true, soldOut: [...state.soldOut, food.id] });
        return soldOutResult(food, order, loadState());
      }
      // One dish per session sells out; afterwards the normal inventory rules apply.
      return evaluateInventory(order, state);
    }

    case "busy":
      return { outcome: "busy", normalMinutes: estimatedMinutes, estimatedMinutes: roundUpTo5(Math.max(25, estimatedMinutes + 10)) };

    case "error": {
      const attempts = (memoryState.attempts.get(fingerprint) ?? 0) + 1;
      memoryState.attempts.set(fingerprint, attempts);
      if (attempts <= MOCK_CONFIG.failingAttempts) {
        return { outcome: "error", message: "Simulated: the kitchen display did not respond." };
      }
      return evaluateInventory(order, state);
    }

    case "auto":
    default:
      return evaluateInventory(order, state);
  }
}

export const mockMenuService: MenuService = {
  async getMenu() {
    await wait(MOCK_CONFIG.menuLatencyMs);
    const { soldOut } = loadState();
    return MENU.map((item) => (soldOut.includes(item.id) ? { ...item, isAvailable: false } : item));
  },
};

export const mockOrderService: OrderService = {
  async *reviewOrder(order, options = {}): AsyncGenerator<ReviewEvent> {
    const { signal, quick = false } = options;
    const delays = quick ? MOCK_CONFIG.recheckStepDelays : MOCK_CONFIG.reviewStepDelays;
    const scenario = readActiveScenario();
    // The outcome is decided when the simulated kitchen is reached, so a
    // review that is aborted early (navigation, re-mount) has no side effects.
    let result: KitchenReviewResult | null = null;

    for (let index = 0; index < REVIEW_STEPS.length; index++) {
      const step = REVIEW_STEPS[index];
      yield { type: "step_started", step };
      await wait(delays[index], signal);
      if (step.id === "availability") result = evaluateScenario(scenario, order);
      if (!result) {
        yield { type: "step_completed", stepId: step.id };
        continue;
      }
      // A temporary error surfaces while talking to the kitchen.
      if (result.outcome === "error" && step.id === "kitchen") {
        yield { type: "result", result };
        return;
      }
      yield { type: "step_completed", stepId: step.id };
    }
    yield { type: "result", result: result ?? evaluateScenario(scenario, order) };
  },

  async checkFoodAvailability(order) {
    await wait(MOCK_CONFIG.reviewStepDelays[1]);
    return evaluateScenario(readActiveScenario(), order);
  },

  async confirmOrder(request: ConfirmOrderRequest, options = {}) {
    await wait(MOCK_CONFIG.confirmDelayMs, options.signal);
    const state = loadState();
    const orderSequence = state.orderSequence + 1;
    const orderId = `BR${1041 + orderSequence}`;
    const placedAt = Date.now();
    saveState({
      ...state,
      orderSequence,
      placedOrders: { ...state.placedOrders, [orderId]: { placedAt, estimatedMinutes: request.estimatedMinutes } },
    });
    return { orderId, placedAt, simulated: true };
  },

  async cancelDraftOrder() {
    await wait(MOCK_CONFIG.cancelDelayMs);
    return { cancelled: true };
  },

  async getOrderStatus(orderId): Promise<OrderStatusUpdate> {
    await wait(200);
    const record = loadState().placedOrders[orderId];
    if (!record) return { orderId, stage: "received", minutesRemaining: 0, simulated: true };
    const elapsedMinutes = (Date.now() - record.placedAt) / 60000;
    const remaining = Math.max(0, Math.ceil(record.estimatedMinutes - elapsedMinutes));
    const stage =
      remaining === 0 ? "ready" : elapsedMinutes < 0.5 ? "received" : remaining <= 3 ? "almost_ready" : "preparing";
    return { orderId, stage, minutesRemaining: remaining, simulated: true };
  },
};

export function mockReply(message: string, context: AssistantContext): AssistantReply {
  const intent = CHAT_INTENTS.find((candidate) => candidate.pattern.test(message));
  return intent ? intent.reply(context, MENU_BY_ID, message) : FALLBACK_REPLY;
}

export const mockAssistantService: AssistantService = {
  async sendAssistantMessage(message, context, options = {}) {
    await wait(MOCK_CONFIG.assistantReplyDelayMs, options.signal);
    return mockReply(message, context);
  },
};

/** As the backend: the same service at the same table within this window returns the open request. */
export const MOCK_SERVICE_REPEAT_MS = 60_000;

/**
 * Mock table service (water, tissues, cutlery, cleaning, the bill), kept in this
 * tab like the mock kitchen. Nothing is sent anywhere; no staff member exists.
 */
export const mockTableService = {
  async requestService(kind: ServiceKind, tableId: TableId, options: { signal?: AbortSignal } = {}): Promise<ServiceRequestRecord> {
    await wait(MOCK_CONFIG.serviceDelayMs, options.signal);
    const state = loadState();
    const now = Date.now();
    const recent = [...(state.serviceRequests ?? [])].reverse().find((r) => r.kind === kind && r.tableId === tableId && now - r.createdAt < MOCK_SERVICE_REPEAT_MS);
    if (recent) return { ...recent, status: "requested", simulated: true, replayed: false, alreadyRequested: true };
    const requests = state.serviceRequests ?? [];
    const record = { requestId: `mock-sr-${requests.length + 1}`, kind, tableId, createdAt: now };
    saveState({ ...state, serviceRequests: [...requests, record] });
    return { ...record, status: "requested", simulated: true, replayed: false, alreadyRequested: false };
  },
  /** Recorded requests (for tests). */
  recorded(): readonly { requestId: string; kind: ServiceKind }[] {
    return loadState().serviceRequests ?? [];
  },
};
