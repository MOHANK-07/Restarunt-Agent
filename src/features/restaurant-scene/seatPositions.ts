import { TABLE_IDS, type TableId } from "@/types/restaurant";
import { DOOR, TABLE_POSITIONS, type Point } from "./restaurantLayout";

export type SeatSide = "N" | "E" | "S" | "W";
export const SEAT_SIDES: readonly SeatSide[] = ["N", "E", "S", "W"];

export type Facing = "down" | "up" | "left" | "right";

export interface SeatRef {
  tableId: TableId;
  side: SeatSide;
}

/** Where a seated guest's feet (ground anchor) are. */
const SEAT_OFFSETS: Record<SeatSide, Point> = {
  N: { x: 0, y: -58 },
  S: { x: 0, y: 58 },
  W: { x: -84, y: 2 },
  E: { x: 84, y: 2 },
};

/**
 * Where a guest stands before sliding into the chair. Approaches are beside or
 * in front of each chair, never through its backrest.
 */
const APPROACH_OFFSETS: Record<SeatSide, Point> = {
  N: { x: -40, y: -62 },
  S: { x: 40, y: 60 },
  W: { x: -86, y: 46 },
  E: { x: 86, y: 46 },
};

/** Seated guests face the table. */
export const SEAT_FACING: Record<SeatSide, Facing> = {
  N: "down",
  S: "up",
  W: "right",
  E: "left",
};

export function seatPoint(seat: SeatRef): Point {
  const table = TABLE_POSITIONS[seat.tableId];
  const off = SEAT_OFFSETS[seat.side];
  return { x: table.x + off.x, y: table.y + off.y };
}

export function approachPoint(seat: SeatRef): Point {
  const table = TABLE_POSITIONS[seat.tableId];
  const off = APPROACH_OFFSETS[seat.side];
  return { x: table.x + off.x, y: table.y + off.y };
}

export function sameSeat(a: SeatRef | null | undefined, b: SeatRef | null | undefined): boolean {
  return !!a && !!b && a.tableId === b.tableId && a.side === b.side;
}

export function distance(a: Point, b: Point): number {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

const DOOR_POINT: Point = { x: DOOR.x, y: DOOR.insideY };

/**
 * Seats ordered from farthest to nearest the entrance, so the first guest
 * through the door takes the far seat and nobody blocks anyone else.
 */
export const SEAT_FILL_ORDER: Record<TableId, SeatSide[]> = Object.fromEntries(
  TABLE_IDS.map((tableId) => [
    tableId,
    [...SEAT_SIDES].sort(
      (a, b) => distance(approachPoint({ tableId, side: b }), DOOR_POINT) - distance(approachPoint({ tableId, side: a }), DOOR_POINT),
    ),
  ]),
) as Record<TableId, SeatSide[]>;
