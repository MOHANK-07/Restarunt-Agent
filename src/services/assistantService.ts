import { IS_MOCK } from "@/config/appMode";
import { localError } from "./api/errors";
import type { AssistantService } from "./contracts";
import { mockAssistantService } from "./mockRestaurantService";

/**
 * Predefined chat replies, for mock builds only. Live builds never answer chat
 * from these: they use the real assistant (src/features/live/chat.ts).
 */
export const assistantService: AssistantService = IS_MOCK
  ? mockAssistantService
  : {
      sendAssistantMessage: async () => {
        throw localError("mock_only", "Predefined chat replies are only used in mock builds.");
      },
    };
