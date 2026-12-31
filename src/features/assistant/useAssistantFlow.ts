"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { assistantCopy, REVIEW_STEPS } from "@/data/mockResponses";
import { playSound } from "@/hooks/useSound";
import { assistantService } from "@/services/assistantService";
import { orderService } from "@/services/orderService";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { AssistantMessage, ConfirmationMessage, DecisionMessage, ProgressMessage, QuickAction, TextMessage } from "@/types/assistant";
import type { FoodItem } from "@/types/menu";
import type { KitchenReviewResult, OrderDraft, OrderSnapshot, PlacedOrder } from "@/types/order";
import { buildSnapshot, orderFingerprint } from "@/utils/cartCalculations";
import type { AssistantFlow } from "./flow";

let messageCounter = 0;
const newId = () => `m${Date.now().toString(36)}${(messageCounter++).toString(36)}`;

const get = useRestaurantStore.getState;

/** A message without its generated id and timestamp (distributes over the union). */
type NewMessage = AssistantMessage extends infer M ? (M extends AssistantMessage ? Omit<M, "id" | "createdAt"> : never) : never;

function push(message: NewMessage): string {
  const id = newId();
  get().pushMessage({ ...message, id, createdAt: Date.now() } as AssistantMessage);
  return id;
}

function say(text: string, actions?: QuickAction[]) {
  return push({ kind: "text", role: "assistant", text, actions });
}

function customerSays(text: string) {
  return push({ kind: "text", role: "customer", text });
}

function roundUpTo5(value: number) {
  return Math.ceil(value / 5) * 5;
}

/** Statuses in which a restored conversation can simply continue. */
const RESUMABLE = ["awaiting_customer", "ready_to_confirm", "error"] as const;

/**
 * MOCK mode: orchestrates the conversation with Aaru against the simulated
 * kitchen: review, customer decisions, confirmation and cancellation. All
 * backend work goes through the service layer; this hook only turns results
 * into messages and state. Live mode uses useLiveAssistantFlow instead.
 */
export function useAssistantFlow(menu: ReadonlyMap<string, FoodItem>): AssistantFlow {
  const abortRef = useRef<AbortController | null>(null);
  const confirmingRef = useRef(false);
  const [typing, setTyping] = useState(false);

  const currentSnapshot = useCallback((): OrderSnapshot | null => {
    const s = get();
    if (!s.tableId) return null;
    return buildSnapshot(s.tableId, s.guestCount, s.cart, s.specialInstructions, menu);
  }, [menu]);

  const currentDraft = (): OrderDraft | null => {
    const s = get();
    if (!s.tableId) return null;
    return { tableId: s.tableId, guestCount: s.guestCount, items: s.cart, specialInstructions: s.specialInstructions };
  };

  /** True while `reviewId` is still the review attached to the current order. */
  const isCurrent = (reviewId: string) => {
    const s = get();
    return s.review?.reviewId === reviewId && s.review.fingerprint === orderFingerprint(s.tableId, s.guestCount, s.cart);
  };

  const finishProgress = (progressId: string, state: ProgressMessage["state"]) => {
    get().updateMessage(progressId, (m) =>
      m.kind === "progress"
        ? { ...m, state, steps: m.steps.map((step) => (state === "done" ? { ...step, state: "done" } : step.state === "active" ? { ...step, state: "pending" } : step)) }
        : m,
    );
  };

  const presentResult = useCallback((result: KitchenReviewResult, reviewId: string) => {
    const s = get();
    if (result.outcome === "sold_out") s.markUnavailable([result.soldOut.foodId]);
    s.patchReview({ result, estimatedMinutes: result.outcome === "error" ? undefined : result.estimatedMinutes });
    say(assistantCopy.result(result));
    if (result.outcome === "available") {
      say(assistantCopy.askToPlace);
      push({ kind: "confirmation", role: "assistant", reviewId, estimatedMinutes: result.estimatedMinutes });
      s.setOrderStatus("ready_to_confirm");
      return;
    }
    push({ kind: "decision", role: "assistant", reviewId, result });
    s.setOrderStatus(result.outcome === "error" ? "error" : "awaiting_customer");
  }, []);

  const runReview = useCallback(
    async (intro: "greeting" | "recheck" | "retry") => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const snapshot = currentSnapshot();
      const draft = currentDraft();
      if (!snapshot || !draft || snapshot.lines.length === 0) return;

      const s = get();
      const reviewId = `${snapshot.fingerprint}#${newId()}`;
      if (intro === "greeting") {
        s.resetConversation();
        say(assistantCopy.greeting(snapshot.tableId, snapshot.guestCount));
        push({ kind: "order", role: "assistant", snapshot, title: "Your Order" });
      } else if (intro === "recheck") {
        say(assistantCopy.recheck);
        push({ kind: "order", role: "assistant", snapshot, title: "Updated Order" });
      } else {
        say(assistantCopy.retry);
      }
      s.setReview({ reviewId, fingerprint: snapshot.fingerprint, result: null });
      s.setOrderStatus("reviewing");
      const progressId = push({
        kind: "progress",
        role: "assistant",
        reviewId,
        state: "running",
        steps: REVIEW_STEPS.map((step) => ({ ...step, state: "pending" as const })),
      });

      try {
        for await (const event of orderService.reviewOrder(draft, { signal: controller.signal, quick: intro !== "greeting" })) {
          if (controller.signal.aborted || !isCurrent(reviewId)) return;
          if (event.type === "step_started") {
            if (event.step.id !== "review") get().setOrderStatus("checking_kitchen");
            get().updateMessage(progressId, (m) =>
              m.kind === "progress" ? { ...m, steps: m.steps.map((step) => (step.id === event.step.id ? { ...step, state: "active" } : step)) } : m,
            );
          } else if (event.type === "step_completed") {
            get().updateMessage(progressId, (m) =>
              m.kind === "progress" ? { ...m, steps: m.steps.map((step) => (step.id === event.stepId ? { ...step, state: "done" } : step)) } : m,
            );
          } else {
            finishProgress(progressId, event.result.outcome === "error" ? "stopped" : "done");
            presentResult(event.result, reviewId);
          }
        }
      } catch (error) {
        if (controller.signal.aborted || (error instanceof DOMException && error.name === "AbortError")) return;
        if (!isCurrent(reviewId)) return;
        finishProgress(progressId, "stopped");
        presentResult({ outcome: "error", message: "The review could not be completed." }, reviewId);
      }
    },
    [currentSnapshot, presentResult],
  );

  // Start (or resume) when the page opens.
  useEffect(() => {
    const s = get();
    if (!s.tableId || s.cart.length === 0) return;
    const fingerprint = orderFingerprint(s.tableId, s.guestCount, s.cart);
    const resumable =
      s.review?.fingerprint === fingerprint &&
      (RESUMABLE as readonly string[]).includes(s.orderStatus) &&
      s.messages.some((m) => m.kind === "progress" && m.reviewId === s.review?.reviewId);
    if (!resumable) void runReview("greeting");
    return () => abortRef.current?.abort();
  }, [runReview]);

  const resolveDecision = (messageId: string, resolution: DecisionMessage["resolution"]) => {
    get().updateMessage(messageId, (m) => (m.kind === "decision" ? { ...m, resolution } : m));
  };

  const decisionIsLive = (message: DecisionMessage) => !message.resolution && isCurrent(message.reviewId);

  const chooseServing = (message: DecisionMessage, kind: "split" | "together") => {
    if (!decisionIsLive(message) || message.result.outcome !== "partial") return;
    const { partial, estimatedMinutes } = message.result;
    resolveDecision(message.id, { type: kind });
    customerSays(kind === "split" ? assistantCopy.splitChosen(partial) : assistantCopy.togetherChosen(partial));
    const minutes = kind === "split" ? estimatedMinutes : Math.max(estimatedMinutes, roundUpTo5(partial.freshBatchMinutes + 2));
    const servingNote = kind === "split" ? assistantCopy.splitNote(partial) : assistantCopy.togetherNote(partial);
    get().patchReview({ estimatedMinutes: minutes, servingNote });
    say(kind === "split" ? assistantCopy.splitAck(partial) : assistantCopy.togetherAck(partial));
    say(assistantCopy.askToPlace);
    push({ kind: "confirmation", role: "assistant", reviewId: message.reviewId, estimatedMinutes: minutes, servingNote, servingFoodId: partial.foodId });
    get().setOrderStatus("ready_to_confirm");
  };

  const replaceSoldOut = (message: DecisionMessage, replacementId: string) => {
    if (!decisionIsLive(message) || message.result.outcome !== "sold_out") return;
    const { soldOut } = message.result;
    const replacement = menu.get(replacementId);
    if (!replacement) return;
    resolveDecision(message.id, { type: "replace", replacementName: replacement.name });
    customerSays(assistantCopy.replaced(soldOut.itemName, replacement.name));
    get().replaceItem(soldOut.foodId, replacementId);
    void runReview("recheck");
  };

  const removeSoldOut = (message: DecisionMessage) => {
    if (!decisionIsLive(message) || message.result.outcome !== "sold_out") return;
    const { soldOut } = message.result;
    resolveDecision(message.id, { type: "remove" });
    customerSays(assistantCopy.removed(soldOut.itemName));
    get().removeItem(soldOut.foodId, { keepConversation: true });
    if (get().cart.length === 0) {
      say(assistantCopy.emptyAfterRemoval, [{ type: "edit_order", label: "Back to menu" }]);
      get().setOrderStatus("draft");
      return;
    }
    void runReview("recheck");
  };

  const continueBusy = (message: DecisionMessage) => {
    if (!decisionIsLive(message) || message.result.outcome !== "busy") return;
    const minutes = message.result.estimatedMinutes;
    resolveDecision(message.id, { type: "continue" });
    customerSays(assistantCopy.busyContinue);
    say(assistantCopy.busyAck(minutes));
    say(assistantCopy.askToPlace);
    push({ kind: "confirmation", role: "assistant", reviewId: message.reviewId, estimatedMinutes: minutes });
    get().setOrderStatus("ready_to_confirm");
  };

  const retry = (message: DecisionMessage) => {
    if (!decisionIsLive(message) || message.result.outcome !== "error") return;
    resolveDecision(message.id, { type: "retry" });
    void runReview("retry");
  };

  /** Places the order once. Repeated clicks are ignored. */
  const confirm = async () => {
    const s = get();
    if (confirmingRef.current || s.orderStatus !== "ready_to_confirm" || !s.review) return;
    const snapshot = currentSnapshot();
    const draft = currentDraft();
    if (!snapshot || !draft || !isCurrent(s.review.reviewId)) return;
    confirmingRef.current = true;
    const { estimatedMinutes = 15, servingNote } = s.review;
    s.setOrderStatus("confirming");
    try {
      const result = await orderService.confirmOrder({ ...draft, estimatedMinutes, servingNote });
      const placedOrder: PlacedOrder = {
        orderId: result.orderId,
        snapshot,
        estimatedMinutes,
        servingNote,
        placedAt: result.placedAt,
        simulated: result.simulated,
      };
      playSound("confirm");
      push({ kind: "outcome", role: "assistant", outcome: "confirmed", placedOrder });
      get().completeOrder(placedOrder);
    } catch {
      get().setOrderStatus("ready_to_confirm");
      say("Sorry, I couldn't place the order just now. Your order is still here, please try again.");
    } finally {
      confirmingRef.current = false;
    }
  };

  /** Cancels the unconfirmed order (also while a review is still running). */
  const cancel = async () => {
    const s = get();
    if (s.orderStatus === "confirmed" || s.orderStatus === "confirming" || s.orderStatus === "cancelled") return;
    abortRef.current?.abort();
    const draft = currentDraft();
    s.setOrderStatus("cancelled");
    if (draft) await orderService.cancelDraftOrder(draft).catch(() => undefined);
    playSound("cancel");
    push({ kind: "outcome", role: "assistant", outcome: "cancelled" });
    get().cancelOrder();
  };

  const sendMessage = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed) return;
    customerSays(trimmed);
    setTyping(true);
    try {
      const s = get();
      const reply = await assistantService.sendAssistantMessage(trimmed, {
        snapshot: currentSnapshot(),
        estimatedMinutes: s.review?.estimatedMinutes ?? s.placedOrder?.estimatedMinutes,
        specialInstructions: s.specialInstructions,
      });
      say(reply.text, reply.actions);
    } catch {
      say("Sorry, I didn't catch that. Could you try again?");
    } finally {
      setTyping(false);
    }
  };

  const runQuickAction = (message: TextMessage, index: number) => {
    const action = message.actions?.[index];
    if (!action || message.usedActions?.includes(index)) return;
    if (action.type === "add_note") {
      get().appendSpecialInstruction(action.note);
      get().updateMessage(message.id, (m) => (m.kind === "text" ? { ...m, usedActions: [...(m.usedActions ?? []), index] } : m));
      say(`Added to your kitchen notes: “${action.note}” The chef will see it with your order.`);
    }
  };

  return {
    mode: "mock",
    chat: null,
    typing,
    savingMessageId: null,
    confirming: false,
    cancelling: false,
    canCancel: null,
    runReview,
    chooseServing,
    replaceSoldOut,
    removeSoldOut,
    reduceItem: () => undefined,
    continueBusy,
    retry,
    confirm,
    cancel,
    sendMessage,
    runQuickAction,
    decisionIsLive,
    confirmationIsLive: (message: ConfirmationMessage) => isCurrent(message.reviewId),
    isCurrent,
  };
}

export type { AssistantFlow };
