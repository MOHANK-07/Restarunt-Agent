import { tableLabel, type GuestCount, type TableId } from "@/types/restaurant";
import { LOOK_COUNT } from "./characterLooks";
import {
  createWalk,
  renderAgent,
  replaceCurrent,
  startQueue,
  stepAgent,
  type Action,
  type Agent,
} from "./MovementController";
import { buildObstacles, DOOR, WAITING_SPOTS, type Point } from "./restaurantLayout";
import { planSeating, type Goal, type SeatingTarget } from "./seatAssignment";
import { approachPoint, distance, SEAT_FACING, sameSeat, seatPoint } from "./seatPositions";
import { buildNavGrid, findPath, type NavGrid } from "./walkingPaths";

export interface GuestView {
  id: number;
  look: number;
}

export interface SeatingStatus {
  settled: boolean;
  tableId: TableId | null;
  seatedAtTable: number;
  text: string;
}

export interface GuestSnapshot {
  id: number;
  x: number;
  y: number;
  phase: Agent["phase"];
  pose: Agent["pose"];
  goal: Goal;
  seat: Agent["seat"];
  opacity: number;
}

const ENTRY_GAP_MS = 380;
const STAND_STAGGER_MS = 150;
const STAND_MS = 420;
const SIT_MS = 520;
const TURN_MS = 160;

const DOOR_INSIDE: Point = { x: DOOR.x, y: DOOR.insideY };
const DOOR_THRESHOLD: Point = { x: DOOR.x, y: DOOR.thresholdY };

let sharedGrid: NavGrid | null = null;
function navGrid(): NavGrid {
  sharedGrid ??= buildNavGrid(buildObstacles());
  return sharedGrid;
}

function goalPoint(goal: Goal): Point {
  if (goal.type === "seat") return approachPoint(goal.seat);
  if (goal.type === "wait") return WAITING_SPOTS[goal.spot];
  return DOOR_INSIDE;
}

/**
 * Owns the guests in the restaurant scene. React tells it the desired table
 * and party size; it works out who walks where and animates them with a
 * single requestAnimationFrame loop that writes transforms straight to the
 * DOM (no React re-render per frame). The loop sleeps when nobody moves.
 */
export class SeatingController {
  private agents: Agent[] = [];
  private elements = new Map<number, HTMLElement>();
  private root: HTMLElement | null = null;
  private listeners = new Set<() => void>();
  private view: GuestView[] = [];
  private status: SeatingStatus = { settled: true, tableId: null, seatedAtTable: 0, text: "" };
  private target: SeatingTarget = { tableId: null, count: 1 };
  private nextId = 1;
  private nextOrder = 1;
  private nextLook = 0;
  private clock = 0;
  private doorReleaseAt = -Infinity;
  private hostWaveUntil = 0;
  private frame = 0;
  private lastTime = 0;
  private paused = false;
  private reducedMotion: boolean;
  private readonly useAnimationFrame: boolean;

  constructor(options: { reducedMotion?: boolean; useAnimationFrame?: boolean } = {}) {
    this.reducedMotion = options.reducedMotion ?? false;
    this.useAnimationFrame = options.useAnimationFrame ?? typeof window !== "undefined";
  }

  // ---- React integration -------------------------------------------------

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getGuests = () => this.view;
  getStatus = () => this.status;

  bindGuest(id: number, element: HTMLElement | null) {
    if (!element) {
      this.elements.delete(id);
      return;
    }
    this.elements.set(id, element);
    const agent = this.agents.find((a) => a.id === id);
    if (agent) {
      agent.rendered = null;
      renderAgent(agent, element);
    }
  }

  bindRoot(element: HTMLElement | null) {
    this.root = element;
  }

  setReducedMotion(value: boolean) {
    this.reducedMotion = value;
  }

  /** Stops the frame loop (component unmounted or hidden). State is kept. */
  pause() {
    this.paused = true;
    if (this.frame && typeof cancelAnimationFrame !== "undefined") cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.lastTime = 0;
  }

  resume() {
    this.paused = false;
    this.kick();
  }

  // ---- Commands ----------------------------------------------------------

  /**
   * Updates the desired seating. Safe to call on every change, however rapid:
   * outdated movements are redirected from wherever each guest currently is.
   */
  setTarget(tableId: TableId | null, count: GuestCount, options: { instant?: boolean } = {}) {
    this.target = { tableId, count };
    const instant = options.instant || this.reducedMotion;
    const live = this.agents.filter((a) => !a.removed);
    const plan = planSeating(
      live.map((a) => ({ id: a.id, order: a.order, position: { x: a.x, y: a.y }, goal: a.goal, pending: a.pending })),
      this.target,
    );

    for (const id of plan.leaving) {
      const agent = live.find((a) => a.id === id);
      if (!agent) continue;
      if (agent.pending) {
        agent.removed = true;
        continue;
      }
      this.plan(agent, { type: "exit" }, instant, 0);
    }

    const moving = [...plan.goals.entries()]
      .map(([id, goal]) => ({ agent: live.find((a) => a.id === id)!, goal }))
      .filter((entry) => entry.agent && !plan.leaving.includes(entry.agent.id))
      .sort((a, b) => distance(a.agent, goalPoint(a.goal)) - distance(b.agent, goalPoint(b.goal)));
    moving.forEach(({ agent, goal }, index) => this.plan(agent, goal, instant, index));

    plan.spawn.forEach((goal) => this.spawn(goal, instant));

    this.prune();
    this.kick();
  }

  // ---- Planning ----------------------------------------------------------

  private route(agent: Agent, from: Point, goal: Goal): Action[] {
    const grid = navGrid();
    const destination = goalPoint(goal);
    const actions: Action[] = [];
    const phase = goal.type === "exit" ? "leaving" : agent.entered ? "walking" : "entering";
    if (distance(from, destination) > 1) {
      actions.push(createWalk(findPath(grid, from, destination), phase, goal.type === "seat"));
    }
    if (goal.type === "seat") {
      const facing = SEAT_FACING[goal.seat.side];
      actions.push(
        { kind: "turn", facing, ms: TURN_MS },
        { kind: "sit", from: destination, to: seatPoint(goal.seat), facing, seat: goal.seat, ms: SIT_MS },
        { kind: "rest", phase: "seated" },
      );
    } else if (goal.type === "wait") {
      actions.push({ kind: "turn", facing: "down", ms: TURN_MS }, { kind: "rest", phase: "idle" });
    } else {
      actions.push({ kind: "turn", facing: "up", ms: 90 }, { kind: "vanish", from: DOOR_INSIDE, to: DOOR_THRESHOLD, ms: 420 });
    }
    return actions;
  }

  private plan(agent: Agent, goal: Goal, instant: boolean, staggerIndex: number) {
    agent.goal = goal;
    if (instant) {
      this.planInstant(agent, goal);
      return;
    }
    const current = agent.current;

    if (agent.pending) {
      // Still outside: keep the place in the entry queue, re-route after the door.
      const appear = agent.queue.find((a) => a.kind === "appear") ?? current;
      agent.queue = appear && appear.kind === "appear" ? [appear, ...this.route(agent, DOOR_INSIDE, goal)] : this.route(agent, DOOR_INSIDE, goal);
      return;
    }

    if (current?.kind === "appear" || current?.kind === "stand") {
      // Let the short step finish, then head for the new goal.
      agent.queue = this.route(agent, current.to, goal);
      return;
    }

    if (current?.kind === "sit") {
      // Interrupted while sitting down: stand back up from where they are.
      const progress = Math.min(1, agent.elapsed / current.ms);
      const stand: Action = { kind: "stand", from: { x: agent.x, y: agent.y }, to: current.from, ms: Math.max(160, STAND_MS * progress) };
      replaceCurrent(agent, stand, this.route(agent, current.from, goal));
      return;
    }

    if (current?.kind === "vanish") {
      // Called back while leaving through the door.
      const back: Action = { kind: "appear", from: { x: agent.x, y: agent.y }, to: DOOR_INSIDE, ms: 300 };
      agent.entered = true;
      replaceCurrent(agent, back, this.route(agent, DOOR_INSIDE, goal));
      return;
    }

    const seatedAt = agent.phase === "seated" || (current?.kind === "delay" && current.phase === "seated") ? agent.seat : null;
    if (seatedAt) {
      if (goal.type === "seat" && sameSeat(seatedAt, goal.seat)) {
        startQueue(agent, [{ kind: "rest", phase: "seated" }]);
        return;
      }
      const from = approachPoint(seatedAt);
      startQueue(agent, [
        { kind: "delay", ms: staggerIndex * STAND_STAGGER_MS, phase: "seated" },
        { kind: "stand", from: seatPoint(seatedAt), to: from, ms: STAND_MS },
        ...this.route(agent, from, goal),
      ]);
      return;
    }

    // Walking, turning or waiting: continue smoothly from the current spot.
    startQueue(agent, this.route(agent, { x: agent.x, y: agent.y }, goal));
  }

  private planInstant(agent: Agent, goal: Goal) {
    const visible = !agent.pending && agent.opacity > 0;
    if (goal.type === "exit") {
      startQueue(agent, [{ kind: "fade", to: 0, ms: visible ? 200 : 1 }]);
      return;
    }
    const to = goal.type === "seat" ? seatPoint(goal.seat) : WAITING_SPOTS[goal.spot];
    const facing = goal.type === "seat" ? SEAT_FACING[goal.seat.side] : "down";
    const pose = goal.type === "seat" ? "sit" : "stand";
    const seat = goal.type === "seat" ? goal.seat : null;
    const actions: Action[] = [];
    if (visible) actions.push({ kind: "fade", to: 0, ms: 140 });
    actions.push(
      { kind: "teleport", to, facing, pose, seat },
      { kind: "fade", to: 1, ms: 200 },
      { kind: "rest", phase: goal.type === "seat" ? "seated" : "idle" },
    );
    agent.pending = false;
    agent.entered = true;
    startQueue(agent, actions);
  }

  private spawn(goal: Goal, instant: boolean) {
    const agent: Agent = {
      id: this.nextId++,
      look: this.nextLook++ % LOOK_COUNT,
      order: this.nextOrder++,
      x: DOOR_THRESHOLD.x,
      y: DOOR_THRESHOLD.y,
      facing: "down",
      pose: "stand",
      phase: "entering",
      opacity: 0,
      goal,
      seat: null,
      current: null,
      queue: [],
      elapsed: 0,
      travelled: 0,
      pending: !instant,
      entered: false,
      removed: false,
      rendered: null,
    };
    this.agents.push(agent);
    if (instant) {
      this.planInstant(agent, goal);
      return;
    }
    const appearAt = Math.max(this.clock, this.doorReleaseAt + ENTRY_GAP_MS);
    this.doorReleaseAt = appearAt;
    startQueue(agent, [
      { kind: "delay", ms: appearAt - this.clock, phase: "entering" },
      { kind: "appear", from: DOOR_THRESHOLD, to: DOOR_INSIDE, ms: 340 },
      ...this.route(agent, DOOR_INSIDE, goal),
    ]);
  }

  // ---- Frame loop --------------------------------------------------------

  private kick() {
    this.emitView();
    if (!this.useAnimationFrame || this.frame || this.paused) return;
    this.lastTime = 0;
    this.frame = requestAnimationFrame(this.tick);
  }

  private tick = (now: number) => {
    this.frame = 0;
    if (this.paused) return;
    const dt = this.lastTime ? Math.min(0.05, (now - this.lastTime) / 1000) : 1 / 60;
    this.lastTime = now;
    const busy = this.step(dt);
    if (busy) this.frame = requestAnimationFrame(this.tick);
    else this.lastTime = 0;
  };

  /** Advances the simulation. Exposed for tests (no DOM, no rAF). */
  advance(ms: number, frameMs = 16) {
    let left = ms;
    while (left > 0) {
      const step = Math.min(frameMs, left);
      this.step(step / 1000);
      left -= step;
    }
  }

  private step(dt: number): boolean {
    this.clock += dt * 1000;
    let busy = false;
    let doorOpen = false;
    for (const agent of this.agents) {
      if (agent.removed) continue;
      if (stepAgent(agent, dt, this.agents)) busy = true;
      if (agent.current?.kind === "appear") this.hostWaveUntil = this.clock + 1400;
      if (
        !agent.removed &&
        (agent.current?.kind === "appear" ||
          agent.current?.kind === "vanish" ||
          (agent.pose === "walk" && distance(agent, DOOR_INSIDE) < 40))
      ) {
        doorOpen = true;
      }
      renderAgent(agent, this.elements.get(agent.id));
    }
    const waving = this.clock < this.hostWaveUntil;
    if (waving) busy = true;
    if (this.root) {
      const door = doorOpen ? "open" : "closed";
      if (this.root.dataset.door !== door) this.root.dataset.door = door;
      const host = waving ? "wave" : "idle";
      if (this.root.dataset.host !== host) this.root.dataset.host = host;
    }
    this.prune();
    this.updateStatus(!busy);
    return busy;
  }

  private prune() {
    if (this.agents.some((a) => a.removed)) {
      this.agents = this.agents.filter((a) => !a.removed);
      this.emitView();
    }
  }

  private emitView() {
    const next = this.agents.map((a) => ({ id: a.id, look: a.look }));
    const same = next.length === this.view.length && next.every((g, i) => g.id === this.view[i].id);
    if (same) return;
    this.view = next;
    this.listeners.forEach((listener) => listener());
  }

  private updateStatus(settled: boolean) {
    const { tableId, count } = this.target;
    const seatedAtTable = tableId
      ? this.agents.filter((a) => a.phase === "seated" && a.seat?.tableId === tableId).length
      : 0;
    let text = "";
    if (settled) {
      if (tableId) {
        text = `${seatedAtTable} ${seatedAtTable === 1 ? "guest is" : "guests are"} seated at ${tableLabel(tableId)}.`;
      } else {
        text = `${count} ${count === 1 ? "guest is" : "guests are"} waiting at the entrance. Choose a table.`;
      }
    }
    const prev = this.status;
    if (prev.settled === settled && prev.tableId === tableId && prev.seatedAtTable === seatedAtTable && prev.text === text) return;
    this.status = { settled, tableId, seatedAtTable, text };
    this.listeners.forEach((listener) => listener());
  }

  /** Read-only view of every guest, for tests and debugging. */
  snapshot(): GuestSnapshot[] {
    return this.agents
      .filter((a) => !a.removed)
      .map((a) => ({ id: a.id, x: a.x, y: a.y, phase: a.phase, pose: a.pose, goal: a.goal, seat: a.seat, opacity: a.opacity }));
  }
}
