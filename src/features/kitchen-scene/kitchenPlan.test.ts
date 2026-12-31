import { describe, expect, it } from "vitest";
import { MENU } from "@/data/menu";
import { DISH_SPECS, dishSpecFor } from "./kitchenDishes";
import { AISLE_Y, KITCHEN_W, LINE_Y, MAX_PLATES, PASS, PASS_SLOTS, STATIONS } from "./kitchenLayout";
import {
  buildKitchenPlan,
  cookStateAt,
  focusAt,
  plateStateAt,
  route,
  stationStateAt,
  stepAt,
  TIMING,
  type KitchenOrder,
  type KitchenOrderLine,
  type KitchenPlan,
} from "./kitchenPlan";

const dish = (foodId: string, quantity: number): KitchenOrderLine => {
  const item = MENU.find((entry) => entry.id === foodId);
  if (!item) throw new Error(foodId);
  return { foodId, name: item.name, quantity, piecesPerServing: item.piecesPerServing };
};

const order = (...lines: KitchenOrderLine[]): KitchenOrder => ({ orderId: "BR0001", tableLabel: "Table 3", lines });

/** Six idlis (three plates of two) and two masala dosas: the example in the brief. */
const IDLI_AND_DOSA = order(dish("idli", 3), dish("masala-dosa", 2));

function sampleTimes(plan: KitchenPlan, step = 0.05): number[] {
  const times: number[] = [];
  for (let t = 0; t <= plan.duration + 1e-9; t += step) times.push(t);
  return times;
}

describe("dish mapping", () => {
  it("knows how to cook and draw every dish on the menu", () => {
    for (const item of MENU) expect(DISH_SPECS[item.id], item.id).toBeDefined();
  });

  it("falls back to a named stove dish for a dish the menu does not know", () => {
    const spec = dishSpecFor("chef-special", "Chef Special");
    expect(spec.station).toBe("stove");
    expect(spec.noun).toEqual(["chef special", "chef special"]);
  });
});

describe("route", () => {
  it("steps back into the aisle, walks along it and steps in at the target", () => {
    expect(route({ x: 100, y: LINE_Y }, { x: 300, y: LINE_Y })).toEqual([
      { x: 100, y: LINE_Y },
      { x: 100, y: AISLE_Y },
      { x: 300, y: AISLE_Y },
      { x: 300, y: LINE_Y },
    ]);
    expect(route({ x: 300, y: AISLE_Y }, { x: 300, y: LINE_Y })).toEqual([
      { x: 300, y: AISLE_Y },
      { x: 300, y: LINE_Y },
    ]);
    expect(route({ x: 5, y: 5 }, { x: 5, y: 5 })).toHaveLength(1);
  });
});

describe("buildKitchenPlan", () => {
  it("cooks six idlis in the steamer and two masala dosas on the griddle, then serves both", () => {
    const plan = buildKitchenPlan(IDLI_AND_DOSA);
    expect(plan.dishes.map((d) => [d.foodId, d.pieces, d.phrase])).toEqual([
      ["idli", 6, "6 idlis"],
      ["masala-dosa", 2, "2 masala dosas"],
    ]);
    expect(plan.stations.map((s) => s.id)).toEqual(["steamer", "tawa"]);
    // The pans show the actual pieces: six idlis, two dosas.
    expect(plan.stations[0].units).toHaveLength(6);
    expect(plan.stations[1].units).toHaveLength(2);
    expect(plan.plates.map((p) => plan.dishes[p.dish].foodId).sort()).toEqual(["idli", "masala-dosa"]);
    expect(new Set(plan.plates.map((p) => p.slot)).size).toBe(plan.plates.length);
    expect(plan.steps.find((s) => s.id === "cook")?.text).toBe("Steaming 6 idlis and roasting 2 masala dosas.");
    expect(plan.steps.find((s) => s.id === "walk")?.text).toBe("The cooks head to the idli steamer and the dosa griddle.");
    expect(plan.hiddenDishes).toBe(0);
  });

  it("follows the ticket-to-counter order for every dish", () => {
    const plan = buildKitchenPlan(IDLI_AND_DOSA);
    expect(plan.ticket.tPrint).toBeLessThan(plan.ticket.tHung);
    expect(plan.ticket.tHung).toBeLessThanOrEqual(TIMING.callStart);
    for (const station of plan.stations) {
      expect(station.tStart).toBeGreaterThanOrEqual(TIMING.workStart);
      expect(station.tDone).toBeGreaterThan(station.tStart);
      expect(station.tEmpty).toBeGreaterThan(station.tDone);
    }
    for (const plate of plan.plates) {
      const station = plan.stations.find((s) => s.dishes.includes(plate.dish))!;
      expect(plate.tPlated).toBeGreaterThan(station.tDone);
      expect(plate.tPlaceStart).toBeGreaterThan(plate.tPlated);
      expect(plate.tPlaced).toBeGreaterThan(plate.tPlaceStart);
      expect(plate.tPlaced).toBeLessThan(plan.bell.t);
      // The cook who carries it is the one who cooked it, and stands at the counter to place it.
      expect(plate.chef).toBe(station.chef);
      const placing = cookStateAt(plan.chefs.find((c) => c.id === plate.chef)!, (plate.tPlaceStart + plate.tPlaced) / 2);
      expect(placing).toMatchObject({ action: "place", zone: "line", pose: "stand" });
      expect(placing.x).toBeGreaterThanOrEqual(PASS.left);
    }
    const order = plan.steps.map((s) => s.id);
    expect(order).toEqual(["ticket", "acknowledge", "walk", "cook", "plate", "serve", "done"]);
    const times = plan.steps.map((s) => s.t);
    expect([...times].sort((a, b) => a - b)).toEqual(times);
  });

  it("is a short demonstration, whatever the real preparation time", () => {
    expect(buildKitchenPlan(IDLI_AND_DOSA).duration).toBeLessThan(20);
    const everything = buildKitchenPlan(order(...MENU.slice(0, 20).map((item) => dish(item.id, 2))));
    expect(everything.duration).toBeLessThan(40);
  });

  it("walks the cooks continuously and never teleports them", () => {
    const plan = buildKitchenPlan(order(dish("idli", 2), dish("plain-dosa", 1), dish("medu-vada", 2), dish("filter-coffee", 2)));
    for (const track of plan.chefs) {
      let previous = cookStateAt(track, 0);
      for (const t of sampleTimes(plan)) {
        const state = cookStateAt(track, t);
        // Top walking speed is 300 units/s with easing: at most ~18 units per 50 ms.
        expect(Math.hypot(state.x - previous.x, state.y - previous.y), `${track.id} at ${t.toFixed(2)}s`).toBeLessThan(22);
        expect(state.x).toBeGreaterThan(0);
        expect(state.x).toBeLessThan(KITCHEN_W);
        previous = state;
      }
      // Segments are contiguous and cover the whole run.
      track.segments.forEach((segment, i) => {
        if (i > 0) expect(segment.t0).toBeCloseTo(track.segments[i - 1].t1, 9);
      });
      expect(track.segments[track.segments.length - 1].t1).toBeCloseTo(plan.duration, 9);
    }
  });

  it("works each station at its own spot, legs hidden behind the line", () => {
    const plan = buildKitchenPlan(IDLI_AND_DOSA);
    for (const station of plan.stations) {
      const state = cookStateAt(plan.chefs.find((c) => c.id === station.chef)!, (station.tStart + station.tDone) / 2);
      expect(state).toMatchObject({ x: STATIONS[station.id].workX, y: LINE_Y, action: "work", zone: "line", facing: "down" });
      expect(stationStateAt(station, (station.tStart + station.tDone) / 2).state).toBe("cooking");
      expect(stationStateAt(station, station.tStart - 0.01).state).toBe("off");
      expect(stationStateAt(station, plan.duration).state).toBe("served");
    }
  });

  it("ends with every visible dish on the serving counter and the cooks back in the aisle", () => {
    const plan = buildKitchenPlan(IDLI_AND_DOSA);
    for (const plate of plan.plates) {
      expect(plateStateAt(plate, 0).kind).toBe("hidden");
      expect(plateStateAt(plate, plan.duration).kind).toBe("placed");
      expect(PASS_SLOTS).toContain(plate.at);
    }
    const end = Object.fromEntries(plan.chefs.map((track) => [track.id, cookStateAt(track, plan.duration)]));
    expect(end.head).toMatchObject({ zone: "line", action: "idle" });
    expect(end.cookA).toMatchObject({ y: AISLE_Y, pose: "stand", facing: "down" });
    expect(stepAt(plan, plan.duration).id).toBe("done");
    expect(stepAt(plan, 0).id).toBe("ticket");
  });

  it("lets the head chef cook only when both cooks are busy", () => {
    const two = buildKitchenPlan(IDLI_AND_DOSA);
    expect(two.stations.map((s) => s.chef)).toEqual(["cookA", "cookB"]);
    const three = buildKitchenPlan(order(dish("idli", 1), dish("plain-dosa", 1), dish("medu-vada", 1)));
    expect(three.stations.map((s) => s.chef)).toEqual(["cookA", "cookB", "head"]);
    const one = buildKitchenPlan(order(dish("filter-coffee", 1)));
    expect(one.stations.map((s) => s.chef)).toEqual(["cookB"]);
    expect(one.steps.find((s) => s.id === "walk")?.text).toBe("A cook heads to the drinks and dessert counter.");
    expect(one.steps.find((s) => s.id === "done")?.text).toBe("Your dish is on the serving counter.");
  });

  it("carries two plates at a time and puts several dishes from one station on separate plates", () => {
    const plan = buildKitchenPlan(order(dish("plain-dosa", 1), dish("masala-dosa", 1), dish("parotta", 2)));
    expect(plan.stations).toHaveLength(1);
    expect(plan.plates.map((p) => [p.hand, p.pair])).toEqual([
      [0, true],
      [1, true],
      [0, false],
    ]);
    // Two dishes fit on the griddle at once; one of each shows first.
    expect(plan.stations[0].units.map((u) => plan.dishes[u.dish].foodId)).toEqual(["plain-dosa", "masala-dosa"]);
  });

  it("shows at most six plates, one from each station used first, and says how many are not drawn", () => {
    const plan = buildKitchenPlan(
      order(dish("idli", 1), dish("plain-dosa", 1), dish("masala-dosa", 1), dish("ghee-roast", 1), dish("parotta", 1), dish("medu-vada", 1), dish("tea", 1), dish("payasam", 1)),
    );
    expect(plan.plates).toHaveLength(MAX_PLATES);
    expect(plan.hiddenDishes).toBe(2);
    const shown = plan.plates.map((p) => plan.dishes[p.dish].foodId);
    for (const id of ["idli", "medu-vada", "tea"]) expect(shown).toContain(id);
    expect(plan.steps.find((s) => s.id === "cook")?.text).toBe("Cooking 8 dishes at 4 stations.");
  });

  it("ignores empty lines and keeps unknown dishes", () => {
    const plan = buildKitchenPlan(order({ foodId: "chef-special", name: "Chef Special", quantity: 1, piecesPerServing: 1 }, { ...dish("tea", 1), quantity: 0 }));
    expect(plan.dishes.map((d) => d.foodId)).toEqual(["chef-special"]);
    expect(plan.plates).toHaveLength(1);
  });

  it("keeps the narrow-screen camera on the kitchen", () => {
    const plan = buildKitchenPlan(IDLI_AND_DOSA);
    for (const t of sampleTimes(plan, 0.25)) {
      const x = focusAt(plan, t);
      expect(x).toBeGreaterThanOrEqual(0);
      expect(x).toBeLessThanOrEqual(KITCHEN_W);
    }
  });
});
