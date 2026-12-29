import { describe, expect, it } from "vitest";
import { MENU, MENU_BY_ID } from "@/data/menu";
import { EMPTY_FILTERS } from "@/types/menu";
import type { CartItem } from "@/types/order";
import {
  buildSnapshot,
  cartTotal,
  changeQuantity,
  countItems,
  MAX_QUANTITY_PER_ITEM,
  orderFingerprint,
  setQuantity,
  totalPieces,
} from "./cartCalculations";
import { formatRupees } from "./currency";
import { filterMenu, groupByCategory } from "./menuFilters";

const add = (cart: CartItem[], id: string, times: number) => {
  let next = cart;
  for (let i = 0; i < times; i++) next = changeQuantity(next, id, 1);
  return next;
};

describe("cart calculations", () => {
  it("Test 6: 2 Masala Dosa + 2 Medu Vada + 1 Filter Coffee = ₹205", () => {
    let cart: CartItem[] = [];
    cart = add(cart, "masala-dosa", 2);
    cart = add(cart, "medu-vada", 2);
    cart = add(cart, "filter-coffee", 1);
    expect(countItems(cart)).toBe(5);
    expect(cartTotal(cart, MENU_BY_ID)).toBe(205);
    expect(formatRupees(cartTotal(cart, MENU_BY_ID))).toBe("₹205");
  });

  it("Test 7: removing one Masala Dosa gives ₹135", () => {
    let cart = add(add(add([], "masala-dosa", 2), "medu-vada", 2), "filter-coffee", 1);
    cart = changeQuantity(cart, "masala-dosa", -1);
    expect(cartTotal(cart, MENU_BY_ID)).toBe(135);
  });

  it("removes a dish when its quantity reaches zero", () => {
    let cart = add([], "tea", 1);
    cart = changeQuantity(cart, "tea", -1);
    expect(cart).toEqual([]);
    expect(changeQuantity([], "tea", -1)).toEqual([]);
  });

  it("caps quantity and ignores fractional input", () => {
    expect(setQuantity([], "tea", 99)[0].quantity).toBe(MAX_QUANTITY_PER_ITEM);
    expect(setQuantity([], "tea", 2.7)[0].quantity).toBe(2);
  });

  it("keeps serving units consistent: 3 plates of idli = 6 idlis", () => {
    const idli = MENU_BY_ID.get("idli")!;
    expect(idli.piecesPerServing).toBe(2);
    expect(totalPieces(3, idli)).toBe(6);
  });

  it("builds a snapshot with line subtotals and no invented charges", () => {
    const cart = add(add([], "masala-dosa", 2), "filter-coffee", 1);
    const snapshot = buildSnapshot("T3", 4, cart, "  less spicy  ", MENU_BY_ID);
    expect(snapshot.lines.map((l) => [l.foodId, l.quantity, l.subtotal])).toEqual([
      ["masala-dosa", 2, 140],
      ["filter-coffee", 1, 25],
    ]);
    expect(snapshot.total).toBe(165);
    expect(snapshot.totalItems).toBe(3);
    expect(snapshot.specialInstructions).toBe("less spicy");
  });

  it("fingerprint changes with table, guests or dishes, not with item order", () => {
    const a: CartItem[] = [{ foodId: "tea", quantity: 1 }, { foodId: "idli", quantity: 2 }];
    const b: CartItem[] = [{ foodId: "idli", quantity: 2 }, { foodId: "tea", quantity: 1 }];
    expect(orderFingerprint("T1", 2, a)).toBe(orderFingerprint("T1", 2, b));
    expect(orderFingerprint("T1", 2, a)).not.toBe(orderFingerprint("T2", 2, a));
    expect(orderFingerprint("T1", 2, a)).not.toBe(orderFingerprint("T1", 3, a));
    expect(orderFingerprint("T1", 2, a)).not.toBe(orderFingerprint("T1", 2, setQuantity(a, "tea", 2)));
  });
});

describe("menu data", () => {
  it("has 25–40 dishes with unique ids, rupee prices and both diets", () => {
    expect(MENU.length).toBeGreaterThanOrEqual(25);
    expect(MENU.length).toBeLessThanOrEqual(40);
    expect(new Set(MENU.map((m) => m.id)).size).toBe(MENU.length);
    expect(MENU.every((m) => Number.isInteger(m.price) && m.price > 0)).toBe(true);
    expect(MENU.some((m) => m.foodType === "veg")).toBe(true);
    expect(MENU.some((m) => m.foodType === "non-veg")).toBe(true);
  });
});

describe("search and filters (Test 8)", () => {
  it("searches names, categories and descriptions", () => {
    expect(filterMenu(MENU, EMPTY_FILTERS, "dosa").map((m) => m.id)).toEqual(
      expect.arrayContaining(["plain-dosa", "masala-dosa", "ghee-roast"]),
    );
    expect(filterMenu(MENU, EMPTY_FILTERS, "biryani").every((m) => m.category === "biryani")).toBe(true);
    expect(filterMenu(MENU, EMPTY_FILTERS, "tumbler").map((m) => m.id)).toEqual(["filter-coffee"]);
    expect(filterMenu(MENU, EMPTY_FILTERS, "  COFFEE ").map((m) => m.id)).toContain("filter-coffee");
  });

  it("combines diet and category filters", () => {
    const vegBreakfast = filterMenu(MENU, { ...EMPTY_FILTERS, diet: "veg", categories: ["breakfast"] }, "");
    expect(vegBreakfast.length).toBeGreaterThan(0);
    expect(vegBreakfast.every((m) => m.foodType === "veg" && m.category === "breakfast")).toBe(true);
    const nonVegMain = filterMenu(MENU, { ...EMPTY_FILTERS, diet: "non-veg", categories: ["main-course"] }, "");
    expect(nonVegMain.map((m) => m.id).sort()).toEqual(["chicken-fried-rice", "chicken-meals", "fish-curry-meals"]);
  });

  it("supports best sellers and returns nothing for unknown food", () => {
    expect(filterMenu(MENU, { ...EMPTY_FILTERS, bestSellersOnly: true }, "").every((m) => m.isBestSeller)).toBe(true);
    expect(filterMenu(MENU, EMPTY_FILTERS, "pizza")).toEqual([]);
    expect(filterMenu(MENU, { ...EMPTY_FILTERS, diet: "non-veg" }, "dosa")).toEqual([]);
  });

  it("groups results by menu category order", () => {
    const groups = groupByCategory(MENU);
    expect(groups[0].category).toBe("breakfast");
    expect(groups.reduce((n, g) => n + g.items.length, 0)).toBe(MENU.length);
  });
});
