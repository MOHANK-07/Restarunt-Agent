"use client";

import { useCallback, useEffect, useMemo } from "react";
import { IS_MOCK } from "@/config/appMode";
import { getLiveApp } from "@/features/live/liveApp";
import { quoteErrorMessage, quoteKey, useQuoteStore } from "@/features/live/quotes";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { FoodItem } from "@/types/menu";

export interface CartPricing {
  total: number;
  /** The server priced exactly this cart (always true in mock builds). Required to review the order. */
  confirmed: boolean;
  checking: boolean;
  /** Why the server could not price the cart, safe to show. */
  error: string | null;
  retry: () => void;
  unitPrice: (foodId: string) => number;
}

/**
 * Cart prices. Live: the server's quote for exactly the current cart; until
 * it arrives the menu's (server) prices are shown and the order cannot be
 * reviewed. Mock: the simulated menu's prices.
 */
export function useCartPricing(menu: ReadonlyMap<string, FoodItem>): CartPricing {
  const cart = useRestaurantStore((s) => s.cart);
  const quote = useQuoteStore();
  const key = quoteKey(cart);
  const retry = useCallback(() => {
    if (!IS_MOCK) getLiveApp().quotes.sync(useRestaurantStore.getState().cart);
  }, []);

  return useMemo<CartPricing>(() => {
    const menuPrice = (foodId: string) => menu.get(foodId)?.price ?? 0;
    const menuTotal = cart.reduce((sum, item) => sum + menuPrice(item.foodId) * item.quantity, 0);
    if (IS_MOCK) return { total: menuTotal, confirmed: true, checking: false, error: null, retry, unitPrice: menuPrice };
    const current = quote.key === key;
    const fresh = current && quote.status === "ready" && quote.quote !== null ? quote.quote : null;
    if (fresh) {
      const prices = new Map(fresh.lines.map((line) => [line.foodId, line.unitPrice]));
      return { total: fresh.total, confirmed: true, checking: false, error: null, retry, unitPrice: (foodId) => prices.get(foodId) ?? menuPrice(foodId) };
    }
    const failed = current && quote.status === "error";
    return {
      total: menuTotal,
      confirmed: false,
      checking: key !== "" && !failed,
      error: failed ? quoteErrorMessage(quote.error) : null,
      retry,
      unitPrice: menuPrice,
    };
  }, [cart, key, menu, quote, retry]);
}

/** Live: asks the server to price the cart whenever it changes (once the visitor stops tapping). */
export function useCartQuoteSync(): void {
  const cart = useRestaurantStore((s) => s.cart);
  const key = quoteKey(cart);
  useEffect(() => {
    if (IS_MOCK) return;
    const timer = window.setTimeout(() => getLiveApp().quotes.sync(useRestaurantStore.getState().cart), 250);
    return () => window.clearTimeout(timer);
  }, [key]);
}
