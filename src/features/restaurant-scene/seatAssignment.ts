import type { GuestCount, TableId } from "@/types/restaurant";
import { WAITING_SPOTS, type Point } from "./restaurantLayout";
import { approachPoint, distance, SEAT_FILL_ORDER, SEAT_SIDES, type SeatRef, type SeatSide } from "./seatPositions";

export type Goal =
  | { type: "seat"; seat: SeatRef }
  | { type: "wait"; spot: number }
  | { type: "exit" };

export interface GuestSummary {
  id: number;
  /** Arrival order; higher means arrived later. */
  order: number;
  position: Point;
  goal: Goal;
  /** True for guests not yet visible (still queued at the door). */
  pending: boolean;
}

export interface SeatingTarget {
  tableId: TableId | null;
  count: GuestCount;
}

export interface AssignmentPlan {
  /** New goals for existing guests (only those that changed). */
  goals: Map<number, Goal>;
  /** Guests that should leave the restaurant. */
  leaving: number[];
  /** Goals for guests that must newly enter, in arrival order. */
  spawn: Goal[];
}

function permutations<T>(items: T[]): T[][] {
  if (items.length <= 1) return [items];
  const result: T[][] = [];
  items.forEach((item, index) => {
    const rest = [...items.slice(0, index), ...items.slice(index + 1)];
    for (const perm of permutations(rest)) result.push([item, ...perm]);
  });
  return result;
}

function sameGoal(a: Goal, b: Goal): boolean {
  if (a.type !== b.type) return false;
  if (a.type === "seat" && b.type === "seat") return a.seat.tableId === b.seat.tableId && a.seat.side === b.seat.side;
  if (a.type === "wait" && b.type === "wait") return a.spot === b.spot;
  return true;
}

/**
 * Decides who sits where. Deterministic and side-effect free so it can be
 * unit tested, and re-run safely on every rapid selection change.
 *
 * - Guests keep their seat if they are already at (or heading to) the table.
 * - When the party shrinks, the most recent arrivals leave.
 * - When it grows, guests on their way out are invited back before new ones enter.
 * - Remaining seats are matched to guests by the shortest total walk.
 */
export function planSeating(guests: readonly GuestSummary[], target: SeatingTarget): AssignmentPlan {
  const goals = new Map<number, Goal>();
  const leaving: number[] = [];

  const staying = guests.filter((g) => g.goal.type !== "exit").sort((a, b) => a.order - b.order);
  const departing = guests.filter((g) => g.goal.type === "exit").sort((a, b) => b.order - a.order);

  let active = staying;
  if (active.length > target.count) {
    const extra = active.slice(target.count);
    leaving.push(...extra.map((g) => g.id));
    active = active.slice(0, target.count);
  } else if (active.length < target.count) {
    const needed = target.count - active.length;
    const returning = departing.filter((g) => !g.pending).slice(0, needed);
    active = [...active, ...returning].sort((a, b) => a.order - b.order);
  }
  const spawnCount = target.count - active.length;

  const assign = (guest: GuestSummary, goal: Goal) => {
    if (!sameGoal(guest.goal, goal)) goals.set(guest.id, goal);
  };

  if (target.tableId === null) {
    active.forEach((guest, index) => assign(guest, { type: "wait", spot: index % WAITING_SPOTS.length }));
    const spawn: Goal[] = [];
    for (let i = 0; i < spawnCount; i++) spawn.push({ type: "wait", spot: (active.length + i) % WAITING_SPOTS.length });
    return { goals, leaving, spawn };
  }

  const tableId = target.tableId;
  const taken = new Set<SeatSide>();
  const unseated: GuestSummary[] = [];
  for (const guest of active) {
    if (guest.goal.type === "seat" && guest.goal.seat.tableId === tableId && !taken.has(guest.goal.seat.side)) {
      taken.add(guest.goal.seat.side);
    } else {
      unseated.push(guest);
    }
  }

  const free = SEAT_SIDES.filter((side) => !taken.has(side));
  const visible = unseated.filter((g) => !g.pending);
  const queued = unseated.filter((g) => g.pending);

  // Visible guests: pick the seat permutation with the shortest total walk.
  if (visible.length > 0) {
    let best: SeatSide[] = free.slice(0, visible.length);
    let bestCost = Infinity;
    for (const perm of permutations(free)) {
      const sides = perm.slice(0, visible.length);
      const cost = sides.reduce(
        (sum, side, i) => sum + distance(visible[i].position, approachPoint({ tableId, side })),
        0,
      );
      if (cost < bestCost - 1e-6) {
        bestCost = cost;
        best = sides;
      }
    }
    visible.forEach((guest, i) => {
      assign(guest, { type: "seat", seat: { tableId, side: best[i] } });
      taken.add(best[i]);
    });
  }

  // Guests still at the door take the farthest seats first.
  const fillOrder = SEAT_FILL_ORDER[tableId].filter((side) => !taken.has(side));
  queued.forEach((guest, i) => {
    const side = fillOrder[i];
    assign(guest, { type: "seat", seat: { tableId, side } });
    taken.add(side);
  });

  // New arrivals take the nearest free seats, filling the farthest of those first.
  const remaining = SEAT_FILL_ORDER[tableId].filter((side) => !taken.has(side));
  const chosen = remaining.slice(remaining.length - spawnCount);
  const spawn: Goal[] = chosen.map((side) => ({ type: "seat", seat: { tableId, side } }));
  return { goals, leaving, spawn };
}
