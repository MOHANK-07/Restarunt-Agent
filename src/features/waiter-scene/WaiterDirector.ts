/**
 * Plays the waiter's jobs on the scene's DOM, one at a time. React renders the
 * sprites once; every animation frame samples the current job and writes
 * positions, stacking and data attributes directly (like the kitchen and the
 * restaurant's seating controller).
 *
 * - The order delivery starts as soon as the scene opens. Service requests that
 *   the backend recorded are queued behind it and played in order; the same
 *   request is never played twice, and a queued or running service is never
 *   started again. Only one job moves at a time.
 * - Time advances only while the scene is mounted, on screen and the tab is
 *   visible, by at most 50 ms per frame: hiding it never skips ahead.
 * - Reduced motion: jobs complete without moving (their end state is shown).
 *   `replay()` is an explicit request and plays the delivery once.
 * - Nothing here sends a request or touches the order.
 */
import type { ServiceKind } from "@/types/assistantTurn";
import { TABLE_POSITIONS } from "@/features/restaurant-scene/restaurantLayout";
import type { TableId } from "@/types/restaurant";
import { depthOf, type Point } from "./waiterLayout";
import {
  CARRY_IDS,
  carryAt,
  planDelivery,
  planService,
  stepAt,
  TABLE_ITEM_IDS,
  tableItemAt,
  trayAt,
  waiterAt,
  withoutFood,
  type CarryId,
  type JobKind,
  type StepId,
  type TableItemId,
  type TableState,
  type WaiterContext,
  type WaiterJob,
} from "./waiterPlan";

export interface WaiterStatus {
  /** The job being played, or null when the waiter waits. */
  activity: JobKind | null;
  step: StepId;
  caption: string;
  /** Services waiting their turn, in order. */
  queue: ServiceKind[];
  /** The scene has moved at least once. */
  played: boolean;
  /** The order's dishes have been served (they may since have been cleared). */
  delivered: boolean;
}

export type EnqueueResult = "started" | "queued" | "duplicate" | "busy" | "elsewhere";

export interface DirectorOptions {
  reducedMotion: boolean;
  raf?: (callback: FrameRequestCallback) => number;
  caf?: (handle: number) => void;
}

const MAX_STEP = 0.05;
/** Narrow screens show this much of the 1000 × 900 floor and follow the waiter. */
export const NARROW_VIEW = { width: 560, height: 504 } as const;
const SCENE = { width: 1000, height: 900 };

type El = HTMLElement;

function setData(el: El, key: string, value: string) {
  if (el.dataset[key] !== value) el.dataset[key] = value;
}

interface Queued {
  kind: ServiceKind;
  requestId: string;
}

export class WaiterDirector {
  private table: TableState = {};
  private job: WaiterJob | null = null;
  private jobBefore: TableState = {};
  private t = 0;
  private readonly queue: Queued[] = [];
  private readonly handled = new Set<string>();
  private status: WaiterStatus;
  private readonly listeners = new Set<() => void>();
  private lastCaption: string;

  private root: El | null = null;
  private stage: El | null = null;
  private waiter: El | null = null;
  private tray: El | null = null;
  private bubble: El | null = null;
  private bubbleText: El | null = null;
  private bell: El | null = null;
  private sparkle: El | null = null;
  private readonly carryEls = new Map<CarryId, El>();
  private readonly tableEls = new Map<TableItemId, El>();
  private readonly written = new Map<El, string>();
  private lastFacing: string | null = null;

  private mounted = false;
  private visible = true;
  private started = false;
  private reducedMotion: boolean;
  private frame: number | null = null;
  private last: number | null = null;
  private view: { width: number; height: number } | null = null;
  private camera: Point = { x: 0, y: 0 };
  private readonly raf: (callback: FrameRequestCallback) => number;
  private readonly caf: (handle: number) => void;

  constructor(
    readonly ctx: WaiterContext,
    options: DirectorOptions,
  ) {
    this.reducedMotion = options.reducedMotion;
    this.raf = options.raf ?? ((callback) => window.requestAnimationFrame(callback));
    this.caf = options.caf ?? ((handle) => window.cancelAnimationFrame(handle));
    this.lastCaption = "Your waiter is waiting for your order.";
    this.status = { activity: null, step: "notify", caption: this.lastCaption, queue: [], played: false, delivered: false };
  }

  // -- React glue ------------------------------------------------------------

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getStatus = () => this.status;

  get time(): number {
    return this.t;
  }

  /** What is on the table now (for tests). */
  tableState(): TableState {
    return { ...this.table };
  }

  private emit() {
    const job = this.job;
    const step = job ? stepAt(job, this.t) : null;
    const next: WaiterStatus = {
      activity: job?.kind ?? null,
      step: step?.id ?? "done",
      caption: step?.text ?? this.lastCaption,
      queue: this.queue.map((entry) => entry.kind),
      played: this.status.played,
      delivered: this.status.delivered,
    };
    const same =
      next.activity === this.status.activity &&
      next.step === this.status.step &&
      next.caption === this.status.caption &&
      next.played === this.status.played &&
      next.delivered === this.status.delivered &&
      next.queue.join() === this.status.queue.join();
    if (same) return;
    this.status = next;
    for (const listener of this.listeners) listener();
  }

  bindRoot(el: El | null) {
    this.root = el;
  }
  bindStage(el: El | null) {
    this.stage = el;
  }
  bindWaiter(el: El | null) {
    this.waiter = el;
    this.lastFacing = null;
  }
  bindTray(el: El | null) {
    this.tray = el;
  }
  bindBubble(el: El | null, text: El | null) {
    this.bubble = el;
    this.bubbleText = text;
  }
  bindBell(el: El | null) {
    this.bell = el;
  }
  bindSparkle(el: El | null) {
    this.sparkle = el;
  }
  bindCarry(id: CarryId, el: El | null) {
    if (el) this.carryEls.set(id, el);
    else this.carryEls.delete(id);
  }
  bindTableItem(id: TableItemId, el: El | null) {
    if (el) this.tableEls.set(id, el);
    else this.tableEls.delete(id);
  }

  /** Narrow screens show part of the floor and follow the waiter; `null` shows all of it. */
  setView(view: { width: number; height: number } | null) {
    this.view = view;
    this.camera = this.cameraTarget();
    this.apply(true);
  }

  // -- Lifecycle ---------------------------------------------------------------

  /** The scene is in the page (also when Next shows the page again after Back). */
  mount() {
    this.mounted = true;
    if (!this.started) {
      this.started = true;
      this.startDelivery(!this.reducedMotion);
    }
    this.camera = this.cameraTarget();
    this.apply(true);
    this.syncLoop();
  }

  unmount() {
    this.mounted = false;
    this.syncLoop();
  }

  setVisible(visible: boolean) {
    this.visible = visible;
    if (this.root) setData(this.root, "paused", visible ? "false" : "true");
    this.syncLoop();
  }

  setReducedMotion(reduced: boolean) {
    if (reduced === this.reducedMotion) return;
    this.reducedMotion = reduced;
    // A job in motion completes at once; the rest of the queue follows instantly.
    if (reduced && this.job) this.finishAll();
    this.applyMotion();
  }

  /**
   * Plays the delivery again from the bell. Refused while a service is running
   * or waiting, so two jobs never overlap.
   */
  replay(): boolean {
    if ((this.job && this.job.kind !== "delivery") || this.queue.length > 0) return false;
    this.job = null;
    this.startDelivery(true);
    this.camera = this.cameraTarget();
    this.apply(true);
    this.syncLoop();
    return true;
  }

  /**
   * A service request the backend recorded. It plays after whatever is running.
   * `tableId` is the table it was recorded for: another table than the scene's
   * is not animated here.
   */
  enqueueService(kind: ServiceKind, requestId: string, tableId: TableId): EnqueueResult {
    if (tableId !== this.ctx.tableId) return "elsewhere";
    if (this.handled.has(requestId)) return "duplicate";
    if (this.isActive(kind)) return "busy";
    this.handled.add(requestId);
    this.queue.push({ kind, requestId });
    if (this.job) {
      this.emit();
      return "queued";
    }
    this.startNext(!this.reducedMotion);
    return "started";
  }

  /** The service is being played or waits its turn. */
  isActive(kind: ServiceKind): boolean {
    return this.job?.kind === kind || this.queue.some((entry) => entry.kind === kind);
  }

  // -- Jobs --------------------------------------------------------------------

  private startDelivery(animate: boolean) {
    this.table = withoutFood(this.table);
    this.begin(planDelivery(this.ctx, this.table), animate);
  }

  private startNext(animate: boolean) {
    const next = this.queue.shift();
    if (!next) {
      this.emit();
      return;
    }
    this.begin(planService(next.kind, this.ctx, this.table, next.requestId), animate);
  }

  private begin(job: WaiterJob, animate: boolean) {
    this.jobBefore = { ...this.table };
    this.lastFacing = null;
    if (!animate) {
      // Reduced motion: the job's end state, at once.
      this.job = job;
      this.t = job.duration;
      this.complete();
      return;
    }
    this.job = job;
    this.t = 0;
    this.last = null;
    if (!this.status.played) this.status = { ...this.status, played: true };
    // The first frame (and its step) is drawn before the job is announced.
    this.apply(true);
    this.emit();
    this.applyMotion();
    this.syncLoop();
  }

  private complete() {
    const job = this.job;
    if (!job) return;
    this.table = { ...job.after };
    this.lastCaption = job.steps.at(-1)?.text ?? this.lastCaption;
    if (job.kind === "delivery") this.status = { ...this.status, delivered: true };
    this.job = null;
    this.t = 0;
    // The next service follows straight on; the waiter is never shown idle in between.
    if (this.queue.length > 0) {
      this.startNext(!this.reducedMotion);
      return;
    }
    this.apply(true);
    this.emit();
    this.applyMotion();
    this.syncLoop();
    this.settleCamera();
  }

  /** Narrow screens: glide back to the guests' table once the waiter is free. */
  private settleCamera() {
    if (!this.view || this.reducedMotion || !this.mounted || this.frame !== null) {
      this.camera = this.cameraTarget();
      this.apply(true);
      return;
    }
    let last: number | null = null;
    const glide = (now: number) => {
      if (this.job || !this.mounted) return;
      const dt = last === null ? 0 : Math.min(MAX_STEP, (now - last) / 1000);
      last = now;
      this.moveCamera(dt);
      this.apply(true);
      const target = this.cameraTarget();
      if (Math.hypot(target.x - this.camera.x, target.y - this.camera.y) > 0.5) this.raf(glide);
    };
    this.raf(glide);
  }

  private finishAll() {
    if (this.job) {
      this.t = this.job.duration;
      const job = this.job;
      this.table = { ...job.after };
      this.lastCaption = job.steps.at(-1)?.text ?? this.lastCaption;
      if (job.kind === "delivery") this.status = { ...this.status, delivered: true };
      this.job = null;
    }
    while (this.queue.length > 0) {
      const next = this.queue.shift()!;
      const job = planService(next.kind, this.ctx, this.table, next.requestId);
      this.table = { ...job.after };
      this.lastCaption = job.steps.at(-1)?.text ?? this.lastCaption;
    }
    this.apply(true);
    this.emit();
    this.syncLoop();
  }

  private applyMotion() {
    if (!this.root) return;
    setData(this.root, "motion", this.reducedMotion && !this.job ? "reduced" : "full");
    setData(this.root, "playback", this.job ? "playing" : "idle");
    setData(this.root, "activity", this.job?.kind ?? "none");
  }

  // -- Frame loop --------------------------------------------------------------

  private syncLoop() {
    const active = this.job !== null && this.mounted && this.visible;
    if (active && this.frame === null) {
      this.last = null;
      this.frame = this.raf(this.tick);
    } else if (!active && this.frame !== null) {
      this.caf(this.frame);
      this.frame = null;
      this.last = null;
    }
    this.applyMotion();
  }

  private tick = (now: number) => {
    this.frame = null;
    if (!this.job) return;
    const dt = this.last === null ? 0 : Math.min(MAX_STEP, Math.max(0, (now - this.last) / 1000));
    this.last = now;
    if (typeof document !== "undefined" && document.visibilityState === "hidden") this.last = null;
    else this.t = Math.min(this.job.duration, this.t + dt);
    if (this.t >= this.job.duration) {
      this.complete();
      return;
    }
    this.moveCamera(dt);
    this.apply(false);
    this.emit();
    if (this.job && this.mounted && this.visible && this.frame === null) this.frame = this.raf(this.tick);
  };

  // -- Camera ------------------------------------------------------------------

  /** Narrow screens: the waiter while he works; the guests' table while he walks back and when he is free. */
  private cameraTarget(): Point {
    if (!this.view) return { x: 0, y: 0 };
    const table = TABLE_POSITIONS[this.ctx.tableId];
    let focus: Point = { x: table.x, y: table.y - 30 };
    if (this.job) {
      const waiter = waiterAt(this.job, this.t);
      focus = stepAt(this.job, this.t).id === "return" ? { x: (waiter.x + focus.x) / 2, y: (waiter.y + focus.y) / 2 } : waiter;
    }
    return {
      x: Math.min(SCENE.width - this.view.width, Math.max(0, focus.x - this.view.width / 2)),
      y: Math.min(SCENE.height - this.view.height, Math.max(0, focus.y - 40 - this.view.height / 2)),
    };
  }

  private moveCamera(dt: number) {
    const target = this.cameraTarget();
    const k = 1 - Math.exp(-dt * 3);
    this.camera = { x: this.camera.x + (target.x - this.camera.x) * k, y: this.camera.y + (target.y - this.camera.y) * k };
  }

  // -- Drawing -----------------------------------------------------------------

  private write(el: El, transform: string, z: number) {
    const key = `${transform}|${z}`;
    if (this.written.get(el) === key) return;
    this.written.set(el, key);
    el.style.transform = transform;
    el.style.zIndex = String(z);
  }

  private apply(snap: boolean) {
    const job = this.job;
    const t = this.t;
    const state = job ? waiterAt(job, t) : { x: 736, y: 252, facing: "down" as const, pose: "stand" as const, action: "idle" as const, tray: "low" as const };

    if (this.waiter) {
      this.write(this.waiter, `translate3d(${(state.x - 30).toFixed(1)}px, ${(state.y - 94).toFixed(1)}px, 0)`, depthOf(state.y));
      if (!snap && this.lastFacing !== null && this.lastFacing !== state.facing) setData(this.waiter, "turn", this.waiter.dataset.turn === "a" ? "b" : "a");
      this.lastFacing = state.facing;
      setData(this.waiter, "facing", state.facing);
      setData(this.waiter, "pose", state.pose);
      setData(this.waiter, "action", state.action);
      setData(this.waiter, "tray", state.tray);
    }
    if (this.root) setData(this.root, "pose", state.pose);
    if (this.tray) {
      const tray = job ? trayAt(job, t) : { x: 736 - 22, y: 252 - 30, z: depthOf(252) + 1 };
      this.write(this.tray, `translate3d(${tray.x.toFixed(1)}px, ${tray.y.toFixed(1)}px, 0)`, tray.z);
      setData(this.tray, "pose", state.pose);
    }

    for (const id of CARRY_IDS) {
      const el = this.carryEls.get(id);
      if (!el) continue;
      const sample = job ? carryAt(job, id, t) : null;
      if (!sample || !sample.visible) {
        setData(el, "state", "hidden");
        continue;
      }
      setData(el, "state", sample.mode);
      setData(el, "on", sample.onTray ? "tray" : "place");
      this.write(el, `translate3d(${sample.x.toFixed(1)}px, ${sample.y.toFixed(1)}px, 0) scale(${sample.scale.toFixed(3)})`, sample.z);
    }

    for (const id of TABLE_ITEM_IDS) {
      const el = this.tableEls.get(id);
      if (!el) continue;
      const item = job ? tableItemAt(job, this.jobBefore, id, t) : (this.table[id] ?? { visible: false });
      setData(el, "state", item.visible ? "on" : "off");
      if (item.fill) setData(el, "fill", item.fill);
    }

    if (this.bubble && this.bubbleText) {
      const bubble = job?.bubbles.find((b) => t >= b.t0 && t < b.t1) ?? null;
      setData(this.bubble, "show", bubble ? "true" : "false");
      if (bubble) {
        if (this.bubbleText.textContent !== bubble.text) this.bubbleText.textContent = bubble.text;
        setData(this.bubble, "icon", bubble.icon);
        this.write(this.bubble, `translate3d(${state.x.toFixed(1)}px, ${(state.y - 100).toFixed(1)}px, 0) translate(-50%, -100%)`, 950);
      }
    }
    const effect = (kind: "bell" | "sparkle" | "host") => job?.effects.find((e) => e.kind === kind && t >= e.t0 && t < e.t1) ?? null;
    if (this.bell) setData(this.bell, "state", effect("bell") ? "ring" : "idle");
    if (this.sparkle) {
      const sparkle = effect("sparkle");
      setData(this.sparkle, "state", sparkle ? "on" : "off");
      if (sparkle && sparkle.kind === "sparkle") this.write(this.sparkle, `translate3d(${sparkle.at.x}px, ${sparkle.at.y}px, 0)`, 940);
    }
    if (this.root) {
      const host = effect("host") ? "wave" : "idle";
      if (job?.effects.some((e) => e.kind === "host") || this.root.dataset.host === "wave") setData(this.root, "host", host);
      setData(this.root, "step", job ? stepAt(job, t).id : "done");
    }
    if (this.stage) {
      const x = this.view ? this.camera.x.toFixed(1) : "0";
      const y = this.view ? this.camera.y.toFixed(1) : "0";
      if (this.stage.style.getPropertyValue("--cam-x") !== x) this.stage.style.setProperty("--cam-x", x);
      if (this.stage.style.getPropertyValue("--cam-y") !== y) this.stage.style.setProperty("--cam-y", y);
    }
  }
}
