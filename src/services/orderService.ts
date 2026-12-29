import type { OrderService } from "./contracts";
import { mockOrderService } from "./mockRestaurantService";

/** Active implementation. Swap for an HTTP/SSE client when the backend exists. */
export const orderService: OrderService = mockOrderService;
