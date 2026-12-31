/**
 * The kitchen animation as data: a pure, deterministic timeline built from the
 * confirmed order. Nothing here touches the DOM, so the whole sequence (who
 * walks where, when each plate is made and served) is unit-tested; the
 * director only samples it at the current time.
 *
 * Sequence: the ticket prints and is hung, the head chef calls it out, the
 * cooks acknowledge, walk to the stations the dishes need, cook, plate each
 * dish and carry it (two at a time) to the serving counter. The head chef
 * rings the bell when the last plate is down. It always runs in seconds,
 * whatever the restaurant's estimated preparation time is.
 */
import { countsPieces, dishSpecFor, PIECE_LIMIT, type DishSpec } from "./kitchenDishes";
import {
  AISLE_Y,
  CHEF_HOMES,
  CHEF_IDS,
  EXPO_SPOT,
  LINE_Y,
  MAX_PLATES,
  PASS,
  PASS_SLOTS,
  STATION_IDS,
  STATIONS,
  TICKET,
  WALK_SPEED,
  type ChefId,
  type Point,
  type StationId,
} from "./kitchenLayout";

export type Facing = "down" | "up" | "left" | "right";

/** What a cook is doing; CSS poses the arms (and shows a tool) from it. */
export type CookAction = "idle" | "read" | "call" | "ack" | "work" | "plate" | "place" | "ring";

/** What the cook holds while working a station. */
export type Tool = "lid" | "ladle" | "spoon" | "skimmer" | "jug";

/** `line`: behind the cooking line, legs hidden and drawn above the counter. */
export type Zone = "floor" | "line";

export interface KitchenOrderLine {
  foodId: string;
  name: string;
  /** Servings ordered. */
  quantity: number;
  /** Pieces in one serving (2 idlis per plate). */
  piecesPerServing: number;
}

export interface KitchenOrder {
  orderId: string;
  tableLabel: string;
  lines: KitchenOrderLine[];
}

export interface PlanDish {
  index: number;
  foodId: string;
  name: string;
  quantity: number;
  /** quantity × piecesPerServing: what is drawn and said ("6 idlis"). */
  pieces: number;
  spec: DishSpec;
  /** "6 idlis", "1 masala dosa". */
  phrase: string;
  /** Short ticket line: "6 idli". */
  ticketLine: string;
  /** Drawn on a plate on the serving counter (at most six dishes are). */
  visible: boolean;
}

export interface PlateTrack {
  dish: number;
  slot: number;
  at: Point;
  chef: ChefId;
  /** 0: the cook's left hand, 1: the right. */
  hand: 0 | 1;
  /** Carried with another plate (one in each hand). */
  pair: boolean;
  /** Appears in the cook's hand. */
  tPlated: number;
  /** Leaves the hand for the counter... */
  tPlaceStart: number;
  /** ...and rests there. */
  tPlaced: number;
}

/** One serving or piece shown in a pan, steamer or glass while it cooks. */
export interface StationUnit {
  dish: number;
}

export interface StationTrack {
  id: StationId;
  dishes: number[];
  chef: ChefId;
  /** Units in the pan (capped per station). */
  units: StationUnit[];
  tStart: number;
  tDone: number;
  /** Everything has been plated. */
  tEmpty: number;
}

export type Segment =
  | { kind: "stay"; t0: number; t1: number; at: Point; facing: Facing; action: CookAction; tool?: Tool; zone: Zone; holding: number }
  | { kind: "walk"; t0: number; t1: number; path: Point[]; cumulative: number[]; length: number; holding: number };

export interface ChefTrack {
  id: ChefId;
  segments: Segment[];
}

export interface Bubble {
  chef: ChefId;
  t0: number;
  t1: number;
  text: string;
}

export type StepId = "ticket" | "acknowledge" | "walk" | "cook" | "plate" | "serve" | "done";

export interface Step {
  id: StepId;
  t: number;
  text: string;
}

export interface KitchenPlan {
  order: KitchenOrder;
  dishes: PlanDish[];
  stations: StationTrack[];
  chefs: ChefTrack[];
  plates: PlateTrack[];
  ticket: { tPrint: number; tPrinted: number; tHung: number };
  bell: { t: number };
  bubbles: Bubble[];
  steps: Step[];
  duration: number;
  /** Dishes cooked but not drawn on the serving counter (more than six). */
  hiddenDishes: number;
}

// ---------------------------------------------------------------------------
// Timing (seconds)

export const TIMING = {
  printStart: 0.25,
  printEnd: 1.1,
  hung: 1.7,
  readStart: 1.0,
  callStart: 2.05,
  callEnd: 3.25,
  lookStart: 2.05,
  ackStart: 2.75,
  ackEnd: 3.65,
  workStart: 3.7,
  plateEach: 0.8,
  /** Into a plate action, when the plate shows in the hand. */
  plateAppears: 0.45,
  placeEach: 0.6,
  placeMove: 0.4,
  /** Turning on the spot before walking (and after arriving). */
  ring: 1.0,
  settle: 1.2,
} as const;

const COOK_TIME: Record<StationId, number> = { steamer: 3.6, tawa: 3.9, stove: 3.4, fryer: 3.3, drinks: 2.5 };
const EXTRA_DISH_TIME = 0.5;
const MAX_EXTRA_TIME = 1.5;
/** The head chef runs the pass and cooks only when both cooks are busy. */
const HEAD_CHEF_PENALTY = 1.0;
const UNITS_PER_STATION: Record<StationId, number> = { steamer: 8, tawa: 2, stove: 2, fryer: 5, drinks: 3 };
const STATION_TOOLS: Record<StationId, Tool> = { steamer: "lid", tawa: "ladle", stove: "spoon", fryer: "skimmer", drinks: "jug" };

// ---------------------------------------------------------------------------
// Words

function plural(count: number, [one, many]: [string, string]): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function joinList(items: string[]): string {
  if (items.length <= 1) return items[0] ?? "";
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

function cookingCaption(dishes: PlanDish[]): string {
  if (dishes.length > 4) {
    const stations = new Set(dishes.map((dish) => dish.spec.station)).size;
    return `Cooking ${dishes.length} dishes at ${stations === 1 ? "one station" : `${stations} stations`}.`;
  }
  const byVerb = new Map<string, string[]>();
  for (const dish of dishes) byVerb.set(dish.spec.verb, [...(byVerb.get(dish.spec.verb) ?? []), dish.phrase]);
  return `${capitalize(joinList([...byVerb].map(([verb, phrases]) => `${verb} ${joinList(phrases)}`)))}.`;
}

// ---------------------------------------------------------------------------
// Motion helpers

function samePoint(a: Point, b: Point) {
  return Math.abs(a.x - b.x) < 0.01 && Math.abs(a.y - b.y) < 0.01;
}

/** Cooks step back into the aisle, walk along it and step in at the target. */
export function route(from: Point, to: Point): Point[] {
  const points: Point[] = [from];
  const push = (point: Point) => {
    if (!samePoint(points[points.length - 1], point)) points.push(point);
  };
  if (from.x !== to.x || from.y !== to.y) {
    if (from.y !== AISLE_Y && from.x !== to.x) push({ x: from.x, y: AISLE_Y });
    if (from.x !== to.x) push({ x: to.x, y: AISLE_Y });
    push(to);
  }
  return points;
}

function pathLength(path: Point[]): { cumulative: number[]; length: number } {
  const cumulative = [0];
  for (let i = 1; i < path.length; i++) {
    cumulative.push(cumulative[i - 1] + Math.hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y));
  }
  return { cumulative, length: cumulative[cumulative.length - 1] };
}

/** Includes a short speed-up and slow-down. */
export function walkDuration(length: number): number {
  return length <= 0 ? 0 : length / WALK_SPEED + 0.25;
}

class TrackBuilder {
  readonly segments: Segment[] = [];
  t = 0;
  facing: Facing = "down";

  constructor(
    readonly id: ChefId,
    public pos: Point,
  ) {}

  stay(duration: number, action: CookAction, options: { facing?: Facing; tool?: Tool; holding?: number } = {}): { t0: number; t1: number } {
    const t0 = this.t;
    const t1 = t0 + duration;
    if (options.facing) this.facing = options.facing;
    if (duration > 0) {
      this.segments.push({
        kind: "stay",
        t0,
        t1,
        at: this.pos,
        facing: this.facing,
        action,
        tool: options.tool,
        zone: this.pos.y === LINE_Y ? "line" : "floor",
        holding: options.holding ?? 0,
      });
    }
    this.t = t1;
    return { t0, t1 };
  }

  walkTo(to: Point, holding = 0): void {
    const path = route(this.pos, to);
    if (path.length < 2) return;
    const { cumulative, length } = pathLength(path);
    const t0 = this.t;
    const t1 = t0 + walkDuration(length);
    this.segments.push({ kind: "walk", t0, t1, path, cumulative, length, holding });
    this.t = t1;
    this.pos = to;
    const a = path[path.length - 2];
    this.facing = directionFacing(to.x - a.x, to.y - a.y, this.facing);
  }

  /** Waits (doing `action`) until time `t`. */
  until(t: number, action: CookAction = "idle", facing?: Facing): void {
    if (t > this.t) this.stay(t - this.t, action, { facing });
  }

  /** Time to walk from here to `to`. */
  walkTime(to: Point): number {
    return walkDuration(pathLength(route(this.pos, to)).length);
  }
}

function directionFacing(dx: number, dy: number, previous: Facing): Facing {
  if (Math.abs(dx) < 1e-6 && Math.abs(dy) < 1e-6) return previous;
  if (Math.abs(dx) >= Math.abs(dy)) return dx > 0 ? "right" : "left";
  return dy > 0 ? "down" : "up";
}

// ---------------------------------------------------------------------------
// Plan

function toDishes(order: KitchenOrder): PlanDish[] {
  return order.lines
    .filter((line) => Number.isInteger(line.quantity) && line.quantity > 0)
    .map((line, index) => {
      const spec = dishSpecFor(line.foodId, line.name);
      const pieces = line.quantity * Math.max(1, Math.round(line.piecesPerServing) || 1);
      return {
        index,
        foodId: line.foodId,
        name: line.name,
        quantity: line.quantity,
        pieces,
        spec,
        phrase: plural(pieces, spec.noun),
        ticketLine: `${pieces} ${spec.noun[0]}`,
        visible: false,
      };
    });
}

/** At most six plates fit on the counter: take dishes round-robin so every station used shows one. */
function chooseVisible(dishes: PlanDish[]): void {
  const queues = STATION_IDS.map((id) => dishes.filter((dish) => dish.spec.station === id));
  let picked = 0;
  for (let round = 0; picked < MAX_PLATES; round++) {
    let any = false;
    for (const queue of queues) {
      if (picked >= MAX_PLATES) break;
      const dish = queue[round];
      if (!dish) continue;
      dish.visible = true;
      picked++;
      any = true;
    }
    if (!any) break;
  }
}

function stationUnits(id: StationId, dishes: PlanDish[]): StationUnit[] {
  const units: StationUnit[] = [];
  const limit = UNITS_PER_STATION[id];
  // One of each dish first, then the rest of the pieces, so every dish shows.
  for (const dish of dishes) if (units.length < limit) units.push({ dish: dish.index });
  for (const dish of dishes) {
    const extra = id === "stove" ? 0 : Math.min(dish.pieces, countsPieces(dish.spec.art) ? (PIECE_LIMIT[dish.spec.art] ?? 1) : 3) - 1;
    for (let i = 0; i < extra && units.length < limit; i++) units.push({ dish: dish.index });
  }
  if (id === "stove") {
    // One pot and one wok at most.
    const pot = dishes.find((dish) => dish.spec.vessel !== "wok");
    const wok = dishes.find((dish) => dish.spec.vessel === "wok");
    return [pot, wok].filter((dish): dish is PlanDish => !!dish).map((dish) => ({ dish: dish.index }));
  }
  return units.sort((a, b) => a.dish - b.dish);
}

export function buildKitchenPlan(order: KitchenOrder): KitchenPlan {
  const dishes = toDishes(order);
  chooseVisible(dishes);

  const builders = Object.fromEntries(CHEF_IDS.map((id) => [id, new TrackBuilder(id, CHEF_HOMES[id])])) as Record<ChefId, TrackBuilder>;
  const head = builders.head;
  const cooks = [builders.cookA, builders.cookB];

  // Ticket in, called out, acknowledged.
  head.stay(TIMING.readStart, "idle", { facing: "down" });
  head.stay(TIMING.callStart - TIMING.readStart, "read", { facing: "up" });
  head.stay(TIMING.callEnd - TIMING.callStart, "call", { facing: "down" });
  for (const cook of cooks) {
    cook.stay(TIMING.lookStart, "idle", { facing: "down" });
    cook.stay(TIMING.ackStart - TIMING.lookStart, "idle", { facing: "right" });
    cook.stay(TIMING.ackEnd - TIMING.ackStart, "ack", { facing: "right" });
    cook.until(TIMING.workStart, "idle");
  }

  const groups = STATION_IDS.map((id) => ({ id, dishes: dishes.filter((dish) => dish.spec.station === id) })).filter((group) => group.dishes.length > 0);
  const plates: PlateTrack[] = [];
  const stations: StationTrack[] = [];
  let nextSlot = 0;
  const cooking = new Set<ChefId>();

  for (const group of groups) {
    const place = STATIONS[group.id];
    const workSpot = { x: place.workX, y: LINE_Y };
    const candidates = [builders.cookA, builders.cookB, head];
    let chef = candidates[0];
    let best = Infinity;
    for (const candidate of candidates) {
      const cost = candidate.t + candidate.walkTime(workSpot) + (candidate === head ? HEAD_CHEF_PENALTY : 0);
      if (cost < best - 1e-9) {
        best = cost;
        chef = candidate;
      }
    }
    cooking.add(chef.id);

    chef.walkTo(workSpot);
    const visible = group.dishes.filter((dish) => dish.visible);
    const cookTime = COOK_TIME[group.id] + Math.min(MAX_EXTRA_TIME, EXTRA_DISH_TIME * (visible.length - 1));
    const work = chef.stay(cookTime, "work", { facing: "down", tool: STATION_TOOLS[group.id] });
    const track: StationTrack = {
      id: group.id,
      dishes: group.dishes.map((dish) => dish.index),
      chef: chef.id,
      units: stationUnits(group.id, visible),
      tStart: work.t0,
      tDone: work.t1,
      tEmpty: work.t1,
    };

    for (let first = 0; first < visible.length; first += 2) {
      const trip = visible.slice(first, first + 2);
      chef.walkTo(workSpot);
      const tripPlates: PlateTrack[] = [];
      trip.forEach((dish, hand) => {
        const plating = chef.stay(TIMING.plateEach, "plate", { facing: "down", holding: hand });
        const slot = nextSlot++;
        const plate: PlateTrack = {
          dish: dish.index,
          slot,
          at: PASS_SLOTS[slot],
          chef: chef.id,
          hand: hand as 0 | 1,
          pair: trip.length === 2,
          tPlated: plating.t0 + TIMING.plateAppears,
          tPlaceStart: 0,
          tPlaced: 0,
        };
        tripPlates.push(plate);
        track.tEmpty = plate.tPlated;
      });
      const standX = tripPlates.reduce((sum, plate) => sum + plate.at.x, 0) / tripPlates.length;
      chef.walkTo({ x: standX, y: LINE_Y }, tripPlates.length);
      tripPlates.forEach((plate) => {
        // The arms keep the trip's carrying pose until both plates are down.
        const placing = chef.stay(TIMING.placeEach, "place", { facing: "down", holding: tripPlates.length });
        plate.tPlaceStart = placing.t0;
        plate.tPlaced = placing.t0 + TIMING.placeMove;
      });
      plates.push(...tripPlates);
    }
    stations.push(track);
  }

  // The head chef runs the pass, then rings the bell once the last plate is down.
  if (!cooking.has("head")) head.walkTo(EXPO_SPOT);
  const lastPlaced = plates.reduce<number>((latest, plate) => Math.max(latest, plate.tPlaced), TIMING.workStart);
  if (cooking.has("head")) head.walkTo(EXPO_SPOT);
  head.until(lastPlaced + 0.2, "idle", "down");
  const ring = head.stay(TIMING.ring, "ring", { facing: "down" });
  const bell = { t: ring.t0 };

  // Cooks go back to their places in the aisle.
  for (const cook of cooks) {
    if (cooking.has(cook.id)) {
      cook.walkTo(CHEF_HOMES[cook.id]);
      cook.stay(0.3, "idle", { facing: "down" });
    }
  }

  const duration = Math.max(ring.t1 + TIMING.settle, ...cooks.map((cook) => cook.t + 0.4));
  for (const builder of Object.values(builders)) builder.until(duration, "idle", "down");

  const visibleDishes = dishes.filter((dish) => dish.visible);
  const firstPlate = plates.reduce((first, plate) => Math.min(first, plate.tPlated - TIMING.plateAppears), Infinity);
  const firstPlace = plates.reduce((first, plate) => Math.min(first, plate.tPlaceStart), Infinity);
  const firstCook = stations.reduce((first, station) => Math.min(first, station.tStart), Infinity);
  const stationNames = groups.map((group) => `the ${STATIONS[group.id].name}`);
  const steps: Step[] = [
    { id: "ticket", t: 0, text: `The order ticket for ${order.tableLabel} arrives in the kitchen.` },
    { id: "acknowledge", t: TIMING.callStart, text: "The head chef calls out the order and the cooks acknowledge it." },
    {
      id: "walk",
      t: TIMING.workStart,
      text:
        groups.length === 1
          ? `A cook heads to ${stationNames[0]}.`
          : groups.length <= 3
            ? `The cooks head to ${joinList(stationNames)}.`
            : `The cooks head to ${groups.length} stations.`,
    },
    { id: "cook", t: Number.isFinite(firstCook) ? firstCook : TIMING.workStart, text: cookingCaption(dishes) },
    { id: "plate", t: Number.isFinite(firstPlate) ? firstPlate : TIMING.workStart, text: "Each dish is plated." },
    { id: "serve", t: Number.isFinite(firstPlace) ? firstPlace : TIMING.workStart, text: "The plates go onto the serving counter." },
    {
      id: "done",
      t: bell.t,
      text: visibleDishes.length === 1 ? "Your dish is on the serving counter." : "Your dishes are on the serving counter.",
    },
  ];

  return {
    order,
    dishes,
    stations,
    chefs: CHEF_IDS.map((id) => ({ id, segments: builders[id].segments })),
    plates,
    ticket: { tPrint: TIMING.printStart, tPrinted: TIMING.printEnd, tHung: TIMING.hung },
    bell,
    bubbles: [
      { chef: "head", t0: TIMING.callStart + 0.1, t1: TIMING.callEnd + 0.2, text: `Order in, ${order.tableLabel}!` },
      ...cooks.map((cook) => ({ chef: cook.id, t0: TIMING.ackStart + 0.05, t1: TIMING.ackEnd + 0.1, text: "Yes, chef!" })),
    ],
    steps,
    duration,
    hiddenDishes: dishes.length - visibleDishes.length,
  };
}

// ---------------------------------------------------------------------------
// Sampling

export interface CookState {
  x: number;
  y: number;
  facing: Facing;
  pose: "stand" | "walk";
  action: CookAction;
  tool?: Tool;
  zone: Zone;
  holding: number;
}

function segmentAt(segments: Segment[], t: number): Segment {
  let low = 0;
  let high = segments.length - 1;
  if (t <= segments[0].t0) return segments[0];
  while (low < high) {
    const mid = (low + high + 1) >> 1;
    if (segments[mid].t0 <= t) low = mid;
    else high = mid - 1;
  }
  return segments[low];
}

/** Distance along a walk at time `tau` into it, easing in and out. */
function distanceAt(length: number, total: number, tau: number): number {
  const ramp = Math.min(0.22, total / 3);
  const speed = length / (total - ramp);
  if (tau <= 0) return 0;
  if (tau >= total) return length;
  if (tau < ramp) return (0.5 * speed * tau * tau) / ramp;
  if (tau <= total - ramp) return 0.5 * speed * ramp + speed * (tau - ramp);
  return length - (0.5 * speed * (total - tau) ** 2) / ramp;
}

export function cookStateAt(track: ChefTrack, t: number): CookState {
  const segment = segmentAt(track.segments, t);
  if (segment.kind === "stay") {
    return {
      x: segment.at.x,
      y: segment.at.y,
      facing: segment.facing,
      pose: "stand",
      action: segment.action,
      tool: segment.tool,
      zone: segment.zone,
      holding: segment.holding,
    };
  }
  const s = distanceAt(segment.length, segment.t1 - segment.t0, Math.min(t, segment.t1) - segment.t0);
  const { path, cumulative } = segment;
  let i = 1;
  while (i < cumulative.length - 1 && cumulative[i] < s) i++;
  const a = path[i - 1];
  const b = path[i];
  const span = cumulative[i] - cumulative[i - 1] || 1;
  const u = Math.min(1, Math.max(0, (s - cumulative[i - 1]) / span));
  const done = t >= segment.t1;
  return {
    x: a.x + (b.x - a.x) * u,
    y: a.y + (b.y - a.y) * u,
    facing: directionFacing(b.x - a.x, b.y - a.y, "down"),
    pose: done ? "stand" : "walk",
    action: "idle",
    zone: "floor",
    holding: segment.holding,
  };
}

export type PlateState =
  | { kind: "hidden" }
  | { kind: "held"; chef: ChefId; hand: 0 | 1 }
  | { kind: "placing"; from: 0 | 1; chef: ChefId; progress: number }
  | { kind: "placed" };

export function plateStateAt(plate: PlateTrack, t: number): PlateState {
  if (t < plate.tPlated) return { kind: "hidden" };
  if (t < plate.tPlaceStart) return { kind: "held", chef: plate.chef, hand: plate.hand };
  if (t < plate.tPlaced) return { kind: "placing", from: plate.hand, chef: plate.chef, progress: (t - plate.tPlaceStart) / (plate.tPlaced - plate.tPlaceStart) };
  return { kind: "placed" };
}

/** Where a held plate sits relative to the cook's feet. */
export function handOffset(facing: Facing, hand: 0 | 1, pair: boolean): Point {
  switch (facing) {
    case "down":
      return pair ? { x: hand === 0 ? -24 : 24, y: -42 } : { x: 0, y: -44 };
    case "up":
      return { x: hand === 0 ? -22 : 22, y: -46 };
    case "left":
    case "right": {
      const ahead = facing === "right" ? 1 : -1;
      return hand === 0 ? { x: ahead * 26, y: -44 } : { x: ahead * 18, y: -58 };
    }
  }
}

export type StationState = "off" | "cooking" | "ready" | "served";

export function stationStateAt(track: StationTrack, t: number): { state: StationState; progress: number } {
  if (t < track.tStart) return { state: "off", progress: 0 };
  if (t < track.tDone) return { state: "cooking", progress: (t - track.tStart) / (track.tDone - track.tStart) };
  if (t < track.tEmpty) return { state: "ready", progress: 1 };
  return { state: "served", progress: 1 };
}

export function stepAt(plan: KitchenPlan, t: number): Step {
  let current = plan.steps[0];
  for (const step of plan.steps) if (step.t <= t && step.t >= current.t) current = step;
  return current;
}

/** Narrow screens: the horizontal centre worth showing at time `t`. */
export function focusAt(plan: KitchenPlan, t: number): number {
  if (t < TIMING.workStart) return (CHEF_HOMES.cookB.x + TICKET.hang.x) / 2;
  if (t >= plan.bell.t) return (PASS.left + PASS.right) / 2 - 60;
  const busy = plan.chefs.map((track) => cookStateAt(track, t)).filter((state) => state.action !== "idle" || state.pose === "walk");
  if (busy.length === 0) return (PASS.left + PASS.right) / 2;
  const xs = busy.map((state) => state.x);
  return (Math.min(...xs) + Math.max(...xs)) / 2;
}

/** The order of a placed order's snapshot, as the plan needs it. */
export function kitchenOrderFrom(order: { orderId: string; snapshot: { lines: { foodId: string; name: string; quantity: number; piecesPerServing: number }[] } }, tableLabel: string): KitchenOrder {
  return {
    orderId: order.orderId,
    tableLabel,
    lines: order.snapshot.lines.map((line) => ({ foodId: line.foodId, name: line.name, quantity: line.quantity, piecesPerServing: line.piecesPerServing })),
  };
}
