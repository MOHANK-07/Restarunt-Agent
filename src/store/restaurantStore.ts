import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import { APP_MODE } from "@/config/appMode";
import { canAddNow } from "@/features/hours/serviceHours";
import type { AssistantMessage } from "@/types/assistant";
import type { AssistantAction, ServiceLogEntry } from "@/types/assistantTurn";
import { EMPTY_FILTERS, type MenuFilters } from "@/types/menu";
import type { CartItem, KitchenReviewResult, OrderStatus, PlacedOrder } from "@/types/order";
import type { OrderReview } from "@/types/orderReview";
import { isGuestCount, isTableId, type GuestCount, type TableId } from "@/types/restaurant";
import { changeQuantity as applyQuantityChange, orderFingerprint, setQuantity } from "@/utils/cartCalculations";

/** The kitchen review currently attached to the order. */
export interface ReviewState {
  reviewId: string;
  fingerprint: string;
  result: KitchenReviewResult | null;
  estimatedMinutes?: number;
  servingNote?: string;
}

/** A confirmation sent (or about to be sent) for one review version; kept to retry it with the same key. */
export interface PendingConfirmation {
  sessionId: string;
  reviewId: string;
  version: number;
  idempotencyKey: string;
}

/** The request key of the latest review run, reused to recover a dropped stream or a reload. */
export interface ReviewRequest {
  fingerprint: string;
  key: string;
}

/** What this tab last knew the server draft to be (it is synced before every chat turn). */
export interface DraftSync {
  sessionId: string;
  revision: number;
  /** Dishes and servings (see `quoteKey`). */
  dishes: string;
  /** The note as the server stores it. */
  note: string;
}

export type ChatContent = { kind: "message"; text: string } | { kind: "action"; action: AssistantAction; label: string };

/** A chat turn sent and not answered yet; kept so a retry reuses its request key. */
export interface PendingTurn {
  sessionId: string;
  requestKey: string;
  /** The guest's message in the conversation. */
  messageId: string;
  content: ChatContent;
  /** The cart sent as context; a retry must send the same one. */
  cart: CartItem[];
  /** The dishes when it was sent (`quoteKey`): a draft answer is applied only if they are unchanged. */
  basis: string;
  /**
   * Dishes of the order the server's clock says are not served now: left out of the
   * server draft for this turn (the server refuses to add them) and kept in the order.
   */
  heldBack?: CartItem[];
}

/** Why the assistant page was opened: to review the order, or to chat first. */
export type AssistantIntent = "review" | "chat";

export interface RestaurantSessionState {
  tableId: TableId | null;
  guestCount: GuestCount;
  cart: CartItem[];
  specialInstructions: string;
  filters: MenuFilters;
  orderStatus: OrderStatus;
  review: ReviewState | null;
  messages: AssistantMessage[];
  placedOrder: PlacedOrder | null;
  /** Dishes the kitchen reported as unavailable during this visit. */
  unavailableItemIds: string[];
  // Live mode only. Server-bound: valid only for the backend session `serverSessionId`.
  /** The backend session that `liveReview`, `pendingConfirm`, `placedOrder` and `unavailableItemIds` came from. */
  serverSessionId: string | null;
  /** The authoritative review currently shown (prices, times, choices and version). */
  liveReview: OrderReview | null;
  reviewRequest: ReviewRequest | null;
  pendingConfirm: PendingConfirmation | null;
  draftSync: DraftSync | null;
  pendingTurn: PendingTurn | null;
  assistantIntent: AssistantIntent;
  /** Table service requests recorded this visit, newest first. Server-bound like the placed order. */
  serviceLog: ServiceLogEntry[];
  /**
   * The order review's "Try asking" guide was shown in this visit (it opens by itself
   * once per visit). Kept with the visit: a new visit or a new tab starts without it.
   */
  guideSeen: boolean;
}

export interface RestaurantActions {
  selectTable: (tableId: TableId) => void;
  setGuestCount: (count: GuestCount) => void;
  addItem: (foodId: string) => void;
  changeQuantity: (foodId: string, delta: number) => void;
  /** `keepConversation` is used by the assistant when the change happens inside the chat. */
  removeItem: (foodId: string, options?: { keepConversation?: boolean }) => void;
  replaceItem: (foodId: string, replacementId: string) => void;
  setSpecialInstructions: (text: string) => void;
  appendSpecialInstruction: (note: string) => void;
  setFilters: (filters: MenuFilters) => void;
  clearFilters: () => void;
  setOrderStatus: (status: OrderStatus) => void;
  setReview: (review: ReviewState | null) => void;
  patchReview: (patch: Partial<ReviewState>) => void;
  pushMessage: (message: AssistantMessage) => void;
  updateMessage: (id: string, update: (message: AssistantMessage) => AssistantMessage) => void;
  resetConversation: () => void;
  markUnavailable: (foodIds: string[]) => void;
  completeOrder: (order: PlacedOrder) => void;
  cancelOrder: () => void;
  startNewSession: () => void;
  /** Live: the server's review replaces the order shown, without invalidating that review. */
  adoptServerReview: (review: OrderReview, items: CartItem[], fingerprint: string) => void;
  setReviewRequest: (request: ReviewRequest | null) => void;
  setPendingConfirm: (pending: PendingConfirmation | null) => void;
  /** Live: forgets everything bound to an ended backend session; keeps table, guests, dishes and notes. */
  clearServerState: () => void;
  /** Live: dishes changed by the assistant; keeps the conversation and notes, drops any review. */
  applyChatDraft: (items: CartItem[], sync: DraftSync) => void;
  setDraftSync: (sync: DraftSync | null) => void;
  setPendingTurn: (turn: PendingTurn | null) => void;
  setAssistantIntent: (intent: AssistantIntent) => void;
  /** Adds a recorded service request once (by its id); the newest first. */
  logService: (entry: ServiceLogEntry) => void;
  markGuideSeen: () => void;
}

export type RestaurantStore = RestaurantSessionState & RestaurantActions;

export const initialSessionState: RestaurantSessionState = {
  tableId: null,
  guestCount: 1,
  cart: [],
  specialInstructions: "",
  filters: EMPTY_FILTERS,
  orderStatus: "draft",
  review: null,
  messages: [],
  placedOrder: null,
  unavailableItemIds: [],
  serverSessionId: null,
  liveReview: null,
  reviewRequest: null,
  pendingConfirm: null,
  draftSync: null,
  pendingTurn: null,
  assistantIntent: "review",
  serviceLog: [],
  guideSeen: false,
};

/** Most service requests kept in the visit's list. */
const MAX_SERVICE_LOG = 30;

const REVIEW_STATUSES: readonly OrderStatus[] = [
  "reviewing",
  "checking_kitchen",
  "awaiting_customer",
  "ready_to_confirm",
  "confirming",
  "error",
];

/**
 * Called after anything that changes the order itself. Any kitchen review that
 * no longer matches the order is dropped, so old answers are never shown for a
 * new order. A finished order (confirmed/cancelled) becomes a fresh draft.
 */
function invalidateIfChanged(
  before: RestaurantSessionState,
  after: Pick<RestaurantSessionState, "tableId" | "guestCount" | "cart">,
  keepConversation = false,
): Partial<RestaurantSessionState> {
  const changed =
    orderFingerprint(before.tableId, before.guestCount, before.cart) !==
    orderFingerprint(after.tableId, after.guestCount, after.cart);
  if (!changed) return {};
  // A pending confirmation key is kept: its answer may still arrive and must not be lost.
  const dropped = { review: null, liveReview: null } as const;
  if (REVIEW_STATUSES.includes(before.orderStatus)) {
    return keepConversation ? { orderStatus: "draft", ...dropped } : { orderStatus: "draft", ...dropped, messages: [] };
  }
  if ((before.orderStatus === "confirmed" || before.orderStatus === "cancelled") && after.cart.length > 0) {
    return { orderStatus: "draft", ...dropped, messages: [] };
  }
  return {};
}

export const useRestaurantStore = create<RestaurantStore>()(
  persist(
    (set, get) => {
      const updateCart = (nextCart: CartItem[], keepConversation = false) => {
        const state = get();
        set({ cart: nextCart, ...invalidateIfChanged(state, { ...state, cart: nextCart }, keepConversation) });
      };

      return {
        ...initialSessionState,

        selectTable: (tableId) => {
          const state = get();
          if (state.tableId === tableId) return;
          set({ tableId, ...invalidateIfChanged(state, { ...state, tableId }) });
        },

        setGuestCount: (guestCount) => {
          const state = get();
          if (state.guestCount === guestCount) return;
          set({ guestCount, ...invalidateIfChanged(state, { ...state, guestCount }) });
        },

        // A dish the server's clock says is not served now never gains a serving here
        // (the server refuses it as well); fewer servings and removal always work.
        addItem: (foodId) => {
          if (!canAddNow(foodId)) return;
          updateCart(applyQuantityChange(get().cart, foodId, 1));
        },
        changeQuantity: (foodId, delta) => {
          if (delta > 0 && !canAddNow(foodId)) return;
          updateCart(applyQuantityChange(get().cart, foodId, delta));
        },
        removeItem: (foodId, options) => updateCart(setQuantity(get().cart, foodId, 0), options?.keepConversation),

        replaceItem: (foodId, replacementId) => {
          const cart = get().cart;
          const quantity = cart.find((item) => item.foodId === foodId)?.quantity ?? 0;
          if (quantity === 0) return;
          const existing = cart.find((item) => item.foodId === replacementId)?.quantity ?? 0;
          const withoutOld = setQuantity(cart, foodId, 0);
          // Keep the replacement in the same position as the dish it replaces.
          const index = cart.findIndex((item) => item.foodId === foodId);
          const filtered = withoutOld.filter((item) => item.foodId !== replacementId);
          filtered.splice(Math.min(index, filtered.length), 0, { foodId: replacementId, quantity: existing + quantity });
          updateCart(filtered, true);
        },

        setSpecialInstructions: (specialInstructions) => set({ specialInstructions: specialInstructions.slice(0, 300) }),

        appendSpecialInstruction: (note) => {
          const current = get().specialInstructions.trim();
          if (current.toLowerCase().includes(note.toLowerCase())) return;
          set({ specialInstructions: (current ? `${current} ${note}` : note).slice(0, 300) });
        },

        setFilters: (filters) => set({ filters }),
        clearFilters: () => set({ filters: EMPTY_FILTERS }),

        setOrderStatus: (orderStatus) => set({ orderStatus }),
        setReview: (review) => set({ review }),
        patchReview: (patch) => {
          const review = get().review;
          if (review) set({ review: { ...review, ...patch } });
        },

        pushMessage: (message) => set({ messages: [...get().messages, message] }),
        updateMessage: (id, update) =>
          set({ messages: get().messages.map((message) => (message.id === id ? update(message) : message)) }),
        resetConversation: () => set({ messages: [], review: null }),

        markUnavailable: (foodIds) => {
          const next = Array.from(new Set([...get().unavailableItemIds, ...foodIds]));
          set({ unavailableItemIds: next });
        },

        completeOrder: (placedOrder) =>
          set({
            placedOrder,
            orderStatus: "confirmed",
            cart: [],
            specialInstructions: "",
            review: null,
            liveReview: null,
            reviewRequest: null,
            pendingConfirm: null,
          }),

        cancelOrder: () =>
          set({
            orderStatus: "cancelled",
            cart: [],
            specialInstructions: "",
            review: null,
            liveReview: null,
            reviewRequest: null,
            pendingConfirm: null,
          }),

        startNewSession: () => set({ ...initialSessionState }),

        adoptServerReview: (liveReview, cart, fingerprint) => {
          const review = get().review;
          set({
            liveReview,
            serverSessionId: liveReview.sessionId,
            cart,
            specialInstructions: liveReview.specialInstructions,
            review: review ? { ...review, fingerprint } : review,
          });
        },

        setReviewRequest: (reviewRequest) => set({ reviewRequest }),
        setPendingConfirm: (pendingConfirm) => set({ pendingConfirm }),

        clearServerState: () =>
          set({
            orderStatus: "draft",
            review: null,
            messages: [],
            placedOrder: null,
            unavailableItemIds: [],
            serverSessionId: null,
            liveReview: null,
            reviewRequest: null,
            pendingConfirm: null,
            draftSync: null,
            pendingTurn: null,
            serviceLog: [],
          }),

        applyChatDraft: (items, draftSync) => {
          const state = get();
          const cart = items.filter((item) => Number.isInteger(item.quantity) && item.quantity > 0);
          // The conversation that made the change stays, also after a finished order.
          const patch = invalidateIfChanged(state, { ...state, cart }, true);
          delete patch.messages;
          set({ cart, draftSync, serverSessionId: draftSync.sessionId, ...patch });
        },

        // Both are bound to a backend session: another session clears them (clearServerState).
        setDraftSync: (draftSync) => set(draftSync ? { draftSync, serverSessionId: draftSync.sessionId } : { draftSync }),
        setPendingTurn: (pendingTurn) => set(pendingTurn ? { pendingTurn, serverSessionId: pendingTurn.sessionId } : { pendingTurn }),
        setAssistantIntent: (assistantIntent) => set({ assistantIntent }),

        logService: (entry) => {
          const log = get().serviceLog;
          if (log.some((item) => item.requestId === entry.requestId)) return;
          set({ serviceLog: [entry, ...log].slice(0, MAX_SERVICE_LOG) });
        },

        markGuideSeen: () => {
          if (!get().guideSeen) set({ guideSeen: true });
        },
      };
    },
    {
      // Mock and live builds never share a dining session in the same tab.
      name: APP_MODE === "mock" ? "baratie:session" : "baratie:live-session",
      version: 1,
      storage: createJSONStorage(() => sessionStorage),
      partialize: (state) => ({
        tableId: state.tableId,
        guestCount: state.guestCount,
        cart: state.cart,
        specialInstructions: state.specialInstructions,
        filters: state.filters,
        orderStatus: state.orderStatus,
        review: state.review,
        messages: state.messages,
        placedOrder: state.placedOrder,
        unavailableItemIds: state.unavailableItemIds,
        serverSessionId: state.serverSessionId,
        liveReview: state.liveReview,
        reviewRequest: state.reviewRequest,
        pendingConfirm: state.pendingConfirm,
        draftSync: state.draftSync,
        pendingTurn: state.pendingTurn,
        assistantIntent: state.assistantIntent,
        serviceLog: state.serviceLog,
        guideSeen: state.guideSeen,
      }),
      merge: (persisted, current) => {
        const saved = (persisted ?? {}) as Partial<RestaurantSessionState>;
        const cart = Array.isArray(saved.cart)
          ? saved.cart.filter((item) => typeof item?.foodId === "string" && Number.isInteger(item.quantity) && item.quantity > 0)
          : current.cart;
        return {
          ...current,
          ...saved,
          tableId: isTableId(saved.tableId) ? saved.tableId : null,
          guestCount: isGuestCount(saved.guestCount) ? saved.guestCount : 1,
          cart,
          serverSessionId: typeof saved.serverSessionId === "string" ? saved.serverSessionId : null,
          liveReview: isObject(saved.liveReview) ? saved.liveReview : null,
          reviewRequest: isObject(saved.reviewRequest) ? saved.reviewRequest : null,
          pendingConfirm: isObject(saved.pendingConfirm) ? saved.pendingConfirm : null,
          draftSync: isObject(saved.draftSync) ? saved.draftSync : null,
          pendingTurn: isObject(saved.pendingTurn) ? saved.pendingTurn : null,
          assistantIntent: saved.assistantIntent === "chat" ? "chat" : "review",
          serviceLog: Array.isArray(saved.serviceLog)
            ? saved.serviceLog.filter((entry) => typeof entry?.requestId === "string" && typeof entry.kind === "string" && isTableId(entry.tableId)).slice(0, MAX_SERVICE_LOG)
            : [],
          guideSeen: saved.guideSeen === true,
          // An interrupted check or confirmation cannot resume after a reload.
          orderStatus:
            saved.orderStatus === "reviewing" || saved.orderStatus === "checking_kitchen"
              ? "draft"
              : saved.orderStatus === "confirming"
                ? "ready_to_confirm"
                : (saved.orderStatus ?? current.orderStatus),
        };
      },
    },
  ),
);

function isObject<T>(value: T | null | undefined): value is T {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Read-only selector helpers. */
export const selectCartCount = (state: RestaurantSessionState) =>
  state.cart.reduce((sum, item) => sum + item.quantity, 0);
