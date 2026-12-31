/**
 * Decoders from the backend's order JSON (paise, ISO times) to the
 * server-authoritative domain types in `@/types/orderReview`.
 */
import { TABLE_IDS, type GuestCount } from "@/types/restaurant";
import type {
  CancelledReview,
  ConfirmedOrder,
  LiveKitchenResult,
  LiveOrderStatus,
  OrderReview,
  OrderStatusSummary,
  PlacedOrderDetails,
  ReviewLine,
  ReviewLineOption,
  ReviewLookup,
  ReviewReplacement,
  ReviewUpdate,
} from "@/types/orderReview";
import {
  array,
  boolean,
  count,
  DecodeError,
  integer,
  isRecord,
  literal,
  map,
  nullable,
  object,
  optionalNullable,
  string,
  tagged,
  type Decoder,
} from "./decode";
import { rupeesFromPaise, timestamp } from "./convert";
import { dishHours } from "./serviceHours";
import type { ErrorExtras } from "./wireErrors";

export const foodType = literal("veg", "non-veg");
export const tableId = literal(...TABLE_IDS);
export const guestCount: Decoder<GuestCount> = literal(1, 2, 3, 4);
export const pieceName = object({ one: string, many: string });

const currencyCheck = object({ currency: literal("INR") });

/** Also requires `currency: "INR"` (amounts are paise of rupees). */
export function inr<T>(decoder: Decoder<T>): Decoder<T> {
  return (input, path) => {
    currencyCheck(input, path);
    return decoder(input, path);
  };
}
const minutes = integer(0, 100_000);
const lineStatus = literal("available", "partially_ready", "insufficient", "sold_out", "temporarily_unavailable");
const servingMode = literal("standard", "split", "together");

/** The wire field `pricePaise` becomes `price` (rupees). */
const replacement: Decoder<ReviewReplacement> = map(
  object({
    foodId: string,
    name: string,
    thumbnail: string,
    foodType,
    pricePaise: rupeesFromPaise,
    quantity: count,
    status: lineStatus,
    minutes,
    sameCategory: boolean,
    sharedTags: array(string, 50),
  }),
  ({ pricePaise, ...dish }) => ({ ...dish, price: pricePaise }),
);

const lineOption: Decoder<ReviewLineOption> = tagged("kind", {
  split: object({ kind: literal("split"), nowPieces: count, nowMinutes: minutes, laterPieces: count, laterMinutes: minutes }),
  together: object({ kind: literal("together"), minutes }),
  reduce: object({ kind: literal("reduce"), quantity: integer(1, 1000) }),
  replace: object({ kind: literal("replace"), replacements: array(replacement, 20) }),
  remove: object({ kind: literal("remove") }),
});

const reviewLine: Decoder<ReviewLine> = map(
  object({
    foodId: string,
    name: string,
    thumbnail: string,
    foodType,
    servingUnit: string,
    piecesPerServing: integer(1),
    pieceName,
    quantity: integer(1),
    pieces: count,
    unitPricePaise: rupeesFromPaise,
    subtotalPaise: rupeesFromPaise,
    status: lineStatus,
    fromReadyPieces: count,
    freshPieces: count,
    shortagePieces: count,
    uncoveredPieces: count,
    maxQuantity: count,
    readyQuantity: count,
    readyMinutes: nullable(minutes),
    freshMinutes: nullable(minutes),
    minutes: nullable(minutes),
    serving: nullable(servingMode),
    options: array(lineOption, 10),
    unavailableReason: optionalNullable(literal("outside_service_hours")),
    serviceHours: optionalNullable(dishHours),
  }),
  ({ unitPricePaise, subtotalPaise, ...line }) => ({ ...line, unitPrice: unitPricePaise, subtotal: subtotalPaise }),
);

export type ReviewData = Omit<OrderReview, "sessionId" | "requestKey">;

const reviewBody: Decoder<ReviewData> = map(
  object({
    reviewId: string,
    version: integer(1),
    status: literal("awaiting_customer", "ready_to_confirm", "confirmed", "cancelled", "editing"),
    tableId,
    guestCount,
    draftRevision: count,
    specialInstructions: string,
    outcome: literal("available", "partial", "unavailable", "busy"),
    lines: array(reviewLine, 100),
    totalServings: count,
    totalPaise: rupeesFromPaise,
    estimatedMinutes: nullable(minutes),
    normalMinutes: nullable(minutes),
    busy: boolean,
    busyAccepted: boolean,
    options: array(object({ kind: literal("continue"), minutes, normalMinutes: minutes }), 5),
    pending: array(object({ kind: literal("serving", "unavailable", "busy"), foodId: nullable(string) }), 100),
    actions: array(literal("serve", "reduce", "replace", "remove", "continue", "edit", "cancel", "confirm"), 20),
    simulated: literal(true),
  }),
  ({ totalPaise, ...review }) => ({ ...review, total: totalPaise }),
);

export const reviewData: Decoder<ReviewData> = inr(reviewBody);

/** Attaches the session and request key the review was obtained with. */
export function stampReview(data: ReviewData, sessionId: string, requestKey: string): OrderReview {
  return { ...data, sessionId, requestKey };
}

const soldOutReplacement = (input: unknown, path: string) => {
  const value = object({ foodId: string, name: string, pricePaise: rupeesFromPaise, thumbnail: string, foodType })(input, path);
  return { foodId: value.foodId, name: value.name, price: value.pricePaise, thumbnail: value.thumbnail, foodType: value.foodType };
};

const kitchenWire = object({
  outcome: literal("available", "partial", "sold_out", "busy", "error"),
  estimatedMinutes: optionalNullable(minutes),
  normalMinutes: optionalNullable(minutes),
  partial: optionalNullable(
    object({
      foodId: string,
      itemName: string,
      pieceName,
      orderedPieces: count,
      readyPieces: count,
      freshBatchMinutes: minutes,
    }),
  ),
  soldOut: optionalNullable(
    object({ foodId: string, itemName: string, quantity: count, replacements: array(soldOutReplacement, 20) }),
  ),
});

export const kitchenResult: Decoder<LiveKitchenResult> = (input, path) => {
  const wire = kitchenWire(input, path);
  const required = (value: number | null, field: string) => {
    if (value === null) throw new DecodeError(`${path}.${field}`, "minutes");
    return value;
  };
  switch (wire.outcome) {
    case "available":
      return { outcome: "available", estimatedMinutes: required(wire.estimatedMinutes, "estimatedMinutes") };
    case "partial":
      if (!wire.partial) throw new DecodeError(`${path}.partial`, "object");
      return { outcome: "partial", estimatedMinutes: required(wire.estimatedMinutes, "estimatedMinutes"), partial: wire.partial };
    case "sold_out":
      if (!wire.soldOut) throw new DecodeError(`${path}.soldOut`, "object");
      return { outcome: "sold_out", estimatedMinutes: wire.estimatedMinutes, soldOut: wire.soldOut };
    case "busy":
      return {
        outcome: "busy",
        estimatedMinutes: required(wire.estimatedMinutes, "estimatedMinutes"),
        normalMinutes: required(wire.normalMinutes, "normalMinutes"),
      };
    default:
      // Failures arrive as error responses or SSE error results, never inside a review.
      throw new DecodeError(`${path}.outcome`, "a review outcome");
  }
};

const updateOutcome = literal("started", "replayed", "applied", "changed", "editing", "failed", "cancelled", "confirmed");

const envelopeWire = object({
  outcome: updateOutcome,
  reason: optionalNullable(string),
  replayed: boolean,
  review: nullable(reviewData),
  result: optionalNullable(kitchenResult),
});

/** A review or decision envelope, with the review stamped for this session. */
export function reviewUpdate(sessionId: string, requestKey: string): Decoder<ReviewUpdate> {
  return (input, path) => {
    const wire = envelopeWire(input, path);
    return {
      outcome: wire.outcome,
      reason: wire.reason,
      replayed: wire.replayed,
      review: wire.review ? stampReview(wire.review, sessionId, requestKey) : null,
      kitchen: wire.result,
    };
  };
}

const placedBody: Decoder<PlacedOrderDetails> = map(
  object({
    orderId: string,
    reviewId: string,
    reviewVersion: integer(1),
    tableId,
    guestCount,
    lines: array(
      map(
        object({
          foodId: string,
          name: string,
          quantity: integer(1),
          pieces: count,
          unitPricePaise: rupeesFromPaise,
          subtotalPaise: rupeesFromPaise,
          fromReadyPieces: count,
          freshPieces: count,
          serving: servingMode,
          readyMinutes: nullable(minutes),
          minutes,
        }),
        ({ unitPricePaise, subtotalPaise, ...line }) => ({ ...line, unitPrice: unitPricePaise, subtotal: subtotalPaise }),
      ),
      100,
    ),
    totalServings: count,
    totalPaise: rupeesFromPaise,
    estimatedMinutes: minutes,
    specialInstructions: string,
    placedAt: timestamp,
    simulated: literal(true),
  }),
  ({ totalPaise, ...order }) => ({ ...order, total: totalPaise }),
);

export const placedOrder: Decoder<PlacedOrderDetails> = inr(placedBody);

export function confirmedOrder(sessionId: string, requestKey: string): Decoder<ConfirmedOrder> {
  return map(
    object({
      orderId: string,
      placedAt: timestamp,
      simulated: literal(true),
      replayed: boolean,
      order: placedOrder,
      review: nullable(reviewData),
    }),
    (wire) => ({ ...wire, review: wire.review ? stampReview(wire.review, sessionId, requestKey) : null }),
  );
}

export function cancelledReview(sessionId: string, requestKey: string): Decoder<CancelledReview> {
  return map(
    object({ cancelled: literal(true), replayed: boolean, review: nullable(reviewData) }),
    (wire) => ({ ...wire, review: wire.review ? stampReview(wire.review, sessionId, requestKey) : null }),
  );
}

const stage = literal("received", "preparing", "almost_ready", "ready");

export const orderStatusSummary: Decoder<OrderStatusSummary> = map(
  object({
    orderId: string,
    stage,
    minutesRemaining: minutes,
    estimatedMinutes: minutes,
    placedAt: timestamp,
    totalServings: count,
    totalPaise: rupeesFromPaise,
    simulated: literal(true),
  }),
  ({ totalPaise, ...status }) => ({ ...status, total: totalPaise }),
);

export const liveOrderStatus: Decoder<LiveOrderStatus> = (input, path) => ({
  ...orderStatusSummary(input, path),
  order: object({ order: placedOrder })(input, path).order,
});

/** A review lookup; `confirmed` must carry the order and every other state none. */
export function reviewLookup(sessionId: string, requestKey: string): Decoder<ReviewLookup> {
  const wire = object({
    sessionId: string,
    reviewId: string,
    state: literal("open", "confirmed", "cancelled", "editing", "expired", "gone"),
    review: nullable(reviewData),
    order: nullable(placedOrder),
  });
  return (input, path) => {
    const value = wire(input, path);
    if ((value.state === "confirmed") !== (value.order !== null)) throw new DecodeError(`${path}.order`, "an order exactly when confirmed");
    // The review is stamped with the session the caller expects; the caller compares `sessionId`.
    return { ...value, review: value.review ? stampReview(value.review, sessionId, requestKey) : null };
  };
}

/** `review` / `order` next to an order error, decoded leniently (bad extras are dropped). */
export function orderErrorExtras(sessionId: string, requestKey: string): (body: Record<string, unknown>) => ErrorExtras {
  return (body) => {
    const extras: ErrorExtras = {};
    try {
      if (isRecord(body.review)) extras.review = stampReview(reviewData(body.review, "review"), sessionId, requestKey);
    } catch {
      // ignore an unreadable review
    }
    try {
      if (isRecord(body.order)) extras.order = placedOrder(body.order, "order");
    } catch {
      // ignore an unreadable order
    }
    return extras;
  };
}
