export const TABLE_IDS = ["T1", "T2", "T3", "T4", "T5", "T6", "T7"] as const;

export type TableId = (typeof TABLE_IDS)[number];

export type GuestCount = 1 | 2 | 3 | 4;

export const GUEST_COUNTS: readonly GuestCount[] = [1, 2, 3, 4];

export const MAX_GUESTS_PER_TABLE = 4;

export function isTableId(value: unknown): value is TableId {
  return typeof value === "string" && (TABLE_IDS as readonly string[]).includes(value);
}

export function isGuestCount(value: unknown): value is GuestCount {
  return value === 1 || value === 2 || value === 3 || value === 4;
}

export function tableNumber(id: TableId): number {
  return Number(id.slice(1));
}

export function tableLabel(id: TableId): string {
  return `Table ${tableNumber(id)}`;
}

export function guestLabel(count: GuestCount): string {
  return count === 1 ? "1 Guest" : `${count} Guests`;
}

export function guestOptionLabel(count: GuestCount): string {
  return count === 1 ? "1 Person" : `${count} People`;
}
