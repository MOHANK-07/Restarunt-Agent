import { beforeEach, describe, expect, it } from "vitest";
import type { CartQuoteService } from "@/services/contracts";
import { ApiError, isAbortError } from "@/services/api/errors";
import type { CartItem } from "@/types/order";
import type { CartQuote } from "@/types/orderReview";
import { QUOTE_TTL_MS, QuoteController, quoteKey, useQuoteStore } from "./quotes";

const A: CartItem[] = [{ foodId: "idli", quantity: 1 }];
const B: CartItem[] = [{ foodId: "idli", quantity: 2 }];

function quote(total: number): CartQuote {
  return { catalogVersion: "v1", lines: [], totalServings: 1, total };
}

/** A quote service whose answers the test releases one by one. */
function manualService() {
  const calls: { items: readonly CartItem[]; signal?: AbortSignal; resolve: (q: CartQuote) => void; reject: (e: unknown) => void }[] = [];
  const service: CartQuoteService = {
    quoteCart: (items, options = {}) =>
      new Promise<CartQuote>((resolve, reject) => {
        calls.push({ items, signal: options.signal, resolve, reject });
      }),
  };
  return { service, calls };
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("cart quotes", () => {
  beforeEach(() => useQuoteStore.setState({ key: null, status: "idle", quote: null, error: null }, true));

  it("keys a cart by dishes and servings, whatever their order", () => {
    expect(quoteKey([{ foodId: "vada", quantity: 1 }, { foodId: "idli", quantity: 2 }])).toBe("idli:2,vada:1");
    expect(quoteKey([])).toBe("");
  });

  it("publishes only the newest cart's answer: an older answer arriving late is dropped", async () => {
    const { service, calls } = manualService();
    const quotes = new QuoteController(service);
    const first = quotes.ensure(A).catch((error: unknown) => error);
    const second = quotes.ensure(B);
    expect(calls).toHaveLength(2);
    expect(calls[0].signal?.aborted).toBe(true);
    calls[1].resolve(quote(60));
    await second;
    calls[0].resolve(quote(30));
    await first;
    await tick();
    expect(useQuoteStore.getState()).toMatchObject({ key: "idli:2", status: "ready", quote: { total: 60 } });
    expect(quotes.fresh(B)?.total).toBe(60);
    expect(quotes.fresh(A)).toBeNull();
  });

  it("shares one request between callers of the same cart, and lets one caller stop waiting", async () => {
    const { service, calls } = manualService();
    const quotes = new QuoteController(service);
    const controller = new AbortController();
    const leaving = quotes.ensure(A, { signal: controller.signal });
    const staying = quotes.ensure(A);
    controller.abort();
    expect(isAbortError(await leaving.catch((error: unknown) => error))).toBe(true);
    calls[0].resolve(quote(30));
    expect((await staying).total).toBe(30);
    expect(calls).toHaveLength(1);
    // Fresh: no new request.
    await quotes.ensure(A);
    expect(calls).toHaveLength(1);
  });

  it("publishes a failure for the current cart, and a retry asks again", async () => {
    const { service, calls } = manualService();
    const quotes = new QuoteController(service);
    quotes.sync(A);
    calls[0].reject(new ApiError({ kind: "network", code: "network_error", message: "offline", retryable: true }));
    await tick();
    expect(useQuoteStore.getState()).toMatchObject({ key: "idli:1", status: "error", error: { code: "network_error" } });
    quotes.sync(A);
    expect(calls).toHaveLength(2);
    expect(useQuoteStore.getState().status).toBe("loading");
  });

  it("asks again once a quote is older than its time to live", async () => {
    let now = 0;
    const { service, calls } = manualService();
    const quotes = new QuoteController(service, () => now);
    const pending = quotes.ensure(A);
    calls[0].resolve(quote(30));
    await pending;
    now = QUOTE_TTL_MS + 1;
    expect(quotes.fresh(A)).toBeNull();
    void quotes.ensure(A);
    expect(calls).toHaveLength(2);
  });

  it("an empty cart clears the published quote", () => {
    const { service } = manualService();
    const quotes = new QuoteController(service);
    quotes.sync(A);
    quotes.sync([]);
    expect(useQuoteStore.getState()).toEqual({ key: null, status: "idle", quote: null, error: null });
  });
});
