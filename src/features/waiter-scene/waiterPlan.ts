/**
 * The waiter's jobs as data: pure, deterministic timelines built from the
 * confirmed order (or one service request) and what is already on the table.
 * The director only samples them, so every walk, hand-over and placement is
 * unit-tested without a browser.
 *
 * Every job starts and ends at the waiting area, facing the room, so jobs can
 * run one after another without the waiter ever jumping. Paths come from the
 * restaurant's own path finding around its tables, chairs and counters.
 */
import type { DishSpec } from "@/features/kitchen-scene/kitchenDishes";
import { facingFor } from "@/features/restaurant-scene/MovementController";
import { findPath, pathLength } from "@/features/restaurant-scene/walkingPaths";
import type { ServiceKind } from "@/types/assistantTurn";
import { tableLabel, type GuestCount, type TableId } from "@/types/restaurant";
import {
  COUNTER_ITEM_Z,
  depthOf,
  HOME,
  MAX_PLACES,
  PASS_BELL,
  PASS_SLOTS,
  PASS_SPOT,
  POUR_OFFSET,
  RECEPTION_ITEM_Z,
  RECEPTION_SPOT,
  REGISTER_SLOT,
  seatedSides,
  serveSpot,
  servingSides,
  TABLE_SLOTS,
  tableItemZ,
  trayOffset,
  TRAY_SLOTS,
  WAITER_SPEED,
  waiterGrid,
  type Facing,
  type Point,
} from "./waiterLayout";

export type JobKind = "delivery" | ServiceKind;

export type WaiterAction = "idle" | "notice" | "collect" | "serve" | "pour" | "wipe" | "bow";
export type TrayMode = "high" | "low";

export type Segment =
  | { kind: "stay"; t0: number; t1: number; at: Point; facing: Facing; action: WaiterAction; tray: TrayMode }
  | { kind: "walk"; t0: number; t1: number; path: Point[]; cumulative: number[]; length: number; facings: Facing[]; tray: TrayMode };

/** Items on the table between jobs. */
export type TableItemId = `dish-${number}` | `glass-${number}` | `cutlery-${number}` | "tissues" | "bill";
/** Items carried during a job (their own elements; they hand over to the table items on landing). */
export type CarryId = `dish-${number}` | `glass-${number}` | `cutlery-${number}` | "tissues" | "bill" | "jug" | "cloth";

export type Fill = "full" | "low";

export interface TableItemState {
  visible: boolean;
  /** Glasses only. */
  fill?: Fill;
}

export type TableState = Partial<Record<TableItemId, TableItemState>>;

export type Place =
  | { kind: "fixed"; at: Point; z: number; scale: number }
  | { kind: "tray"; slot: number; scale: number }
  /** The jug held tilted above a glass. */
  | { kind: "pour"; glass: Point; z: number }
  /** The cloth in the waiter's hand, wiping the table top. */
  | { kind: "wipe"; at: Point; z: number }
  | { kind: "gone" };

export interface CarryKey {
  t: number;
  place: Place;
  /** Seconds to move here from the previous place. */
  move: number;
}

export interface TableKey {
  t: number;
  state: TableItemState;
}

export type Effect =
  | { kind: "bell"; t0: number; t1: number }
  | { kind: "sparkle"; t0: number; t1: number; at: Point }
  | { kind: "host"; t0: number; t1: number };

export interface Bubble {
  t0: number;
  t1: number;
  text: string;
  icon: JobKind | "smile";
}

export type StepId = "notify" | "fetch" | "carry" | "serve" | "return" | "done";

export interface Step {
  id: StepId;
  t: number;
  text: string;
}

export interface WaiterJob {
  kind: JobKind;
  tableId: TableId;
  /** For a service: the backend record it illustrates. */
  requestId?: string;
  segments: Segment[];
  carry: Partial<Record<CarryId, CarryKey[]>>;
  table: Partial<Record<TableItemId, TableKey[]>>;
  effects: Effect[];
  bubbles: Bubble[];
  steps: Step[];
  duration: number;
  /** The table once the job is done. */
  after: TableState;
}

export interface DeliveryDish {
  foodId: string;
  name: string;
  pieces: number;
  spec: DishSpec;
}

export interface WaiterContext {
  tableId: TableId;
  guests: GuestCount;
  /** Up to four dishes are drawn (one per place setting). */
  dishes: DeliveryDish[];
}

export const TIMING = {
  notice: 1.1,
  collectLead: 0.3,
  handover: 0.42,
  move: 0.38,
  lift: 0.35,
  serveLead: 0.35,
  place: 0.55,
  pour: 0.9,
  wipe: 1.8,
  bow: 0.8,
  rest: 0.5,
  /** Plates and cloths fade out at the pass. */
  dropOff: 0.4,
} as const;

/** Scale of items on the counter and table, and on the tray. */
export const ITEM_SCALE = { table: 0.42, tray: 0.3 } as const;

export const SERVICE_NOUNS: Record<ServiceKind, string> = {
  water: "Water",
  tissues: "Tissues",
  cutlery: "Cutlery",
  cleaning: "Table cleaning",
  bill: "The bill",
};

// ---------------------------------------------------------------------------
// Builders

function legFacings(path: Point[], start: Facing): Facing[] {
  const facings: Facing[] = [];
  let facing = start;
  for (let i = 1; i < path.length; i++) {
    const dx = path[i].x - path[i - 1].x;
    const dy = path[i].y - path[i - 1].y;
    const length = Math.hypot(dx, dy) || 1;
    facing = facingFor({ x: dx / length, y: dy / length }, facing);
    facings.push(facing);
  }
  return facings;
}

function cumulativeOf(path: Point[]): number[] {
  const cumulative = [0];
  for (let i = 1; i < path.length; i++) cumulative.push(cumulative[i - 1] + Math.hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y));
  return cumulative;
}

/** Includes a short speed-up and slow-down. */
export function walkDuration(length: number): number {
  return length <= 0 ? 0 : length / WAITER_SPEED + 0.3;
}

class JobBuilder {
  readonly segments: Segment[] = [];
  readonly carry: Partial<Record<CarryId, CarryKey[]>> = {};
  readonly table: Partial<Record<TableItemId, TableKey[]>> = {};
  readonly effects: Effect[] = [];
  readonly bubbles: Bubble[] = [];
  readonly steps: Step[] = [];
  t = 0;
  pos: Point = HOME;
  facing: Facing = "down";

  constructor(
    readonly kind: JobKind,
    readonly tableId: TableId,
    readonly before: TableState,
  ) {}

  stay(duration: number, action: WaiterAction, tray: TrayMode, facing: Facing = this.facing) {
    this.facing = facing;
    const t0 = this.t;
    if (duration > 0) this.segments.push({ kind: "stay", t0, t1: t0 + duration, at: this.pos, facing, action, tray });
    this.t = t0 + duration;
    return { t0, t1: this.t };
  }

  walkTo(to: Point, tray: TrayMode) {
    if (Math.hypot(to.x - this.pos.x, to.y - this.pos.y) < 1) return;
    const path = findPath(waiterGrid(), this.pos, to);
    const cumulative = cumulativeOf(path);
    const length = cumulative[cumulative.length - 1];
    const facings = legFacings(path, this.facing);
    const t0 = this.t;
    const t1 = t0 + walkDuration(length);
    this.segments.push({ kind: "walk", t0, t1, path, cumulative, length, facings, tray });
    this.t = t1;
    this.pos = to;
    this.facing = facings[facings.length - 1] ?? this.facing;
  }

  step(id: StepId, text: string, t = this.t) {
    this.steps.push({ id, t, text });
  }

  key(id: CarryId, t: number, place: Place, move = 0) {
    (this.carry[id] ??= []).push({ t, place, move });
  }

  tableKey(id: TableItemId, t: number, state: TableItemState) {
    (this.table[id] ??= []).push({ t, state });
  }

  /** Items appear on a counter at time `t`. */
  onCounter(ids: CarryId[], slots: readonly Point[], z: number, t: number) {
    ids.forEach((id, i) => this.key(id, t, { kind: "fixed", at: slots[i], z, scale: ITEM_SCALE.table }));
  }

  /** One by one from where they are onto the tray, facing the counter. */
  collect(ids: CarryId[], facing: Facing) {
    const span = this.stay(TIMING.collectLead + ids.length * TIMING.handover + 0.15, "collect", "high", facing);
    ids.forEach((id, i) => this.key(id, span.t0 + TIMING.collectLead + i * TIMING.handover, { kind: "tray", slot: i, scale: ITEM_SCALE.tray }, TIMING.move));
    return span;
  }

  /** One by one from the tray to their places; the table items take over as each lands. */
  place(items: { id: CarryId; at: Point; table?: TableItemId; state?: TableItemState }[]) {
    const span = this.stay(TIMING.serveLead + items.length * TIMING.place + 0.15, "serve", "low", "down");
    const z = tableItemZ(this.tableId);
    items.forEach((item, i) => {
      const t = span.t0 + TIMING.serveLead + i * TIMING.place;
      this.key(item.id, t, { kind: "fixed", at: item.at, z, scale: ITEM_SCALE.table }, TIMING.move + 0.05);
      if (item.table) {
        this.key(item.id, t + TIMING.move + 0.05, { kind: "gone" });
        this.tableKey(item.table, t + TIMING.move + 0.05, item.state ?? { visible: true });
      }
    });
    return span;
  }

  /** Back to the waiting area, turned to face the room. */
  goHome() {
    this.step("return", "Your waiter returns to the waiting area.");
    this.walkTo(HOME, "low");
    this.stay(TIMING.rest, "idle", "low", "down");
  }

  build(after: TableState, done: string, requestId?: string): WaiterJob {
    this.step("done", done);
    return {
      kind: this.kind,
      tableId: this.tableId,
      requestId,
      segments: this.segments,
      carry: this.carry,
      table: this.table,
      effects: this.effects,
      bubbles: this.bubbles,
      steps: this.steps,
      duration: this.t,
      after,
    };
  }
}

const dishId = (i: number) => `dish-${i}` as const;
const glassId = (i: number) => `glass-${i}` as const;
const cutleryId = (i: number) => `cutlery-${i}` as const;

/** Dishes drawn on the table: one per place setting, the seated guests' first. */
export function shownDishes(ctx: WaiterContext): DeliveryDish[] {
  return ctx.dishes.slice(0, MAX_PLACES);
}

/** The table without the order's food (before it is served, or after cleaning). */
export function withoutFood(state: TableState): TableState {
  const next: TableState = { ...state };
  for (let i = 0; i < MAX_PLACES; i++) delete next[dishId(i)];
  return next;
}

export function foodOnTable(state: TableState): number {
  let count = 0;
  for (let i = 0; i < MAX_PLACES; i++) if (state[dishId(i)]?.visible) count++;
  return count;
}

/**
 * The order arrives: the pass bell rings, the waiter is notified, collects the
 * dishes from the kitchen counter onto his tray, carries it around the tables
 * to the guests' table, serves each dish at a place setting and goes back.
 */
export function planDelivery(ctx: WaiterContext, before: TableState): WaiterJob {
  const job = new JobBuilder("delivery", ctx.tableId, withoutFood(before));
  const table = tableLabel(ctx.tableId);
  const dishes = shownDishes(ctx);
  const ids = dishes.map((_, i) => dishId(i));
  const sides = servingSides(ctx.tableId, ctx.guests);

  job.step("notify", `The kitchen rings the bell: the order for ${table} is ready.`, 0);
  job.effects.push({ kind: "bell", t0: 0.15, t1: 1.15 });
  job.bubbles.push({ t0: 0.2, t1: TIMING.notice + 0.4, text: `Order up, ${table}!`, icon: "delivery" });
  job.onCounter(ids, PASS_SLOTS, COUNTER_ITEM_Z, 0);
  job.stay(TIMING.notice, "notice", "low", "down");

  job.step("fetch", "Your waiter heads to the serving counter.");
  job.walkTo(PASS_SPOT, "low");
  job.step("fetch", dishes.length === 1 ? "He collects your dish onto his tray." : `He collects your ${dishes.length} dishes onto his tray.`);
  job.collect(ids, "up");
  job.stay(TIMING.lift, "idle", "high", "up");

  job.step("carry", `He carries the tray around the tables to ${table}.`);
  job.walkTo(serveSpot(ctx.tableId), "high");

  job.step("serve", `He serves your ${dishes.length === 1 ? "dish" : "dishes"} at ${table}.`);
  job.place(dishes.map((_, i) => ({ id: ids[i], at: TABLE_SLOTS.dish(ctx.tableId, sides[i]), table: dishId(i) })));
  const bow = job.stay(TIMING.bow, "bow", "low", "down");
  job.bubbles.push({ t0: bow.t0, t1: bow.t1 + 0.6, text: "Enjoy your meal!", icon: "smile" });
  job.goHome();

  const after: TableState = { ...withoutFood(before) };
  dishes.forEach((_, i) => (after[dishId(i)] = { visible: true }));
  return job.build(after, dishes.length === 1 ? `Your dish is served at ${table}.` : `Your dishes are served at ${table}.`);
}

/**
 * One table service. Water: glasses for each guest (when missing) and the jug,
 * poured at the table. Tissues, cutlery: placed at the table. Bill: printed at
 * the reception desk and placed in a folder. Cleaning: the plates are cleared
 * onto the tray, the table is wiped and the plates go back to the kitchen.
 */
export function planService(kind: ServiceKind, ctx: Pick<WaiterContext, "tableId" | "guests">, before: TableState, requestId?: string): WaiterJob {
  const job = new JobBuilder(kind, ctx.tableId, before);
  const table = tableLabel(ctx.tableId);
  const seated = seatedSides(ctx.tableId, ctx.guests);
  const after: TableState = { ...before };

  job.step("notify", `${SERVICE_NOUNS[kind]} requested for ${table}.`, 0);
  job.bubbles.push({ t0: 0.1, t1: TIMING.notice + 0.3, text: `${SERVICE_NOUNS[kind]} for ${table}`, icon: kind });
  job.stay(TIMING.notice, "notice", "low", "down");

  if (kind === "bill") {
    job.step("fetch", "Your waiter collects the bill from the reception desk.");
    job.walkTo(RECEPTION_SPOT, "low");
    job.effects.push({ kind: "host", t0: job.t, t1: job.t + 1.4 });
    job.onCounter(["bill"], [REGISTER_SLOT], RECEPTION_ITEM_Z, job.t);
    job.collect(["bill"], "up");
    job.stay(TIMING.lift, "idle", "high", "up");
    job.step("carry", `He brings the bill to ${table}.`);
    job.walkTo(serveSpot(ctx.tableId), "high");
    job.step("serve", "He places the bill folder on the table.");
    job.place([{ id: "bill", at: TABLE_SLOTS.bill(ctx.tableId), table: "bill" }]);
    after.bill = { visible: true };
    job.stay(TIMING.bow, "bow", "low", "down");
    job.goHome();
    return job.build(after, `The bill is on ${table}.`, requestId);
  }

  // Everything else comes from the kitchen counter.
  const fetched: CarryId[] = [];
  const missingGlasses = kind === "water" ? seated.filter((_, i) => !before[glassId(i)]?.visible) : [];
  if (kind === "water") {
    for (let i = 0; i < seated.length; i++) if (!before[glassId(i)]?.visible) fetched.push(glassId(i));
    fetched.push("jug");
  } else if (kind === "tissues") fetched.push("tissues");
  else if (kind === "cutlery") seated.forEach((_, i) => fetched.push(cutleryId(i)));
  else fetched.push("cloth");

  const fetchText: Record<Exclude<ServiceKind, "bill">, string> = {
    water: missingGlasses.length > 0 ? "Your waiter fetches a jug of water and glasses." : "Your waiter fetches a jug of water.",
    tissues: "Your waiter fetches a box of tissues.",
    cutlery: seated.length === 1 ? "Your waiter fetches a cutlery set." : `Your waiter fetches ${seated.length} cutlery sets.`,
    cleaning: "Your waiter fetches a cloth.",
  };
  job.step("fetch", fetchText[kind]);
  job.walkTo(PASS_SPOT, "low");
  job.onCounter(fetched, PASS_SLOTS, COUNTER_ITEM_Z, job.t - 0.3);
  job.collect(fetched, "up");
  job.stay(TIMING.lift, "idle", "high", "up");
  job.step("carry", kind === "cleaning" ? `He heads to ${table} to clean it.` : `He carries it to ${table}.`);
  job.walkTo(serveSpot(ctx.tableId), "high");

  if (kind === "water") {
    job.step("serve", "He pours water for each guest.");
    const glasses = seated.map((side, i) => ({ id: glassId(i), at: TABLE_SLOTS.glass(ctx.tableId, side) }));
    const placed = job.place(glasses.filter((glass) => !before[glass.id]?.visible).map((glass) => ({ ...glass, table: glass.id, state: { visible: true, fill: "low" as Fill } })));
    // Glasses already on the table were drunk from: they are refilled.
    glasses.forEach((glass) => {
      if (before[glass.id]?.visible) job.tableKey(glass.id, placed.t0, { visible: true, fill: "low" });
    });
    const pour = job.stay(glasses.length * TIMING.pour + 0.3, "pour", "low", "down");
    const z = tableItemZ(ctx.tableId) + 2;
    glasses.forEach((glass, i) => {
      const t = pour.t0 + 0.15 + i * TIMING.pour;
      job.key("jug", t, { kind: "pour", glass: glass.at, z }, TIMING.move);
      job.tableKey(glass.id, t + TIMING.move + 0.15, { visible: true, fill: "full" });
      after[glass.id] = { visible: true, fill: "full" };
    });
    job.key("jug", pour.t1 - 0.25, { kind: "tray", slot: 0, scale: ITEM_SCALE.tray }, 0.25);
    job.stay(0.3, "bow", "low", "down");
    // The jug goes back with him and is put away.
    job.goHome();
    job.key("jug", job.t - TIMING.rest, { kind: "gone" });
    return job.build(after, `Water poured for everyone at ${table}.`, requestId);
  }

  if (kind === "tissues") {
    job.step("serve", "He places the tissues on the table.");
    job.place([{ id: "tissues", at: TABLE_SLOTS.tissues(ctx.tableId), table: "tissues" }]);
    after.tissues = { visible: true };
    job.stay(TIMING.bow, "bow", "low", "down");
    job.goHome();
    return job.build(after, `Tissues are on ${table}.`, requestId);
  }

  if (kind === "cutlery") {
    job.step("serve", "He sets cutlery at each place.");
    job.place(seated.map((side, i) => ({ id: cutleryId(i), at: TABLE_SLOTS.cutlery(ctx.tableId, side), table: cutleryId(i) })));
    seated.forEach((_, i) => (after[cutleryId(i)] = { visible: true }));
    job.stay(TIMING.bow, "bow", "low", "down");
    job.goHome();
    return job.build(after, `Cutlery is set at ${table}.`, requestId);
  }

  // Cleaning: clear the plates, wipe, take the plates back to the kitchen.
  const plates = Array.from({ length: MAX_PLACES }, (_, i) => i).filter((i) => before[dishId(i)]?.visible);
  const sides = servingSides(ctx.tableId, ctx.guests);
  job.step("serve", plates.length > 0 ? "He clears the plates and wipes the table." : "He wipes the table.");
  const clearing = job.stay(TIMING.serveLead + plates.length * TIMING.handover + 0.1, "collect", "low", "down");
  const z = tableItemZ(ctx.tableId);
  plates.forEach((i, n) => {
    const t = clearing.t0 + TIMING.serveLead + n * TIMING.handover;
    job.tableKey(dishId(i), t, { visible: false });
    job.key(dishId(i), t, { kind: "fixed", at: TABLE_SLOTS.dish(ctx.tableId, sides[i]), z, scale: ITEM_SCALE.table });
    job.key(dishId(i), t + 0.01, { kind: "tray", slot: n + 1, scale: ITEM_SCALE.tray }, TIMING.move);
  });
  const wipe = job.stay(TIMING.wipe, "wipe", "low", "down");
  job.key("cloth", wipe.t0, { kind: "wipe", at: TABLE_SLOTS.centre(ctx.tableId), z: z + 2 }, TIMING.move);
  job.key("cloth", wipe.t1, { kind: "tray", slot: 0, scale: ITEM_SCALE.tray }, TIMING.move);
  job.effects.push({ kind: "sparkle", t0: wipe.t0 + 0.4, t1: wipe.t1 + 0.6, at: TABLE_SLOTS.centre(ctx.tableId) });
  for (let i = 0; i < MAX_PLACES; i++) delete after[dishId(i)];

  if (plates.length > 0) {
    job.step("return", "He takes the plates back to the kitchen.");
    job.walkTo(PASS_SPOT, "high");
    const drop = job.stay(TIMING.collectLead + plates.length * TIMING.handover + 0.2, "collect", "high", "up");
    plates.forEach((i, n) => {
      const t = drop.t0 + TIMING.collectLead + n * TIMING.handover;
      job.key(dishId(i), t, { kind: "fixed", at: PASS_SLOTS[n], z: COUNTER_ITEM_Z, scale: ITEM_SCALE.table }, TIMING.move);
      job.key(dishId(i), drop.t1, { kind: "gone" });
    });
    job.key("cloth", drop.t1, { kind: "gone" });
  }
  job.goHome();
  if (plates.length === 0) job.key("cloth", job.t - TIMING.rest, { kind: "gone" });
  return job.build(after, `${table} is clean.`, requestId);
}

// ---------------------------------------------------------------------------
// Sampling

export interface WaiterState {
  x: number;
  y: number;
  facing: Facing;
  pose: "stand" | "walk";
  action: WaiterAction;
  tray: TrayMode;
}

function segmentIndexAt(segments: Segment[], t: number): number {
  let low = 0;
  let high = segments.length - 1;
  if (t <= segments[0].t0) return 0;
  while (low < high) {
    const mid = (low + high + 1) >> 1;
    if (segments[mid].t0 <= t) low = mid;
    else high = mid - 1;
  }
  return low;
}

/** Distance along a walk `tau` seconds into it, easing in and out. */
function distanceAt(length: number, total: number, tau: number): number {
  const ramp = Math.min(0.3, total / 3);
  const speed = length / (total - ramp);
  if (tau <= 0) return 0;
  if (tau >= total) return length;
  if (tau < ramp) return (0.5 * speed * tau * tau) / ramp;
  if (tau <= total - ramp) return 0.5 * speed * ramp + speed * (tau - ramp);
  return length - (0.5 * speed * (total - tau) ** 2) / ramp;
}

function sampleSegment(segment: Segment, t: number): WaiterState {
  if (segment.kind === "stay") {
    return { x: segment.at.x, y: segment.at.y, facing: segment.facing, pose: "stand", action: segment.action, tray: segment.tray };
  }
  const s = distanceAt(segment.length, segment.t1 - segment.t0, Math.min(t, segment.t1) - segment.t0);
  const { path, cumulative } = segment;
  let i = 1;
  while (i < cumulative.length - 1 && cumulative[i] < s) i++;
  const a = path[i - 1];
  const b = path[i];
  const span = cumulative[i] - cumulative[i - 1] || 1;
  const u = Math.min(1, Math.max(0, (s - cumulative[i - 1]) / span));
  return {
    x: a.x + (b.x - a.x) * u,
    y: a.y + (b.y - a.y) * u,
    facing: segment.facings[i - 1] ?? "down",
    pose: t >= segment.t1 ? "stand" : "walk",
    action: "idle",
    tray: segment.tray,
  };
}

export function waiterAt(job: WaiterJob, t: number): WaiterState {
  return sampleSegment(job.segments[segmentIndexAt(job.segments, t)], t);
}

/** Seconds the tray takes to move between hands or heights. */
export const TRAY_BLEND = 0.3;

const ease = (u: number) => (u < 0.5 ? 2 * u * u : 1 - (-2 * u + 2) ** 2 / 2);

/** The tray's drawn position and stacking. It glides between poses instead of jumping. */
export function trayAt(job: WaiterJob, t: number): { x: number; y: number; z: number } {
  const index = segmentIndexAt(job.segments, t);
  const segment = job.segments[index];
  const here = waiterAt(job, t);
  const offset = trayOffset(here.facing, here.tray);
  let x = here.x + offset.x;
  let y = here.y + offset.y;
  const since = t - segment.t0;
  if (index > 0 && since >= 0 && since < TRAY_BLEND) {
    const previous = sampleSegment(job.segments[index - 1], segment.t0);
    const from = trayOffset(previous.facing, previous.tray);
    if (from.x !== offset.x || from.y !== offset.y) {
      const u = ease(since / TRAY_BLEND);
      x = previous.x + from.x + (x - previous.x - from.x) * u;
      y = previous.y + from.y + (y - previous.y - from.y) * u;
    }
  }
  return { x, y, z: depthOf(here.y) + 1 };
}

export interface CarrySample {
  visible: boolean;
  x: number;
  y: number;
  z: number;
  scale: number;
  /** The jug tilts while pouring; the cloth wipes. */
  mode: "still" | "moving" | "pour" | "wipe";
  /** Riding on the tray (it bobs with it). */
  onTray: boolean;
}

function placeAt(job: WaiterJob, place: Place, t: number): Omit<CarrySample, "visible" | "mode" | "onTray"> | null {
  switch (place.kind) {
    case "gone":
      return null;
    case "fixed":
      return { x: place.at.x, y: place.at.y, z: place.z, scale: place.scale };
    case "tray": {
      const tray = trayAt(job, t);
      const slot = TRAY_SLOTS[place.slot % TRAY_SLOTS.length];
      // Items further back on the tray are drawn first.
      return { x: tray.x + slot.x, y: tray.y + slot.y, z: tray.z + 1 + Math.round((slot.y + 6) / 4), scale: place.scale };
    }
    case "pour":
      return { x: place.glass.x + POUR_OFFSET.x, y: place.glass.y + POUR_OFFSET.y, z: place.z, scale: ITEM_SCALE.table };
    case "wipe":
      return { x: place.at.x, y: place.at.y, z: place.z, scale: ITEM_SCALE.table };
  }
}

const HIDDEN: CarrySample = { visible: false, x: 0, y: 0, z: 0, scale: 1, mode: "still", onTray: false };

export function carryAt(job: WaiterJob, id: CarryId, t: number): CarrySample {
  const keys = job.carry[id];
  if (!keys || keys.length === 0 || t < keys[0].t) return HIDDEN;
  let k = 0;
  while (k + 1 < keys.length && keys[k + 1].t <= t) k++;
  const key = keys[k];
  const target = placeAt(job, key.place, t);
  if (!target) return HIDDEN;
  const mode: CarrySample["mode"] = key.place.kind === "pour" ? "pour" : key.place.kind === "wipe" ? "wipe" : "still";
  const previous = k > 0 ? keys[k - 1] : null;
  if (!previous || key.move <= 0 || t >= key.t + key.move) return { visible: true, ...target, mode, onTray: key.place.kind === "tray" };
  const from = placeAt(job, previous.place, key.t);
  if (!from) return { visible: true, ...target, mode, onTray: false };
  const u = ease((t - key.t) / key.move);
  const lift = Math.sin(Math.PI * u) * 10;
  return {
    visible: true,
    x: from.x + (target.x - from.x) * u,
    y: from.y + (target.y - from.y) * u - lift,
    z: Math.max(from.z, target.z) + 2,
    scale: from.scale + (target.scale - from.scale) * u,
    mode: "moving",
    onTray: false,
  };
}

/** A table item during a job: its state before the job, then its keys. */
export function tableItemAt(job: WaiterJob, before: TableState, id: TableItemId, t: number): TableItemState {
  let state = before[id] ?? { visible: false };
  for (const key of job.table[id] ?? []) if (key.t <= t) state = key.state;
  return state;
}

export function stepAt(job: WaiterJob, t: number): Step {
  let current = job.steps[0];
  for (const step of job.steps) if (step.t <= t) current = step;
  return current;
}

export const PASS_BELL_POINT = PASS_BELL;

/** Every item id the scene draws. */
export const CARRY_IDS: readonly CarryId[] = [
  ...Array.from({ length: MAX_PLACES }, (_, i) => dishId(i)),
  ...Array.from({ length: MAX_PLACES }, (_, i) => glassId(i)),
  ...Array.from({ length: MAX_PLACES }, (_, i) => cutleryId(i)),
  "tissues",
  "bill",
  "jug",
  "cloth",
];
export const TABLE_ITEM_IDS: readonly TableItemId[] = [
  ...Array.from({ length: MAX_PLACES }, (_, i) => dishId(i)),
  ...Array.from({ length: MAX_PLACES }, (_, i) => glassId(i)),
  ...Array.from({ length: MAX_PLACES }, (_, i) => cutleryId(i)),
  "tissues",
  "bill",
];

/** Where each table item is drawn on the scene's table. */
export function tableItemPoint(ctx: Pick<WaiterContext, "tableId" | "guests">, id: TableItemId): Point {
  if (id === "tissues") return TABLE_SLOTS.tissues(ctx.tableId);
  if (id === "bill") return TABLE_SLOTS.bill(ctx.tableId);
  const [kind, n] = id.split("-") as ["dish" | "glass" | "cutlery", string];
  const index = Number(n);
  if (kind === "dish") return TABLE_SLOTS.dish(ctx.tableId, servingSides(ctx.tableId, ctx.guests)[index]);
  const side = servingSides(ctx.tableId, ctx.guests)[index];
  return kind === "glass" ? TABLE_SLOTS.glass(ctx.tableId, side) : TABLE_SLOTS.cutlery(ctx.tableId, side);
}

/** Total path length of a job's walks (for tests and tuning). */
export function walkedDistance(job: WaiterJob): number {
  return job.segments.reduce((sum, segment) => sum + (segment.kind === "walk" ? pathLength(segment.path) : 0), 0);
}
