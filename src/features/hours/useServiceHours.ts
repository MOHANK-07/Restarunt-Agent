"use client";

import { useEffect, useState } from "react";
import { IS_LIVE } from "@/config/appMode";
import { getApiServices } from "@/services/api/client";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { DishHours, DishStock } from "@/types/serviceHours";
import { getHoursController } from "./runtime";
import { monotonicNow, serverNow, useHoursStore, type HoursState } from "./serviceHours";

export function useServiceHours(): HoursState {
  return useHoursStore();
}

/** The server time, estimated from its last reading and re-read every `tickMs`. */
export function useServerTime(tickMs = 15_000): number | null {
  const state = useHoursStore();
  const [now, setNow] = useState(() => monotonicNow());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(monotonicNow()), tickMs);
    return () => window.clearInterval(timer);
  }, [tickMs]);
  return serverNow(state, Math.max(now, state.receivedAt));
}

export interface DishAvailabilityNow {
  hours: DishHours | null;
  stock: DishStock | null;
  /** The server's last reading says it is not served now. */
  notServed: boolean;
}

/** One dish's hours and stock at the server's last reading. */
export function useDishAvailability(foodId: string): DishAvailabilityNow {
  const hours = useHoursStore((s) => s.snapshot?.dishes[foodId] ?? null);
  const stock = useHoursStore((s) => s.stock?.[foodId] ?? null);
  return { hours, stock, notServed: hours !== null && !hours.servedNow };
}

/**
 * Mounted once in the root layout (browser only): reads the hours when the page
 * opens, again at every boundary the server reported, when the page becomes visible
 * or comes back online, and (live) the visit's stock once a session is active and
 * after an order is placed.
 */
export function useServiceHoursRuntime(): void {
  useEffect(() => {
    const controller = getHoursController();
    void controller.refresh();
    const again = () => {
      if (document.visibilityState !== "hidden") void controller.refresh();
    };
    document.addEventListener("visibilitychange", again);
    window.addEventListener("focus", again);
    window.addEventListener("online", again);
    window.addEventListener("pageshow", again);
    const unsubscribers: (() => void)[] = [];
    if (IS_LIVE) {
      let active = false;
      unsubscribers.push(
        getApiServices().session.subscribe((snapshot) => {
          const now = snapshot.status === "active";
          if (now && !active) void controller.refreshStock();
          active = now;
        }),
      );
      unsubscribers.push(
        useRestaurantStore.subscribe((state, previous) => {
          if (state.placedOrder?.orderId !== previous.placedOrder?.orderId) void controller.refreshStock();
        }),
      );
    }
    return () => {
      document.removeEventListener("visibilitychange", again);
      window.removeEventListener("focus", again);
      window.removeEventListener("online", again);
      window.removeEventListener("pageshow", again);
      for (const unsubscribe of unsubscribers) unsubscribe();
      controller.stop();
    };
  }, []);
}

export function ServiceHoursRuntime(): null {
  useServiceHoursRuntime();
  return null;
}
