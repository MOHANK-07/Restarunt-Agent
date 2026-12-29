"use client";

import { use, useMemo } from "react";
import { getMenu } from "@/services/menuService";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { FoodItem } from "@/types/menu";

/**
 * The menu from the menu service (suspends while loading), with any dishes the
 * kitchen reported as sold out during this visit marked unavailable.
 */
export function useMenu(): { items: FoodItem[]; byId: ReadonlyMap<string, FoodItem> } {
  const menu = use(getMenu());
  const unavailable = useRestaurantStore((s) => s.unavailableItemIds);
  return useMemo(() => {
    const items = unavailable.length
      ? menu.map((item) => (unavailable.includes(item.id) ? { ...item, isAvailable: false } : item))
      : menu;
    return { items, byId: new Map(items.map((item) => [item.id, item])) };
  }, [menu, unavailable]);
}
