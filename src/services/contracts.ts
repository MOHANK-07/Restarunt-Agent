/**
 * Typed contracts between the UI and the restaurant backend.
 * The UI only depends on these interfaces, never on the mock implementation.
 */
import type { ApiError } from "@/services/api/errors";
import type { AssistantContext, AssistantReply } from "@/types/assistant";
import type { AssistantAction, AssistantTurn, DraftOrder, ServiceKind, ServiceRequestRecord } from "@/types/assistantTurn";
import type { FoodItem } from "@/types/menu";
import type { CartItem, KitchenReviewResult, OrderDraft, OrderStatusUpdate, ReviewEvent } from "@/types/order";
import type {
  CancelledReview,
  CartQuote,
  ConfirmedOrder,
  LiveOrderStatus,
  OrderReview,
  ReviewDecision,
  ReviewStreamEvent,
  ReviewUpdate,
} from "@/types/orderReview";
import type { Seating, SessionInfo, SessionSnapshot } from "@/types/session";

export interface RequestOptions {
  signal?: AbortSignal;
}

export interface MenuService {
  getMenu(options?: RequestOptions): Promise<FoodItem[]>;
}

export interface ConfirmOrderRequest extends OrderDraft {
  estimatedMinutes: number;
  servingNote?: string;
}

/** The mock kitchen's order flow (client-side estimates). The real backend uses `OrderReviewService`. */
export interface OrderService {
  /**
   * Streams progress while the kitchen reviews an order, ending with one
   * `result` event. Shaped so a future SSE / WebSocket endpoint can feed it.
   */
  reviewOrder(order: OrderDraft, options?: RequestOptions & { quick?: boolean }): AsyncIterable<ReviewEvent>;
  checkFoodAvailability(order: OrderDraft): Promise<KitchenReviewResult>;
  confirmOrder(order: ConfirmOrderRequest, options?: RequestOptions): Promise<{ orderId: string; placedAt: number; simulated: boolean }>;
  cancelDraftOrder(order: OrderDraft): Promise<{ cancelled: boolean }>;
  getOrderStatus(orderId: string): Promise<OrderStatusUpdate>;
}

export interface AssistantService {
  sendAssistantMessage(message: string, context: AssistantContext, options?: RequestOptions): Promise<AssistantReply>;
}

// Server-authoritative contracts (real backend). Every failure is an `ApiError`,
// except a caller's abort, which is a DOMException named "AbortError".

/** Server prices for a cart (no session needed). */
export interface CartQuoteService {
  quoteCart(items: readonly CartItem[], options?: RequestOptions): Promise<CartQuote>;
}

/** The visitor's backend session; the token itself stays in an HttpOnly cookie. */
export interface SessionService {
  snapshot(): SessionSnapshot;
  subscribe(listener: (snapshot: SessionSnapshot) => void): () => void;
  /** Reuses or starts the session and syncs the latest seating. Refuses after expiry. */
  ensure(seating?: Seating, options?: RequestOptions): Promise<SessionInfo>;
  updateSeating(seating: Seating, options?: RequestOptions): Promise<SessionInfo>;
  /** After expiry: a session with the retained (or given) seating. Replays nothing. */
  recover(seating?: Seating, options?: RequestOptions): Promise<SessionInfo>;
  /** Fresh kitchen stock, same seating, new session. */
  reset(options?: RequestOptions): Promise<SessionInfo>;
  /** Re-reads the cookie's session (another tab may have replaced it). */
  refresh(options?: RequestOptions): Promise<SessionInfo>;
}

export interface ReviewOptions extends RequestOptions {
  /** Reuse to recover a dropped stream; by default the same order reuses its key. */
  requestKey?: string;
}

export interface ConfirmOptions extends RequestOptions {
  /** Defaults to `confirmationKey(review)`; persist it to retry after a reload. */
  idempotencyKey?: string;
}

export type ApplyDecisionsOptions = RequestOptions;

export interface ApplyDecisionsResult {
  /** The newest authoritative review (from the last answer or error). */
  review: OrderReview;
  last: ReviewUpdate | null;
  applied: ReviewDecision[];
  /** Not offered by the review they were checked against. */
  skipped: ReviewDecision[];
  /** Not sent because a step failed or the order changed underneath. */
  remaining: ReviewDecision[];
  error: ApiError | null;
}

export interface OrderReviewService {
  review(order: OrderDraft, options?: ReviewOptions): AsyncIterable<ReviewStreamEvent>;
  decide(review: OrderReview, decision: ReviewDecision, options?: RequestOptions): Promise<ReviewUpdate>;
  applyDecisions(review: OrderReview, decisions: readonly ReviewDecision[], options?: ApplyDecisionsOptions): Promise<ApplyDecisionsResult>;
  confirmationKey(review: OrderReview): string;
  confirm(review: OrderReview, options?: ConfirmOptions): Promise<ConfirmedOrder>;
  cancel(review: OrderReview, options?: RequestOptions): Promise<CancelledReview>;
  getOrderStatus(orderId: string, options?: RequestOptions): Promise<LiveOrderStatus>;
}

export interface TurnOptions extends RequestOptions {
  /** Reuse the key of a failed attempt to retry it without repeating its effects. */
  requestKey?: string;
  /** The client's cart, for context only. */
  cart?: readonly CartItem[];
}

export interface AssistantTurnService {
  sendMessage(text: string, options?: TurnOptions): Promise<AssistantTurn>;
  sendAction(action: AssistantAction, options?: TurnOptions): Promise<AssistantTurn>;
  getDraft(options?: RequestOptions): Promise<DraftOrder>;
  syncDraft(items: readonly CartItem[], note: string, options?: TurnOptions): Promise<DraftOrder>;
  requestService(kind: ServiceKind, options?: Omit<TurnOptions, "cart">): Promise<ServiceRequestRecord>;
}
