import { describe, expect, it } from "vitest";
import type { GuestCount, TableId } from "@/types/restaurant";
import { TABLE_IDS } from "@/types/restaurant";
import { buildObstacles, TABLE_POSITIONS, WAITING_SPOTS } from "./restaurantLayout";
import { SeatingController } from "./SeatingController";
import { approachPoint, SEAT_SIDES, seatPoint } from "./seatPositions";
import { buildNavGrid, findPath, isWalkable, lineOfSight } from "./walkingPaths";

function makeController() {
  return new SeatingController({ useAnimationFrame: false });
}

function seatedAt(controller: SeatingController, tableId: TableId) {
  return controller.snapshot().filter((g) => g.phase === "seated" && g.seat?.tableId === tableId);
}

function expectSettledAt(controller: SeatingController, tableId: TableId, count: GuestCount) {
  const guests = controller.snapshot();
  expect(guests).toHaveLength(count);
  const seated = seatedAt(controller, tableId);
  expect(seated).toHaveLength(count);
  const sides = new Set(seated.map((g) => g.seat!.side));
  expect(sides.size).toBe(count);
  for (const guest of seated) {
    const seat = seatPoint(guest.seat!);
    expect(Math.hypot(guest.x - seat.x, guest.y - seat.y)).toBeLessThan(0.5);
    expect(guest.opacity).toBe(1);
  }
}

describe("navigation", () => {
  const grid = buildNavGrid(buildObstacles());

  it("has every approach point and waiting spot on walkable floor", () => {
    for (const tableId of TABLE_IDS) {
      for (const side of SEAT_SIDES) {
        expect(isWalkable(grid, approachPoint({ tableId, side })), `${tableId}-${side}`).toBe(true);
      }
    }
    for (const spot of WAITING_SPOTS) expect(isWalkable(grid, spot)).toBe(true);
  });

  it("finds obstacle-free paths from the door to every seat", () => {
    const door = { x: 100, y: 204 };
    for (const tableId of TABLE_IDS) {
      for (const side of SEAT_SIDES) {
        const target = approachPoint({ tableId, side });
        const path = findPath(grid, door, target);
        expect(path[0]).toEqual(door);
        expect(path[path.length - 1]).toEqual(target);
        for (let i = 1; i < path.length; i++) {
          // Each leg is clear of furniture (small tolerance for curve sampling).
          expect(lineOfSight(grid, path[i - 1], path[i], 6), `${tableId}-${side} leg ${i}`).toBe(true);
        }
      }
    }
  });

  it("never routes through a table", () => {
    const from = approachPoint({ tableId: "T3", side: "W" });
    const to = approachPoint({ tableId: "T5", side: "E" });
    const path = findPath(grid, from, to);
    const t4 = TABLE_POSITIONS.T4;
    for (const p of path) {
      const insideTable = Math.abs(p.x - t4.x) < 70 && Math.abs(p.y - t4.y) < 38;
      expect(insideTable).toBe(false);
    }
  });
});

describe("SeatingController", () => {
  it("starts with one guest waiting near the entrance", () => {
    const c = makeController();
    c.setTarget(null, 1);
    c.advance(5000);
    const guests = c.snapshot();
    expect(guests).toHaveLength(1);
    expect(guests[0].phase).toBe("idle");
  });

  it("Scenario 1: one guest walks to Table 2 and sits", () => {
    const c = makeController();
    c.setTarget("T2", 1);
    c.advance(1200);
    expect(c.snapshot()[0].pose).toBe("walk");
    c.advance(8000);
    expectSettledAt(c, "T2", 1);
  });

  it("Test 1 / Scenario 2: four guests take four different chairs at Table 3", () => {
    const c = makeController();
    c.setTarget("T3", 4);
    c.advance(12000);
    expectSettledAt(c, "T3", 4);
  });

  it("Test 2 / Scenario 3: the party stands, walks and sits at the new table", () => {
    const c = makeController();
    c.setTarget("T3", 4);
    c.advance(12000);
    const ids = c.snapshot().map((g) => g.id).sort();
    c.setTarget("T7", 4);
    c.advance(300);
    expect(c.snapshot().some((g) => g.phase === "standing" || g.phase === "walking")).toBe(true);
    c.advance(12000);
    expectSettledAt(c, "T7", 4);
    // Same people, nobody vanished and reappeared.
    expect(c.snapshot().map((g) => g.id).sort()).toEqual(ids);
  });

  it("Test 3 / Scenario 5: reducing four to two sends exactly two guests out", () => {
    const c = makeController();
    c.setTarget("T4", 4);
    c.advance(12000);
    const before = c.snapshot().map((g) => g.id);
    c.setTarget("T4", 2);
    c.advance(400);
    expect(c.snapshot().filter((g) => g.goal.type === "exit")).toHaveLength(2);
    expect(seatedAt(c, "T4")).toHaveLength(2);
    c.advance(10000);
    expectSettledAt(c, "T4", 2);
    const after = c.snapshot().map((g) => g.id);
    expect(after.every((id) => before.includes(id))).toBe(true);
  });

  it("Test 4 / Scenario 4: increasing two to four keeps the first two seated", () => {
    const c = makeController();
    c.setTarget("T4", 2);
    c.advance(10000);
    const firstTwo = seatedAt(c, "T4").map((g) => `${g.id}:${g.seat!.side}`).sort();
    c.setTarget("T4", 4);
    c.advance(200);
    expect(seatedAt(c, "T4").map((g) => `${g.id}:${g.seat!.side}`).sort()).toEqual(firstTwo);
    c.advance(12000);
    expectSettledAt(c, "T4", 4);
  });

  it("Test 5 / Scenario 6: rapid table changes settle on the final table", () => {
    const c = makeController();
    c.setTarget("T3", 4);
    c.advance(2500);
    for (const table of ["T6", "T1", "T5", "T2", "T7"] as const) {
      c.setTarget(table, 4);
      c.advance(180);
    }
    c.advance(15000);
    expectSettledAt(c, "T7", 4);
  });

  it("handles rapid guest-count changes without duplicates", () => {
    const c = makeController();
    c.setTarget("T5", 1);
    const counts: GuestCount[] = [4, 1, 3, 2, 4, 1, 4, 2];
    for (const n of counts) {
      c.setTarget("T5", n);
      c.advance(150);
    }
    c.advance(15000);
    expectSettledAt(c, "T5", 2);
  });

  it("selecting the same table twice changes nothing", () => {
    const c = makeController();
    c.setTarget("T1", 3);
    c.advance(12000);
    const before = JSON.stringify(c.snapshot());
    c.setTarget("T1", 3);
    c.advance(1000);
    expect(JSON.stringify(c.snapshot())).toBe(before);
  });

  it("changing table while guests are still walking redirects them", () => {
    const c = makeController();
    c.setTarget("T6", 4);
    c.advance(1500);
    c.setTarget("T2", 3);
    c.advance(800);
    c.setTarget("T4", 4);
    c.advance(15000);
    expectSettledAt(c, "T4", 4);
  });

  it("instant placement seats everyone immediately (restore / reduced motion)", () => {
    const c = makeController();
    c.setTarget("T6", 3, { instant: true });
    c.advance(400);
    expectSettledAt(c, "T6", 3);
  });

  it("reports an accessible status once settled", () => {
    const c = makeController();
    c.setTarget("T3", 2);
    c.advance(12000);
    expect(c.getStatus().text).toBe("2 guests are seated at Table 3.");
  });
});
