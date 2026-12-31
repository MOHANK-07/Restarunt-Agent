/**
 * Baratie's service hours as the backend reports them (`GET /api/service-hours`).
 * The server's clock is the only source of the time: the browser shows it and
 * schedules a refresh at the next boundary, but never decides on its own clock
 * whether a dish can be ordered. Times are epoch milliseconds; texts such as
 * "7:00 AM tomorrow" are the server's, written for the restaurant's time zone.
 */

export type ServicePhase = "ordering" | "last_orders_passed" | "closed";

/** The server's clock reading and the service running at it. */
export interface ServiceClock {
  timezone: "Asia/Kolkata";
  /** When the server read its clock. */
  instant: number;
  /** "2:30 PM", restaurant time. */
  timeText: string;
  /** "Wednesday 30 December". */
  dayText: string;
  phase: ServicePhase;
  /** The running service ("morning", "afternoon", ...), or null while no orders are taken. */
  period: string | null;
  periodLabel: string | null;
  /** "4:00 PM", or "7:00 AM tomorrow" across midnight: when the running service ends. */
  periodUntil: string | null;
  /** When the running service ends (null from an older backend, or while closed). */
  periodEndsAt: number | null;
  /** The running service is demo hours (overnight: the night menu, 10:30 PM to 7:00 AM). */
  periodDemo: boolean;
  /** The services cover the whole day, so orders are taken around the clock. */
  alwaysOpen: boolean;
  orderingOpen: boolean;
  diningOpen: boolean;
  firstOrder: string;
  lastOrders: string;
  diningCloses: string;
  /** While no orders are taken: the service that opens next and when. */
  nextPeriod: string | null;
  nextOpening: number | null;
  nextOpeningText: string | null;
}

/** One service of the day. Times are "HH:MM" in restaurant time. */
export interface ServicePeriod {
  id: string;
  label: string;
  starts: string;
  /** Exclusive end ("11:00"); earlier than `starts` across midnight ("22:30" to "07:00"). */
  ends: string;
  /** The last minute an order is taken. */
  lastOrder: string;
  foodIds: string[];
  /** Demo hours (overnight). */
  demo: boolean;
}

/** One dish's hours at the clock reading. */
export interface DishHours {
  periods: string[];
  servedNow: boolean;
  /** "the morning menu (7:00 AM to 11:00 AM)". */
  hoursText: string;
  nextPeriod: string | null;
  nextServedAt: number | null;
  /** "7:00 AM tomorrow". */
  nextText: string | null;
  /** While served now: when it stops being served (back-to-back services count as one). */
  servedUntil: number | null;
}

export interface ServiceHoursSnapshot {
  clock: ServiceClock;
  periods: ServicePeriod[];
  diningOpens: string;
  diningCloses: string;
  dishes: Record<string, DishHours>;
  /**
   * The in-browser demo kitchen (mock build): every dish all day, nothing enforced.
   * Never set for the real backend.
   */
  simulated: boolean;
}

/** The session's stock combined with the hours (`GET /api/sessions/current/inventory`). */
export interface DishStock {
  /** Kitchen-level: "available" or paused ("temporarily_unavailable"). */
  availability: "available" | "temporarily_unavailable";
  /** At least one serving can still be made (ready plus makeable). */
  inStock: boolean;
  /** Served now, not paused and in stock. */
  orderableNow: boolean;
}
