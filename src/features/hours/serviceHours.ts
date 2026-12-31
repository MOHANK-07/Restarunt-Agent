/**
 * Service hours in the browser: the server's latest clock reading, every dish's
 * hours at that reading and (live, with a session) the visit's stock.
 *
 * - The browser never decides on its own clock what can be ordered. It shows the
 *   server's reading, estimates the server time since then with a monotonic timer
 *   (only to tick the displayed clock and to know when to ask again), and asks the
 *   server again at the next boundary the server reported (a service starting or
 *   ending), when the page becomes visible or comes back online, every few minutes
 *   while visible, and whenever an answer shows that the service changed (a chat
 *   turn's clock reading, `ordering_closed`, `not_served_now`, `service_hours_changed`).
 * - While no snapshot is known (first load, or a failure), nothing is blocked here:
 *   the server still refuses what it does not serve, and that answer is shown.
 */
import { create } from "zustand";
import { ApiError, isAbortError } from "@/services/api/errors";
import type { RequestOptions } from "@/services/contracts";
import type { DishHours, DishStock, ServiceClock, ServiceHoursSnapshot } from "@/types/serviceHours";

export type HoursStatus = "idle" | "loading" | "ready" | "error";

export interface HoursState {
  status: HoursStatus;
  snapshot: ServiceHoursSnapshot | null;
  /** Monotonic time (ms) when the snapshot arrived, to estimate the server time since. */
  receivedAt: number;
  stock: Record<string, DishStock> | null;
  error: ApiError | null;
  /** Bumped by every new snapshot, so views can tell a refresh happened. */
  revision: number;
}

export const INITIAL_HOURS: HoursState = { status: "idle", snapshot: null, receivedAt: 0, stock: null, error: null, revision: 0 };

export const useHoursStore = create<HoursState>(() => INITIAL_HOURS);

/** How the browser measures elapsed time (never the wall clock). */
export const monotonicNow = (): number => (typeof performance !== "undefined" ? performance.now() : Date.now());

/** The server time now, estimated from its last reading. null while none is known. */
export function serverNow(state: Pick<HoursState, "snapshot" | "receivedAt">, now: number = monotonicNow()): number | null {
  if (!state.snapshot) return null;
  return state.snapshot.clock.instant + Math.max(0, now - state.receivedAt);
}

/** The dish's hours at the last reading, or null when unknown (nothing is blocked then). */
export function dishHoursOf(state: Pick<HoursState, "snapshot">, foodId: string): DishHours | null {
  return state.snapshot?.dishes[foodId] ?? null;
}

/**
 * Whether the server's last reading says the dish is not served now. Unknown hours
 * (no reading yet, or an unknown dish) are not refused here: the server decides.
 */
export function notServedNow(state: Pick<HoursState, "snapshot">, foodId: string): boolean {
  const hours = dishHoursOf(state, foodId);
  return hours !== null && !hours.servedNow;
}

/** Guard for every way the guest adds a dish or a serving in this tab. */
export function canAddNow(foodId: string): boolean {
  return !notServedNow(useHoursStore.getState(), foodId);
}

/** The earliest moment after the reading at which the server's answer will differ. */
export function nextBoundary(snapshot: ServiceHoursSnapshot): number | null {
  const after = snapshot.clock.instant;
  let next: number | null = null;
  const consider = (value: number | null) => {
    if (value !== null && value > after && (next === null || value < next)) next = value;
  };
  consider(snapshot.clock.nextOpening);
  // The running service ends (night -> overnight), even when its dishes are still served.
  consider(snapshot.clock.periodEndsAt);
  for (const hours of Object.values(snapshot.dishes)) {
    consider(hours.servedUntil);
    consider(hours.nextServedAt);
  }
  return next;
}

/** Two readings name the same service state (so a new reading changes nothing shown). */
export function sameService(a: ServiceClock, b: ServiceClock): boolean {
  return a.phase === b.phase && a.period === b.period && a.nextOpening === b.nextOpening;
}

const TIME_FORMAT = new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", hour12: true });

/** "2:31 PM" in restaurant time, for an instant the server's reading gave (plus elapsed). */
export function formatRestaurantTime(instant: number): string {
  return TIME_FORMAT.format(new Date(instant));
}

/** One line about a dish that is not served now: "Breakfast only · next 7:00 AM tomorrow". */
export function notServedLabel(hours: DishHours, clock: ServiceClock | null): string {
  if (clock && !clock.orderingOpen) return hours.nextText ? `Kitchen closed · from ${hours.nextText}` : "Kitchen closed";
  return hours.nextText ? `Not served now · from ${hours.nextText}` : "Not served now";
}

export interface HoursSource {
  getServiceHours(options?: RequestOptions): Promise<ServiceHoursSnapshot>;
}

export interface StockSource {
  /** Whether a backend session is active now (stock is only read with one). */
  ready(): boolean;
  getStock(options?: RequestOptions): Promise<{ clock: ServiceClock | null; dishes: Record<string, DishStock> }>;
}

export interface HoursTimers {
  setTimeout(handler: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

export interface HoursControllerDeps {
  hours: HoursSource;
  stock?: StockSource | null;
  monotonic?: () => number;
  timers?: HoursTimers;
  /** While visible, the reading is refreshed this often anyway (default 5 minutes). */
  pollMs?: number;
}

/** A refresh waits this long after a boundary, so the server's clock is past it. */
export const BOUNDARY_GRACE_MS = 1_500;
const MIN_DELAY_MS = 1_000;
/** setTimeout's longest delay is about 24.8 days; the poll comes much sooner. */
const MAX_DELAY_MS = 6 * 60 * 60 * 1000;
const DEFAULT_POLL_MS = 5 * 60 * 1000;

const browserTimers: HoursTimers = {
  setTimeout: (handler, ms) => globalThis.setTimeout(handler, ms),
  clearTimeout: (handle) => globalThis.clearTimeout(handle as ReturnType<typeof setTimeout>),
};

export class ServiceHoursController {
  private inflight: Promise<void> | null = null;
  private stockInflight: Promise<void> | null = null;
  private boundaryTimer: unknown = null;
  private pollTimer: unknown = null;
  private controller: AbortController | null = null;
  private readonly monotonic: () => number;
  private readonly timers: HoursTimers;
  private readonly pollMs: number;
  private stopped = false;

  constructor(private readonly deps: HoursControllerDeps) {
    this.monotonic = deps.monotonic ?? monotonicNow;
    this.timers = deps.timers ?? browserTimers;
    this.pollMs = deps.pollMs ?? DEFAULT_POLL_MS;
  }

  /** Reads the hours now (one request at a time; callers share it). */
  refresh(): Promise<void> {
    if (this.inflight) return this.inflight;
    this.stopped = false;
    const controller = new AbortController();
    this.controller = controller;
    const sentAt = this.monotonic();
    if (useHoursStore.getState().status !== "ready") useHoursStore.setState({ status: "loading" });
    const run = this.deps.hours.getServiceHours({ signal: controller.signal }).then(
      (snapshot) => {
        if (controller.signal.aborted) return;
        // The reading is from somewhere between sending and now; the start is the safe side
        // for "already ended" and the boundary timer adds a grace period on top.
        useHoursStore.setState((state) => ({ status: "ready", snapshot, receivedAt: sentAt, error: null, revision: state.revision + 1 }));
        this.schedule(snapshot);
      },
      (error: unknown) => {
        if (controller.signal.aborted || isAbortError(error)) return;
        useHoursStore.setState({ status: "error", error: error instanceof ApiError ? error : null });
        this.schedulePoll();
      },
    );
    this.inflight = run.finally(() => {
      if (this.inflight === tracked) this.inflight = null;
    });
    const tracked = this.inflight;
    return tracked.then(() => this.refreshStock());
  }

  /** Reads the visit's stock (live, with an active session); failures keep the last one. */
  refreshStock(): Promise<void> {
    const source = this.deps.stock;
    if (!source || !source.ready()) return Promise.resolve();
    if (this.stockInflight) return this.stockInflight;
    const run = source.getStock().then(
      ({ clock, dishes }) => {
        useHoursStore.setState({ stock: dishes });
        if (clock) this.noteClock(clock);
      },
      () => undefined,
    );
    this.stockInflight = run.finally(() => {
      this.stockInflight = null;
    });
    return this.stockInflight;
  }

  /**
   * Another answer carried the server's clock (a chat turn, the inventory, an order
   * review). When it names another service or phase than the snapshot, read again.
   */
  noteClock(clock: ServiceClock): void {
    const snapshot = useHoursStore.getState().snapshot;
    if (!snapshot || snapshot.simulated || !sameService(snapshot.clock, clock)) void this.refresh();
  }

  /** The server said the service changed (an error such as `ordering_closed`). */
  serviceChanged(): void {
    void this.refresh();
  }

  /** Stops timers and the request in flight (tests, page teardown). */
  stop(): void {
    this.stopped = true;
    this.controller?.abort();
    this.controller = null;
    this.inflight = null;
    this.clearTimers();
  }

  private clearTimers(): void {
    if (this.boundaryTimer !== null) this.timers.clearTimeout(this.boundaryTimer);
    if (this.pollTimer !== null) this.timers.clearTimeout(this.pollTimer);
    this.boundaryTimer = null;
    this.pollTimer = null;
  }

  private schedule(snapshot: ServiceHoursSnapshot): void {
    this.clearTimers();
    if (this.stopped) return;
    const boundary = snapshot.simulated ? null : nextBoundary(snapshot);
    if (boundary !== null) {
      const now = serverNow(useHoursStore.getState(), this.monotonic()) ?? snapshot.clock.instant;
      const delay = Math.min(MAX_DELAY_MS, Math.max(MIN_DELAY_MS, boundary - now + BOUNDARY_GRACE_MS));
      this.boundaryTimer = this.timers.setTimeout(() => {
        this.boundaryTimer = null;
        void this.refresh();
      }, delay);
    }
    this.schedulePoll();
  }

  private schedulePoll(): void {
    if (this.stopped) return;
    if (this.pollTimer !== null) this.timers.clearTimeout(this.pollTimer);
    this.pollTimer = this.timers.setTimeout(() => {
      this.pollTimer = null;
      if (typeof document === "undefined" || document.visibilityState !== "hidden") void this.refresh();
      else this.schedulePoll();
    }, this.pollMs);
  }
}
