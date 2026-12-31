/**
 * Plays a KitchenPlan on the scene's DOM. React renders the sprites once; on
 * every animation frame the director samples the plan and writes positions,
 * stacking and data attributes (facing, pose, action, station state) directly,
 * like the restaurant's SeatingController.
 *
 * - Time only advances while the scene is mounted, on screen and the tab is
 *   visible, by at most 50 ms per frame: pausing (another tab of the page,
 *   Back/Forward, scrolling away) never skips ahead.
 * - Reduced motion: no autoplay; the finished scene is shown. `replay()` is an
 *   explicit request and plays it once.
 * - Nothing here reads or changes the order.
 */
import { CHEF_IDS, COOK_BOX, KITCHEN_W, PLATE_BOX, TICKET, Z, type ChefId, type StationId } from "./kitchenLayout";
import {
  cookStateAt,
  focusAt,
  handOffset,
  plateStateAt,
  stationStateAt,
  stepAt,
  type CookState,
  type KitchenPlan,
  type StepId,
} from "./kitchenPlan";

export type Playback = "playing" | "finished";

export interface DirectorStatus {
  playback: Playback;
  step: StepId;
  /** The animation has been shown in motion at least once. */
  played: boolean;
}

export interface DirectorOptions {
  reducedMotion: boolean;
  raf?: (callback: FrameRequestCallback) => number;
  caf?: (handle: number) => void;
}

const TICKET_BOX = { width: 52, height: 80 };
const MAX_STEP = 0.05;

type Writable = HTMLElement;

function setData(el: Writable, key: string, value: string) {
  if (el.dataset[key] !== value) el.dataset[key] = value;
}

export class KitchenDirector {
  private t = 0;
  private status: DirectorStatus;
  private readonly listeners = new Set<() => void>();
  private root: Writable | null = null;
  private stage: Writable | null = null;
  private readonly cooks = new Map<ChefId, Writable>();
  private readonly plates = new Map<number, Writable>();
  private readonly stations = new Map<StationId, Writable[]>();
  private readonly units = new Map<Writable, HTMLElement[]>();
  private readonly bubbles = new Map<number, Writable>();
  private ticket: Writable | null = null;
  private bell: Writable | null = null;
  private readonly lastFacing = new Map<ChefId, string>();
  private readonly written = new Map<Writable, string>();
  private running: boolean;
  private mounted = false;
  private visible = true;
  private reducedMotion: boolean;
  private frame: number | null = null;
  private last: number | null = null;
  private viewWidth = KITCHEN_W;
  private cameraX = 0;
  private readonly raf: (callback: FrameRequestCallback) => number;
  private readonly caf: (handle: number) => void;

  constructor(
    readonly plan: KitchenPlan,
    options: DirectorOptions,
  ) {
    this.reducedMotion = options.reducedMotion;
    this.raf = options.raf ?? ((callback) => window.requestAnimationFrame(callback));
    this.caf = options.caf ?? ((handle) => window.cancelAnimationFrame(handle));
    this.running = !options.reducedMotion;
    if (options.reducedMotion) this.t = plan.duration;
    this.status = { playback: this.running ? "playing" : "finished", step: stepAt(plan, this.t).id, played: false };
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

  private setStatus(patch: Partial<DirectorStatus>) {
    const next = { ...this.status, ...patch };
    if (next.playback === this.status.playback && next.step === this.status.step && next.played === this.status.played) return;
    this.status = next;
    for (const listener of this.listeners) listener();
  }

  bindRoot(el: Writable | null) {
    this.root = el;
  }
  bindStage(el: Writable | null) {
    this.stage = el;
  }
  bindCook(id: ChefId, el: Writable | null) {
    if (el) this.cooks.set(id, el);
    else this.cooks.delete(id);
  }
  bindPlate(index: number, el: Writable | null) {
    if (el) this.plates.set(index, el);
    else this.plates.delete(index);
  }
  /** The station sprite and its steam both get the station's state. */
  bindStation(id: StationId, el: Writable) {
    const list = this.stations.get(id) ?? [];
    if (!list.includes(el)) list.push(el);
    this.stations.set(id, list);
    this.units.set(el, Array.from(el.querySelectorAll<HTMLElement>("[data-unit-dish]")));
  }
  unbindStation(id: StationId, el: Writable) {
    this.stations.set(
      id,
      (this.stations.get(id) ?? []).filter((item) => item !== el),
    );
    this.units.delete(el);
  }
  bindTicket(el: Writable | null) {
    this.ticket = el;
  }
  bindBell(el: Writable | null) {
    this.bell = el;
  }
  bindBubble(index: number, el: Writable | null) {
    if (el) this.bubbles.set(index, el);
    else this.bubbles.delete(index);
  }

  /** Narrow screens show `width` units and pan; `null` shows the whole kitchen. */
  setViewWidth(width: number | null) {
    this.viewWidth = width ?? KITCHEN_W;
    this.cameraX = this.cameraTarget(this.t);
    this.apply(this.t, true);
  }

  // -- Lifecycle ---------------------------------------------------------------

  /** The scene is in the page (also when Next shows a page again after Back). */
  mount() {
    this.mounted = true;
    this.cameraX = this.cameraTarget(this.t);
    this.apply(this.t, true);
    this.syncLoop();
  }

  /** The scene left the page or was hidden; the time is kept. */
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
    if (reduced && this.running) this.finish();
    this.applyMotion();
  }

  /** Plays the whole sequence again from the ticket. */
  replay() {
    this.t = 0;
    this.running = true;
    this.last = null;
    this.lastFacing.clear();
    this.setStatus({ playback: "playing", step: stepAt(this.plan, 0).id, played: true });
    this.applyMotion();
    this.cameraX = this.cameraTarget(0);
    this.apply(0, true);
    this.syncLoop();
  }

  private finish() {
    this.t = this.plan.duration;
    this.running = false;
    this.last = null;
    this.apply(this.t, true);
    this.setStatus({ playback: "finished", step: stepAt(this.plan, this.t).id });
    this.applyMotion();
    this.syncLoop();
  }

  /** Ambient CSS loops run only while the scene plays in motion. */
  private applyMotion() {
    if (!this.root) return;
    setData(this.root, "motion", this.reducedMotion && !this.running ? "reduced" : "full");
    setData(this.root, "playback", this.running ? "playing" : "finished");
  }

  private syncLoop() {
    const active = this.running && this.mounted && this.visible;
    if (active && this.frame === null) {
      this.last = null;
      this.frame = this.raf(this.tick);
      if (this.status.played === false) this.setStatus({ played: true });
    } else if (!active && this.frame !== null) {
      this.caf(this.frame);
      this.frame = null;
      this.last = null;
    }
    this.applyMotion();
  }

  private tick = (now: number) => {
    this.frame = null;
    const dt = this.last === null ? 0 : Math.min(MAX_STEP, Math.max(0, (now - this.last) / 1000));
    this.last = now;
    if (typeof document !== "undefined" && document.visibilityState === "hidden") {
      this.last = null;
    } else {
      this.t = Math.min(this.plan.duration, this.t + dt);
    }
    if (this.t >= this.plan.duration) {
      this.finish();
      return;
    }
    this.moveCamera(dt);
    this.apply(this.t, false);
    const step = stepAt(this.plan, this.t).id;
    if (step !== this.status.step) this.setStatus({ step });
    if (this.running && this.mounted && this.visible) this.frame = this.raf(this.tick);
  };

  // -- Camera ------------------------------------------------------------------

  private cameraTarget(t: number): number {
    const span = KITCHEN_W - this.viewWidth;
    if (span <= 0) return 0;
    return Math.min(span, Math.max(0, focusAt(this.plan, t) - this.viewWidth / 2));
  }

  private moveCamera(dt: number) {
    const target = this.cameraTarget(this.t);
    this.cameraX += (target - this.cameraX) * (1 - Math.exp(-dt * 2.4));
  }

  // -- Drawing -----------------------------------------------------------------

  private write(el: Writable, transform: string, z: number) {
    const key = `${transform}|${z}`;
    if (this.written.get(el) === key) return;
    this.written.set(el, key);
    el.style.transform = transform;
    el.style.zIndex = String(z);
  }

  /** Samples the plan at `t` and updates the DOM. `snap`: no turn animation (a seek, not playback). */
  apply(t: number, snap: boolean) {
    const plan = this.plan;
    const states = new Map<ChefId, CookState>();
    for (const track of plan.chefs) states.set(track.id, cookStateAt(track, t));

    for (const id of CHEF_IDS) {
      const state = states.get(id)!;
      const el = this.cooks.get(id);
      if (!el) continue;
      const z = state.zone === "line" ? Z.lineCook : 100 + Math.round(state.y);
      this.write(el, `translate(${(state.x + COOK_BOX.left).toFixed(1)}px, ${(state.y + COOK_BOX.top).toFixed(1)}px)`, z);
      const previous = this.lastFacing.get(id);
      if (!snap && previous !== undefined && previous !== state.facing) setData(el, "turn", el.dataset.turn === "a" ? "b" : "a");
      this.lastFacing.set(id, state.facing);
      setData(el, "facing", state.facing);
      setData(el, "pose", state.pose);
      setData(el, "action", state.action);
      setData(el, "tool", state.tool ?? "none");
      setData(el, "zone", state.zone);
      setData(el, "hold", String(state.holding));
    }

    plan.plates.forEach((plate, index) => {
      const el = this.plates.get(index);
      if (!el) return;
      const ps = plateStateAt(plate, t);
      setData(el, "state", ps.kind);
      if (ps.kind === "hidden") return;
      if (ps.kind === "placed") {
        this.write(el, `translate(${plate.at.x + PLATE_BOX.left}px, ${plate.at.y + PLATE_BOX.top}px)`, Z.placedPlate + (plate.slot < 3 ? 1 : 0));
        return;
      }
      const chef = states.get(ps.chef)!;
      const offset = handOffset(chef.facing, ps.kind === "held" ? ps.hand : ps.from, plate.pair);
      const hx = chef.x + offset.x;
      const hy = chef.y + offset.y;
      const chefZ = chef.zone === "line" ? Z.lineCook : 100 + Math.round(chef.y);
      if (ps.kind === "held") {
        this.write(el, `translate(${(hx + PLATE_BOX.left).toFixed(1)}px, ${(hy + PLATE_BOX.top).toFixed(1)}px)`, chefZ + (chef.facing === "up" ? -1 : 1 + plate.hand));
        return;
      }
      const u = 1 - (1 - ps.progress) ** 3;
      const x = hx + (plate.at.x - hx) * u;
      const y = hy + (plate.at.y - hy) * u;
      this.write(el, `translate(${(x + PLATE_BOX.left).toFixed(1)}px, ${(y + PLATE_BOX.top).toFixed(1)}px)`, Z.placedPlate + 2);
    });

    const platedAt = new Map(plan.plates.map((plate) => [plate.dish, plate.tPlated]));
    for (const track of plan.stations) {
      const { state, progress } = stationStateAt(track, t);
      for (const el of this.stations.get(track.id) ?? []) {
        setData(el, "state", state);
        const p = progress.toFixed(2);
        if (el.style.getPropertyValue("--p") !== p) el.style.setProperty("--p", p);
        for (const unit of this.units.get(el) ?? []) {
          const dish = Number(unit.dataset.unitDish);
          const on = state !== "off" && t < (platedAt.get(dish) ?? Infinity);
          const value = on ? "true" : "false";
          if (unit.dataset.on !== value) unit.dataset.on = value;
        }
      }
    }

    if (this.ticket) this.drawTicket(this.ticket, t);
    if (this.bell) setData(this.bell, "state", t >= plan.bell.t && t < plan.bell.t + 1 ? "ring" : "idle");

    plan.bubbles.forEach((bubble, index) => {
      const el = this.bubbles.get(index);
      if (!el) return;
      const show = t >= bubble.t0 && t < bubble.t1;
      setData(el, "show", show ? "true" : "false");
      if (!show) return;
      const chef = states.get(bubble.chef)!;
      this.write(el, `translate(${chef.x.toFixed(1)}px, ${(chef.y - 146).toFixed(1)}px) translate(-50%, -100%)`, Z.bubble);
    });

    if (this.stage) {
      const value = this.viewWidth >= KITCHEN_W ? "0" : this.cameraX.toFixed(1);
      if (this.stage.style.getPropertyValue("--cam-x") !== value) this.stage.style.setProperty("--cam-x", value);
    }
    if (this.root) setData(this.root, "step", stepAt(plan, t).id);
  }

  private drawTicket(el: Writable, t: number) {
    const { tPrint, tPrinted, tHung } = this.plan.ticket;
    const slot = { x: TICKET.printer.x + 9, y: TICKET.printer.y + 10 };
    if (t < tPrint) {
      setData(el, "state", "hidden");
      return;
    }
    if (t < tPrinted) {
      const p = (t - tPrint) / (tPrinted - tPrint);
      setData(el, "state", "printing");
      el.style.clipPath = `inset(0 0 ${((1 - p) * 100).toFixed(1)}% 0)`;
      this.write(el, `translate(${slot.x - TICKET_BOX.width / 2}px, ${slot.y}px)`, 300);
      return;
    }
    el.style.clipPath = "";
    const p = Math.min(1, (t - tPrinted) / (tHung - tPrinted));
    const u = p < 0.5 ? 2 * p * p : 1 - (-2 * p + 2) ** 2 / 2;
    const x = slot.x + (TICKET.hang.x - slot.x) * u;
    const y = slot.y + (TICKET.hang.y - slot.y) * u - Math.sin(Math.PI * u) * 14;
    setData(el, "state", t < tHung ? "moving" : "hung");
    this.write(el, `translate(${(x - TICKET_BOX.width / 2).toFixed(1)}px, ${y.toFixed(1)}px)`, 300);
  }
}
