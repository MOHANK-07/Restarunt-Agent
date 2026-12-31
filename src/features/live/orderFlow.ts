/**
 * The live order conversation: review over SSE, the server's questions one at
 * a time, versioned decisions, explicit confirmation and cancellation.
 *
 * - Every price, total, time and serving note shown comes from the server.
 *   The cart and kitchen note follow the server's review after each answer.
 * - Confirmation is only ever sent from the guest's tap. Its idempotency key
 *   is stored (sessionStorage) before sending, so a retry after a lost answer
 *   or a reload reuses it and can never place the order twice.
 * - "Confirmed" and "Cancelled" are only shown with the server's answer.
 * - A run survives the assistant page being hidden (Next keeps it mounted in
 *   an Activity), so returning to the page never starts the same review twice.
 */
import { create } from "zustand";
import { assistantCopy, REVIEW_STEPS } from "@/data/mockResponses";
import { ApiError, isAbortError, SAFE_MESSAGES } from "@/services/api/errors";
import type { KeyFactory } from "@/services/api/keys";
import type { ApiOrderService, ReviewRef } from "@/services/api/orders";
import type { SessionManager } from "@/services/api/session";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { ConfirmationMessage, DecisionMessage } from "@/types/assistant";
import type { OrderDraft, PlacedOrder } from "@/types/order";
import { pluralize } from "@/utils/currency";
import type { LiveOrderStatus, OrderReview, PlacedOrderDetails, ReviewDecision, ReviewLookupState, ReviewUpdate } from "@/types/orderReview";
import { customerSays, finishProgress, markStep, newMessageId, push, resolveDecision, say } from "@/features/assistant/messages";
import {
  isOpenReview,
  liveFingerprint,
  nextQuestion,
  placedSnapshot,
  quoteSnapshot,
  readyText,
  reviewSnapshot,
  servingNotes,
  unavailableDishes,
} from "./presentation";
import { quoteErrorMessage, type QuoteController } from "./quotes";
import { showVisitNotice } from "./visit";

export interface LiveFlowUiState {
  /** The decision message whose answer is being saved. */
  savingMessageId: string | null;
  confirming: boolean;
  cancelling: boolean;
}

export const useLiveFlowStore = create<LiveFlowUiState>(() => ({ savingMessageId: null, confirming: false, cancelling: false }));

export interface LiveFlowDeps {
  orders: Pick<ApiOrderService, "review" | "decide" | "confirm" | "cancel" | "getOrderStatus" | "closeForEdit" | "lookupReview">;
  session: Pick<SessionManager, "snapshot" | "refresh">;
  quotes: Pick<QuoteController, "ensure">;
  newKey: KeyFactory;
  /** Asks for a new session after expiry (the visitor's explicit retry). */
  recover: () => Promise<void>;
  sound?: (name: "confirm" | "cancel") => void;
  /** Told when an answer shows the service changed (`ordering_closed`, a dish's hours ended). */
  serviceChanged?: () => void;
}

/** Why a confirmation was refused because of the time, from `review_changed` details. */
export function hoursChange(error: unknown): "service_hours_changed" | "ordering_closed" | null {
  if (!(error instanceof ApiError)) return null;
  if (error.code === "ordering_closed") return "ordering_closed";
  if (error.code !== "review_changed") return null;
  const type = error.details[0]?.type;
  return type === "service_hours_changed" || type === "ordering_closed" ? type : null;
}

const get = useRestaurantStore.getState;
const ui = useLiveFlowStore;

/** Statuses in which a restored conversation can simply continue. */
const RESUMABLE = new Set(["awaiting_customer", "ready_to_confirm", "error"]);
/**
 * The review is closed or gone on the server. For a confirmation of it this proves
 * nothing was placed (the server checks for an order first). For anything else it
 * proves nothing by itself: an order may have been placed from it earlier, so the
 * read-only lookup (`GET /orders/reviews/{id}`) decides. `/orders/confirm` is only
 * ever sent for the guest's own tap on Confirm Order.
 */
const REVIEW_GONE = new Set(["review_not_found", "review_expired", "review_closed"]);

/** Lookup states that are final and have no order: nothing can be placed from them. */
const FINAL_WITHOUT_ORDER: ReadonlySet<ReviewLookupState> = new Set(["cancelled", "editing", "expired", "gone"]);

type Intro = "greeting" | "recheck" | "retry";

/** What became of a confirmation whose answer was lost. */
type Settled =
  | { kind: "none" }
  | { kind: "not_placed" }
  | { kind: "placed"; order: PlacedOrderDetails; review: OrderReview | null }
  | { kind: "unknown" };

interface Run {
  controller: AbortController;
  localId: string;
  fingerprint: string;
}

function code(error: unknown): string | null {
  return error instanceof ApiError ? error.code : null;
}

/** One sentence for a failed review, safe to show. */
export function reviewFailureText(error: unknown): string {
  if (!(error instanceof ApiError)) return SAFE_MESSAGES.protocol;
  if (error.sessionLost) return "Your visit timed out. Your table, guests and dishes are kept; tap “Continue my visit” to carry on.";
  if (error.code === "session_changed") return SAFE_MESSAGES.sessionChanged;
  if (error.kind === "timeout") return "The kitchen is taking longer than usual to answer. Your order is safe; please try again.";
  if (error.kind === "network") return "I couldn't reach the kitchen. Please check your connection and try again. Your order is safe.";
  if (error.code === "validation_error" || error.code === "invalid_request") return quoteErrorMessage(error);
  return error.message;
}

export class LiveOrderFlow {
  private run: Run | null = null;

  constructor(private readonly deps: LiveFlowDeps) {}

  /** The order shown now: table, guests, dishes and note. */
  private fingerprintNow(): string {
    const s = get();
    return liveFingerprint(s.tableId, s.guestCount, s.cart, s.specialInstructions);
  }

  /** True while `localId` is the review attached to the order shown. */
  isCurrent(localId: string): boolean {
    const s = get();
    return s.review?.reviewId === localId && s.review.fingerprint === this.fingerprintNow();
  }

  /** The server review behind `localId` while it is current and open. */
  private currentReview(localId: string): OrderReview | null {
    if (!this.isCurrent(localId)) return null;
    const review = get().liveReview;
    return isOpenReview(review) ? review : null;
  }

  decisionIsLive(message: DecisionMessage): boolean {
    if (message.resolution || ui.getState().savingMessageId) return false;
    if (message.result.outcome === "error") return this.isCurrent(message.reviewId);
    const review = this.currentReview(message.reviewId);
    return review !== null && review.status === "awaiting_customer" && review.version === message.live?.version;
  }

  confirmationIsLive(message: ConfirmationMessage): boolean {
    const status = get().orderStatus;
    const review = this.currentReview(message.reviewId);
    return (
      review !== null &&
      review.status === "ready_to_confirm" &&
      review.version === message.version &&
      (status === "ready_to_confirm" || status === "confirming")
    );
  }

  canCancel(): boolean {
    const s = get();
    const flags = ui.getState();
    if (!s.review || flags.confirming || flags.cancelling) return false;
    if (s.orderStatus !== "awaiting_customer" && s.orderStatus !== "ready_to_confirm") return false;
    return this.currentReview(s.review.reviewId) !== null;
  }

  /**
   * The assistant page is showing: resume the conversation, or review the order
   * once. Opened to chat first ("Ask Aaru"), nothing is reviewed until asked.
   */
  start(): void {
    const s = get();
    if (s.assistantIntent !== "review") return;
    if (!s.tableId || s.cart.length === 0) return;
    if (this.deps.session.snapshot().status === "expired") return;
    const flags = ui.getState();
    if (flags.confirming || flags.cancelling) return;
    const fingerprint = this.fingerprintNow();
    if (this.run && this.run.fingerprint === fingerprint) return;
    const resumable = s.review?.fingerprint === fingerprint && RESUMABLE.has(s.orderStatus) && s.messages.length > 0;
    if (!resumable) void this.runReview("greeting");
  }

  /** Stops a running review (a new visit, or the order changed). */
  abort(): void {
    this.run?.controller.abort();
    this.run = null;
  }

  private runIsCurrent(run: Run): boolean {
    return this.run === run && !run.controller.signal.aborted && this.isCurrent(run.localId);
  }

  /** The request key for this exact order, kept across reloads to replay a dropped stream. */
  private reviewKey(fingerprint: string): string {
    const saved = get().reviewRequest;
    if (saved?.fingerprint === fingerprint) return saved.key;
    const key = this.deps.newKey("review");
    get().setReviewRequest({ fingerprint, key });
    return key;
  }

  /** "Check my order with the kitchen" (from the chat). */
  reviewOrder(): Promise<void> {
    get().setAssistantIntent("review");
    return this.runReview("greeting");
  }

  async runReview(intro: Intro): Promise<void> {
    this.abort();
    const s = get();
    if (!s.tableId || s.cart.length === 0) return;
    const draft: OrderDraft = { tableId: s.tableId, guestCount: s.guestCount, items: s.cart, specialInstructions: s.specialInstructions };
    const fingerprint = this.fingerprintNow();
    const run: Run = { controller: new AbortController(), localId: `${fingerprint}#${newMessageId()}`, fingerprint };
    this.run = run;
    const { signal } = run.controller;

    // A chat with Aaru stays; the review continues below it.
    const chatting = s.messages.some((message) => message.kind === "reply" || message.kind === "service");
    if (intro === "greeting" && !chatting) {
      s.resetConversation();
      say(assistantCopy.greeting(draft.tableId, draft.guestCount));
    } else if (intro === "greeting") {
      say("Let me check your order with the kitchen.");
    } else {
      say(intro === "recheck" ? assistantCopy.recheck : assistantCopy.retry);
    }
    s.setReview({ reviewId: run.localId, fingerprint, result: null });
    s.setOrderStatus("reviewing");

    let progressId: string | null = null;
    try {
      // A confirmation whose answer was lost may have placed an order: settle it before
      // reviewing again, so an edited order is never placed as a second one by accident.
      const settled = await this.settlePendingConfirmation(signal);
      if (!this.runIsCurrent(run)) return;
      if (settled.kind === "placed") {
        this.run = null;
        this.earlierOrderFound(settled.order, settled.review, run.localId);
        return;
      }
      if (settled.kind === "unknown") {
        this.reviewFailed(
          run.localId,
          new ApiError({
            kind: "local",
            code: "confirmation_unsettled",
            message: "I couldn't check whether your earlier confirmation went through, so I haven't checked this order yet. Please try again.",
            retryable: true,
          }),
        );
        return;
      }
      // The order card shows server prices; no review starts without them.
      const quote = await this.deps.quotes.ensure(draft.items, { signal });
      if (!this.runIsCurrent(run)) return;
      if (intro !== "retry") {
        push({
          kind: "order",
          role: "assistant",
          snapshot: quoteSnapshot(quote, draft.tableId, draft.guestCount, draft.specialInstructions),
          title: intro === "greeting" ? "Your Order" : "Updated Order",
        });
      }
      progressId = push({
        kind: "progress",
        role: "assistant",
        reviewId: run.localId,
        state: "running",
        steps: REVIEW_STEPS.map((step) => ({ ...step, state: "pending" as const })),
      });
      const requestKey = this.reviewKey(fingerprint);
      for await (const event of this.deps.orders.review(draft, { signal, requestKey })) {
        if (!this.runIsCurrent(run)) {
          run.controller.abort();
          return;
        }
        if (event.type === "step_started") {
          if (event.step.id !== "review") get().setOrderStatus("checking_kitchen");
          markStep(progressId, event.step.id, "active");
        } else if (event.type === "step_completed") {
          markStep(progressId, event.stepId, "done");
        } else {
          this.run = null;
          this.onReviewResult(event, run.localId, progressId);
          return;
        }
      }
    } catch (error) {
      if (signal.aborted || isAbortError(error) || !this.runIsCurrent(run)) return;
      if (progressId) finishProgress(progressId, "stopped");
      // Resending the key is the recovery for dropped streams and busy servers only.
      if (error instanceof ApiError && error.kind === "http" && !error.retryable) get().setReviewRequest(null);
      this.reviewFailed(run.localId, error);
    } finally {
      if (this.run === run) this.run = null;
    }
  }

  private onReviewResult(update: ReviewUpdate, localId: string, progressId: string): void {
    const review = update.review;
    if (!review || !isOpenReview(review)) {
      get().setReviewRequest(null);
      finishProgress(progressId, "stopped");
      if (review?.status === "editing" && update.reason === "empty") {
        this.emptyOrder();
        return;
      }
      this.reviewFailed(localId, new ApiError({ kind: "http", code: "review_closed", message: "That order review had already closed. Please try again." }));
      return;
    }
    finishProgress(progressId, "done");
    this.adopt(review);
    this.ask(review, localId, "first");
  }

  /** The server's review becomes the order shown (dishes, servings and note). */
  private adopt(review: OrderReview): void {
    const items = review.lines.map((line) => ({ foodId: line.foodId, quantity: line.quantity }));
    const fingerprint = liveFingerprint(review.tableId, review.guestCount, items, review.specialInstructions);
    const s = get();
    s.adoptServerReview(review, items, fingerprint);
    const unavailable = unavailableDishes(review);
    if (unavailable.length > 0) s.markUnavailable(unavailable);
  }

  /**
   * Asks the next open question, or offers confirmation.
   * `first`: the review's first answer; `choice`: right after a serving or wait choice (already acknowledged);
   * `changed`: after the order itself changed.
   */
  private ask(review: OrderReview, localId: string, after: "first" | "choice" | "changed"): void {
    const s = get();
    const question = nextQuestion(review);
    if (question) {
      s.patchReview({ result: question.result, estimatedMinutes: review.estimatedMinutes ?? undefined });
      say(question.text);
      push({ kind: "decision", role: "assistant", reviewId: localId, result: question.result, live: question.live });
      s.setOrderStatus("awaiting_customer");
      return;
    }
    if (review.status !== "ready_to_confirm") {
      this.reviewFailed(
        localId,
        new ApiError({ kind: "protocol", code: "invalid_response", message: "I couldn't show the kitchen's question. Please edit your order or try again." }),
      );
      return;
    }
    const minutes = review.estimatedMinutes ?? 0;
    s.patchReview({ result: { outcome: "available", estimatedMinutes: minutes }, estimatedMinutes: minutes });
    if (after !== "choice") say(readyText(review));
    say(assistantCopy.askToPlace);
    push({
      kind: "confirmation",
      role: "assistant",
      reviewId: localId,
      estimatedMinutes: minutes,
      version: review.version,
      snapshot: reviewSnapshot(review),
      servingNotes: servingNotes(review),
    });
    s.setOrderStatus("ready_to_confirm");
  }

  private reviewFailed(localId: string, error: unknown): void {
    if (hoursChange(error)) this.deps.serviceChanged?.();
    if (!this.isCurrent(localId)) return;
    const s = get();
    const message = reviewFailureText(error);
    s.patchReview({ result: { outcome: "error", message }, estimatedMinutes: undefined });
    say(message);
    push({ kind: "decision", role: "assistant", reviewId: localId, result: { outcome: "error", message } });
    s.setOrderStatus("error");
  }

  /** The last dish was removed: the server closed the review and the order is empty. */
  private emptyOrder(): void {
    const s = get();
    for (const item of [...s.cart]) s.removeItem(item.foodId, { keepConversation: true });
    get().setReviewRequest(null);
    say(assistantCopy.emptyAfterRemoval, [{ type: "edit_order", label: "Back to menu" }]);
    get().setOrderStatus("draft");
  }

  // Decisions

  chooseServing(message: DecisionMessage, mode: "split" | "together"): Promise<void> {
    if (message.result.outcome !== "partial" || !message.live?.foodId) return Promise.resolve();
    const partial = message.result.partial;
    return this.decide(
      message,
      { kind: "serve", foodId: message.live.foodId, mode },
      mode === "split" ? assistantCopy.splitChosen(partial) : assistantCopy.togetherChosen(partial),
      { type: mode },
      mode === "split" ? assistantCopy.splitAck(partial) : assistantCopy.togetherAck(partial),
    );
  }

  replace(message: DecisionMessage, replacementId: string): Promise<void> {
    if (message.result.outcome !== "sold_out" || !message.live?.foodId) return Promise.resolve();
    const { soldOut } = message.result;
    const replacement = soldOut.replacements.find((dish) => dish.foodId === replacementId);
    if (!replacement) return Promise.resolve();
    return this.decide(
      message,
      { kind: "replace", foodId: message.live.foodId, replacementId },
      assistantCopy.replaced(soldOut.itemName, replacement.name),
      { type: "replace", replacementName: replacement.name },
      null,
    );
  }

  remove(message: DecisionMessage): Promise<void> {
    if (message.result.outcome !== "sold_out" || !message.live?.foodId || !message.live.canRemove) return Promise.resolve();
    return this.decide(message, { kind: "remove", foodId: message.live.foodId }, assistantCopy.removed(message.result.soldOut.itemName), { type: "remove" }, null);
  }

  reduce(message: DecisionMessage): Promise<void> {
    const quantity = message.live?.reduceTo;
    if (message.result.outcome !== "sold_out" || !message.live?.foodId || !quantity) return Promise.resolve();
    return this.decide(
      message,
      { kind: "reduce", foodId: message.live.foodId },
      `Make it ${pluralize(quantity, "serving", "servings")} of ${message.result.soldOut.itemName}, please.`,
      { type: "reduce", quantity },
      null,
    );
  }

  continueBusy(message: DecisionMessage): Promise<void> {
    if (message.result.outcome !== "busy") return Promise.resolve();
    return this.decide(message, { kind: "continue" }, assistantCopy.busyContinue, { type: "continue" }, assistantCopy.busyAck(message.result.estimatedMinutes));
  }

  retry(message: DecisionMessage): Promise<void> {
    if (!this.decisionIsLive(message) || message.result.outcome !== "error") return Promise.resolve();
    resolveDecision(message.id, { type: "retry" });
    // After expiry the retry is the visitor asking for a new session; the review follows once it is active.
    if (this.deps.session.snapshot().status === "expired") return this.deps.recover();
    return this.runReview("retry");
  }

  /** `ack`: what Aaru says after a serving or wait choice; null for choices that change the dishes. */
  private async decide(
    message: DecisionMessage,
    decision: ReviewDecision,
    customerText: string,
    resolution: NonNullable<DecisionMessage["resolution"]>,
    ack: string | null,
  ): Promise<void> {
    if (!this.decisionIsLive(message)) return;
    const localId = message.reviewId;
    const review = this.currentReview(localId);
    if (!review) return;
    ui.setState({ savingMessageId: message.id });
    customerSays(customerText);
    try {
      const update = await this.deps.orders.decide(review, decision);
      if (!this.isCurrent(localId)) return;
      this.afterDecision(message, update, resolution, ack);
    } catch (error) {
      if (isAbortError(error) || !this.isCurrent(localId)) return;
      await this.decisionFailed(message, error);
    } finally {
      ui.setState({ savingMessageId: null });
    }
  }

  private afterDecision(message: DecisionMessage, update: ReviewUpdate, resolution: NonNullable<DecisionMessage["resolution"]>, ack: string | null): void {
    const localId = message.reviewId;
    const review = update.review;
    if (update.outcome === "editing" && update.reason === "empty") {
      resolveDecision(message.id, resolution);
      this.emptyOrder();
      return;
    }
    if (!review || !isOpenReview(review)) {
      get().setReviewRequest(null);
      this.reviewFailed(localId, new ApiError({ kind: "http", code: "review_closed", message: "That order review closed. Please try again." }));
      return;
    }
    if (update.outcome === "changed") {
      // The choice was not applied: the order changed elsewhere and was recalculated.
      this.adopt(review);
      say("Your order changed while I was saving that, so I checked it with the kitchen again.");
      push({ kind: "order", role: "assistant", snapshot: reviewSnapshot(review), title: "Updated Order" });
      this.ask(review, localId, "changed");
      return;
    }
    resolveDecision(message.id, resolution);
    this.adopt(review);
    if (ack === null) {
      say("Thanks! I've updated your order and checked it with the kitchen again.");
      push({ kind: "order", role: "assistant", snapshot: reviewSnapshot(review), title: "Updated Order" });
      this.ask(review, localId, "changed");
    } else {
      say(ack);
      this.ask(review, localId, "choice");
    }
  }

  private async decisionFailed(message: DecisionMessage, error: unknown): Promise<void> {
    const localId = message.reviewId;
    if (error instanceof ApiError && isOpenReview(error.review) && (error.code === "review_stale" || error.code === "decision_rejected")) {
      // The server's current review wins; ask again from it.
      this.adopt(error.review);
      say(error.code === "review_stale" ? "Your order was updated in the meantime, so here is the latest version." : `${error.message} Here is your order as it stands now.`);
      push({ kind: "order", role: "assistant", snapshot: reviewSnapshot(error.review), title: "Updated Order" });
      this.ask(error.review, localId, "changed");
      return;
    }
    if (REVIEW_GONE.has(code(error) ?? "")) {
      get().setReviewRequest(null);
      if (code(error) === "review_not_found") {
        // Another tab may have replaced the session; a new one clears this state.
        await this.deps.session.refresh().catch(() => undefined);
        if (!this.isCurrent(localId)) return;
      }
      say("That kitchen check has expired, so let me check your order again.");
      await this.runReview("recheck");
      return;
    }
    say(`I couldn't save that choice. ${reviewFailureText(error)} Please choose again.`);
  }

  // Confirmation

  async confirm(): Promise<void> {
    const s = get();
    if (ui.getState().confirming || s.orderStatus !== "ready_to_confirm" || !s.review) return;
    const localId = s.review.reviewId;
    const review = this.currentReview(localId);
    if (!review || review.status !== "ready_to_confirm") return;

    let pending = s.pendingConfirm;
    if (!pending || pending.reviewId !== review.reviewId || pending.version !== review.version || pending.sessionId !== review.sessionId) {
      pending = { sessionId: review.sessionId, reviewId: review.reviewId, version: review.version, idempotencyKey: this.deps.newKey("confirm") };
    }
    // Stored before sending, so a lost answer or a reload retries with the same key.
    s.setPendingConfirm(pending);
    s.setOrderStatus("confirming");
    ui.setState({ confirming: true });
    try {
      const confirmed = await this.deps.orders.confirm(review, { idempotencyKey: pending.idempotencyKey });
      if (this.isCurrent(localId)) this.placed(confirmed.order, confirmed.review ?? review, review.sessionId);
      // The dishes were edited while the order was being placed: keep the edits, but never lose the order.
      else this.placedMeanwhile(confirmed.order, confirmed.review ?? review, review.sessionId, pending.idempotencyKey);
    } catch (error) {
      if (!this.isCurrent(localId)) return;
      await this.confirmFailed(localId, error);
    } finally {
      ui.setState({ confirming: false });
    }
  }

  private placed(order: PlacedOrderDetails, review: OrderReview, sessionId: string): void {
    const placedOrder = this.placedOrderOf(order, review, sessionId);
    this.deps.sound?.("confirm");
    push({ kind: "outcome", role: "assistant", outcome: "confirmed", placedOrder });
    get().completeOrder(placedOrder);
  }

  private placedMeanwhile(order: PlacedOrderDetails, review: OrderReview, sessionId: string, key: string): void {
    const s = get();
    if (s.serverSessionId !== null && s.serverSessionId !== sessionId) return;
    useRestaurantStore.setState({
      placedOrder: this.placedOrderOf(order, review, sessionId),
      pendingConfirm: s.pendingConfirm?.idempotencyKey === key ? null : s.pendingConfirm,
    });
    showVisitNotice(`Your order #${order.orderId} was placed. The changes you made meanwhile are kept as a new order.`);
  }

  private async confirmFailed(localId: string, error: unknown): Promise<void> {
    const s = get();
    const failure = error instanceof ApiError ? error : null;
    const hours = hoursChange(error);
    if (hours) this.deps.serviceChanged?.();
    if (failure && isOpenReview(failure.review) && (failure.code === "review_changed" || failure.code === "review_stale")) {
      // Nothing was ordered. The new version needs its own confirmation (and key).
      s.setPendingConfirm(null);
      this.adopt(failure.review);
      say(
        hours === "ordering_closed"
          ? "The kitchen stopped taking orders before this reached it, so nothing was placed. Here is your order as it stands; nothing can be confirmed until orders start again."
          : hours === "service_hours_changed"
            ? "The menu changed for the next part of the day before this reached the kitchen, so nothing was placed. Here is the updated summary: please replace or remove what isn't served now, then confirm again."
            : "Your order changed since you saw it, so nothing was placed yet. Here is the updated summary; please confirm again.",
      );
      push({ kind: "order", role: "assistant", snapshot: reviewSnapshot(failure.review), title: "Updated Order" });
      this.ask(failure.review, localId, "changed");
      return;
    }
    if (failure && REVIEW_GONE.has(failure.code)) {
      // The server looks for an order with this key, and one for this review, before
      // anything else: so this review was not placed, and now never will be.
      s.setPendingConfirm(null);
      s.setReviewRequest(null);
      s.setOrderStatus("ready_to_confirm");
      say("That kitchen check had ended before your order could be placed, so it wasn't placed. Let me check your order again.");
      await this.runReview("recheck");
      return;
    }
    if (failure?.code === "order_key_conflict") {
      // The key belongs to another order; it proves nothing about this one. A fresh check settles it.
      s.setPendingConfirm(null);
      s.setReviewRequest(null);
      s.setOrderStatus("ready_to_confirm");
      say("I couldn't place the order with that confirmation. Let me check your order with the kitchen again.");
      await this.runReview("recheck");
      return;
    }
    s.setOrderStatus("ready_to_confirm");
    if (failure?.sessionLost) {
      say("Your visit timed out, so I couldn't place or check the order. Tap “Continue my visit” to carry on; your dishes are kept.");
      return;
    }
    if (failure && (failure.kind === "network" || failure.kind === "timeout")) {
      // The answer was lost: the order may or may not be placed. The same key tells.
      say("I couldn't hear back from the kitchen, so I don't know yet whether your order went through. Tap Confirm Order again to check. It won't be placed twice.");
      return;
    }
    if (failure?.retryable) {
      say(`${failure.message} Your order has not been placed twice; tap Confirm Order to try again.`);
      return;
    }
    s.setPendingConfirm(null);
    say(`I couldn't place the order. ${reviewFailureText(error)}`);
  }

  // Cancellation

  /**
   * Cancels the open review. "Cancelled" is shown only when the server cancelled it,
   * or when it is proven that no order exists for it and none can be placed from it.
   * An uncertain answer changes nothing here.
   */
  async cancel(): Promise<void> {
    if (!this.canCancel()) return;
    const localId = get().review!.reviewId;
    const review = this.currentReview(localId)!;
    ui.setState({ cancelling: true });
    try {
      await this.deps.orders.cancel(review);
      if (this.isCurrent(localId)) this.cancelled();
    } catch (error) {
      if (!this.isCurrent(localId) || isAbortError(error)) return;
      await this.cancelFailed(localId, review, error);
    } finally {
      ui.setState({ cancelling: false });
    }
  }

  private async cancelFailed(localId: string, review: OrderReview, error: unknown): Promise<void> {
    const failure = error instanceof ApiError ? error : null;
    if (failure?.code === "review_closed" && failure.order) {
      // A confirmation won the race: the order is placed and cannot be cancelled.
      say("This order had already been placed, so it can't be cancelled.");
      this.placed(failure.order, failure.review ?? review, review.sessionId);
      return;
    }
    if (failure?.code === "review_stale" && isOpenReview(failure.review)) {
      this.adopt(failure.review);
      say("Your order was updated in the meantime, so nothing was cancelled. Here is the latest version; tap Cancel Order again if you still want to cancel it.");
      push({ kind: "order", role: "assistant", snapshot: reviewSnapshot(failure.review), title: "Updated Order" });
      this.ask(failure.review, localId, "changed");
      return;
    }
    if (failure && (REVIEW_GONE.has(failure.code) || failure.code === "review_stale")) {
      // Closed or gone (a restart loses open reviews): the read-only lookup says whether
      // an order was placed from it. Only a final state without an order counts as cancelled.
      let settled: Settled;
      try {
        settled = await this.lookup(this.refOf(review.reviewId, review.version, review.sessionId));
      } catch (lookupError) {
        if (isAbortError(lookupError)) return;
        say("Your visit timed out, so I couldn't cancel. Tap “Continue my visit” to carry on; your dishes are kept.");
        return;
      }
      if (!this.isCurrent(localId)) return;
      if (settled.kind === "placed") {
        say("This order had already been placed, so it can't be cancelled.");
        this.placed(settled.order, settled.review ?? review, review.sessionId);
        return;
      }
      if (settled.kind === "not_placed") {
        say("That order review had already ended in the kitchen, and no order was placed from it.");
        get().setPendingConfirm(null);
        this.cancelled();
        return;
      }
      say("I couldn't confirm the cancellation with the kitchen. Your order is unchanged here; please try again.");
      return;
    }
    if (failure?.sessionLost) {
      say("Your visit timed out, so I couldn't cancel. Tap “Continue my visit” to carry on; your dishes are kept.");
      return;
    }
    say(`I couldn't cancel just now. ${reviewFailureText(error)} Your order is unchanged here; please try again.`);
  }

  private cancelled(): void {
    this.deps.sound?.("cancel");
    push({ kind: "outcome", role: "assistant", outcome: "cancelled" });
    get().cancelOrder();
  }

  // Lost confirmations and edits

  private refOf(reviewId: string, version: number, sessionId: string): ReviewRef {
    const live = get().liveReview;
    return { sessionId, reviewId, version, requestKey: live?.reviewId === reviewId ? live.requestKey : "unknown" };
  }

  /**
   * Was an order placed from this review? The server's read-only lookup decides; it
   * never confirms anything. `not_placed` only for a final state without an order;
   * an open review or any uncertain answer settles nothing (`unknown`). Throws when
   * the session ended (the visitor must recover first) or on abort.
   */
  private async lookup(ref: ReviewRef, signal?: AbortSignal): Promise<Settled> {
    try {
      const found = await this.deps.orders.lookupReview(ref, { signal });
      if (found.order) return { kind: "placed", order: found.order, review: found.review };
      return FINAL_WITHOUT_ORDER.has(found.state) ? { kind: "not_placed" } : { kind: "unknown" };
    } catch (error) {
      if (isAbortError(error) || (error instanceof ApiError && error.sessionLost)) throw error;
      if (error instanceof ApiError && error.code === "session_changed") {
        // The cookie holds another session (the visit was restarted elsewhere). Switching to
        // it clears everything bound to the old one, which this lookup cannot speak for.
        await this.deps.session.refresh().catch(() => undefined);
      }
      return { kind: "unknown" };
    }
  }

  /**
   * Settles a confirmation whose answer was lost, without placing anything and
   * without confirming again: the server's `edit` decision closes that review, so it
   * either was placed already (the server returns the order) or never will be. When
   * the review is already closed or gone, the read-only lookup decides.
   */
  private async settlePendingConfirmation(signal?: AbortSignal): Promise<Settled> {
    const pending = get().pendingConfirm;
    if (!pending) return { kind: "none" };
    const clear = () => {
      if (get().pendingConfirm?.idempotencyKey === pending.idempotencyKey) get().setPendingConfirm(null);
    };
    const ref = this.refOf(pending.reviewId, pending.version, pending.sessionId);
    let settled: Settled;
    try {
      await this.deps.orders.closeForEdit(ref, { signal });
      settled = { kind: "not_placed" };
    } catch (error) {
      if (isAbortError(error)) throw error;
      if (!(error instanceof ApiError)) return { kind: "unknown" };
      if (error.sessionLost) throw error;
      if (error.code === "session_changed") {
        // It belonged to an earlier session, whose orders are gone with it.
        clear();
        return { kind: "none" };
      }
      if (error.code === "review_closed" && error.order?.reviewId === pending.reviewId) {
        settled = { kind: "placed", order: error.order, review: error.review };
      } else if (error.code === "review_stale" && isOpenReview(error.review)) {
        // Still open at a newer version: never confirmed, and this version never will be.
        settled = { kind: "not_placed" };
      } else if (REVIEW_GONE.has(error.code) || error.code === "review_stale") {
        settled = await this.lookup(ref, signal);
      } else {
        return { kind: "unknown" };
      }
    }
    if (settled.kind === "placed" || settled.kind === "not_placed") clear();
    return settled;
  }

  /** An earlier confirmation turned out to have been placed. The dishes shown now are kept. */
  private earlierOrderFound(order: PlacedOrderDetails, review: OrderReview | null, localId: string): void {
    const s = get();
    const sessionId = s.serverSessionId ?? review?.sessionId ?? "";
    const placedOrder = this.placedOrderOf(order, review, sessionId);
    useRestaurantStore.setState({ placedOrder });
    if (this.isCurrent(localId)) useRestaurantStore.setState({ review: null, orderStatus: "draft" });
    this.deps.sound?.("confirm");
    say(`Your earlier confirmation went through: order #${order.orderId} is with the kitchen.`);
    push({ kind: "outcome", role: "assistant", outcome: "confirmed", placedOrder });
    if (get().cart.length > 0) {
      say("The dishes you have now are not part of it. Would you like me to check them with the kitchen as a new order?", [
        { type: "review_order", label: "Check as a new order" },
      ]);
    }
  }

  /**
   * "Edit order": the open review is closed on the server (its `edit` decision), so no
   * confirmation of it can place an order later. The dishes and the conversation stay.
   */
  async editOrder(): Promise<void> {
    if (ui.getState().confirming) return;
    this.abort();
    const s = get();
    const review = s.liveReview;
    const open = isOpenReview(review) ? review : null;
    useRestaurantStore.setState({ liveReview: null, review: null, reviewRequest: null, orderStatus: "draft" });
    try {
      const pending = s.pendingConfirm;
      const settled = await this.settlePendingConfirmation();
      if (settled.kind === "placed") {
        useRestaurantStore.setState({ placedOrder: this.placedOrderOf(settled.order, settled.review, pending?.sessionId ?? "") });
        showVisitNotice(`Your earlier confirmation went through: order #${settled.order.orderId} is with the kitchen. The dishes you have now would be a new order.`);
        return;
      }
      if (open && open.reviewId !== pending?.reviewId) {
        await this.deps.orders.closeForEdit(this.refOf(open.reviewId, open.version, open.sessionId));
      }
    } catch (error) {
      if (error instanceof ApiError && error.code === "review_closed" && error.order) {
        useRestaurantStore.setState({ placedOrder: this.placedOrderOf(error.order, error.review, open?.sessionId ?? "") });
        showVisitNotice(`Order #${error.order.orderId} had already been placed. The dishes you have now would be a new order.`);
      }
      // Otherwise the review stays open on the server; the next review replaces it.
    }
  }

  private placedOrderOf(order: PlacedOrderDetails, review: OrderReview | null, sessionId: string): PlacedOrder {
    const notes = review ? servingNotes(review) : [];
    return {
      orderId: order.orderId,
      snapshot: placedSnapshot(order, review),
      estimatedMinutes: order.estimatedMinutes,
      servingNotes: notes,
      servingNote: notes.length > 0 ? notes.map((note) => note.text).join(" · ") : undefined,
      placedAt: order.placedAt,
      simulated: order.simulated,
      sessionId,
    };
  }

  getOrderStatus(orderId: string): Promise<LiveOrderStatus> {
    return this.deps.orders.getOrderStatus(orderId);
  }
}
