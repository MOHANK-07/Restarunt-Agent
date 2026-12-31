import { describe, expect, it } from "vitest";
import { DISH_SPECS } from "@/features/kitchen-scene/kitchenDishes";
import { TABLE_POSITIONS } from "@/features/restaurant-scene/restaurantLayout";
import { SeatingController } from "@/features/restaurant-scene/SeatingController";
import { isWalkable, lineOfSight } from "@/features/restaurant-scene/walkingPaths";
import type { ServiceKind } from "@/types/assistantTurn";
import { GUEST_COUNTS, TABLE_IDS, type GuestCount, type TableId } from "@/types/restaurant";
import { depthOf, HOME, PASS_SPOT, RECEPTION_SPOT, seatedSides, serveSpot, TABLE_SLOTS, servingSides, tableItemZ, waiterGrid } from "./waiterLayout";
import {
  carryAt,
  planDelivery,
  planService,
  stepAt,
  tableItemAt,
  trayAt,
  waiterAt,
  type CarryId,
  type TableState,
  type WaiterContext,
  type WaiterJob,
} from "./waiterPlan";

const dish = (foodId: string, pieces: number) => ({ foodId, name: foodId, pieces, spec: DISH_SPECS[foodId] });
const context = (tableId: TableId, guests: GuestCount, dishes = [dish("idli", 6), dish("masala-dosa", 2)]): WaiterContext => ({ tableId, guests, dishes });
const SERVICES: ServiceKind[] = ["water", "tissues", "cutlery", "cleaning", "bill"];

function times(job: WaiterJob, step = 0.05): number[] {
  const out: number[] = [];
  for (let t = 0; t <= job.duration + 1e-9; t += step) out.push(t);
  return out;
}

/** Stays where the waiter does something, in order. */
const stays = (job: WaiterJob) => job.segments.filter((s) => s.kind === "stay");

function expectWellFormed(job: WaiterJob) {
  // Contiguous segments from 0 to the end, starting and ending at the waiting area facing the room.
  job.segments.forEach((segment, i) => {
    if (i > 0) expect(segment.t0).toBeCloseTo(job.segments[i - 1].t1, 9);
    expect(segment.t1).toBeGreaterThan(segment.t0);
  });
  expect(job.segments[0].t0).toBe(0);
  expect(job.segments.at(-1)!.t1).toBeCloseTo(job.duration, 9);
  expect(waiterAt(job, 0)).toMatchObject({ x: HOME.x, y: HOME.y, facing: "down", pose: "stand" });
  expect(waiterAt(job, job.duration)).toMatchObject({ x: HOME.x, y: HOME.y, facing: "down", pose: "stand", action: "idle" });

  const grid = waiterGrid();
  let previous = waiterAt(job, 0);
  for (const t of times(job)) {
    const state = waiterAt(job, t);
    // Walking speed is 205 units/s with easing: never more than ~11 units per 50 ms.
    expect(Math.hypot(state.x - previous.x, state.y - previous.y), `jump at ${t.toFixed(2)}s`).toBeLessThan(12);
    if (state.pose === "walk") {
      // Facing follows the direction of travel (with some hysteresis on diagonals, never backwards).
      const dx = state.x - previous.x;
      const dy = state.y - previous.y;
      const moved = Math.hypot(dx, dy);
      if (moved > 2) {
        const v = { down: [0, 1], up: [0, -1], left: [-1, 0], right: [1, 0] }[state.facing];
        expect((dx * v[0] + dy * v[1]) / moved, `facing ${state.facing} at ${t.toFixed(2)}s`).toBeGreaterThan(-0.2);
      }
    }
    previous = state;
  }
  // Every leg of every walk is clear of tables, chairs, counters and walls.
  for (const segment of job.segments) {
    if (segment.kind !== "walk") continue;
    for (let i = 1; i < segment.path.length; i++) {
      expect(lineOfSight(grid, segment.path[i - 1], segment.path[i], 6), `leg ${i} of a walk`).toBe(true);
    }
  }
}

describe("seated party", () => {
  it("serves the places where the restaurant's seating engine actually seats the party", () => {
    for (const tableId of TABLE_IDS) {
      for (const guests of GUEST_COUNTS) {
        const controller = new SeatingController({ useAnimationFrame: false });
        controller.setTarget(tableId, guests, { instant: true });
        controller.advance(1000);
        const sides = controller.snapshot().map((g) => g.seat?.side).sort();
        expect(sides, `${tableId} × ${guests}`).toEqual([...seatedSides(tableId, guests)].sort());
        // Dishes go to the guests' places first.
        expect(servingSides(tableId, guests).slice(0, guests).sort()).toEqual(sides);
      }
    }
  });
});

describe("serving spots", () => {
  it("has a clear spot behind every table's corner, reachable from the pass", () => {
    const grid = waiterGrid();
    for (const tableId of TABLE_IDS) {
      expect(isWalkable(grid, serveSpot(tableId)), tableId).toBe(true);
      // Behind the table: the waiter is drawn behind its top.
      expect(depthOf(serveSpot(tableId).y)).toBeLessThan(tableItemZ(tableId));
    }
    for (const point of [HOME, PASS_SPOT, RECEPTION_SPOT]) expect(isWalkable(grid, point)).toBe(true);
  });
});

describe("delivery", () => {
  it.each(TABLE_IDS)("serves the confirmed dishes at %s for every party size, around the furniture", (tableId) => {
    for (const guests of GUEST_COUNTS) {
      const job = planDelivery(context(tableId, guests), {});
      expectWellFormed(job);
      // Notified, to the pass, collect facing the counter, carry, serve at this table, back.
      const actions = stays(job).map((s) => s.action);
      expect(actions).toEqual(["notice", "collect", "idle", "serve", "bow", "idle"]);
      const [, collect, , serve] = stays(job);
      expect(collect).toMatchObject({ at: PASS_SPOT, facing: "up" });
      expect(serve).toMatchObject({ at: serveSpot(tableId), facing: "down", tray: "low" });
      expect(job.steps.map((s) => s.id)).toEqual(["notify", "fetch", "fetch", "carry", "serve", "return", "done"]);

      const sides = servingSides(tableId, guests);
      ["dish-0", "dish-1"].forEach((id, i) => {
        // On the counter at the start, on the tray while carried, then on this table.
        expect(carryAt(job, id as CarryId, 0.1)).toMatchObject({ visible: true, mode: "still" });
        const carrying = job.segments.find((s) => s.kind === "walk" && s.t0 > collect.t1)!;
        const mid = (carrying.t0 + carrying.t1) / 2;
        const onTray = carryAt(job, id as CarryId, mid);
        const tray = trayAt(job, mid);
        expect(Math.hypot(onTray.x - tray.x, onTray.y - tray.y)).toBeLessThan(12);
        expect(onTray.z).toBeGreaterThan(tray.z);
        expect(carryAt(job, id as CarryId, job.duration).visible).toBe(false);
        expect(tableItemAt(job, {}, id as "dish-0", job.duration)).toEqual({ visible: true });
        expect(TABLE_SLOTS.dish(tableId, sides[i]).x).toBeCloseTo(TABLE_POSITIONS[tableId].x + (sides[i] === "W" ? -49 : sides[i] === "E" ? 49 : 0));
      });
      expect(job.after).toEqual({ "dish-0": { visible: true }, "dish-1": { visible: true } });
      expect(job.duration).toBeLessThan(25);
    }
  });

  it("carries the tray high while walking with dishes and low while empty", () => {
    const job = planDelivery(context("T7", 2), {});
    const walks = job.segments.filter((s) => s.kind === "walk");
    expect(walks.map((w) => w.tray)).toEqual(["low", "high", "low"]);
    // The tray glides between poses rather than jumping.
    let previous = trayAt(job, 0);
    for (const t of times(job, 1 / 60)) {
      const tray = trayAt(job, t);
      expect(Math.hypot(tray.x - previous.x, tray.y - previous.y), `tray at ${t.toFixed(2)}s`).toBeLessThan(14);
      previous = tray;
    }
  });

  it("draws at most four dishes, one per place setting", () => {
    const job = planDelivery(context("T4", 1, ["idli", "plain-dosa", "medu-vada", "tea", "payasam"].map((id) => dish(id, 1))), {});
    expect(Object.keys(job.after).sort()).toEqual(["dish-0", "dish-1", "dish-2", "dish-3"]);
    expect(job.carry["dish-4" as CarryId]).toBeUndefined();
  });

  it("keeps service items that are already on the table", () => {
    const job = planDelivery(context("T2", 2), { tissues: { visible: true }, "dish-0": { visible: true } });
    expect(job.after.tissues).toEqual({ visible: true });
    // The food is served afresh.
    expect(tableItemAt(job, { tissues: { visible: true } }, "dish-0", 0)).toEqual({ visible: false });
  });
});

describe("table service", () => {
  it.each(TABLE_IDS)("every service at %s is fetched, brought to this table and ends back at the waiting area", (tableId) => {
    for (const kind of SERVICES) {
      const served: TableState = { "dish-0": { visible: true }, "dish-1": { visible: true } };
      const job = planService(kind, { tableId, guests: 3 }, served, "req-1");
      expectWellFormed(job);
      expect(job).toMatchObject({ kind, tableId, requestId: "req-1" });
      expect(job.steps[0]).toMatchObject({ id: "notify", t: 0 });
      expect(job.steps.at(-1)!.id).toBe("done");
      const spots = stays(job).map((s) => s.at);
      expect(spots).toContainEqual(kind === "bill" ? RECEPTION_SPOT : PASS_SPOT);
      expect(spots).toContainEqual(serveSpot(tableId));
      expect(job.duration).toBeLessThan(25);
      // Nothing carried is left floating at the end.
      for (const id of Object.keys(job.carry) as CarryId[]) expect(carryAt(job, id, job.duration).visible, `${kind} ${id}`).toBe(false);
    }
  });

  it("water: a glass for each guest, then the jug pours each one full", () => {
    const job = planService("water", { tableId: "T3", guests: 2 }, {});
    expect(stays(job).map((s) => s.action)).toContain("pour");
    expect(job.after).toEqual({ "glass-0": { visible: true, fill: "full" }, "glass-1": { visible: true, fill: "full" } });
    const pour = stays(job).find((s) => s.action === "pour")!;
    // Low until the jug reaches it, then full.
    expect(tableItemAt(job, {}, "glass-0", pour.t0)).toEqual({ visible: true, fill: "low" });
    expect(tableItemAt(job, {}, "glass-1", job.duration)).toEqual({ visible: true, fill: "full" });
    expect(carryAt(job, "jug", (pour.t0 + pour.t1) / 2).mode).toMatch(/pour|moving/);
  });

  it("water again: the glasses on the table are refilled, no new glasses are brought", () => {
    const before: TableState = { "glass-0": { visible: true, fill: "full" }, "glass-1": { visible: true, fill: "full" } };
    const job = planService("water", { tableId: "T3", guests: 2 }, before);
    expect(job.carry["glass-0"]).toBeUndefined();
    expect(Object.keys(job.carry)).toEqual(["jug"]);
    expect(job.after["glass-1"]).toEqual({ visible: true, fill: "full" });
  });

  it("cutlery: one set per guest; tissues and bill: one each", () => {
    expect(planService("cutlery", { tableId: "T5", guests: 4 }, {}).after).toEqual({
      "cutlery-0": { visible: true },
      "cutlery-1": { visible: true },
      "cutlery-2": { visible: true },
      "cutlery-3": { visible: true },
    });
    expect(planService("tissues", { tableId: "T5", guests: 1 }, {}).after).toEqual({ tissues: { visible: true } });
    const bill = planService("bill", { tableId: "T5", guests: 1 }, {});
    expect(bill.after).toEqual({ bill: { visible: true } });
    expect(bill.effects.map((e) => e.kind)).toEqual(["host"]);
  });

  it("cleaning: clears the plates onto the tray, wipes, takes them to the kitchen and keeps the rest", () => {
    const before: TableState = { "dish-0": { visible: true }, "dish-1": { visible: true }, tissues: { visible: true } };
    const job = planService("cleaning", { tableId: "T6", guests: 2 }, before);
    expect(stays(job).map((s) => s.action)).toEqual(["notice", "collect", "idle", "collect", "wipe", "collect", "idle"]);
    expect(job.after).toEqual({ tissues: { visible: true } });
    expect(job.effects.map((e) => e.kind)).toEqual(["sparkle"]);
    const wipe = stays(job).find((s) => s.action === "wipe")!;
    expect(carryAt(job, "cloth", (wipe.t0 + wipe.t1) / 2).mode).toBe("wipe");
    expect(tableItemAt(job, before, "dish-0", wipe.t0)).toEqual({ visible: false });
    // Back to the pass with the plates before going home.
    const lastStays = stays(job).slice(-2);
    expect(lastStays[0]).toMatchObject({ at: PASS_SPOT, action: "collect" });
    // Without plates there is nothing to take back.
    const empty = planService("cleaning", { tableId: "T6", guests: 2 }, {});
    const wiped = stays(empty).findIndex((s) => s.action === "wipe");
    expect(stays(empty).slice(wiped).map((s) => s.at)).not.toContainEqual(PASS_SPOT);
  });

  it("names the request and its table in the steps", () => {
    const job = planService("bill", { tableId: "T1", guests: 2 }, {});
    expect(stepAt(job, 0).text).toBe("The bill requested for Table 1.");
    expect(stepAt(job, job.duration).text).toBe("The bill is on Table 1.");
  });
});
