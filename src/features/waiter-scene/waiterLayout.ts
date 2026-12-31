/**
 * Where the waiter works on the restaurant floor. Everything is in the
 * restaurant scene's logical space (1000 × 900; see restaurantLayout.ts):
 * floor points are (x, y), and objects on a counter or table are placed by
 * their drawn position. Paths use the restaurant's own obstacles and
 * path finding, so the waiter walks around the same furniture as the guests.
 */
import { buildObstacles, PROP_FOOTPRINTS, TABLE_POSITIONS, type Point } from "@/features/restaurant-scene/restaurantLayout";
import { planSeating } from "@/features/restaurant-scene/seatAssignment";
import { SEAT_FILL_ORDER, type Facing, type SeatSide } from "@/features/restaurant-scene/seatPositions";
import { buildNavGrid, type NavGrid } from "@/features/restaurant-scene/walkingPaths";
import type { GuestCount, TableId } from "@/types/restaurant";

export type { Facing, Point };

/** The waiter's waiting area: beside the kitchen pass, where the restaurant scene shows him. */
export const HOME: Point = { x: 736, y: 252 };

/** In front of the kitchen counter (the pass), facing it. */
export const PASS_SPOT: Point = { x: 906, y: 272 };
/** In front of the reception desk, where the bill is printed. */
export const RECEPTION_SPOT: Point = { x: 228, y: 274 };

/** Dishes and service items waiting on the kitchen counter (drawn positions). */
export const PASS_SLOTS: readonly Point[] = [
  { x: 902, y: 197 },
  { x: 936, y: 197 },
  { x: 890, y: 183 },
  { x: 922, y: 183 },
  { x: 950, y: 186 },
];
/** The bill comes from the register on the reception desk. */
export const REGISTER_SLOT: Point = { x: 246, y: 186 };

/** The pass bell on the kitchen counter, rung when a dish is ready. */
export const PASS_BELL: Point = { x: 964, y: 178 };

/** Logical units per second (a little slower than guests: he carries a tray). */
export const WAITER_SPEED = 205;

/** Where the waiter stands to serve a table: behind its right-hand corner, clear of every chair. */
export function serveSpot(tableId: TableId): Point {
  const table = TABLE_POSITIONS[tableId];
  return { x: table.x + 56, y: table.y - 60 };
}

/** Drawn place settings on a table top, relative to its centre (see RestaurantTable.tsx). */
export const PLACE_SETTINGS: Record<SeatSide, Point> = {
  N: { x: 0, y: -49 },
  S: { x: 0, y: -6 },
  W: { x: -49, y: -27 },
  E: { x: 49, y: -27 },
};

/** Sides the seating engine seats a newly arrived party at (the scene seats them the same way). */
export function seatedSides(tableId: TableId, guests: GuestCount): SeatSide[] {
  return planSeating([], { tableId, count: guests }).spawn.flatMap((goal) => (goal.type === "seat" ? [goal.seat.side] : []));
}

/** Place settings in serving order: the seated guests' first, then the empty places. */
export function servingSides(tableId: TableId, guests: GuestCount): SeatSide[] {
  const seated = seatedSides(tableId, guests);
  return [...seated, ...SEAT_FILL_ORDER[tableId].filter((side) => !seated.includes(side))];
}

const at = (tableId: TableId, offset: Point): Point => {
  const table = TABLE_POSITIONS[tableId];
  return { x: table.x + offset.x, y: table.y + offset.y };
};

/** Table slots (drawn positions) for each kind of item. */
export const TABLE_SLOTS = {
  dish: (tableId: TableId, side: SeatSide) => at(tableId, PLACE_SETTINGS[side]),
  glass: (tableId: TableId, side: SeatSide) => at(tableId, { x: PLACE_SETTINGS[side].x + 15, y: PLACE_SETTINGS[side].y - 7 }),
  cutlery: (tableId: TableId, side: SeatSide) => at(tableId, { x: PLACE_SETTINGS[side].x - 17, y: PLACE_SETTINGS[side].y + 1 }),
  tissues: (tableId: TableId) => at(tableId, { x: -52, y: -6 }),
  bill: (tableId: TableId) => at(tableId, { x: 50, y: -5 }),
  /** Centre of the table top, where the cloth wipes. */
  centre: (tableId: TableId) => at(tableId, { x: 0, y: -28 }),
};

/** Most dishes, glasses and cutlery sets drawn on a table: one per place setting. */
export const MAX_PLACES = 4;

/**
 * Where the tray sits relative to the waiter's feet. Carried high on the
 * screen-left hand in the front and back views, ahead of him in the side view;
 * held low beside the table while serving.
 */
export function trayOffset(facing: Facing, mode: "high" | "low"): Point {
  if (mode === "high") {
    if (facing === "left") return { x: -11, y: -64 };
    if (facing === "right") return { x: 11, y: -64 };
    return { x: -20, y: -65 };
  }
  if (facing === "left") return { x: -7, y: -29 };
  if (facing === "right") return { x: 7, y: -29 };
  return { x: -22, y: -30 };
}

/** Slots on the tray, relative to its centre. Up to five items (four glasses and the jug). */
export const TRAY_SLOTS: readonly Point[] = [
  { x: -7, y: -2 },
  { x: 7, y: -2 },
  { x: 0, y: -6 },
  { x: -9, y: 1 },
  { x: 9, y: 1 },
];

/** Where the jug is held while pouring, relative to the glass. */
export const POUR_OFFSET: Point = { x: -6, y: -16 };

/** The waiter's own grid: the restaurant's obstacles without the standing waiter prop (that is him). */
let grid: NavGrid | null = null;
export function waiterGrid(): NavGrid {
  grid ??= buildNavGrid(buildObstacles().filter((rect) => rect !== PROP_FOOTPRINTS.waiter));
  return grid;
}

/** Stacking, as the restaurant: 100 + floor y. */
export const Z_BASE = 100;
export const depthOf = (floorY: number) => Z_BASE + Math.round(floorY);
/** Above a table top (its sprite's depth is the table's floor y). */
export const tableItemZ = (tableId: TableId) => depthOf(TABLE_POSITIONS[tableId].y) + 1;
/** Above the kitchen counter and reception desk sprites. */
export const COUNTER_ITEM_Z = depthOf(252) + 1;
export const RECEPTION_ITEM_Z = depthOf(254) + 1;
