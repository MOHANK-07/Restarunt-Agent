/** What the assistant page needs from an order flow, mock or live. */
import type { AppMode } from "@/config/appMode";
import type { ChoiceSelection, ServiceStatus } from "@/features/live/chat";
import type { ConfirmationMessage, DecisionMessage, TextMessage } from "@/types/assistant";
import type { ServiceKind } from "@/types/assistantTurn";

/** Live only: chat with Aaru and table service. Mock flows leave these inert. */
export interface ChatControls {
  /** The guest's message whose answer is missing and can be sent again. */
  retryMessageId: string | null;
  retryAfterSeconds: number | null;
  retryTurn: () => void;
  runSuggestion: (messageId: string, index: number) => void;
  selectChoice: (messageId: string, choiceId: string) => void;
  /** Only the newest recommendation can still be added. */
  latestRecommendationId: string | null;
  /**
   * A choice sent and not answered yet: `sending` while its turn runs, else its answer
   * was lost and Retry sends it again. Never shown as added until the server says so.
   */
  pendingChoice: (ChoiceSelection & { sending: boolean }) | null;
  services: Partial<Record<ServiceKind, ServiceStatus>>;
  requestService: (kind: ServiceKind) => void;
  /** Check the order as it is now with the kitchen. */
  reviewOrder: () => void;
  /** "Edit order": closes the open review on the server; navigation goes to the menu. */
  editOrder: () => void;
}

export interface AssistantFlow {
  mode: AppMode;
  chat: ChatControls | null;
  typing: boolean;
  /** The decision whose answer is being saved (live). */
  savingMessageId: string | null;
  confirming: boolean;
  cancelling: boolean;
  /** Live: whether the server review can be cancelled now. Mock: null (decided from the order status). */
  canCancel: boolean | null;
  runReview: (intro: "greeting" | "recheck" | "retry") => Promise<void>;
  chooseServing: (message: DecisionMessage, kind: "split" | "together") => void;
  replaceSoldOut: (message: DecisionMessage, replacementId: string) => void;
  removeSoldOut: (message: DecisionMessage) => void;
  reduceItem: (message: DecisionMessage) => void;
  continueBusy: (message: DecisionMessage) => void;
  retry: (message: DecisionMessage) => void;
  confirm: () => Promise<void>;
  cancel: () => Promise<void>;
  sendMessage: (text: string) => Promise<void>;
  runQuickAction: (message: TextMessage, index: number) => void;
  decisionIsLive: (message: DecisionMessage) => boolean;
  confirmationIsLive: (message: ConfirmationMessage) => boolean;
  isCurrent: (reviewId: string) => boolean;
}
