import type { Point } from "./restaurantLayout";
import type { Goal } from "./seatAssignment";
import type { Facing, SeatRef } from "./seatPositions";

export type Pose = "stand" | "walk" | "sit";

export type GuestPhase =
  | "idle"
  | "entering"
  | "walking"
  | "approaching"
  | "turning"
  | "sitting"
  | "seated"
  | "standing"
  | "leaving"
  | "exiting";

export type WalkPhase = "entering" | "walking" | "leaving";

export type Action =
  | { kind: "delay"; ms: number; phase: GuestPhase }
  | { kind: "appear"; from: Point; to: Point; ms: number }
  | { kind: "walk"; path: Point[]; cumulative: number[]; length: number; phase: WalkPhase; approach: boolean }
  | { kind: "turn"; facing: Facing; ms: number }
  | { kind: "sit"; from: Point; to: Point; facing: Facing; seat: SeatRef; ms: number }
  | { kind: "stand"; from: Point; to: Point; ms: number }
  | { kind: "vanish"; from: Point; to: Point; ms: number }
  | { kind: "fade"; to: 0 | 1; ms: number }
  | { kind: "teleport"; to: Point; facing: Facing; pose: Pose; seat: SeatRef | null }
  | { kind: "rest"; phase: "idle" | "seated" };

export interface Agent {
  id: number;
  look: number;
  order: number;
  x: number;
  y: number;
  facing: Facing;
  pose: Pose;
  phase: GuestPhase;
  opacity: number;
  goal: Goal;
  /** Seat the guest is sitting on (or getting into). */
  seat: SeatRef | null;
  current: Action | null;
  queue: Action[];
  /** Time spent in the current action. */
  elapsed: number;
  /** Distance travelled along the current walk. */
  travelled: number;
  /** Not yet visible: waiting outside the door for their turn to enter. */
  pending: boolean;
  /** Has reached a resting spot at least once since entering. */
  entered: boolean;
  removed: boolean;
  /** Last values written to the DOM, to avoid redundant style writes. */
  rendered: { x: number; y: number; z: number; opacity: number; facing: string; pose: string; phase: string } | null;
}

export const WALK_SPEED = 228; // logical units per second
const ACCEL_TIME = 0.28;
const DECEL_DISTANCE = 34;
const MIN_SPEED_FACTOR = 0.22;
const YIELD_DISTANCE = 26;
export const Z_BASE = 100;

const easeInOut = (t: number) => (t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2);
const lerp = (a: number, b: number, t: number) => a + (b - a) * t;

export function createWalk(path: Point[], phase: WalkPhase, approach: boolean): Extract<Action, { kind: "walk" }> {
  const cumulative = [0];
  for (let i = 1; i < path.length; i++) {
    cumulative.push(cumulative[i - 1] + Math.hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y));
  }
  return { kind: "walk", path, cumulative, length: cumulative[cumulative.length - 1], phase, approach };
}

function pointAlong(action: Extract<Action, { kind: "walk" }>, s: number): { point: Point; dir: Point } {
  const { path, cumulative } = action;
  if (path.length === 1) return { point: path[0], dir: { x: 0, y: 1 } };
  let i = 1;
  while (i < cumulative.length - 1 && cumulative[i] < s) i++;
  const segStart = cumulative[i - 1];
  const segLength = cumulative[i] - segStart || 1;
  const t = Math.min(1, Math.max(0, (s - segStart) / segLength));
  const a = path[i - 1];
  const b = path[i];
  return {
    point: { x: lerp(a.x, b.x, t), y: lerp(a.y, b.y, t) },
    dir: { x: (b.x - a.x) / segLength, y: (b.y - a.y) / segLength },
  };
}

/** Picks one of four facings, with hysteresis so diagonal walks don't flicker. */
export function facingFor(dir: Point, previous: Facing): Facing {
  const ax = Math.abs(dir.x);
  const ay = Math.abs(dir.y);
  if (ax < 1e-3 && ay < 1e-3) return previous;
  const horizontal = previous === "left" || previous === "right";
  const bias = 1.25;
  if (horizontal ? ax * bias >= ay : ax > ay * bias) return dir.x >= 0 ? "right" : "left";
  return dir.y >= 0 ? "down" : "up";
}

function beginAction(agent: Agent, action: Action) {
  agent.current = action;
  agent.elapsed = 0;
  agent.travelled = 0;
  switch (action.kind) {
    case "delay":
      agent.phase = action.phase;
      break;
    case "appear":
      agent.pending = false;
      agent.phase = "entering";
      agent.pose = "walk";
      agent.facing = "down";
      agent.x = action.from.x;
      agent.y = action.from.y;
      break;
    case "walk":
      agent.pose = "walk";
      agent.phase = action.phase;
      break;
    case "turn":
      agent.pose = "stand";
      if (agent.facing !== action.facing) agent.phase = "turning";
      agent.facing = action.facing;
      break;
    case "sit":
      agent.phase = "sitting";
      agent.pose = "stand";
      agent.facing = action.facing;
      agent.seat = action.seat;
      break;
    case "stand":
      agent.phase = "standing";
      agent.pose = "stand";
      agent.seat = null;
      break;
    case "vanish":
      agent.phase = "exiting";
      agent.pose = "walk";
      agent.facing = "up";
      break;
    case "teleport":
      agent.x = action.to.x;
      agent.y = action.to.y;
      agent.facing = action.facing;
      agent.pose = action.pose;
      agent.seat = action.seat;
      agent.pending = false;
      break;
    case "fade":
      break;
    case "rest":
      agent.phase = action.phase;
      agent.pose = action.phase === "seated" ? "sit" : "stand";
      agent.entered = true;
      break;
  }
}

/** Starts the next queued action. Returns false when the agent has nothing left. */
function advanceQueue(agent: Agent): boolean {
  const next = agent.queue.shift();
  if (!next) {
    agent.current = null;
    return false;
  }
  beginAction(agent, next);
  return true;
}

/** Replaces the whole plan; the first action starts immediately. */
export function startQueue(agent: Agent, actions: Action[]) {
  agent.queue = actions;
  advanceQueue(agent);
}

/** Replaces the current action with a new one, starting it immediately. */
export function replaceCurrent(agent: Agent, action: Action, rest: Action[]) {
  agent.queue = rest;
  beginAction(agent, action);
}

/** Other walking guests close ahead of this one; used to keep a polite gap. */
function yieldFactor(agent: Agent, others: readonly Agent[], dir: Point): number {
  let factor = 1;
  for (const other of others) {
    if (other === agent || other.removed || other.pending || other.order > agent.order) continue;
    if (other.pose !== "walk" && other.phase !== "standing") continue;
    const dx = other.x - agent.x;
    const dy = other.y - agent.y;
    const dist = Math.hypot(dx, dy);
    if (dist > YIELD_DISTANCE || dist < 1e-3) continue;
    const ahead = (dx * dir.x + dy * dir.y) / dist;
    if (ahead > 0.3) factor = Math.min(factor, Math.max(0.35, dist / YIELD_DISTANCE));
  }
  return factor;
}

/**
 * Advances one agent by `dt` seconds. Returns true while the agent is still
 * animating (so the frame loop knows when it can sleep).
 */
export function stepAgent(agent: Agent, dt: number, others: readonly Agent[]): boolean {
  let budget = dt;
  // Several short actions can complete within one frame.
  for (let guard = 0; guard < 8; guard++) {
    const action = agent.current;
    if (!action) {
      if (!advanceQueue(agent)) return false;
      continue;
    }
    switch (action.kind) {
      case "rest":
        if (agent.queue.length > 0) {
          advanceQueue(agent);
          continue;
        }
        return false;

      case "delay": {
        agent.elapsed += budget * 1000;
        if (agent.elapsed < action.ms) return true;
        budget = (agent.elapsed - action.ms) / 1000;
        advanceQueue(agent);
        continue;
      }

      case "appear":
      case "vanish":
      case "stand":
      case "sit": {
        agent.elapsed += budget * 1000;
        const t = Math.min(1, agent.elapsed / action.ms);
        const e = easeInOut(t);
        agent.x = lerp(action.from.x, action.to.x, e);
        agent.y = lerp(action.from.y, action.to.y, e);
        if (action.kind === "appear") agent.opacity = Math.min(1, t * 1.6);
        if (action.kind === "vanish") agent.opacity = Math.max(0, 1 - t * 1.4);
        if (action.kind === "sit" && t > 0.35) agent.pose = "sit";
        if (t < 1) return true;
        budget = (agent.elapsed - action.ms) / 1000;
        if (action.kind === "vanish") {
          agent.removed = true;
          agent.current = null;
          agent.queue = [];
          return false;
        }
        if (action.kind === "sit") {
          agent.pose = "sit";
          agent.phase = "seated";
        }
        advanceQueue(agent);
        continue;
      }

      case "fade": {
        agent.elapsed += budget * 1000;
        const t = Math.min(1, agent.elapsed / action.ms);
        agent.opacity = action.to === 1 ? Math.max(agent.opacity, t) : Math.min(agent.opacity, 1 - t);
        if (t < 1) return true;
        budget = 0;
        if (action.to === 0 && agent.queue.length === 0) {
          agent.removed = true;
          agent.current = null;
          return false;
        }
        advanceQueue(agent);
        continue;
      }

      case "teleport":
        advanceQueue(agent);
        continue;

      case "turn": {
        agent.elapsed += budget * 1000;
        if (agent.elapsed < action.ms) return true;
        budget = (agent.elapsed - action.ms) / 1000;
        advanceQueue(agent);
        continue;
      }

      case "walk": {
        agent.elapsed += budget * 1000;
        const remaining = action.length - agent.travelled;
        const { dir } = pointAlong(action, agent.travelled);
        const accel = Math.min(1, Math.max(MIN_SPEED_FACTOR, agent.elapsed / 1000 / ACCEL_TIME));
        const decel = Math.min(1, Math.max(MIN_SPEED_FACTOR + 0.1, remaining / DECEL_DISTANCE));
        const speed = WALK_SPEED * Math.min(accel, decel) * yieldFactor(agent, others, dir);
        agent.travelled = Math.min(action.length, agent.travelled + speed * budget);
        const { point, dir: newDir } = pointAlong(action, agent.travelled);
        agent.x = point.x;
        agent.y = point.y;
        agent.facing = facingFor(newDir, agent.facing);
        if (action.approach && action.length - agent.travelled < 60) agent.phase = "approaching";
        if (agent.travelled < action.length - 0.01) return true;
        budget = 0;
        advanceQueue(agent);
        continue;
      }
    }
  }
  return true;
}

/** Writes position and state to the guest's DOM node, only when changed. */
export function renderAgent(agent: Agent, element: HTMLElement | undefined) {
  if (!element) return;
  const x = Math.round(agent.x * 10) / 10;
  const y = Math.round(agent.y * 10) / 10;
  const z = Z_BASE + Math.round(agent.y);
  const opacity = Math.round(agent.opacity * 100) / 100;
  const r = agent.rendered;
  if (!r || r.x !== x || r.y !== y) element.style.transform = `translate3d(${x - 30}px, ${y - 94}px, 0)`;
  if (!r || r.z !== z) element.style.zIndex = String(z);
  if (!r || r.opacity !== opacity) element.style.opacity = String(opacity);
  if (!r || r.facing !== agent.facing) element.dataset.facing = agent.facing;
  if (!r || r.pose !== agent.pose) element.dataset.pose = agent.pose;
  if (!r || r.phase !== agent.phase) element.dataset.phase = agent.phase;
  agent.rendered = { x, y, z, opacity, facing: agent.facing, pose: agent.pose, phase: agent.phase };
}
