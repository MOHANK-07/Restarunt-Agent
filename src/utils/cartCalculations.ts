import type { FoodItem } from "@/types/menu";
import type { CartItem, OrderLine, OrderSnapshot } from "@/types/order";
import type { GuestCount, TableId } from "@/types/restaurant";

export const MAX_QUANTITY_PER_ITEM = 20;

export function getQuantity(cart: readonly CartItem[], foodId: string): number {
  return cart.find((item) => item.foodId === foodId)?.quantity ?? 0;
}

/** Returns a new cart with `delta` applied to one item. Items at zero are removed. */
export function changeQuantity(cart: readonly CartItem[], foodId: string, delta: number): CartItem[] {
  const current = getQuantity(cart, foodId);
  return setQuantity(cart, foodId, current + delta);
}

export function setQuantity(cart: readonly CartItem[], foodId: string, quantity: number): CartItem[] {
  const next = Math.max(0, Math.min(MAX_QUANTITY_PER_ITEM, Math.floor(quantity)));
  const exists = cart.some((item) => item.foodId === foodId);
  if (next === 0) return cart.filter((item) => item.foodId !== foodId);
  if (!exists) return [...cart, { foodId, quantity: next }];
  return cart.map((item) => (item.foodId === foodId ? { ...item, quantity: next } : item));
}

export function buildOrderLines(cart: readonly CartItem[], menu: ReadonlyMap<string, FoodItem>): OrderLine[] {
  const lines: OrderLine[] = [];
  for (const item of cart) {
    const food = menu.get(item.foodId);
    if (!food || item.quantity <= 0) continue;
    lines.push({
      foodId: food.id,
      name: food.name,
      thumbnail: food.thumbnail,
      foodType: food.foodType,
      unitPrice: food.price,
      quantity: item.quantity,
      subtotal: food.price * item.quantity,
      servingUnit: food.servingUnit,
      piecesPerServing: food.piecesPerServing,
    });
  }
  return lines;
}

export function countItems(cart: readonly CartItem[]): number {
  return cart.reduce((sum, item) => sum + item.quantity, 0);
}

export function cartTotal(cart: readonly CartItem[], menu: ReadonlyMap<string, FoodItem>): number {
  return cart.reduce((sum, item) => sum + (menu.get(item.foodId)?.price ?? 0) * item.quantity, 0);
}

/** Total individual pieces, e.g. 3 plates of idli (2 per plate) = 6. */
export function totalPieces(quantity: number, food: Pick<FoodItem, "piecesPerServing">): number {
  return quantity * food.piecesPerServing;
}

/**
 * A stable identifier for one exact order. Any change to the table, guests
 * or dishes produces a different fingerprint, which invalidates old reviews.
 */
export function orderFingerprint(
  tableId: TableId | null,
  guestCount: GuestCount,
  cart: readonly CartItem[],
): string {
  const items = [...cart]
    .filter((item) => item.quantity > 0)
    .sort((a, b) => a.foodId.localeCompare(b.foodId))
    .map((item) => `${item.foodId}:${item.quantity}`)
    .join(",");
  return `${tableId ?? "none"}|${guestCount}|${items}`;
}

export function buildSnapshot(
  tableId: TableId,
  guestCount: GuestCount,
  cart: readonly CartItem[],
  specialInstructions: string,
  menu: ReadonlyMap<string, FoodItem>,
): OrderSnapshot {
  const lines = buildOrderLines(cart, menu);
  return {
    tableId,
    guestCount,
    lines,
    totalItems: lines.reduce((sum, line) => sum + line.quantity, 0),
    total: lines.reduce((sum, line) => sum + line.subtotal, 0),
    specialInstructions: specialInstructions.trim(),
    fingerprint: orderFingerprint(tableId, guestCount, cart),
  };
}
