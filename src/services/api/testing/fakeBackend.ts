/**
 * Test support only: a synthetic `fetch` and backend-shaped JSON fixtures.
 * Nothing here is imported by the app.
 */
import { abortError } from "../errors";

export interface RecordedCall {
  method: string;
  url: string;
  headers: Record<string, string>;
  body: unknown;
  credentials: RequestCredentials | undefined;
  mode: RequestMode | undefined;
  signal: AbortSignal | null;
}

export type Route = (call: RecordedCall) => Response | Promise<Response>;

/**
 * Routes are keyed "METHOD /api/path". Several handlers given together answer
 * in turn; the last one keeps answering. A pending handler rejects on abort, as
 * real fetch does.
 */
export function createFakeFetch() {
  const calls: RecordedCall[] = [];
  const routes = new Map<string, Route[]>();

  /** Replaces the handlers for `key`. */
  const on = (key: string, ...handlers: Route[]) => {
    routes.set(key, [...handlers]);
  };

  const fetchImpl = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init.method ?? "GET").toUpperCase();
    const headers = Object.fromEntries(new Headers(init.headers).entries());
    const call: RecordedCall = {
      method,
      url,
      headers,
      body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
      credentials: init.credentials,
      mode: init.mode,
      signal: init.signal ?? null,
    };
    calls.push(call);
    const queue = routes.get(`${method} ${url}`);
    if (!queue || queue.length === 0) throw new Error(`Unexpected request ${method} ${url}`);
    const handler = queue.length > 1 ? queue.shift()! : queue[0];
    const signal = init.signal;
    if (signal?.aborted) throw abortError();
    const pending = Promise.resolve().then(() => handler(call));
    if (!signal) return pending;
    return new Promise<Response>((resolve, reject) => {
      const onAbort = () => reject(abortError());
      signal.addEventListener("abort", onAbort, { once: true });
      pending.then(
        (response) => {
          signal.removeEventListener("abort", onAbort);
          resolve(response);
        },
        (error: unknown) => {
          signal.removeEventListener("abort", onAbort);
          reject(error);
        },
      );
    });
  };

  const count = (key: string) => calls.filter((call) => `${call.method} ${call.url}` === key).length;
  const bodies = (key: string) => calls.filter((call) => `${call.method} ${call.url}` === key).map((call) => call.body);

  return { fetch: fetchImpl as typeof fetch, calls, on, count, bodies };
}

export type FakeFetch = ReturnType<typeof createFakeFetch>;

export function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "x-request-id": "req-test-0001", ...headers },
  });
}

export function apiError(
  status: number,
  code: string,
  message = "Something happened.",
  extra: Record<string, unknown> = {},
  headers: Record<string, string> = {},
): Response {
  return json(status, { error: { code, message, requestId: "req-error-0001", details: null }, ...extra }, headers);
}

export function sseFrame(event: string, data: unknown, id?: number): string {
  return `${id === undefined ? "" : `id: ${id}\n`}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

export interface StreamControl {
  response: Response;
  /** Resolves when the client cancelled the body. */
  cancelled: Promise<void>;
  isCancelled: () => boolean;
}

/**
 * An SSE response that sends `chunks` (strings are UTF-8 encoded) one per
 * pull. `then` decides the end: close, stay open forever, or fail the body.
 */
export function sseStream(chunks: (string | Uint8Array)[], then: "close" | "hang" | "error" = "close"): StreamControl {
  const encoder = new TextEncoder();
  let index = 0;
  let cancelledFlag = false;
  let markCancelled: () => void = () => undefined;
  const cancelled = new Promise<void>((resolve) => {
    markCancelled = resolve;
  });
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (index < chunks.length) {
        const chunk = chunks[index++];
        controller.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk);
        return;
      }
      if (then === "close") controller.close();
      else if (then === "error") controller.error(new TypeError("network connection lost"));
      else return new Promise<void>(() => undefined);
    },
    cancel() {
      cancelledFlag = true;
      markCancelled();
    },
  });
  return {
    response: new Response(body, { status: 200, headers: { "content-type": "text/event-stream; charset=utf-8" } }),
    cancelled,
    isCancelled: () => cancelledFlag,
  };
}

/** Splits text into UTF-8 byte chunks of `size` bytes (cutting through characters). */
export function byteChunks(text: string, size: number): Uint8Array[] {
  const bytes = new TextEncoder().encode(text);
  const out: Uint8Array[] = [];
  for (let start = 0; start < bytes.length; start += size) out.push(bytes.slice(start, start + size));
  return out;
}

// Backend JSON fixtures (camelCase, paise, ISO times), per backend/app/schemas.py.

export function wireSession(overrides: Record<string, unknown> = {}) {
  return {
    sessionId: "s-public-0001",
    tableId: "T3",
    guestCount: 2,
    createdAt: "2026-12-30T09:00:00Z",
    lastActiveAt: "2026-12-30T09:00:00Z",
    expiresAt: "2026-12-30T09:30:00Z",
    idleTimeoutMinutes: 30,
    ...overrides,
  };
}

const pieceNames: Record<string, { one: string; many: string }> = {
  idli: { one: "idli", many: "idlis" },
  "medu-vada": { one: "vada", many: "vadas" },
  "masala-dosa": { one: "dosa", many: "dosas" },
  "filter-coffee": { one: "coffee", many: "coffees" },
};

export function wireLine(foodId: string, overrides: Record<string, unknown> = {}) {
  const quantity = (overrides.quantity as number | undefined) ?? 1;
  const unitPricePaise = (overrides.unitPricePaise as number | undefined) ?? 3000;
  return {
    foodId,
    name: foodId.replace(/-/g, " "),
    thumbnail: `/food/thumb/${foodId}.webp`,
    foodType: "veg",
    servingUnit: "Plate of 2",
    piecesPerServing: 2,
    pieceName: pieceNames[foodId] ?? { one: "piece", many: "pieces" },
    quantity,
    pieces: quantity * 2,
    unitPricePaise,
    subtotalPaise: unitPricePaise * quantity,
    status: "available",
    fromReadyPieces: quantity * 2,
    freshPieces: 0,
    shortagePieces: 0,
    uncoveredPieces: 0,
    maxQuantity: 20,
    readyQuantity: quantity,
    readyMinutes: 3,
    freshMinutes: null,
    minutes: 3,
    serving: "standard",
    options: [],
    ...overrides,
  };
}

export const REVIEW_ID = "0123456789abcdef0123456789abcdef";

export function wireReview(overrides: Record<string, unknown> = {}) {
  const lines = (overrides.lines as ReturnType<typeof wireLine>[] | undefined) ?? [wireLine("masala-dosa", { quantity: 2, unitPricePaise: 7000 })];
  return {
    reviewId: REVIEW_ID,
    version: 1,
    status: "ready_to_confirm",
    tableId: "T3",
    guestCount: 2,
    draftRevision: 1,
    specialInstructions: "",
    outcome: "available",
    lines,
    currency: "INR",
    totalServings: lines.reduce((sum, line) => sum + line.quantity, 0),
    totalPaise: lines.reduce((sum, line) => sum + line.subtotalPaise, 0),
    estimatedMinutes: 12,
    normalMinutes: 12,
    busy: false,
    busyAccepted: false,
    options: [],
    pending: [],
    actions: ["edit", "cancel", "confirm"],
    simulated: true,
    ...overrides,
  };
}

export function wireEnvelope(review: ReturnType<typeof wireReview> | null, overrides: Record<string, unknown> = {}) {
  return {
    outcome: "started",
    reason: null,
    replayed: false,
    review,
    result:
      review && (review.status === "ready_to_confirm" || review.status === "awaiting_customer")
        ? { outcome: "available", estimatedMinutes: review.estimatedMinutes, normalMinutes: null, partial: null, soldOut: null, message: null }
        : null,
    ...overrides,
  };
}

/** Three open questions at once: partly ready idli, sold-out vada, a busy kitchen. */
export function wireMultiIssueReview(version = 1) {
  return wireReview({
    version,
    status: "awaiting_customer",
    outcome: "unavailable",
    lines: [
      wireLine("idli", {
        quantity: 3,
        status: "partially_ready",
        fromReadyPieces: 5,
        freshPieces: 1,
        shortagePieces: 1,
        readyQuantity: 2,
        freshMinutes: 17,
        minutes: 17,
        serving: null,
        options: [
          { kind: "split", nowPieces: 5, nowMinutes: 3, laterPieces: 1, laterMinutes: 17 },
          { kind: "together", minutes: 17 },
        ],
      }),
      wireLine("medu-vada", {
        quantity: 2,
        unitPricePaise: 4500,
        status: "sold_out",
        fromReadyPieces: 0,
        uncoveredPieces: 4,
        maxQuantity: 0,
        readyQuantity: 0,
        readyMinutes: null,
        minutes: null,
        serving: null,
        options: [
          {
            kind: "replace",
            replacements: [
              {
                foodId: "masala-vada",
                name: "Masala Vada",
                thumbnail: "/food/thumb/masala-vada.webp",
                foodType: "veg",
                pricePaise: 4000,
                quantity: 2,
                status: "available",
                minutes: 4,
                sameCategory: true,
                sharedTags: ["fried"],
              },
            ],
          },
          { kind: "remove" },
        ],
      }),
    ],
    estimatedMinutes: 27,
    normalMinutes: 17,
    busy: true,
    options: [{ kind: "continue", minutes: 27, normalMinutes: 17 }],
    pending: [
      { kind: "unavailable", foodId: "medu-vada" },
      { kind: "serving", foodId: "idli" },
      { kind: "busy", foodId: null },
    ],
    actions: ["serve", "replace", "remove", "continue", "edit", "cancel"],
  });
}

export function wirePlacedOrder(overrides: Record<string, unknown> = {}) {
  return {
    orderId: "BR0123456789",
    reviewId: REVIEW_ID,
    reviewVersion: 1,
    tableId: "T3",
    guestCount: 2,
    lines: [
      {
        foodId: "masala-dosa",
        name: "masala dosa",
        quantity: 2,
        pieces: 4,
        unitPricePaise: 7000,
        subtotalPaise: 14000,
        fromReadyPieces: 4,
        freshPieces: 0,
        serving: "standard",
        readyMinutes: null,
        minutes: 12,
      },
    ],
    currency: "INR",
    totalServings: 2,
    totalPaise: 14000,
    estimatedMinutes: 12,
    specialInstructions: "",
    placedAt: "2026-12-30T09:05:00.250000Z",
    simulated: true,
    ...overrides,
  };
}

export function wireTurn(overrides: Record<string, unknown> = {}) {
  return {
    requestKey: "turn-0000000000000001",
    turnId: "t1",
    replayed: false,
    status: "completed",
    intent: "recommend",
    intents: ["recommend"],
    route: "rules",
    reply: { text: "Try the idli.", citations: [{ id: "menu", label: "Menu" }] },
    operations: { recommend: "completed" },
    recommendation: {
      recommendationId: "abc123",
      basis: "one_serving_each",
      simulated: true,
      choices: [
        {
          choiceId: "1",
          kind: "dish",
          lines: [{ foodId: "idli", name: "Idli", quantity: 1, unitPricePaise: 3000, subtotalPaise: 3000 }],
          totalPaise: 3000,
          estimatedMinutes: 8,
          outcome: "available",
          reasons: ["Within ₹300"],
        },
      ],
    },
    draft: null,
    serviceRequests: [],
    orderStatus: null,
    suggestedActions: [
      { label: "Add idli", action: { type: "add_to_draft", items: [{ foodId: "idli", quantity: 1 }] } },
      { label: "Something new", action: { type: "teleport", where: "kitchen" } },
    ],
    execution: {
      steps: [{ name: "supervisor", kind: "node", status: "completed", durationMs: 4, detail: "rules" }],
      toolCalls: 1,
      modelCalls: 0,
      providerCalls: 0,
      elapsedMs: 12,
      ai: { available: false, reason: "disabled" },
    },
    error: null,
    ...overrides,
  };
}
