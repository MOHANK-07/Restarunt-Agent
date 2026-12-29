import type {
  KitchenReviewResult,
  OrderSnapshot,
  PlacedOrder,
  ReviewStep,
  ReviewStepId,
} from "./order";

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
  | { type: "show_time"; label: string };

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
  | { type: "continue" }
  | { type: "edit" }
  | { type: "retry" };

export interface DecisionMessage extends BaseMessage {
  kind: "decision";
  role: "assistant";
  reviewId: string;
  result: Exclude<KitchenReviewResult, { outcome: "available" }>;
  resolution?: DecisionResolution;
}

export interface ConfirmationMessage extends BaseMessage {
  kind: "confirmation";
  role: "assistant";
  reviewId: string;
  estimatedMinutes: number;
  servingNote?: string;
  /** Dish the serving note applies to (partial availability). */
  servingFoodId?: string;
}

export interface OutcomeMessage extends BaseMessage {
  kind: "outcome";
  role: "assistant";
  outcome: "confirmed" | "cancelled";
  placedOrder?: PlacedOrder;
}

export type AssistantMessage =
  | TextMessage
  | OrderCardMessage
  | ProgressMessage
  | DecisionMessage
  | ConfirmationMessage
  | OutcomeMessage;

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
