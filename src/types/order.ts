import type { GuestCount, TableId } from "./restaurant";

export interface CartItem {
  foodId: string;
  quantity: number;
}

export type OrderStatus =
  | "draft"
  | "reviewing"
  | "checking_kitchen"
  | "awaiting_customer"
  | "ready_to_confirm"
  | "confirming"
  | "confirmed"
  | "cancelled"
  | "error";

/** A priced line of the order, derived from the cart and the menu. */
export interface OrderLine {
  foodId: string;
  name: string;
  thumbnail: string;
  foodType: "veg" | "non-veg";
  unitPrice: number;
  quantity: number;
  subtotal: number;
  servingUnit: string;
  piecesPerServing: number;
}

/** Everything the kitchen needs to review an order. Sent to the order service. */
export interface OrderDraft {
  tableId: TableId;
  guestCount: GuestCount;
  items: CartItem[];
  specialInstructions: string;
}

export interface OrderSnapshot {
  tableId: TableId;
  guestCount: GuestCount;
  lines: OrderLine[];
  totalItems: number;
  total: number;
  specialInstructions: string;
  /** Identifies the exact table/guests/items combination this snapshot describes. */
  fingerprint: string;
}

export type ReviewStepId = "review" | "availability" | "kitchen" | "timing";

export interface ReviewStep {
  id: ReviewStepId;
  label: string;
}

export interface PartialAvailability {
  foodId: string;
  itemName: string;
  pieceName: { one: string; many: string };
  orderedPieces: number;
  readyPieces: number;
  freshBatchMinutes: number;
}

export interface SoldOutItem {
  foodId: string;
  itemName: string;
  quantity: number;
  replacements: { foodId: string; name: string; price: number; thumbnail: string; foodType: "veg" | "non-veg" }[];
}

export type KitchenReviewResult =
  | { outcome: "available"; estimatedMinutes: number }
  | { outcome: "partial"; estimatedMinutes: number; partial: PartialAvailability }
  | { outcome: "sold_out"; estimatedMinutes: number; soldOut: SoldOutItem }
  | { outcome: "busy"; estimatedMinutes: number; normalMinutes: number }
  | { outcome: "error"; message: string };

/** Streamed events emitted while the kitchen review runs. */
export type ReviewEvent =
  | { type: "step_started"; step: ReviewStep }
  | { type: "step_completed"; stepId: ReviewStepId }
  | { type: "result"; result: KitchenReviewResult };

export type ServingPreference =
  | { kind: "standard" }
  | { kind: "split"; foodId: string; nowPieces: number; laterPieces: number; laterMinutes: number }
  | { kind: "together"; foodId: string; minutes: number };

export interface PlacedOrder {
  orderId: string;
  snapshot: OrderSnapshot;
  estimatedMinutes: number;
  servingNote?: string;
  placedAt: number;
  /** True while the frontend runs against mock services. */
  simulated: boolean;
}

export type KitchenOrderStage = "received" | "preparing" | "almost_ready" | "ready";

export interface OrderStatusUpdate {
  orderId: string;
  stage: KitchenOrderStage;
  minutesRemaining: number;
  simulated: boolean;
}
