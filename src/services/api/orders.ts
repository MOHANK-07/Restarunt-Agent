/**
 * Real order adapter for `/api/orders`.
 *
 * - `review` streams the backend's review over SSE (`fetch` + POST) and ends
 *   with exactly one `result`. A dropped stream or timeout is retryable with the
 *   same request key, which returns the same review without new work.
 * - Decisions, confirmation and cancellation name the review version the guest
 *   saw. Confirmation uses one idempotency key per review version, kept for
 *   retries, so a retry can never order twice.
 * - Requests carry dish IDs, serving counts, the note and review IDs only. No
 *   price, total, time or serving note is ever sent.
 * - Work for a review of another session (after expiry, reset or recovery) is
 *   refused in the browser before anything is sent.
 */
import type {
  ApplyDecisionsOptions,
  ApplyDecisionsResult,
  ConfirmOptions,
  OrderReviewService,
  RequestOptions,
  ReviewOptions,
} from "@/services/contracts";
import type { CartItem, OrderDraft, OrderSnapshot } from "@/types/order";
import type {
  CancelledReview,
  ConfirmedOrder,
  LiveOrderStatus,
  OrderReview,
  ReviewDecision,
  ReviewLookup,
  ReviewStreamEvent,
  ReviewUpdate,
} from "@/types/orderReview";
import { isGuestCount, isTableId } from "@/types/restaurant";
import { orderFingerprint } from "@/utils/cartCalculations";
import { DecodeError, integer, isRecord, literal, object, record, string, type Decoder } from "./decode";
import { ApiError, isAbortError, localError, SAFE_MESSAGES } from "./errors";
import { errorFromBody, translateFailure, type HttpClient, type OpenedResponse } from "./http";
import { isRequestKey, type KeyFactory } from "./keys";
import type { SessionManager } from "./session";
import { readEventStream, type SseEvent } from "./sse";
import { cancelledReview, confirmedOrder, liveOrderStatus, orderErrorExtras, reviewLookup, reviewUpdate } from "./wireOrders";

/** A review by its IDs and the version the guest saw (enough to close or check it). */
export interface ReviewRef {
  sessionId: string;
  reviewId: string;
  version: number;
  requestKey: string;
}

export interface OrderTimeouts {
  requestMs: number;
  /** Until the review stream's headers arrive. */
  streamConnectMs: number;
  /** Longest silence between two stream chunks. */
  streamIdleMs: number;
}

export const MAX_ORDER_LINES = 36;
export const MAX_SERVINGS = 20;
export const MAX_NOTE_CHARS = 300;
const FOOD_ID = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const ORDER_ID = /^BR[0-9A-F]{10}$/;
const REVIEW_ID = /^[0-9a-f]{32}$/;
// Control and format characters the backend refuses (whitespace is allowed).
const FORBIDDEN_NOTE_CHAR = /(?![\t\n\v\f\r\u001c-\u001f\u0085])[\p{Cc}\p{Cf}\p{Co}\p{Cs}]/u;

const OPEN_STATUSES = new Set(["awaiting_customer", "ready_to_confirm"]);
const REVIEW_GONE = new Set<string>(["review_not_found", "review_expired", "review_closed"]);

function invalid(message: string): ApiError {
  return localError("invalid_request", message);
}

/** Dish IDs and whole servings only, as the backend accepts them. */
export function validateOrderItems(items: readonly CartItem[]): CartItem[] {
  if (!Array.isArray(items) || items.length === 0) throw invalid("Your order is empty. Add a dish first.");
  if (items.length > MAX_ORDER_LINES) throw invalid(`An order can hold at most ${MAX_ORDER_LINES} dishes.`);
  const seen = new Set<string>();
  return items.map((item) => {
    if (typeof item.foodId !== "string" || item.foodId.length > 64 || !FOOD_ID.test(item.foodId)) {
      throw invalid("A dish in your order is not on the menu.");
    }
    if (seen.has(item.foodId)) throw invalid("Each dish may appear only once.");
    seen.add(item.foodId);
    if (!Number.isInteger(item.quantity) || item.quantity < 1 || item.quantity > MAX_SERVINGS) {
      throw invalid(`Each dish needs 1 to ${MAX_SERVINGS} servings.`);
    }
    return { foodId: item.foodId, quantity: item.quantity };
  });
}

/** The note exactly as typed; refused (never silently changed) if the backend would refuse it. */
export function validateNote(note: string): string {
  if (typeof note !== "string") throw invalid("Kitchen notes must be text.");
  if (Array.from(note).length > MAX_NOTE_CHARS) throw invalid(`Kitchen notes can be at most ${MAX_NOTE_CHARS} characters.`);
  if (FORBIDDEN_NOTE_CHAR.test(note)) throw invalid("Kitchen notes cannot contain hidden or control characters.");
  return note;
}

const isOpen = (review: OrderReview) => OPEN_STATUSES.has(review.status);

/** Why the review does not accept `decision` now, or null when it does. */
export function decisionProblem(review: OrderReview, decision: ReviewDecision): string | null {
  if (!isOpen(review)) return "This order review is closed.";
  if (!review.actions.includes(decision.kind)) return "That choice is not available for this order.";
  if (decision.kind === "continue") {
    return review.options.some((option) => option.kind === "continue") ? null : "There is no longer wait to accept.";
  }
  if (decision.kind === "edit") return null;
  const line = review.lines.find((candidate) => candidate.foodId === decision.foodId);
  if (!line) return "That dish is not in this order.";
  switch (decision.kind) {
    case "serve":
      return line.options.some((option) => option.kind === decision.mode) ? null : "That serving choice is not offered.";
    case "reduce":
    case "remove":
      return line.options.some((option) => option.kind === decision.kind) ? null : "That choice is not offered for this dish.";
    case "replace": {
      const offered = line.options.find((option) => option.kind === "replace");
      return offered?.kind === "replace" && offered.replacements.some((dish) => dish.foodId === decision.replacementId)
        ? null
        : "That replacement is not offered.";
    }
  }
}

/** Only the fields the backend accepts, whatever else the object carries. */
function wireDecision(decision: ReviewDecision): Record<string, string> {
  switch (decision.kind) {
    case "serve":
      return { kind: "serve", foodId: decision.foodId, mode: decision.mode };
    case "reduce":
      return { kind: "reduce", foodId: decision.foodId };
    case "replace":
      return { kind: "replace", foodId: decision.foodId, replacementId: decision.replacementId };
    case "remove":
      return { kind: "remove", foodId: decision.foodId };
    case "continue":
      return { kind: "continue" };
    case "edit":
      return { kind: "edit" };
  }
}

/**
 * Line changes first, then serving choices, then accepting a longer wait: the
 * backend keeps a serving choice or an accepted wait only while a later
 * recalculation offers the same one, so this order preserves them.
 */
const DECISION_ORDER: Record<ReviewDecision["kind"], number> = {
  remove: 0,
  replace: 0,
  reduce: 0,
  serve: 1,
  continue: 2,
  edit: 3,
};

/** The authoritative review as the UI's `OrderSnapshot` (server prices and totals). */
export function reviewToSnapshot(review: OrderReview): OrderSnapshot {
  return {
    tableId: review.tableId,
    guestCount: review.guestCount,
    lines: review.lines.map((line) => ({
      foodId: line.foodId,
      name: line.name,
      thumbnail: line.thumbnail,
      foodType: line.foodType,
      unitPrice: line.unitPrice,
      quantity: line.quantity,
      subtotal: line.subtotal,
      servingUnit: line.servingUnit,
      piecesPerServing: line.piecesPerServing,
    })),
    totalItems: review.totalServings,
    total: review.total,
    specialInstructions: review.specialInstructions,
    fingerprint: orderFingerprint(review.tableId, review.guestCount, reviewItems(review)),
  };
}

/** The review's dishes and servings, to bring the cart in line after a decision. */
export function reviewItems(review: OrderReview): CartItem[] {
  return review.lines.map((line) => ({ foodId: line.foodId, quantity: line.quantity }));
}

const stepId = literal("review", "availability", "kitchen", "timing");

const stepStarted = object({ type: literal("step_started"), step: object({ id: stepId, label: string }) });

const detailValue: Decoder<string | number | boolean | null> = (input, path) => {
  if (input === null || typeof input === "string" || typeof input === "boolean") return input;
  if (typeof input === "number" && Number.isFinite(input)) return input;
  throw new DecodeError(path, "primitive");
};

const stepCompleted = object({
  type: literal("step_completed"),
  stepId,
  detail: (input: unknown, path: string) => (input === undefined || input === null ? {} : record(detailValue, 50)(input, path)),
});

export class ApiOrderService implements OrderReviewService {
  private currentReviewKey: { fingerprint: string; key: string } | null = null;
  private readonly confirmKeys = new Map<string, string>();

  constructor(
    private readonly http: HttpClient,
    private readonly session: SessionManager,
    private readonly timeouts: OrderTimeouts,
    private readonly newKey: KeyFactory,
  ) {}

  /**
   * Streams the review of `order`. Ensures the session first (reusing it,
   * syncing table and guests). Throws `ApiError` (or `AbortError`).
   */
  async *review(order: OrderDraft, options: ReviewOptions = {}): AsyncGenerator<ReviewStreamEvent> {
    if (!isTableId(order.tableId)) throw invalid("Please choose your table first.");
    if (!isGuestCount(order.guestCount)) throw invalid("Please choose how many guests are at the table.");
    const items = validateOrderItems(order.items);
    const note = validateNote(order.specialInstructions);
    const session = await this.session.ensure({ tableId: order.tableId, guestCount: order.guestCount }, { signal: options.signal });
    const generation = this.session.currentGeneration;
    const fingerprint = JSON.stringify([session.sessionId, order.tableId, order.guestCount, items.map((item) => [item.foodId, item.quantity]), note]);
    const requestKey = options.requestKey ?? this.reviewKeyFor(fingerprint);
    if (!isRequestKey(requestKey)) throw invalid("The review request key is not valid.");
    const extras = orderErrorExtras(session.sessionId, requestKey);

    let opened: OpenedResponse;
    try {
      opened = await this.http.open({
        method: "POST",
        path: "/orders/review",
        body: { requestKey, items, specialInstructions: note, tableId: order.tableId, guestCount: order.guestCount },
        accept: "text/event-stream",
        okStatuses: [200, 201],
        timeoutMs: this.timeouts.streamConnectMs,
        signal: options.signal,
        requestKey,
        errorExtras: extras,
      });
    } catch (error) {
      this.afterFailure(error, requestKey, generation);
      throw error;
    }

    const { response, deadline } = opened;
    try {
      const contentType = response.headers.get("content-type") ?? "";
      if (/\bjson\b/i.test(contentType)) {
        // A JSON envelope (a proxy may drop the Accept header): the result alone.
        let raw: unknown;
        try {
          raw = JSON.parse(await response.text());
        } catch (error) {
          if (error instanceof SyntaxError) throw this.protocolError(requestKey);
          throw error;
        }
        const result = this.toResult(raw, session.sessionId, requestKey);
        deadline.clear();
        this.afterResult(result);
        yield result;
        return;
      }
      if (!/^text\/event-stream\b/i.test(contentType.trim()) || !response.body) throw this.protocolError(requestKey);

      deadline.restart(this.timeouts.streamIdleMs);
      const events = readEventStream(response.body, {
        signal: deadline.signal,
        onChunk: () => deadline.restart(this.timeouts.streamIdleMs),
      });
      for await (const event of events) {
        const parsed = this.parseEvent(event, session.sessionId, requestKey, extras);
        if (!parsed) continue;
        if (parsed.type === "result") {
          // Exactly one result: stop reading; anything after it is ignored.
          deadline.clear();
          this.afterResult(parsed);
          yield parsed;
          return;
        }
        // The consumer's own pace does not count as stream silence.
        deadline.restart(0);
        yield parsed;
        deadline.restart(this.timeouts.streamIdleMs);
      }
      throw new ApiError({ kind: "network", code: "stream_interrupted", message: SAFE_MESSAGES.stream, retryable: true, requestKey });
    } catch (error) {
      const failure = translateFailure(error, deadline, requestKey);
      this.afterFailure(failure, requestKey, generation);
      throw failure;
    } finally {
      deadline.clear();
    }
  }

  /** Answers one open question at the version the guest saw. */
  async decide(review: OrderReview, decision: ReviewDecision, options: RequestOptions = {}): Promise<ReviewUpdate> {
    await this.ensureSession(review, options);
    const problem = decisionProblem(review, decision);
    if (problem) throw localError("decision_not_offered", problem, { review });
    try {
      const { data } = await this.session.run(() =>
        this.http.json({
          method: "POST",
          path: "/orders/decision",
          body: { reviewId: review.reviewId, version: review.version, decision: wireDecision(decision) },
          okStatuses: [200],
          decode: reviewUpdate(review.sessionId, review.requestKey),
          timeoutMs: this.timeouts.requestMs,
          signal: options.signal,
          errorExtras: orderErrorExtras(review.sessionId, review.requestKey),
        }),
        { signal: options.signal },
      );
      this.afterResult(data);
      return data;
    } catch (error) {
      this.afterReviewError(error, review.requestKey);
      throw error;
    }
  }

  /**
   * Applies several choices (one per open question) one after another, each at
   * the newest version. Stops at the first failure or when the order changed
   * underneath; choices the newest review no longer offers are skipped.
   */
  async applyDecisions(
    review: OrderReview,
    decisions: readonly ReviewDecision[],
    options: ApplyDecisionsOptions = {},
  ): Promise<ApplyDecisionsResult> {
    if (decisions.some((decision) => decision.kind === "edit")) {
      throw invalid("Editing closes the review; send it on its own with decide().");
    }
    const ordered = decisions
      .map((decision, index) => ({ decision, index }))
      .sort((a, b) => DECISION_ORDER[a.decision.kind] - DECISION_ORDER[b.decision.kind] || a.index - b.index)
      .map(({ decision }) => decision);
    let current = review;
    const applied: ReviewDecision[] = [];
    const skipped: ReviewDecision[] = [];
    let last: ReviewUpdate | null = null;
    for (let index = 0; index < ordered.length; index++) {
      const decision = ordered[index];
      if (decisionProblem(current, decision)) {
        skipped.push(decision);
        continue;
      }
      try {
        last = await this.decide(current, decision, options);
      } catch (error) {
        if (isAbortError(error)) throw error;
        const failure = error instanceof ApiError ? error : invalid("That choice could not be applied.");
        return { review: failure.review ?? current, last, applied, skipped, remaining: ordered.slice(index), error: failure };
      }
      if (last.review) current = last.review;
      if (last.outcome !== "applied" || !last.review || !isOpen(last.review)) {
        // The order changed elsewhere, or the review closed: the guest must look again.
        return { review: current, last, applied, skipped, remaining: ordered.slice(index), error: null };
      }
      applied.push(decision);
    }
    return { review: current, last, applied, skipped, remaining: [], error: null };
  }

  /** The idempotency key for confirming this review version (stable across retries). */
  confirmationKey(review: OrderReview): string {
    const slot = `${review.reviewId}:${review.version}`;
    let key = this.confirmKeys.get(slot);
    if (!key) {
      key = this.newKey("confirm");
      this.confirmKeys.set(slot, key);
    }
    return key;
  }

  /** Places the reviewed version: the guest's explicit confirmation. */
  async confirm(review: OrderReview, options: ConfirmOptions = {}): Promise<ConfirmedOrder> {
    await this.ensureSession(review, options);
    if (review.status !== "ready_to_confirm" || !review.actions.includes("confirm")) {
      throw localError("review_not_ready", "Please answer the open questions before placing the order.", { review });
    }
    const slot = `${review.reviewId}:${review.version}`;
    const idempotencyKey = options.idempotencyKey ?? this.confirmationKey(review);
    if (!isRequestKey(idempotencyKey)) throw invalid("The confirmation key is not valid.");
    this.confirmKeys.set(slot, idempotencyKey);
    try {
      const { data } = await this.session.run(() =>
        this.http.json({
          method: "POST",
          path: "/orders/confirm",
          body: { reviewId: review.reviewId, version: review.version, idempotencyKey },
          okStatuses: [200, 201],
          decode: confirmedOrder(review.sessionId, review.requestKey),
          timeoutMs: this.timeouts.requestMs,
          signal: options.signal,
          requestKey: idempotencyKey,
          errorExtras: orderErrorExtras(review.sessionId, review.requestKey),
        }),
        { signal: options.signal },
      );
      this.confirmKeys.delete(slot);
      this.retireReviewKey(review.requestKey);
      return data;
    } catch (error) {
      if (error instanceof ApiError && error.code === "review_closed" && error.order?.reviewId === review.reviewId) {
        // Already placed (another tab, or a retry after a lost key): report that order.
        this.confirmKeys.delete(slot);
        this.retireReviewKey(review.requestKey);
        const order = error.order;
        return { orderId: order.orderId, placedAt: order.placedAt, simulated: true, replayed: true, order, review: error.review };
      }
      // A refused confirmation (changed review, key conflict, ...) needs a new decision and key.
      if (error instanceof ApiError && error.kind === "http" && !error.retryable) this.confirmKeys.delete(slot);
      this.afterReviewError(error, review.requestKey);
      throw error;
    }
  }

  /** Cancels the review at the version the guest saw. Never touches stock. */
  async cancel(review: OrderReview, options: RequestOptions = {}): Promise<CancelledReview> {
    await this.ensureSession(review, options);
    try {
      const { data } = await this.session.run(() =>
        this.http.json({
          method: "POST",
          path: "/orders/cancel",
          body: { reviewId: review.reviewId, version: review.version },
          okStatuses: [200],
          decode: cancelledReview(review.sessionId, review.requestKey),
          timeoutMs: this.timeouts.requestMs,
          signal: options.signal,
          errorExtras: orderErrorExtras(review.sessionId, review.requestKey),
        }),
        { signal: options.signal },
      );
      this.retireReviewKey(review.requestKey);
      return data;
    } catch (error) {
      this.afterReviewError(error, review.requestKey);
      throw error;
    }
  }

  /**
   * Closes a review for editing (the server's `edit` decision), by its IDs and the
   * version the guest saw. Never places or deducts anything. After it, the review
   * cannot be confirmed: a confirmation sent earlier either placed the order already
   * (409 `review_closed` with the order) or never will.
   */
  async closeForEdit(ref: ReviewRef, options: RequestOptions = {}): Promise<ReviewUpdate> {
    await this.session.ensure(undefined, { signal: options.signal });
    this.session.assertCurrent(ref.sessionId);
    const { data } = await this.session.run(
      () =>
        this.http.json({
          method: "POST",
          path: "/orders/decision",
          body: { reviewId: ref.reviewId, version: ref.version, decision: { kind: "edit" } },
          okStatuses: [200],
          decode: reviewUpdate(ref.sessionId, ref.requestKey),
          timeoutMs: this.timeouts.requestMs,
          signal: options.signal,
          errorExtras: orderErrorExtras(ref.sessionId, ref.requestKey),
        }),
      { signal: options.signal },
    );
    this.retireReviewKey(ref.requestKey);
    return data;
  }

  /**
   * What became of a review (`GET /orders/reviews/{id}`). Read-only: it never
   * confirms anything and sends no idempotency key, so it is the way to settle a
   * confirmation whose answer was lost. An answer from another session than the
   * review's is refused (`session_changed`): it would say nothing about this review.
   */
  async lookupReview(ref: ReviewRef, options: RequestOptions = {}): Promise<ReviewLookup> {
    if (!REVIEW_ID.test(ref.reviewId)) throw invalid("That order review is not valid.");
    await this.session.ensure(undefined, { signal: options.signal });
    this.session.assertCurrent(ref.sessionId);
    const { data } = await this.session.run(
      () =>
        this.http.json({
          method: "GET",
          path: `/orders/reviews/${encodeURIComponent(ref.reviewId)}`,
          okStatuses: [200],
          decode: reviewLookup(ref.sessionId, ref.requestKey),
          timeoutMs: this.timeouts.requestMs,
          signal: options.signal,
        }),
      { signal: options.signal },
    );
    if (data.sessionId !== ref.sessionId) throw localError("session_changed", SAFE_MESSAGES.sessionChanged);
    if (data.reviewId !== ref.reviewId) throw this.protocolError(ref.requestKey);
    return data;
  }

  /** A placed order of this session and its simulated kitchen stage. */
  async getOrderStatus(orderId: string, options: RequestOptions = {}): Promise<LiveOrderStatus> {
    if (!ORDER_ID.test(orderId)) throw invalid("That order number is not valid.");
    const { data } = await this.session.run(() =>
      this.http.json({
        method: "GET",
        path: `/orders/${encodeURIComponent(orderId)}`,
        okStatuses: [200],
        decode: liveOrderStatus,
        timeoutMs: this.timeouts.requestMs,
        signal: options.signal,
      }),
      { signal: options.signal },
    );
    return data;
  }

  /**
   * The session must be the review's. After a reload the session is first
   * resumed from the cookie; a different (new) session refuses the work.
   */
  private async ensureSession(review: OrderReview, options: RequestOptions): Promise<void> {
    await this.session.ensure(undefined, { signal: options.signal });
    this.session.assertCurrent(review.sessionId);
  }

  private reviewKeyFor(fingerprint: string): string {
    if (this.currentReviewKey?.fingerprint !== fingerprint) {
      this.currentReviewKey = { fingerprint, key: this.newKey("review") };
    }
    return this.currentReviewKey.key;
  }

  private retireReviewKey(key: string): void {
    if (this.currentReviewKey?.key === key) this.currentReviewKey = null;
  }

  /** A closed review must not be replayed by the next review of the same order. */
  private afterResult(update: ReviewUpdate & { requestKey?: string }): void {
    const review = update.review;
    if (!review) {
      if (update.requestKey) this.retireReviewKey(update.requestKey);
      return;
    }
    if (!isOpen(review)) this.retireReviewKey(review.requestKey);
  }

  /** A failed review request keeps its key only where resending it is the recovery (network, timeout, busy). */
  private afterFailure(error: unknown, requestKey: string, generation: number): void {
    this.session.noteFailure(error, generation);
    if (error instanceof ApiError && error.kind === "http" && !error.retryable) this.retireReviewKey(requestKey);
  }

  /** After a decision, confirmation or cancellation: forget the key of a review that is gone. */
  private afterReviewError(error: unknown, requestKey: string): void {
    if (error instanceof ApiError && REVIEW_GONE.has(error.code)) this.retireReviewKey(requestKey);
  }

  private protocolError(requestKey: string): ApiError {
    return new ApiError({ kind: "protocol", code: "invalid_response", message: SAFE_MESSAGES.protocol, requestKey });
  }

  private toResult(raw: unknown, sessionId: string, requestKey: string): ReviewStreamEvent & { type: "result" } {
    try {
      return { type: "result", requestKey, ...reviewUpdate(sessionId, requestKey)(raw, "result") };
    } catch (error) {
      if (error instanceof DecodeError) throw this.protocolError(requestKey);
      throw error;
    }
  }

  private parseEvent(
    event: SseEvent,
    sessionId: string,
    requestKey: string,
    extras: ReturnType<typeof orderErrorExtras>,
  ): ReviewStreamEvent | null {
    if (event.event !== "step_started" && event.event !== "step_completed" && event.event !== "result") return null;
    let data: unknown;
    try {
      data = JSON.parse(event.data);
    } catch {
      throw this.protocolError(requestKey);
    }
    try {
      if (event.event === "step_started") {
        return { type: "step_started", step: stepStarted(data, "event").step };
      }
      if (event.event === "step_completed") {
        const value = stepCompleted(data, "event");
        return { type: "step_completed", stepId: value.stepId, detail: value.detail };
      }
    } catch (error) {
      if (error instanceof DecodeError) throw this.protocolError(requestKey);
      throw error;
    }
    if (isRecord(data) && isRecord(data.error)) {
      // A failure after streaming began: the status and error body JSON would have had.
      let status = 500;
      try {
        status = integer(400, 599)(data.status, "status");
      } catch {
        // keep 500
      }
      throw errorFromBody(data, status, { requestId: null, retryAfterSeconds: null }, requestKey, extras);
    }
    return this.toResult(data, sessionId, requestKey);
  }
}
