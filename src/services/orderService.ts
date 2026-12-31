import { IS_MOCK } from "@/config/appMode";
import { localError } from "./api/errors";
import type { OrderService } from "./contracts";
import { mockOrderService } from "./mockRestaurantService";

function mockOnly(): never {
  throw localError("mock_only", "The simulated kitchen is not available in this build.");
}

/**
 * The simulated kitchen's order flow, for mock builds only. Live builds use
 * the server-authoritative OrderReviewService (src/services/api) and never
 * fall back to this one.
 */
export const orderService: OrderService = IS_MOCK
  ? mockOrderService
  : {
      reviewOrder: mockOnly,
      checkFoodAvailability: async () => mockOnly(),
      confirmOrder: async () => mockOnly(),
      cancelDraftOrder: async () => mockOnly(),
      getOrderStatus: async () => mockOnly(),
    };
