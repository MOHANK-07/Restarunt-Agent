/**
 * One turn with the real assistant (`POST /api/assistant/message`), the draft it
 * keeps and simulated table service requests. Amounts are rupees converted from
 * server paise; times are epoch milliseconds.
 */
import type { ServiceClock } from "@/types/serviceHours";
import type { CartItem } from "./order";
import type { OrderStatusSummary } from "./orderReview";
import type { FoodCategory, FoodType } from "./menu";
import type { TableId } from "./restaurant";

export type ServiceKind = "water" | "tissues" | "cleaning" | "cutlery" | "bill";
export type Course = "breakfast" | "snack" | "main" | "biryani" | "side" | "drink" | "dessert";
export type SpicePreference = "not_spicy" | "mild" | "spicy" | "very_spicy";
export type Allergen =
  | "peanut"
  | "tree-nuts"
  | "milk"
  | "wheat"
  | "egg"
  | "fish"
  | "shellfish"
  | "soy"
  | "sesame"
  | "mustard"
  | "coconut";

/**
 * Explicit app actions (buttons). They never call a model. Field names and
 * units are the wire format, so a suggested action can be sent back as is;
 * `maxPricePaise` is a filter in integer paise, never a total.
 */
export type AssistantAction =
  | { type: "check_availability"; items: CartItem[] }
  | {
      type: "browse_menu";
      foodIds?: string[];
      category?: FoodCategory | null;
      foodType?: FoodType | null;
      maxPricePaise?: number | null;
      /** One service's dishes ("morning", ...), or "now" for the one running at the server's clock. */
      period?: "morning" | "afternoon" | "evening" | "night" | "overnight" | "now" | null;
    }
  | {
      type: "recommend";
      courses?: Course[];
      foodType?: FoodType | null;
      spice?: SpicePreference | null;
      maxPricePaise?: number | null;
      priceInclusive?: boolean;
      maxMinutes?: number | null;
      timeInclusive?: boolean;
      quick?: boolean;
      weather?: boolean;
    }
  | { type: "set_constraints"; allergies?: Allergen[]; foodType?: "veg" | "any" | null; spice?: SpicePreference | "any" | null }
  | { type: "select_choice"; recommendationId: string; choiceId: string }
  | { type: "add_to_draft"; items: CartItem[] }
  | { type: "update_draft_item"; foodId: string; quantity: number }
  | { type: "remove_from_draft"; foodId: string }
  | { type: "clear_draft" }
  | { type: "service_request"; request: ServiceKind }
  | { type: "order_status"; orderId?: string | null }
  | { type: "place_order" }
  | { type: "modify_order" };

export type AssistantActionType = AssistantAction["type"];

export type TurnStatus = "completed" | "partial" | "needs_clarification" | "rejected" | "not_supported" | "failed";

export type OperationOutcome = "completed" | "failed" | "rejected" | "not_supported";

export interface Citation {
  id: string;
  label: string;
}

export interface RecommendationLine {
  foodId: string;
  name: string;
  quantity: number;
  unitPrice: number;
  subtotal: number;
}

export interface RecommendationChoice {
  choiceId: string;
  kind: "dish" | "combination";
  lines: RecommendationLine[];
  total: number;
  estimatedMinutes: number;
  outcome: "available" | "partial" | "busy";
  reasons: string[];
}

export interface Recommendation {
  recommendationId: string;
  basis: "one_serving_each";
  simulated: true;
  choices: RecommendationChoice[];
}

export interface DraftLine {
  foodId: string;
  name: string;
  servingUnit: string;
  quantity: number;
  unitPrice: number;
  subtotal: number;
}

/** The session's draft order, priced by the server. Never ordered by itself. */
export interface DraftOrder {
  revision: number;
  lines: DraftLine[];
  totalServings: number;
  total: number;
  specialInstructions: string;
  /** An open order review shows exactly this revision. */
  reviewed: boolean;
}

export interface ServiceRequestRecord {
  requestId: string;
  kind: ServiceKind;
  tableId: TableId;
  status: "requested";
  simulated: true;
  createdAt: number;
  replayed: boolean;
  alreadyRequested: boolean;
}

/** The answer to one table service request, as the experience page needs it. */
export type ServiceOutcome =
  | { type: "recorded"; record: ServiceRequestRecord }
  | { type: "failed"; message: string; retryable: boolean; sessionLost: boolean }
  /** The same service is already being sent. */
  | { type: "busy" }
  /** The visit changed while it was sent: the answer belongs to another session and is ignored. */
  | { type: "stale" };

/** A recorded service request, kept for the visit's list of requests. */
export interface ServiceLogEntry {
  requestId: string;
  kind: ServiceKind;
  tableId: TableId;
  /** When the backend (or the mock) recorded it. */
  at: number;
  alreadyRequested: boolean;
}

export interface SuggestedAction {
  label: string;
  /** Nothing ran yet; send it with `sendAction` to confirm. */
  action: AssistantAction;
}

export interface PendingReviewSummary {
  reviewId: string;
  version: number;
  status: "awaiting_customer" | "ready_to_confirm";
  total: number;
}

export interface AssistantOrderStatus {
  orders: OrderStatusSummary[];
  pendingReview: PendingReviewSummary | null;
  unknownOrder: boolean;
  simulated: true;
}

export interface ExecutionStep {
  name: string;
  kind: "node" | "tool" | "model";
  status: "completed" | "failed";
  durationMs: number;
  detail: string;
}

export interface TurnExecution {
  steps: ExecutionStep[];
  toolCalls: number;
  modelCalls: number;
  providerCalls: number;
  elapsedMs: number;
  ai: { available: boolean; reason: string | null };
}

export interface AssistantTurn {
  requestKey: string;
  turnId: string;
  /** The stored answer to an earlier identical request (a retry). */
  replayed: boolean;
  status: TurnStatus;
  intent: string;
  intents: string[];
  route: "action" | "rules" | "model" | "";
  reply: { text: string; citations: Citation[] };
  operations: Record<string, OperationOutcome>;
  recommendation: Recommendation | null;
  /** Present when the turn changed the draft. */
  draft: DraftOrder | null;
  serviceRequests: ServiceRequestRecord[];
  orderStatus: AssistantOrderStatus | null;
  /** Unknown action types from a newer backend are left out. */
  suggestedActions: SuggestedAction[];
  execution: TurnExecution;
  error: string | null;
  /** The server's clock reading this turn used (order-related turns), else null. */
  service: ServiceClock | null;
}
