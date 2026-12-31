import type { AssistantContext, AssistantReply } from "@/types/assistant";
import type { FoodItem } from "@/types/menu";
import type { KitchenReviewResult, PartialAvailability, ReviewStep } from "@/types/order";
import { guestLabel, tableLabel } from "@/types/restaurant";
import { formatRupees, pluralize } from "@/utils/currency";

export const ASSISTANT_NAME = "Aaru";
export const ASSISTANT_ROLE = "Your AI Dining Assistant";

export const REVIEW_STEPS: ReviewStep[] = [
  { id: "review", label: "Reviewing your order" },
  { id: "availability", label: "Checking food availability" },
  { id: "kitchen", label: "Checking with the kitchen" },
  { id: "timing", label: "Estimating preparation time" },
];

function piecesLabel(count: number, partial: Pick<PartialAvailability, "pieceName">): string {
  return pluralize(count, partial.pieceName.one, partial.pieceName.many);
}

/** Customer-facing copy for each step of the conversation. */
export const assistantCopy = {
  greeting: (table: Parameters<typeof tableLabel>[0], guests: Parameters<typeof guestLabel>[0]) =>
    `Hello, and welcome to Baratie! I'm ${ASSISTANT_NAME}. I've got your order for ${tableLabel(table)} · ${guestLabel(guests)}. Let me review it and check with the kitchen.`,
  recheck: "Thanks! Let me quickly re-check your updated order with the kitchen.",
  retry: "Let me try the kitchen again.",
  result(result: KitchenReviewResult): string {
    switch (result.outcome) {
      case "available":
        return `Great news! All your selected dishes are available. Your order should be ready in approximately ${result.estimatedMinutes} minutes.`;
      case "partial": {
        const p = result.partial;
        const missing = p.orderedPieces - p.readyPieces;
        if (p.readyPieces === 0) {
          return `Your ${p.itemName} needs a fresh batch, which takes approximately ${p.freshBatchMinutes} minutes. How would you like us to serve it?`;
        }
        return `We have ${piecesLabel(p.readyPieces, p)} ready right now. ${missing === 1 ? "The remaining one needs" : `The remaining ${missing} need`} a fresh batch, which takes approximately ${p.freshBatchMinutes} minutes. How would you like us to serve them?`;
      }
      case "sold_out":
        return `Sorry, ${result.soldOut.itemName} is sold out for today. Would you like to replace it with another dish?`;
      case "busy":
        return `Our kitchen is currently handling several orders. Your estimated preparation time is approximately ${result.estimatedMinutes} minutes.`;
      case "error":
        return "I couldn't check with the kitchen right now. Please try again.";
    }
  },
  askToPlace: "Would you like me to place this order?",
  splitChosen: (p: PartialAvailability) => {
    const later = p.orderedPieces - p.readyPieces;
    return p.readyPieces === 0
      ? `Serve the rest of my order now and the ${p.itemName} when it's ready.`
      : `Serve ${p.readyPieces} now and the remaining ${later} later.`;
  },
  togetherChosen: (p: PartialAvailability) => `Wait and serve all ${piecesLabel(p.orderedPieces, p)} together.`,
  splitNote: (p: PartialAvailability) => {
    const later = p.orderedPieces - p.readyPieces;
    return p.readyPieces === 0
      ? `${p.itemName} served when the fresh batch is ready (~${p.freshBatchMinutes} min)`
      : `${piecesLabel(p.readyPieces, p)} now, ${later} more in ~${p.freshBatchMinutes} min`;
  },
  togetherNote: (p: PartialAvailability) => `All ${piecesLabel(p.orderedPieces, p)} served together`,
  splitAck: (p: PartialAvailability) =>
    p.readyPieces === 0
      ? `Done. Everything else comes out as soon as it's ready, and the ${p.itemName} follows from the fresh batch.`
      : `Done. ${piecesLabel(p.readyPieces, p)} will come out with your order, and the rest follows from the fresh batch.`,
  togetherAck: (p: PartialAvailability) =>
    `Of course. We'll wait for the fresh batch and serve all ${piecesLabel(p.orderedPieces, p)} together.`,
  replaced: (from: string, to: string) => `Replace ${from} with ${to}.`,
  removed: (name: string) => `Remove ${name} from my order.`,
  emptyAfterRemoval: "Your order is empty now. Head back to the menu whenever you're ready to pick something new.",
  busyContinue: "Continue anyway, I don't mind the wait.",
  busyAck: (minutes: number) => `Thank you for your patience! I'll let the kitchen know. Expect it in about ${minutes} minutes.`,
  confirmedNote: "Your order has been sent to the kitchen.",
};

export interface ChatIntent {
  id: string;
  pattern: RegExp;
  reply: (context: AssistantContext, menu: ReadonlyMap<string, FoodItem>, message: string) => AssistantReply;
}

function findMentionedDish(message: string, menu: ReadonlyMap<string, FoodItem>): FoodItem | undefined {
  const text = message.toLowerCase();
  let best: FoodItem | undefined;
  for (const item of menu.values()) {
    const names = [item.name.toLowerCase(), ...item.tags.map((tag) => tag.toLowerCase())];
    if (names.some((name) => name.length > 3 && text.includes(name))) {
      if (!best || item.name.length > best.name.length) best = item;
    }
  }
  return best;
}

/** Predefined mock replies. Order matters: the first matching intent wins. */
export const CHAT_INTENTS: ChatIntent[] = [
  {
    id: "timing",
    pattern: /\b(how long|how much time|when will|wait time|ready|minutes?|eta|take long)\b/i,
    reply: (ctx) =>
      ctx.estimatedMinutes
        ? { text: `The kitchen estimates about ${ctx.estimatedMinutes} minutes once the order is placed. Lighter dishes and drinks usually come out first.` }
        : { text: "I'll have a time estimate as soon as the kitchen check finishes. It usually takes just a few seconds." },
  },
  {
    id: "spice",
    pattern: /(\bspic|less chilli|\bmild\b|not hot|less hot|\bchilli\b)/i,
    reply: () => ({
      text: "I can add a note asking the chef to keep it mild. The chef will see it with your order when it's placed.",
      actions: [{ type: "add_note", label: "Add note: less spicy", note: "Please make it less spicy." }],
    }),
  },
  {
    id: "drinks-first",
    pattern: /(drink|beverage|coffee|tea|juice).*(first|before|early)|(first|before).*(drink|beverage|coffee|tea|juice)/i,
    reply: () => ({
      text: "Happy to. I can add a note so your drinks are served first.",
      actions: [{ type: "add_note", label: "Add note: drinks first", note: "Please serve the drinks first." }],
    }),
  },
  {
    id: "veg",
    pattern: /\b(veg|vegetarian|vegan|meat|non.?veg|eggs?|chicken|contains)\b/i,
    reply: (ctx, menu, message) => {
      const dish = findMentionedDish(message, menu);
      if (dish) {
        return {
          text: `${dish.name} is ${dish.foodType === "veg" ? "vegetarian" : "non-vegetarian"}. ${dish.description}`,
        };
      }
      const lines = ctx.snapshot?.lines ?? [];
      if (lines.length === 0) return { text: "Your order is empty right now. Every dish on the menu shows a green (veg) or brown (non-veg) mark." };
      const nonVeg = lines.filter((line) => line.foodType === "non-veg").map((line) => line.name);
      return nonVeg.length === 0
        ? { text: "Yes, everything in your order is vegetarian." }
        : { text: `Most of it is vegetarian, but ${nonVeg.join(", ")} ${nonVeg.length === 1 ? "is" : "are"} non-vegetarian.` };
    },
  },
  {
    id: "change",
    pattern: /\b(change|edit|modify|add more|remove|update)\b|\border\b.*\b(change|edit)\b/i,
    reply: () => ({
      text: "Of course. You can edit your dishes on the menu, and I'll re-check everything with the kitchen when you come back.",
      actions: [{ type: "edit_order", label: "Edit order" }],
    }),
  },
  {
    id: "total",
    pattern: /\b(total|bill|price|cost|how much|amount)\b/i,
    reply: (ctx) =>
      ctx.snapshot
        ? { text: `Your order comes to ${formatRupees(ctx.snapshot.total)} for ${pluralize(ctx.snapshot.totalItems, "item", "items")}. There are no extra charges added.` }
        : { text: "Your order is empty right now." },
  },
  {
    id: "thanks",
    pattern: /\b(thanks?|thank you|great|awesome|perfect|nice)\b/i,
    reply: () => ({ text: "My pleasure! Let me know if there's anything else I can do for you." }),
  },
  {
    id: "greeting",
    pattern: /^(hi|hello|hey|vanakkam|namaste)\b/i,
    reply: () => ({ text: "Hello! I can help with timings, dish details, or notes for the kitchen." }),
  },
];

export const FALLBACK_REPLY: AssistantReply = {
  text: "I can help with your order, timings, dish details and notes for the chef. For anything else, a member of our staff will be happy to help at your table.",
};

/** Live builds: questions the real assistant answers (recommendations, menu, drafts, status). */
export const LIVE_QUICK_REPLIES = [
  "Recommend something spicy under ₹300",
  "What can I order now?",
  "What's on the night menu?",
  "What are your special dishes?",
  "How did Baratie begin?",
  "What's quick and vegetarian?",
  "Is everything in my order available?",
  "How long will my order take?",
  "I'm allergic to peanuts",
];

export const QUICK_REPLIES = [
  "How long will my order take?",
  "Can you make it less spicy?",
  "Is my order vegetarian?",
  "Can you serve the drinks first?",
  "Can I change my order?",
];
