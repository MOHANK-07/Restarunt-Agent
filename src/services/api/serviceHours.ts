/**
 * Service hours adapter: `GET /api/service-hours` (no session) and the
 * session's stock with the hours combined (`GET /api/sessions/current/inventory`).
 *
 * The server's clock is the authority. Every field is checked at this boundary:
 * a fixed time zone and phases, period IDs and "HH:MM" times of a fixed shape,
 * ISO instants with an offset, dish IDs of the menu's shape. An answer that does
 * not fit is refused as a whole, so the UI never guesses the time.
 */
import type { RequestOptions } from "@/services/contracts";
import type { DishHours, DishStock, ServiceClock, ServiceHoursSnapshot, ServicePeriod } from "@/types/serviceHours";
import {
  array,
  boolean,
  count,
  DecodeError,
  integer,
  literal,
  map,
  nullable,
  object,
  optionalNullable,
  pattern,
  string,
  withDefault,
  type Decoder,
} from "./decode";
import { timestamp } from "./convert";
import type { HttpClient } from "./http";
import type { SessionManager } from "./session";

export interface ServiceHoursTimeouts {
  requestMs: number;
}

const periodId = pattern(/^[a-z][a-z_]{0,31}$/, "service period ID");
const foodId = pattern(/^[a-z0-9]+(-[a-z0-9]+)*$/, "food ID");
const hhmm = pattern(/^([01]\d|2[0-3]):[0-5]\d$/, "HH:MM");
/** Short server-written texts ("7:00 AM tomorrow"); bounded so nothing long is shown. */
const shortText = (max: number): Decoder<string> => (input, path) => {
  const value = string(input, path);
  if (value.length === 0 || value.length > max) throw new DecodeError(path, `text of 1 to ${max} characters`);
  return value;
};

export const serviceClock: Decoder<ServiceClock> = object({
  timezone: literal("Asia/Kolkata"),
  instant: timestamp,
  timeText: shortText(16),
  dayText: shortText(40),
  phase: literal("ordering", "last_orders_passed", "closed"),
  period: nullable(periodId),
  periodLabel: nullable(shortText(32)),
  periodUntil: nullable(shortText(32)),
  periodEndsAt: optionalNullable(timestamp),
  periodDemo: withDefault(boolean, false),
  alwaysOpen: withDefault(boolean, false),
  orderingOpen: boolean,
  diningOpen: boolean,
  firstOrder: shortText(16),
  lastOrders: shortText(16),
  diningCloses: shortText(16),
  nextPeriod: nullable(periodId),
  nextOpening: nullable(timestamp),
  nextOpeningText: nullable(shortText(40)),
});

/** The clock agrees with itself: ordering means a running service, and the reverse. */
const consistentClock: Decoder<ServiceClock> = map(serviceClock, (clock, path) => {
  const open = clock.phase === "ordering";
  if (clock.orderingOpen !== open || (open && clock.period === null) || (!open && clock.period !== null)) {
    throw new DecodeError(`${path}.phase`, "a phase that matches orderingOpen and period");
  }
  if (!open && (clock.nextOpening === null || clock.nextOpeningText === null)) {
    throw new DecodeError(`${path}.nextOpening`, "the next opening while ordering is closed");
  }
  if (clock.alwaysOpen && !open) throw new DecodeError(`${path}.alwaysOpen`, "ordering open around the clock");
  if (clock.periodDemo && !open) throw new DecodeError(`${path}.periodDemo`, "a running service");
  return clock;
});

const dishHoursFields = {
  periods: array(periodId, 16),
  servedNow: boolean,
  hoursText: shortText(160),
  nextPeriod: nullable(periodId),
  nextServedAt: nullable(timestamp),
  nextText: nullable(shortText(40)),
  servedUntil: nullable(timestamp),
};

export const dishHours: Decoder<DishHours> = object(dishHoursFields);

const period: Decoder<ServicePeriod> = object({
  id: periodId,
  label: shortText(32),
  starts: hhmm,
  ends: hhmm,
  lastOrder: hhmm,
  foodIds: array(foodId, 500),
  demo: withDefault(boolean, false),
});

const hoursResponse: Decoder<ServiceHoursSnapshot> = map(
  object({
    clock: consistentClock,
    periods: array(period, 16),
    diningOpens: hhmm,
    diningCloses: hhmm,
    items: array(object({ foodId, ...dishHoursFields }), 500),
  }),
  ({ clock, periods, diningOpens, diningCloses, items }, path) => {
    if (periods.length === 0) throw new DecodeError(`${path}.periods`, "at least one service");
    const ids = new Set(periods.map((item) => item.id));
    if (ids.size !== periods.length) throw new DecodeError(`${path}.periods`, "unique service IDs");
    if (clock.period !== null && !ids.has(clock.period)) throw new DecodeError(`${path}.clock.period`, "a listed service");
    const dishes: Record<string, DishHours> = Object.create(null);
    for (const { foodId: id, ...hours } of items) {
      if (hours.periods.some((value) => !ids.has(value))) throw new DecodeError(`${path}.items`, "listed services");
      dishes[id] = hours;
    }
    return { clock, periods, diningOpens, diningCloses, dishes, simulated: false };
  },
);

const inventoryResponse = object({
  simulated: literal(true),
  service: optionalNullable(consistentClock),
  items: array(
    object({
      foodId,
      piecesPerServing: integer(1, 1000),
      readyPieces: count,
      makeablePieces: count,
      availability: literal("available", "temporarily_unavailable"),
      orderableNow: optionalNullable(boolean),
    }),
    500,
  ),
});

export interface SessionStock {
  /** The clock reading the stock was combined with (null from an older backend). */
  clock: ServiceClock | null;
  dishes: Record<string, DishStock>;
}

export class ApiServiceHoursService {
  constructor(
    private readonly http: HttpClient,
    private readonly session: SessionManager,
    private readonly timeouts: ServiceHoursTimeouts,
  ) {}

  /** The schedule and every dish's hours at the server's clock, read now. */
  async getServiceHours(options: RequestOptions = {}): Promise<ServiceHoursSnapshot> {
    const { data } = await this.http.json({
      method: "GET",
      path: "/service-hours",
      okStatuses: [200],
      decode: hoursResponse,
      timeoutMs: this.timeouts.requestMs,
      signal: options.signal,
    });
    return data;
  }

  /** The visitor's stock with the hours combined. Call it only while a session is active. */
  async getStock(options: RequestOptions = {}): Promise<SessionStock> {
    const { data } = await this.session.run(
      () =>
        this.http.json({
          method: "GET",
          path: "/sessions/current/inventory",
          okStatuses: [200],
          decode: inventoryResponse,
          timeoutMs: this.timeouts.requestMs,
          signal: options.signal,
        }),
      { signal: options.signal },
    );
    const dishes: Record<string, DishStock> = Object.create(null);
    for (const item of data.items) {
      const inStock = item.readyPieces + item.makeablePieces >= item.piecesPerServing;
      dishes[item.foodId] = {
        availability: item.availability,
        inStock,
        orderableNow: item.orderableNow ?? (inStock && item.availability === "available"),
      };
    }
    return { clock: data.service, dishes };
  }
}
