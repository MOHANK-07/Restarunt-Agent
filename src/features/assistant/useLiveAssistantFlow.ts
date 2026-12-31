"use client";

import { useEffect, useMemo } from "react";
import { selectionOf, useChatStore } from "@/features/live/chat";
import { getLiveApp } from "@/features/live/liveApp";
import { useLiveFlowStore } from "@/features/live/orderFlow";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { AssistantFlow } from "./flow";

/**
 * The assistant page's view of the live order flow and chat. Both live outside
 * React, so a review or a chat turn keeps running while Next keeps this page
 * hidden, and showing the page again never starts a second one.
 */
export function useLiveAssistantFlow(): AssistantFlow {
  const app = getLiveApp();
  const { flow, chat } = app;
  const savingMessageId = useLiveFlowStore((s) => s.savingMessageId);
  const confirming = useLiveFlowStore((s) => s.confirming);
  const cancelling = useLiveFlowStore((s) => s.cancelling);
  const canCancel = useRestaurantStore(() => flow.canCancel());
  const busy = useChatStore((s) => s.busy);
  const retryAfterSeconds = useChatStore((s) => s.retryAfterSeconds);
  const services = useChatStore((s) => s.services);
  const pendingTurn = useRestaurantStore((s) => s.pendingTurn);
  const latestRecommendationId = useRestaurantStore(() => chat.latestRecommendationId());
  // An unanswered turn (a failure, or a reload while waiting) can be sent again with its key.
  const retryMessageId = pendingTurn && !busy ? pendingTurn.messageId : null;
  const selecting = useChatStore((s) => s.selecting);
  const waitingChoice = busy ? null : selectionOf(pendingTurn?.content);
  const pendingRecommendationId = selecting?.recommendationId ?? waitingChoice?.recommendationId ?? null;
  const pendingChoiceId = selecting?.choiceId ?? waitingChoice?.choiceId ?? null;
  const pendingChoice = useMemo(
    () => (pendingRecommendationId && pendingChoiceId ? { recommendationId: pendingRecommendationId, choiceId: pendingChoiceId, sending: selecting !== null } : null),
    [pendingRecommendationId, pendingChoiceId, selecting],
  );

  // Runs on every hide-to-visible transition; `start` resumes rather than repeats.
  useEffect(() => {
    flow.start();
    // A new session (recovery, a restart elsewhere) clears the old review: start afresh.
    return app.services.session.subscribe((snapshot) => {
      if (snapshot.status === "active") flow.start();
    });
  }, [app, flow]);

  return useMemo<AssistantFlow>(
    () => ({
      mode: "live",
      typing: busy,
      savingMessageId,
      confirming,
      cancelling,
      canCancel,
      runReview: (intro) => flow.runReview(intro),
      chooseServing: (message, kind) => void flow.chooseServing(message, kind),
      replaceSoldOut: (message, replacementId) => void flow.replace(message, replacementId),
      removeSoldOut: (message) => void flow.remove(message),
      reduceItem: (message) => void flow.reduce(message),
      continueBusy: (message) => void flow.continueBusy(message),
      retry: (message) => void flow.retry(message),
      confirm: () => flow.confirm(),
      cancel: () => flow.cancel(),
      sendMessage: (text) => chat.sendMessage(text),
      runQuickAction: (message, index) => {
        const action = message.actions?.[index];
        if (action?.type !== "review_order" || message.usedActions?.includes(index)) return;
        useRestaurantStore.getState().updateMessage(message.id, (m) => (m.kind === "text" ? { ...m, usedActions: [...(m.usedActions ?? []), index] } : m));
        void flow.reviewOrder();
      },
      decisionIsLive: (message) => flow.decisionIsLive(message),
      confirmationIsLive: (message) => flow.confirmationIsLive(message),
      isCurrent: (reviewId) => flow.isCurrent(reviewId),
      chat: {
        retryMessageId,
        retryAfterSeconds,
        retryTurn: () => void chat.retry(),
        runSuggestion: (messageId, index) => void chat.runSuggestion(messageId, index),
        selectChoice: (messageId, choiceId) => void chat.selectChoice(messageId, choiceId),
        latestRecommendationId,
        pendingChoice,
        services,
        requestService: (kind) => void chat.requestService(kind),
        reviewOrder: () => void flow.reviewOrder(),
        editOrder: () => void flow.editOrder(),
      },
    }),
    [flow, chat, busy, savingMessageId, confirming, cancelling, canCancel, retryMessageId, retryAfterSeconds, latestRecommendationId, pendingChoice, services],
  );
}
