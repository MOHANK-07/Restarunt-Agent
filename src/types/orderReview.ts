/**
 * Server-authoritative order review, decisions and placed orders, as the real
 * backend returns them. Every price, total and time here comes from the server;
 * the client never sends them. Amounts are rupees (converted from integer paise
 * at the API boundary) and times are epoch milliseconds.
 */
import type { DishHours } from "@/types/serviceHours";
import type { OrderStatusUpdate, PartialAvailability, ReviewStep, ReviewStepId, SoldOutItem } from "./order";
import type { GuestCount, TableId } from "./restaurant";

export type ReviewStatus = "awaiting_customer" | "ready_to_confirm" | "confirmed" | "cancelled" | "editing";

/** `unavailable` is shown as the frontend's `sold_out`. */
export type ReviewKitchenOutcome = "available" | "partial" | "unavailable" | "busy";

export type ReviewLineStatus = "available" | "partially_ready" | "insufficient" | "sold_out" | "temporarily_unavailable";

export type ServingMode = "standard" | "split" | "together";

export type ReviewAction = "serve" | "reduce" | "replace" | "remove" | "continue" | "edit" | "cancel" | "confirm";

export interface ReviewReplacement {
  foodId: string;
  name: string;
  thumbnail: string;
  foodType: "veg" | "non-veg";
  price: number;
  quantity: number;
  status: ReviewLineStatus;
  minutes: number;
  sameCategory: boolean;
  sharedTags: string[];
}

export type ReviewLineOption =
  | { kind: "split"; nowPieces: number; nowMinutes: number; laterPieces: number; laterMinutes: number }
  | { kind: "together"; minutes: number }
  | { kind: "reduce"; quantity: number }
  | { kind: "replace"; replacements: ReviewReplacement[] }
  | { kind: "remove" };

export interface ReviewLine {
  foodId: string;
  name: string;
  thumbnail: string;
  foodType: "veg" | "non-veg";
  servingUnit: string;
  piecesPerServing: number;
  pieceName: { one: string; many: string };
  /** Servings. */
  quantity: number;
  pieces: number;
  unitPrice: number;
  subtotal: number;
  status: ReviewLineStatus;
  fromReadyPieces: number;
  freshPieces: number;
  shortagePieces: number;
  uncoveredPieces: number;
  maxQuantity: number;
  readyQuantity: number;
  readyMinutes: number | null;
  freshMinutes: number | null;
  minutes: number | null;
  /** null while a serving choice is open or the dish cannot be served. */
  serving: ServingMode | null;
  options: ReviewLineOption[];
  /** Set when the dish is not served at the service running at the server's clock. */
  unavailableReason: "outside_service_hours" | null;
  /** The dish's hours when the review was made (null from an older backend). */
  serviceHours: DishHours | null;
}

export interface PendingDecision {
  kind: "serving" | "unavailable" | "busy";
  foodId: string | null;
}

export interface ContinueOption {
  kind: "continue";
  minutes: number;
  normalMinutes: number;
}

export interface OrderReview {
  /** Client-attached: the backend session this review belongs to. */
  sessionId: string;
  /** Client-attached: the review request key, reused to recover a dropped stream. */
  requestKey: string;
  reviewId: string;
  /** Sent with every decision, confirmation and cancellation. */
  version: number;
  status: ReviewStatus;
  tableId: TableId;
  guestCount: GuestCount;
  draftRevision: number;
  specialInstructions: string;
  outcome: ReviewKitchenOutcome;
  lines: ReviewLine[];
  totalServings: number;
  total: number;
  estimatedMinutes: number | null;
  normalMinutes: number | null;
  busy: boolean;
  busyAccepted: boolean;
  options: ContinueOption[];
  /** Every open question, not only the first one. */
  pending: PendingDecision[];
  /** Decisions the server accepts now. */
  actions: ReviewAction[];
  simulated: true;
}

/**
 * The review in the shape of the frontend's `KitchenReviewResult` (first dish
 * needing a decision). A sold-out-only order has no estimate, so it may be null.
 */
export type LiveKitchenResult =
  | { outcome: "available"; estimatedMinutes: number }
  | { outcome: "partial"; estimatedMinutes: number; partial: PartialAvailability }
  | { outcome: "sold_out"; estimatedMinutes: number | null; soldOut: SoldOutItem }
  | { outcome: "busy"; estimatedMinutes: number; normalMinutes: number };

export type ReviewDecision =
  | { kind: "serve"; foodId: string; mode: "split" | "together" }
  | { kind: "reduce"; foodId: string }
  | { kind: "replace"; foodId: string; replacementId: string }
  | { kind: "remove"; foodId: string }
  | { kind: "continue" }
  | { kind: "edit" };

export type ReviewUpdateOutcome =
  | "started"
  | "replayed"
  | "applied"
  | "changed"
  | "editing"
  | "failed"
  | "cancelled"
  | "confirmed";

/** What a review request or decision did, and the review as it stands now. */
export interface ReviewUpdate {
  outcome: ReviewUpdateOutcome;
  /** draft_changed, seating_changed, kitchen_changed, draft_rejected, empty, ... */
  reason: string | null;
  replayed: boolean;
  review: OrderReview | null;
  /** null once the review is closed. */
  kitchen: LiveKitchenResult | null;
}

export type StepDetail = Readonly<Record<string, string | number | boolean | null>>;

/** Streamed while the backend reviews an order; exactly one `result` ends it. */
export type ReviewStreamEvent =
  | { type: "step_started"; step: ReviewStep }
  | { type: "step_completed"; stepId: ReviewStepId; detail: StepDetail }
  | ({ type: "result"; requestKey: string } & ReviewUpdate);

export interface PlacedLine {
  foodId: string;
  name: string;
  quantity: number;
  pieces: number;
  unitPrice: number;
  subtotal: number;
  fromReadyPieces: number;
  freshPieces: number;
  serving: ServingMode;
  /** split: when the ready pieces are served. */
  readyMinutes: number | null;
  minutes: number;
}

export interface PlacedOrderDetails {
  orderId: string;
  reviewId: string;
  reviewVersion: number;
  tableId: TableId;
  guestCount: GuestCount;
  lines: PlacedLine[];
  totalServings: number;
  total: number;
  estimatedMinutes: number;
  specialInstructions: string;
  placedAt: number;
  simulated: true;
}

export interface ConfirmedOrder {
  orderId: string;
  placedAt: number;
  simulated: true;
  /** This confirmation had already placed the order (a retry or a second tab). */
  replayed: boolean;
  order: PlacedOrderDetails;
  review: OrderReview | null;
}

export interface CancelledReview {
  cancelled: true;
  replayed: boolean;
  review: OrderReview | null;
}

/**
 * What became of a review, from `GET /api/orders/reviews/{id}` (read-only).
 * `confirmed` always has `order`. `open` can still be answered. The others are
 * final and have no order: nothing can be placed from them.
 */
export type ReviewLookupState = "open" | "confirmed" | "cancelled" | "editing" | "expired" | "gone";

export interface ReviewLookup {
  /** The session that answered; must be the review's. */
  sessionId: string;
  reviewId: string;
  state: ReviewLookupState;
  /** The review as the server still holds it. */
  review: OrderReview | null;
  order: PlacedOrderDetails | null;
}

/** A placed order's simulated kitchen stage, computed by the server when asked. */
export interface OrderStatusSummary extends OrderStatusUpdate {
  estimatedMinutes: number;
  placedAt: number;
  totalServings: number;
  total: number;
  simulated: true;
}

export interface LiveOrderStatus extends OrderStatusSummary {
  order: PlacedOrderDetails;
}

/** Server prices for dishes and serving counts (`POST /api/cart/quote`). */
export interface CartQuoteLine {
  foodId: string;
  name: string;
  thumbnail: string;
  foodType: "veg" | "non-veg";
  servingUnit: string;
  piecesPerServing: number;
  pieceName: { one: string; many: string };
  quantity: number;
  pieces: number;
  unitPrice: number;
  subtotal: number;
}

export interface CartQuote {
  catalogVersion: string;
  lines: CartQuoteLine[];
  totalServings: number;
  total: number;
}
