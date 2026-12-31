/**
 * Real assistant adapter: one turn per `POST /api/assistant/message` (a typed
 * message or an explicit action), the server-kept draft and simulated table
 * service requests. Each call has a request key; retrying with the same key
 * (after a timeout or dropped connection) returns the stored answer and never
 * repeats a draft change or service request.
 */
import type { AssistantTurnService, RequestOptions, TurnOptions } from "@/services/contracts";
import type {
  AssistantAction,
  AssistantTurn,
  DraftOrder,
  ServiceKind,
  ServiceRequestRecord,
  SuggestedAction,
} from "@/types/assistantTurn";
import { FOOD_CATEGORIES } from "@/types/menu";
import type { CartItem } from "@/types/order";
import {
  array,
  boolean,
  count,
  integer,
  isRecord,
  literal,
  map,
  nullable,
  object,
  optionalNullable,
  pattern,
  record,
  string,
  tagged,
  withDefault,
  type Decoder,
} from "./decode";
import { rupeesFromPaise, timestamp } from "./convert";
import { localError } from "./errors";
import type { HttpClient } from "./http";
import { isRequestKey, type KeyFactory } from "./keys";
import { MAX_ORDER_LINES, validateNote, validateOrderItems } from "./orders";
import type { SessionManager } from "./session";
import { serviceClock } from "./serviceHours";
import { foodType, inr, orderStatusSummary, tableId } from "./wireOrders";

export interface AssistantTimeouts {
  /** A turn may run the whole workflow (up to the backend's 30 s budget). */
  turnMs: number;
  requestMs: number;
}

export const MAX_MESSAGE_CHARS = 4000;
const MAX_ACTION_DISHES = 8;

const SERVICE_KINDS: readonly ServiceKind[] = ["water", "tissues", "cleaning", "cutlery", "bill"];
const serviceKind = literal(...SERVICE_KINDS);
const foodId = pattern(/^[a-z0-9]+(-[a-z0-9]+)*$/, "food id");
const servings = integer(1, 20);
const dishQuantities = array(object({ foodId, quantity: servings }), MAX_ACTION_DISHES);
const spice = literal("not_spicy", "mild", "spicy", "very_spicy");
const pricePaiseFilter = integer(1, 100_000);

/** Suggested actions are sent back as is, so they are checked like requests. */
const assistantAction: Decoder<AssistantAction> = tagged("type", {
  check_availability: object({ type: literal("check_availability"), items: dishQuantities }),
  browse_menu: object({
    type: literal("browse_menu"),
    foodIds: withDefault(array(foodId, MAX_ACTION_DISHES), []),
    category: optionalNullable(literal(...FOOD_CATEGORIES)),
    foodType: optionalNullable(foodType),
    maxPricePaise: optionalNullable(pricePaiseFilter),
    period: optionalNullable(literal("morning", "afternoon", "evening", "night", "overnight", "now")),
  }),
  recommend: object({
    type: literal("recommend"),
    courses: withDefault(array(literal("breakfast", "snack", "main", "biryani", "side", "drink", "dessert"), 7), []),
    foodType: optionalNullable(foodType),
    spice: optionalNullable(spice),
    maxPricePaise: optionalNullable(pricePaiseFilter),
    priceInclusive: withDefault(boolean, true),
    maxMinutes: optionalNullable(integer(1, 180)),
    timeInclusive: withDefault(boolean, true),
    quick: withDefault(boolean, false),
    weather: withDefault(boolean, false),
  }),
  set_constraints: object({
    type: literal("set_constraints"),
    allergies: withDefault(
      array(literal("peanut", "tree-nuts", "milk", "wheat", "egg", "fish", "shellfish", "soy", "sesame", "mustard", "coconut"), 11),
      [],
    ),
    foodType: optionalNullable(literal("veg", "any")),
    spice: optionalNullable(literal("not_spicy", "mild", "spicy", "very_spicy", "any")),
  }),
  select_choice: object({
    type: literal("select_choice"),
    recommendationId: pattern(/^[0-9a-f]{1,64}$/, "recommendation id"),
    choiceId: pattern(/^[0-9]{1,4}$/, "choice id"),
  }),
  add_to_draft: object({ type: literal("add_to_draft"), items: dishQuantities }),
  update_draft_item: object({ type: literal("update_draft_item"), foodId, quantity: servings }),
  remove_from_draft: object({ type: literal("remove_from_draft"), foodId }),
  clear_draft: object({ type: literal("clear_draft") }),
  service_request: object({ type: literal("service_request"), request: serviceKind }),
  order_status: object({ type: literal("order_status"), orderId: optionalNullable(pattern(/^BR[0-9A-F]{10}$/, "order id")) }),
  place_order: object({ type: literal("place_order") }),
  modify_order: object({ type: literal("modify_order") }),
});

/** Drops suggestions this client cannot send back (for example from a newer backend). */
const suggestedActions: Decoder<SuggestedAction[]> = (input, path) =>
  array((item: unknown) => item, 20)(input, path).flatMap((item, index) => {
    try {
      return [object({ label: string, action: assistantAction })(item, `${path}[${index}]`)];
    } catch {
      return [];
    }
  });

const pricedLine = map(
  object({ foodId: string, name: string, quantity: integer(1), unitPricePaise: rupeesFromPaise, subtotalPaise: rupeesFromPaise }),
  ({ unitPricePaise, subtotalPaise, ...line }) => ({ ...line, unitPrice: unitPricePaise, subtotal: subtotalPaise }),
);

const draftBody: Decoder<DraftOrder> = map(
  object({
    revision: count,
    lines: array(
      map(
        object({ foodId: string, name: string, servingUnit: string, quantity: integer(1), unitPricePaise: rupeesFromPaise, subtotalPaise: rupeesFromPaise }),
        ({ unitPricePaise, subtotalPaise, ...line }) => ({ ...line, unitPrice: unitPricePaise, subtotal: subtotalPaise }),
      ),
      100,
    ),
    totalServings: count,
    totalPaise: rupeesFromPaise,
    specialInstructions: withDefault(string, ""),
    reviewed: boolean,
  }),
  ({ totalPaise, ...draft }) => ({ ...draft, total: totalPaise }),
);

const draftOrder: Decoder<DraftOrder> = inr(draftBody);

const serviceRequestRecord: Decoder<ServiceRequestRecord> = object({
  requestId: string,
  kind: serviceKind,
  tableId,
  status: literal("requested"),
  simulated: literal(true),
  createdAt: timestamp,
  replayed: boolean,
  alreadyRequested: boolean,
});

const minutes = integer(0, 100_000);

const assistantTurn: Decoder<AssistantTurn> = object({
  requestKey: string,
  turnId: string,
  replayed: boolean,
  status: literal("completed", "partial", "needs_clarification", "rejected", "not_supported", "failed"),
  intent: string,
  intents: array(string, 20),
  route: literal("action", "rules", "model", ""),
  reply: object({ text: string, citations: array(object({ id: string, label: string }), 50) }),
  operations: record(literal("completed", "failed", "rejected", "not_supported"), 50),
  recommendation: nullable(
    object({
      recommendationId: string,
      basis: literal("one_serving_each"),
      simulated: literal(true),
      choices: array(
        map(
          object({
            choiceId: string,
            kind: literal("dish", "combination"),
            lines: array(pricedLine, 20),
            totalPaise: rupeesFromPaise,
            estimatedMinutes: minutes,
            outcome: literal("available", "partial", "busy"),
            reasons: array(string, 20),
          }),
          ({ totalPaise, ...choice }) => ({ ...choice, total: totalPaise }),
        ),
        20,
      ),
    }),
  ),
  draft: nullable(draftOrder),
  serviceRequests: array(serviceRequestRecord, 20),
  orderStatus: optionalNullable(
    object({
      orders: array(orderStatusSummary, 50),
      pendingReview: nullable(
        map(
          object({
            reviewId: string,
            version: integer(1),
            status: literal("awaiting_customer", "ready_to_confirm"),
            totalPaise: rupeesFromPaise,
          }),
          ({ totalPaise, ...review }) => ({ ...review, total: totalPaise }),
        ),
      ),
      unknownOrder: boolean,
      simulated: literal(true),
    }),
  ),
  suggestedActions,
  execution: object({
    steps: array(
      object({
        name: string,
        kind: literal("node", "tool", "model"),
        status: literal("completed", "failed"),
        durationMs: count,
        detail: string,
      }),
      200,
    ),
    toolCalls: count,
    modelCalls: count,
    providerCalls: count,
    elapsedMs: count,
    ai: object({ available: boolean, reason: optionalNullable(string) }),
  }),
  error: optionalNullable(string),
  // Order-related turns carry the server's clock reading; an older backend sends none.
  service: optionalNullable(serviceClock),
});

/** Only the fields the backend accepts for `action`, whatever else the object carries. */
export function wireAction(action: AssistantAction): Record<string, unknown> {
  if (!isRecord(action)) throw localError("invalid_request", "That action is not valid.");
  try {
    // The same checks the backend applies; refuses unknown types and fields' bad values.
    return assistantAction(action, "action") as unknown as Record<string, unknown>;
  } catch {
    throw localError("invalid_request", "That action is not valid.");
  }
}

function contextCart(cart: readonly CartItem[] | undefined): CartItem[] | undefined {
  if (!cart || cart.length === 0) return undefined;
  if (cart.length > MAX_ORDER_LINES) throw localError("invalid_request", "Your cart has too many dishes.");
  return validateOrderItems(cart);
}

export class ApiAssistantService implements AssistantTurnService {
  constructor(
    private readonly http: HttpClient,
    private readonly session: SessionManager,
    private readonly timeouts: AssistantTimeouts,
    private readonly newKey: KeyFactory,
  ) {}

  /** A typed customer message. `cart` is context only; prices never come from it. */
  async sendMessage(text: string, options: TurnOptions = {}): Promise<AssistantTurn> {
    if (typeof text !== "string") throw localError("invalid_request", "Please type a message.");
    const message = text.trim();
    if (!message) throw localError("invalid_request", "Please type a message.");
    if (Array.from(message).length > MAX_MESSAGE_CHARS) {
      throw localError("invalid_request", `Messages can be at most ${MAX_MESSAGE_CHARS} characters.`);
    }
    return this.turn({ message }, options);
  }

  /** An explicit app action (a button or a suggested action). Never calls a model. */
  async sendAction(action: AssistantAction, options: TurnOptions = {}): Promise<AssistantTurn> {
    return this.turn({ action: wireAction(action) }, options);
  }

  /** The session's draft order, priced by the server. */
  async getDraft(options: RequestOptions = {}): Promise<DraftOrder> {
    const { data } = await this.session.run(() =>
      this.http.json({
        method: "GET",
        path: "/assistant/draft",
        okStatuses: [200],
        decode: draftOrder,
        timeoutMs: this.timeouts.requestMs,
        signal: options.signal,
      }),
      { signal: options.signal },
    );
    return data;
  }

  /**
   * Makes the session's draft exactly the order the guest sees (dishes, servings and
   * note), so a chat turn works on it. The same dishes in any order with the same note
   * change nothing on the server (an open review stays valid).
   */
  async syncDraft(items: readonly CartItem[], note: string, options: TurnOptions = {}): Promise<DraftOrder> {
    const body = {
      requestKey: this.key(options.requestKey, "draft"),
      items: items.length === 0 ? [] : validateOrderItems(items),
      specialInstructions: validateNote(note),
    };
    const { data } = await this.session.run(
      () =>
        this.http.json({
          method: "PUT",
          path: "/assistant/draft",
          body,
          okStatuses: [200],
          decode: draftOrder,
          timeoutMs: this.timeouts.requestMs,
          signal: options.signal,
          requestKey: body.requestKey,
        }),
      { signal: options.signal },
    );
    return data;
  }

  /** Water, tissues, cleaning, cutlery or the bill for the session's table (simulated). */
  async requestService(kind: ServiceKind, options: TurnOptions = {}): Promise<ServiceRequestRecord> {
    if (!SERVICE_KINDS.includes(kind)) throw localError("invalid_request", "That service is not available.");
    const request = kind;
    const requestKey = this.key(options.requestKey, "service");
    const { data } = await this.session.run(() =>
      this.http.json({
        method: "POST",
        path: "/services/request",
        body: { requestKey, request },
        okStatuses: [200, 201],
        decode: serviceRequestRecord,
        timeoutMs: this.timeouts.requestMs,
        signal: options.signal,
        requestKey,
      }),
      { signal: options.signal },
    );
    return data;
  }

  private async turn(content: { message: string } | { action: Record<string, unknown> }, options: TurnOptions): Promise<AssistantTurn> {
    const requestKey = this.key(options.requestKey, "turn");
    const cart = contextCart(options.cart);
    const { data } = await this.session.run(() =>
      this.http.json({
        method: "POST",
        path: "/assistant/message",
        body: { requestKey, ...content, ...(cart ? { cart } : {}) },
        okStatuses: [200],
        decode: assistantTurn,
        timeoutMs: this.timeouts.turnMs,
        signal: options.signal,
        requestKey,
      }),
      { signal: options.signal },
    );
    return data;
  }

  private key(given: string | undefined, purpose: string): string {
    if (given === undefined) return this.newKey(purpose);
    if (!isRequestKey(given)) throw localError("invalid_request", "The request key is not valid.");
    return given;
  }
}
