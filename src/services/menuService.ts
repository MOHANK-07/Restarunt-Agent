import { IS_MOCK } from "@/config/appMode";
import type { FoodItem } from "@/types/menu";
import { getApiServices } from "./api/client";
import type { MenuService } from "./contracts";
import { mockMenuService } from "./mockRestaurantService";

/** The backend menu (live) or the simulated one (mock build). Never both. */
export const menuService: MenuService = IS_MOCK ? mockMenuService : { getMenu: (options) => getApiServices().menu.getMenu(options) };

let menuPromise: Promise<FoodItem[]> | null = null;
let menuFailed = false;
const names = new Map<string, string>();

/** A dish's name from the menu loaded in this page, if it has loaded. */
export function loadedDishName(foodId: string): string | undefined {
  return names.get(foodId);
}

/**
 * Shared, cached menu request for React's `use()`. A failed request stays cached,
 * so `use()` sees the rejection and the error boundary shows it (dropping it here
 * would make every re-render ask again and never show the error). Try again calls
 * `forgetFailedMenu` first.
 */
export function getMenu(): Promise<FoodItem[]> {
  if (!menuPromise) {
    const request = Promise.resolve().then(() => menuService.getMenu());
    menuPromise = request;
    request.then(
      (items) => {
        for (const item of items) names.set(item.id, item.name);
      },
      () => undefined,
    );
    request.catch(() => {
      if (menuPromise === request) menuFailed = true;
    });
  }
  return menuPromise;
}

/** After a failed menu request: the next `getMenu()` asks the server again. */
export function forgetFailedMenu(): void {
  if (!menuFailed) return;
  menuPromise = null;
  menuFailed = false;
}
