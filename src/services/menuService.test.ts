import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FoodItem } from "@/types/menu";

const getMenuMock = vi.fn<() => Promise<FoodItem[]>>();
vi.mock("./api/client", () => ({ getApiServices: () => ({ menu: { getMenu: getMenuMock } }) }));

const { forgetFailedMenu, getMenu } = await import("./menuService");

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("the shared menu request", () => {
  beforeEach(() => {
    getMenuMock.mockReset();
    forgetFailedMenu();
  });

  it("keeps a failed request, so React's use() sees the error instead of asking again on every render", async () => {
    getMenuMock.mockRejectedValueOnce(new Error("502"));
    const first = getMenu();
    await expect(first).rejects.toThrow("502");
    await tick();
    expect(getMenu()).toBe(first);
    expect(getMenu()).toBe(first);
    expect(getMenuMock).toHaveBeenCalledTimes(1);

    // Try again: one new request.
    getMenuMock.mockResolvedValueOnce([]);
    forgetFailedMenu();
    const second = getMenu();
    expect(second).not.toBe(first);
    await expect(second).resolves.toEqual([]);
    expect(getMenuMock).toHaveBeenCalledTimes(2);
    // A loaded menu is never dropped by Try again.
    forgetFailedMenu();
    expect(getMenu()).toBe(second);
  });
});
