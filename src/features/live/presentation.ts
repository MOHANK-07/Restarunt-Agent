/**
 * Pure helpers that turn the server's authoritative review into what the
 * conversation shows: one open question at a time, serving notes, order
 * cards and Aaru's words. Every number comes from the server.
 */
import { assistantCopy } from "@/data/mockResponses";
import type { DecisionMessage, LiveDecision } from "@/types/assistant";
import type { CartItem, OrderSnapshot, PartialAvailability, ServingNoteLine } from "@/types/order";
import type { CartQuote, OrderReview, PendingDecision, PlacedOrderDetails, ReviewLine, ReviewLineOption } from "@/types/orderReview";
import type { GuestCount, TableId } from "@/types/restaurant";
import { orderFingerprint } from "@/utils/cartCalculations";
import { pluralize } from "@/utils/currency";

/** The note as the backend stores it: whitespace runs become one space, ends trimmed. */
export function normalizeNote(note: string): string {
  return note.split(/\s+/u).filter(Boolean).join(" ");
}

/** Identifies one exact order for the live flow, including the kitchen note (the server reviews it too). */
export function liveFingerprint(tableId: TableId | null, guestCount: GuestCount, cart: readonly CartItem[], note: string): string {
  return `${orderFingerprint(tableId, guestCount, cart)}|${normalizeNote(note)}`;
}

export type OpenReview = OrderReview & { status: "awaiting_customer" | "ready_to_confirm" };

export function isOpenReview(review: OrderReview | null | undefined): review is OpenReview {
  return review?.status === "awaiting_customer" || review?.status === "ready_to_confirm";
}

// Line changes first: a recalculation after them keeps serving choices only if still offered.
const PRIORITY: Record<PendingDecision["kind"], number> = { unavailable: 0, serving: 1, busy: 2 };

/** The open questions, in the order they are asked. */
export function orderedQuestions(review: OrderReview): PendingDecision[] {
  return review.pending
    .map((pending, index) => ({ pending, index }))
    .sort((a, b) => PRIORITY[a.pending.kind] - PRIORITY[b.pending.kind] || a.index - b.index)
    .map(({ pending }) => pending);
}

function option<K extends ReviewLineOption["kind"]>(line: ReviewLine, kind: K): Extract<ReviewLineOption, { kind: K }> | null {
  return (line.options.find((candidate) => candidate.kind === kind) as Extract<ReviewLineOption, { kind: K }> | undefined) ?? null;
}

function partialOf(line: ReviewLine): PartialAvailability {
  const split = option(line, "split");
  const together = option(line, "together");
  return {
    foodId: line.foodId,
    itemName: line.name,
    pieceName: line.pieceName,
    orderedPieces: line.pieces,
    readyPieces: line.fromReadyPieces,
    freshBatchMinutes: split?.laterMinutes ?? together?.minutes ?? line.freshMinutes ?? 0,
  };
}

export interface Question {
  result: DecisionMessage["result"];
  live: LiveDecision;
  /** What Aaru says when asking. */
  text: string;
}

/** The next open question of `review`, or null when it is ready to confirm (or closed). */
export function nextQuestion(review: OrderReview): Question | null {
  if (review.status !== "awaiting_customer") return null;
  const questions = orderedQuestions(review);
  for (let index = 0; index < questions.length; index++) {
    const question = buildQuestion(review, questions[index], questions.length - index - 1);
    if (question) return question;
  }
  return null;
}

function buildQuestion(review: OrderReview, pending: PendingDecision, remaining: number): Question | null {
  const base = { version: review.version, kind: pending.kind, foodId: pending.foodId, remaining };
  if (pending.kind === "busy") {
    const busy = review.options.find((candidate) => candidate.kind === "continue");
    if (!busy) return null;
    const result = { outcome: "busy" as const, estimatedMinutes: busy.minutes, normalMinutes: busy.normalMinutes };
    return {
      result,
      live: { ...base, lineStatus: null, split: null, together: null, reduceTo: null, canRemove: false },
      text: assistantCopy.result(result),
    };
  }
  const line = review.lines.find((candidate) => candidate.foodId === pending.foodId);
  if (!line) return null;
  if (pending.kind === "serving") {
    const split = option(line, "split");
    const together = option(line, "together");
    if (!split && !together) return null;
    const result = { outcome: "partial" as const, estimatedMinutes: review.estimatedMinutes ?? together?.minutes ?? 0, partial: partialOf(line) };
    return {
      result,
      live: {
        ...base,
        lineStatus: line.status,
        split: split ? { nowPieces: split.nowPieces, nowMinutes: split.nowMinutes, laterPieces: split.laterPieces, laterMinutes: split.laterMinutes } : null,
        together: together ? { minutes: together.minutes } : null,
        reduceTo: null,
        canRemove: false,
      },
      text: assistantCopy.result(result),
    };
  }
  const replace = option(line, "replace");
  const reduce = option(line, "reduce");
  const remove = option(line, "remove");
  const result = {
    outcome: "sold_out" as const,
    // Not shown for this question; a sold-out-only order has no estimate.
    estimatedMinutes: review.estimatedMinutes ?? 0,
    soldOut: {
      foodId: line.foodId,
      itemName: line.name,
      quantity: line.quantity,
      replacements: (replace?.replacements ?? []).map((dish) => ({
        foodId: dish.foodId,
        name: dish.name,
        price: dish.price,
        thumbnail: dish.thumbnail,
        foodType: dish.foodType,
      })),
    },
  };
  return {
    result,
    live: {
      ...base,
      lineStatus: line.status,
      split: null,
      together: null,
      reduceTo: reduce?.quantity ?? null,
      canRemove: remove !== null,
      hoursNote: hoursNoteOf(line),
    },
    text: unavailableText(line, reduce?.quantity ?? null, result.soldOut.replacements.length > 0),
  };
}

/** For a dish outside the running service: "On the morning menu (...) · next from 7:00 AM tomorrow". */
export function hoursNoteOf(line: ReviewLine): string | null {
  if (line.unavailableReason !== "outside_service_hours") return null;
  const hours = line.serviceHours;
  if (!hours) return "Not served at this time of day";
  return `On ${hours.hoursText}${hours.nextText ? ` · next from ${hours.nextText}` : ""}`;
}

function unavailableText(line: ReviewLine, reduceTo: number | null, hasReplacements: boolean): string {
  const ask = hasReplacements ? "Would you like to replace it with another dish?" : "Would you like to remove it?";
  if (line.unavailableReason === "outside_service_hours") {
    const hours = line.serviceHours;
    const when = hours ? ` It's on ${hours.hoursText}${hours.nextText ? ` and is next served from ${hours.nextText}` : ""}.` : "";
    const swap = hasReplacements ? "Would you like to replace it with a dish served now, or remove it?" : "Would you like to remove it?";
    return `Sorry, ${line.name} isn't served at this time of day.${when} ${swap}`;
  }
  if (line.status === "insufficient" && reduceTo !== null) {
    return `Sorry, the kitchen can only make ${pluralize(reduceTo, "serving", "servings")} of ${line.name} right now, not ${line.quantity}. Would you like ${reduceTo === 1 ? "one" : reduceTo}, a replacement, or to remove it?`;
  }
  if (line.status === "temporarily_unavailable") return `Sorry, ${line.name} isn't available right now. ${ask}`;
  return `Sorry, ${line.name} is sold out for today. ${ask}`;
}

/** Notes for dishes served split or together, from the server's chosen option. */
export function servingNotes(review: OrderReview): ServingNoteLine[] {
  const notes: ServingNoteLine[] = [];
  for (const line of review.lines) {
    const pieces = (count: number) => pluralize(count, line.pieceName.one, line.pieceName.many);
    if (line.serving === "split") {
      const split = option(line, "split");
      if (!split) continue;
      notes.push({
        foodId: line.foodId,
        text:
          split.nowPieces > 0
            ? `${pieces(split.nowPieces)} now, ${split.laterPieces} more in ~${split.laterMinutes} min`
            : `${line.name} served when the fresh batch is ready (~${split.laterMinutes} min)`,
      });
    } else if (line.serving === "together") {
      const together = option(line, "together");
      notes.push({ foodId: line.foodId, text: `All ${pieces(line.pieces)} served together${together ? ` (~${together.minutes} min)` : ""}` });
    }
  }
  return notes;
}

/** What Aaru says once every question is answered. */
export function readyText(review: OrderReview): string {
  return `Great news! All your selected dishes are available. Your order should be ready in approximately ${review.estimatedMinutes ?? 0} minutes.`;
}

/** The review as an order card: the server's dishes, prices and total. */
export function reviewSnapshot(review: OrderReview): OrderSnapshot {
  const items = review.lines.map((line) => ({ foodId: line.foodId, quantity: line.quantity }));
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
    fingerprint: liveFingerprint(review.tableId, review.guestCount, items, review.specialInstructions),
  };
}

/** The cart as an order card, priced by the server's quote. */
export function quoteSnapshot(quote: CartQuote, tableId: TableId, guestCount: GuestCount, note: string): OrderSnapshot {
  const items = quote.lines.map((line) => ({ foodId: line.foodId, quantity: line.quantity }));
  return {
    tableId,
    guestCount,
    lines: quote.lines.map((line) => ({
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
    totalItems: quote.totalServings,
    total: quote.total,
    specialInstructions: normalizeNote(note),
    fingerprint: liveFingerprint(tableId, guestCount, items, note),
  };
}

/** The placed order as the confirmed card shows it: the server's order, with pictures from the review. */
export function placedSnapshot(order: PlacedOrderDetails, review: OrderReview | null): OrderSnapshot {
  const reviewed = new Map((review?.lines ?? []).map((line) => [line.foodId, line]));
  const items = order.lines.map((line) => ({ foodId: line.foodId, quantity: line.quantity }));
  return {
    tableId: order.tableId,
    guestCount: order.guestCount,
    lines: order.lines.map((line) => {
      const seen = reviewed.get(line.foodId);
      return {
        foodId: line.foodId,
        name: line.name,
        thumbnail: seen?.thumbnail ?? `/food/thumb/${line.foodId}.webp`,
        foodType: seen?.foodType ?? "veg",
        unitPrice: line.unitPrice,
        quantity: line.quantity,
        subtotal: line.subtotal,
        servingUnit: seen?.servingUnit ?? "",
        piecesPerServing: seen?.piecesPerServing ?? Math.max(1, Math.round(line.pieces / line.quantity)),
      };
    }),
    totalItems: order.totalServings,
    total: order.total,
    specialInstructions: order.specialInstructions,
    fingerprint: liveFingerprint(order.tableId, order.guestCount, items, order.specialInstructions),
  };
}

/** Dishes the session's kitchen cannot serve at all, to mark on the menu. */
export function unavailableDishes(review: OrderReview): string[] {
  return review.lines.filter((line) => line.status === "sold_out" || line.status === "temporarily_unavailable").map((line) => line.foodId);
}
