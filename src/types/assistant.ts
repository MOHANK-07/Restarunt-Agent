import type {
  KitchenReviewResult,
  OrderSnapshot,
  PlacedOrder,
  ReviewStep,
  ReviewStepId,
  ServingNoteLine,
} from "./order";
import type { PendingDecision, ReviewLineStatus } from "./orderReview";
import type { Citation, Recommendation, ServiceKind, SuggestedAction, TurnStatus } from "./assistantTurn";
import type { TableId } from "./restaurant";

export type AssistantMood =
  | "idle"
  | "greeting"
  | "thinking"
  | "checking"
  | "waiting"
  | "success"
  | "unable";

/** Small follow-up actions the assistant can offer under a text reply. */
export type QuickAction =
  | { type: "add_note"; label: string; note: string }
  | { type: "edit_order"; label: string }
  | { type: "show_time"; label: string }
  /** Live: check the order as it is now with the kitchen. */
  | { type: "review_order"; label: string };

interface BaseMessage {
  id: string;
  createdAt: number;
}

export interface TextMessage extends BaseMessage {
  kind: "text";
  role: "assistant" | "customer";
  text: string;
  actions?: QuickAction[];
  /** Indexes of actions that were already used. */
  usedActions?: number[];
}

export interface OrderCardMessage extends BaseMessage {
  kind: "order";
  role: "assistant";
  snapshot: OrderSnapshot;
  title: string;
}

export interface ProgressMessage extends BaseMessage {
  kind: "progress";
  role: "assistant";
  reviewId: string;
  steps: (ReviewStep & { state: "pending" | "active" | "done" })[];
  state: "running" | "done" | "stopped";
}

export type DecisionResolution =
  | { type: "split" | "together" }
  | { type: "replace"; replacementName: string }
  | { type: "remove" }
  | { type: "reduce"; quantity: number }
  | { type: "continue" }
  | { type: "edit" }
  | { type: "retry" };

/** Live: one open question of the server's review and the exact options it offered. */
export interface LiveDecision {
  /** The review version the question was asked at; answers name it. */
  version: number;
  kind: PendingDecision["kind"];
  foodId: string | null;
  lineStatus: ReviewLineStatus | null;
  split: { nowPieces: number; nowMinutes: number; laterPieces: number; laterMinutes: number } | null;
  together: { minutes: number } | null;
  /** Servings the dish can be lowered to, when offered. */
  reduceTo: number | null;
  canRemove: boolean;
  /** Not served at the running service: when it is served ("Breakfast · next 7:00 AM tomorrow"). */
  hoursNote?: string | null;
  /** Open questions after this one. */
  remaining: number;
}

export interface DecisionMessage extends BaseMessage {
  kind: "decision";
  role: "assistant";
  reviewId: string;
  result: Exclude<KitchenReviewResult, { outcome: "available" }>;
  resolution?: DecisionResolution;
  live?: LiveDecision;
}

export interface ConfirmationMessage extends BaseMessage {
  kind: "confirmation";
  role: "assistant";
  reviewId: string;
  estimatedMinutes: number;
  servingNote?: string;
  /** Dish the serving note applies to (partial availability). */
  servingFoodId?: string;
  /** Live: the server review version this confirms, with its prices and serving notes. */
  version?: number;
  snapshot?: OrderSnapshot;
  servingNotes?: ServingNoteLine[];
}

export interface OutcomeMessage extends BaseMessage {
  kind: "outcome";
  role: "assistant";
  outcome: "confirmed" | "cancelled";
  placedOrder?: PlacedOrder;
}

/** Live: one answer of the real assistant (`POST /api/assistant/message`). */
export interface ChatReplyMessage extends BaseMessage {
  kind: "reply";
  role: "assistant";
  turnId: string;
  status: TurnStatus;
  text: string;
  citations: Citation[];
  recommendation: Recommendation | null;
  suggestedActions: SuggestedAction[];
  /** Indexes of suggested actions already sent. */
  usedSuggestions?: number[];
  /** The recommendation choice added from this reply: set only after the server applied it here. */
  chosenChoiceId?: string;
  /** The choice the guest tried last that was not added (refused, failed or not applied here). */
  notAddedChoiceId?: string;
  /** Why the AI model was not used (rules answered instead). */
  aiNotice?: string;
  /** Set when the assistant's change to the dishes was not applied here. */
  draftNotice?: string;
  /** Dishes in the order that are not served now, so the turn left them out (they stay in the order). */
  hoursNotice?: string;
}

/** Live: a simulated table service request (water, tissues, ...). */
export interface ServiceMessage extends BaseMessage {
  kind: "service";
  role: "assistant";
  service: ServiceKind;
  tableId: TableId;
  requestedAt: number;
  alreadyRequested: boolean;
}

export type AssistantMessage =
  | TextMessage
  | OrderCardMessage
  | ProgressMessage
  | DecisionMessage
  | ConfirmationMessage
  | OutcomeMessage
  | ChatReplyMessage
  | ServiceMessage;

export interface AssistantContext {
  snapshot: OrderSnapshot | null;
  estimatedMinutes?: number;
  specialInstructions: string;
}

export interface AssistantReply {
  text: string;
  actions?: QuickAction[];
}

export type { ReviewStepId };
