/**
 * Typed contracts between the UI and the restaurant backend.
 * The UI only depends on these interfaces, never on the mock implementation.
 */
import type { AssistantContext, AssistantReply } from "@/types/assistant";
import type { FoodItem } from "@/types/menu";
import type { KitchenReviewResult, OrderDraft, OrderStatusUpdate, ReviewEvent } from "@/types/order";

export interface RequestOptions {
  signal?: AbortSignal;
}

export interface MenuService {
  getMenu(): Promise<FoodItem[]>;
}

export interface ConfirmOrderRequest extends OrderDraft {
  estimatedMinutes: number;
  servingNote?: string;
}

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
