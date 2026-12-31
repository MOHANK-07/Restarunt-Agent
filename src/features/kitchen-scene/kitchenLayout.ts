/**
 * Geometry of the kitchen stage, in logical units (the stage is scaled to fit).
 * Same three-quarter view as the restaurant floor: the back wall at the top,
 * a back counter against it, an aisle where the cooks walk, then the cooking
 * line facing the viewer. Its right end is the serving counter (the pass).
 * Points are floor anchors (a cook's feet, a plate's centre).
 */
export interface Point {
  x: number;
  y: number;
}

export const KITCHEN_W = 1100;
export const KITCHEN_H = 640;

/** On narrow screens the camera shows this much of the width and follows the cooks. */
export const NARROW_VIEW_W = 700;

/** Feet line of the aisle between the back counter and the cooking line. */
export const AISLE_Y = 420;
/** Feet line of a cook standing behind the cooking line (hidden from the hips down). */
export const LINE_Y = 492;

/** The cooking line: top surface from `back` to `front`, then its front face down to `floor`. */
export const COUNTER = { left: 16, right: 1084, back: 460, front: 522, floor: 570 } as const;
/** The serving counter at the right end of the line. */
export const PASS = { left: 764, right: 1084 } as const;

export const STATION_IDS = ["steamer", "tawa", "stove", "fryer", "drinks"] as const;
export type StationId = (typeof STATION_IDS)[number];

export interface StationPlace {
  /** Centre of the equipment on the counter. */
  x: number;
  /** Where the cook stands to work it. */
  workX: number;
  /** In captions: "the idli steamer". */
  name: string;
}

export const STATIONS: Record<StationId, StationPlace> = {
  steamer: { x: 86, workX: 158, name: "idli steamer" },
  tawa: { x: 254, workX: 254, name: "dosa griddle" },
  stove: { x: 436, workX: 436, name: "stove" },
  fryer: { x: 592, workX: 592, name: "frying station" },
  drinks: { x: 704, workX: 704, name: "drinks and dessert counter" },
};

/** Plate spots on the serving counter: the front row first, then the back row. */
export const PASS_SLOTS: readonly Point[] = [
  { x: 818, y: 506 },
  { x: 906, y: 506 },
  { x: 994, y: 506 },
  { x: 818, y: 476 },
  { x: 906, y: 476 },
  { x: 994, y: 476 },
];
export const MAX_PLATES = PASS_SLOTS.length;

export const BELL: Point = { x: 1066, y: 474 };
/** The head chef's place at the pass, beside the bell. */
export const EXPO_SPOT: Point = { x: 1042, y: LINE_Y };

/** The ticket printer on the wall and the rail the ticket hangs on. */
export const TICKET = { printer: { x: 1046, y: 150 }, hang: { x: 958, y: 158 } } as const;

export const CHEF_IDS = ["head", "cookA", "cookB"] as const;
export type ChefId = (typeof CHEF_IDS)[number];

/** Where each cook waits in the aisle. */
export const CHEF_HOMES: Record<ChefId, Point> = {
  head: { x: 958, y: AISLE_Y },
  cookA: { x: 318, y: AISLE_Y },
  cookB: { x: 560, y: AISLE_Y },
};

/** Logical units per second (the restaurant's pace for figures 1.5 times as tall). */
export const WALK_SPEED = 300;

/** Characters are drawn 1.5 times their restaurant size (a closer camera). */
export const COOK_SCALE = 1.5;

/** Drawing box of a cook around the feet (the character viewBox is -30 -94 60 100). */
export const COOK_BOX = { left: -30 * COOK_SCALE, top: -94 * COOK_SCALE, width: 60 * COOK_SCALE, height: 100 * COOK_SCALE } as const;

/** Drawing box of a plate sprite around the plate's centre. */
export const PLATE_BOX = { left: -62, top: -84, width: 124, height: 104 } as const;

/** Plated dishes are drawn larger than life so they read at phone size. */
export const PLATE_SCALE = 1.25;

/** Stacking: floor sprites use 100 + y; these sit above the floor. */
export const Z = {
  counter: 700,
  lineCook: 710,
  placedPlate: 715,
  tall: 720,
  effects: 725,
  bubble: 900,
} as const;
