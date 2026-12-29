import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import type { AssistantMessage } from "@/types/assistant";
import { EMPTY_FILTERS, type MenuFilters } from "@/types/menu";
import type { CartItem, KitchenReviewResult, OrderStatus, PlacedOrder } from "@/types/order";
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
};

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
  if (REVIEW_STATUSES.includes(before.orderStatus)) {
    return keepConversation ? { orderStatus: "draft", review: null } : { orderStatus: "draft", review: null, messages: [] };
  }
  if ((before.orderStatus === "confirmed" || before.orderStatus === "cancelled") && after.cart.length > 0) {
    return { orderStatus: "draft", review: null, messages: [] };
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

        addItem: (foodId) => updateCart(applyQuantityChange(get().cart, foodId, 1)),
        changeQuantity: (foodId, delta) => updateCart(applyQuantityChange(get().cart, foodId, delta)),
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
          set({ placedOrder, orderStatus: "confirmed", cart: [], specialInstructions: "", review: null }),

        cancelOrder: () => set({ orderStatus: "cancelled", cart: [], specialInstructions: "", review: null }),

        startNewSession: () => set({ ...initialSessionState }),
      };
    },
    {
      name: "baratie:session",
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

/** Read-only selector helpers. */
export const selectCartCount = (state: RestaurantSessionState) =>
  state.cart.reduce((sum, item) => sum + item.quantity, 0);
