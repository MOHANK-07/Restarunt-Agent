import type { FoodItem } from "@/types/menu";
import type { MenuService } from "./contracts";
import { mockMenuService } from "./mockRestaurantService";

/** Active implementation. Swap for an HTTP client when the backend exists. */
export const menuService: MenuService = mockMenuService;

let menuPromise: Promise<FoodItem[]> | null = null;

/** Shared, cached menu request for React's `use()`. */
export function getMenu(): Promise<FoodItem[]> {
  if (!menuPromise) {
    menuPromise = menuService.getMenu().catch((error: unknown) => {
      menuPromise = null;
      throw error;
    });
  }
  return menuPromise;
}
