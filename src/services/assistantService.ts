import type { AssistantService } from "./contracts";
import { mockAssistantService } from "./mockRestaurantService";

/** Active implementation. Swap for the LangGraph-backed endpoint later. */
export const assistantService: AssistantService = mockAssistantService;
