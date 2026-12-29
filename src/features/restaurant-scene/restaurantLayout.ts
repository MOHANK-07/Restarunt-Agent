import type { TableId } from "@/types/restaurant";

/**
 * Logical scene coordinates. Everything (furniture, seats, paths) lives in this
 * 1000 × 900 space; the rendered scene is scaled to fit its container, so
 * resizing never breaks seat positions or walking paths.
 *
 * Projection: a slightly elevated 3/4 view. A point on the floor is (x, y);
 * an object `h` units tall is drawn `h` units higher on screen. Depth order is
 * simply the floor y of each sprite's ground anchor.
 */
export const SCENE_W = 1000;
export const SCENE_H = 900;

/** Floor starts below the back wall. */
export const WALL_BASE_Y = 196;

export interface Point {
  x: number;
  y: number;
}

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** Entrance doorway in the back wall (left). */
export const DOOR = {
  x: 100,
  /** Inner edges of the door opening. */
  left: 62,
  right: 138,
  /** Where guests appear / disappear inside the doorway. */
  thresholdY: 176,
  /** First free floor point inside the restaurant. */
  insideY: 204,
} as const;

export const TABLE_POSITIONS: Record<TableId, Point> = {
  T1: { x: 340, y: 365 },
  T2: { x: 660, y: 365 },
  T3: { x: 180, y: 555 },
  T4: { x: 500, y: 555 },
  T5: { x: 820, y: 555 },
  T6: { x: 340, y: 745 },
  T7: { x: 660, y: 745 },
};

/** Spots near the entrance where guests wait before a table is chosen. */
export const WAITING_SPOTS: Point[] = [
  { x: 100, y: 252 },
  { x: 140, y: 268 },
  { x: 66, y: 276 },
  { x: 116, y: 300 },
];

/** Static props that guests must walk around (floor footprints). */
export const PROP_FOOTPRINTS = {
  reception: { x: 172, y: 200, w: 128, h: 50 },
  wallPlant: { x: 318, y: 200, w: 36, h: 30 },
  waiter: { x: 722, y: 234, w: 28, h: 22 },
  kitchenCounter: { x: 786, y: 200, w: 192, h: 48 },
  frontPlantLeft: { x: 22, y: 826, w: 56, h: 50 },
  frontPlantRight: { x: 922, y: 826, w: 56, h: 50 },
} satisfies Record<string, Rect>;

/** Table footprint, relative to the table centre. */
export const TABLE_FOOTPRINT: Rect = { x: -70, y: -38, w: 140, h: 76 };

/** Chair footprints relative to the table centre. */
export const CHAIR_FOOTPRINTS = {
  N: { x: -17, y: -72, w: 34, h: 26 },
  S: { x: -17, y: 46, w: 34, h: 26 },
  W: { x: -100, y: -12, w: 30, h: 28 },
  E: { x: 70, y: -12, w: 30, h: 28 },
} satisfies Record<string, Rect>;

function offset(rect: Rect, by: Point): Rect {
  return { x: rect.x + by.x, y: rect.y + by.y, w: rect.w, h: rect.h };
}

/** Everything that blocks walking, in floor coordinates (not yet inflated). */
export function buildObstacles(): Rect[] {
  const walls: Rect[] = [
    // Back wall, split around the door opening.
    { x: 0, y: 0, w: DOOR.left, h: 206 },
    { x: DOOR.right, y: 0, w: SCENE_W - DOOR.right, h: 206 },
    { x: DOOR.left, y: 0, w: DOOR.right - DOOR.left, h: DOOR.thresholdY },
    // Side and front edges of the room.
    { x: 0, y: 0, w: 22, h: SCENE_H },
    { x: SCENE_W - 22, y: 0, w: 22, h: SCENE_H },
    { x: 0, y: SCENE_H - 24, w: SCENE_W, h: 24 },
  ];
  const furniture: Rect[] = [];
  for (const center of Object.values(TABLE_POSITIONS)) {
    furniture.push(offset(TABLE_FOOTPRINT, center));
    for (const chair of Object.values(CHAIR_FOOTPRINTS)) furniture.push(offset(chair, center));
  }
  return [...walls, ...Object.values(PROP_FOOTPRINTS), ...furniture];
}
