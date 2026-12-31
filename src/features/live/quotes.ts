/**
 * Server prices for the cart (`POST /api/cart/quote`), kept in step with the
 * cart. Only the newest cart's answer is ever published: older requests are
 * aborted, and an answer for a cart that is no longer current is dropped.
 * The order can be reviewed only with a fresh quote for exactly this cart.
 */
import { create } from "zustand";
import type { CartQuoteService, RequestOptions } from "@/services/contracts";
import { ApiError, isAbortError, SAFE_MESSAGES } from "@/services/api/errors";
import { raceAbort } from "@/services/api/session";
import type { CartItem } from "@/types/order";
import type { CartQuote } from "@/types/orderReview";

export type QuoteStatus = "idle" | "loading" | "ready" | "error";

export interface QuoteState {
  /** The cart this state describes (see `quoteKey`). */
  key: string | null;
  status: QuoteStatus;
  quote: CartQuote | null;
  error: ApiError | null;
}

const IDLE: QuoteState = { key: null, status: "idle", quote: null, error: null };

export const useQuoteStore = create<QuoteState>(() => IDLE);

/** One cart's dishes and servings, independent of their order in the cart. */
export function quoteKey(cart: readonly CartItem[]): string {
  return [...cart]
    .filter((item) => item.quantity > 0)
    .sort((a, b) => a.foodId.localeCompare(b.foodId))
    .map((item) => `${item.foodId}:${item.quantity}`)
    .join(",");
}

/** Quotes are reused this long; the menu (and so the prices) can change between deployments. */
export const QUOTE_TTL_MS = 60_000;

/** A quote failure as one sentence for the cart. */
export function quoteErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "validation_error" && error.details.some((detail) => detail.type === "unknown_menu_item")) {
      return "A dish in your order is no longer on the menu. Please remove it.";
    }
    if (error.code === "validation_error" || error.code === "invalid_request") {
      return error.kind === "local" ? error.message : "Something in your order can't be priced. Please check it.";
    }
    return error.message;
  }
  return SAFE_MESSAGES.protocol;
}

export class QuoteController {
  private inflight: { key: string; promise: Promise<CartQuote>; controller: AbortController } | null = null;
  private cache: { key: string; quote: CartQuote; at: number } | null = null;

  constructor(
    private readonly service: CartQuoteService,
    private readonly now: () => number = Date.now,
  ) {}

  /** The fresh quote for exactly `cart`, if there is one. */
  fresh(cart: readonly CartItem[]): CartQuote | null {
    const key = quoteKey(cart);
    return this.cache && this.cache.key === key && this.now() - this.cache.at < QUOTE_TTL_MS ? this.cache.quote : null;
  }

  /** Resolves with the server's quote for exactly `cart` (reused while fresh). */
  ensure(cart: readonly CartItem[], options: RequestOptions = {}): Promise<CartQuote> {
    const key = quoteKey(cart);
    if (!key) return Promise.reject(new ApiError({ kind: "local", code: "invalid_request", message: "Your order is empty. Add a dish first." }));
    const cached = this.fresh(cart);
    if (cached) {
      this.publish({ key, status: "ready", quote: cached, error: null });
      return Promise.resolve(cached);
    }
    if (this.inflight?.key === key) return raceAbort(this.inflight.promise, options.signal);

    this.inflight?.controller.abort();
    const controller = new AbortController();
    const previous = useQuoteStore.getState();
    this.publish({ key, status: "loading", quote: previous.quote, error: null });
    const entry: { key: string; promise: Promise<CartQuote>; controller: AbortController } = { key, controller, promise: Promise.resolve(null as never) };
    // Only the entry still in flight may publish; a replaced or aborted one is dropped.
    entry.promise = this.service.quoteCart(cart, { signal: controller.signal }).then(
      (quote) => {
        if (this.inflight === entry) {
          this.inflight = null;
          this.cache = { key, quote, at: this.now() };
          this.publish({ key, status: "ready", quote, error: null });
        }
        return quote;
      },
      (error: unknown) => {
        if (this.inflight === entry) {
          this.inflight = null;
          if (!isAbortError(error)) this.publish({ key, status: "error", quote: null, error: error instanceof ApiError ? error : null });
        }
        throw error;
      },
    );
    this.inflight = entry;
    const promise = entry.promise;
    return raceAbort(promise, options.signal);
  }

  /** Keeps the published quote in step with the cart; failures are published, not thrown. */
  sync(cart: readonly CartItem[]): void {
    if (!quoteKey(cart)) {
      this.inflight?.controller.abort();
      this.inflight = null;
      this.publish(IDLE);
      return;
    }
    this.ensure(cart).catch(() => undefined);
  }

  /** Forgets every quote (a new visit). */
  clear(): void {
    this.inflight?.controller.abort();
    this.inflight = null;
    this.cache = null;
    this.publish(IDLE);
  }

  private publish(state: QuoteState): void {
    useQuoteStore.setState(state, true);
  }
}
