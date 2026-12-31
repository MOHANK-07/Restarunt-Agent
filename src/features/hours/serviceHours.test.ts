import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createApiServices } from "@/services/api/client";
import { apiError, createFakeFetch, json, wireSession, wireTurn, type FakeFetch } from "@/services/api/testing/fakeBackend";
import { mockServiceHours } from "@/services/mockServiceHours";
import { initialSessionState, useRestaurantStore } from "@/store/restaurantStore";
import type { ChatReplyMessage } from "@/types/assistant";
import type { ServiceHoursSnapshot } from "@/types/serviceHours";
import { hoursNoteOf } from "@/features/live/presentation";
import { offHoursItems, refusedDishes, useChatStore } from "@/features/live/chat";
import { createLiveApp } from "@/features/live/liveApp";
import { hoursChange } from "@/features/live/orderFlow";
import { ApiError } from "@/services/api/errors";
import {
  BOUNDARY_GRACE_MS,
  canAddNow,
  INITIAL_HOURS,
  nextBoundary,
  notServedLabel,
  serverNow,
  ServiceHoursController,
  useHoursStore,
  type HoursTimers,
} from "./serviceHours";

const TIMEOUTS = { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 1000, streamConnectMs: 1000, streamIdleMs: 1000 };

/** A reading in restaurant time (+05:30): 30 December 2026 at `hhmm`. */
const ist = (hhmm: string, day = 30) => `2026-12-${day}T${hhmm}:00+05:30`;
const ms = (iso: string) => Date.parse(iso);

/** `GET /api/service-hours` as the backend answers at 2:30 PM IST (the afternoon menu). */
function wireHours(overrides: { clock?: Record<string, unknown>; items?: Record<string, unknown>[] } = {}) {
  return {
    clock: {
      timezone: "Asia/Kolkata",
      instant: "2026-12-30T09:00:00Z",
      localTime: ist("14:30"),
      timeText: "2:30 PM",
      dayText: "Wednesday 30 December",
      phase: "ordering",
      period: "afternoon",
      periodLabel: "Afternoon",
      periodUntil: "4:00 PM",
      orderingOpen: true,
      diningOpen: true,
      firstOrder: "7:00 AM",
      lastOrders: "10:30 PM",
      diningCloses: "11:00 PM",
      nextPeriod: null,
      nextOpening: null,
      nextOpeningText: null,
      ...overrides.clock,
    },
    periods: [
      { id: "morning", label: "Morning", starts: "07:00", ends: "11:00", lastOrder: "10:59", foodIds: ["idli", "pongal"] },
      { id: "afternoon", label: "Afternoon", starts: "11:00", ends: "16:00", lastOrder: "15:59", foodIds: ["idli", "chicken-biryani"] },
      { id: "evening", label: "Evening", starts: "16:00", ends: "19:00", lastOrder: "18:59", foodIds: ["idli"] },
      { id: "night", label: "Night", starts: "19:00", ends: "22:31", lastOrder: "22:30", foodIds: ["idli", "chicken-biryani"] },
    ],
    diningOpens: "07:00",
    diningCloses: "23:00",
    items: overrides.items ?? [
      { foodId: "idli", periods: ["morning", "afternoon", "evening", "night"], servedNow: true, hoursText: "every menu (7:00 AM to 10:30 PM)", nextPeriod: null, nextServedAt: null, nextText: null, servedUntil: ist("16:00") },
      { foodId: "pongal", periods: ["morning"], servedNow: false, hoursText: "the morning menu (7:00 AM to 11:00 AM)", nextPeriod: "morning", nextServedAt: ist("07:00", 31), nextText: "7:00 AM tomorrow", servedUntil: null },
      { foodId: "chicken-biryani", periods: ["afternoon", "night"], servedNow: true, hoursText: "the afternoon and night menus (11:00 AM to 4:00 PM and 7:00 PM to 10:30 PM)", nextPeriod: null, nextServedAt: null, nextText: null, servedUntil: ist("16:00") },
    ],
  };
}

const CLOSED = {
  instant: "2026-12-30T17:15:00Z",
  localTime: ist("22:45"),
  timeText: "10:45 PM",
  phase: "last_orders_passed",
  period: null,
  periodLabel: null,
  periodUntil: null,
  orderingOpen: false,
  nextPeriod: "morning",
  nextOpening: ist("07:00", 31),
  nextOpeningText: "7:00 AM tomorrow",
};

function services(fake: FakeFetch) {
  return createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS });
}

class FakeTimers implements HoursTimers {
  pending: { handler: () => void; ms: number; id: number }[] = [];
  private next = 1;
  setTimeout(handler: () => void, delay: number) {
    const id = this.next++;
    this.pending.push({ handler, ms: delay, id });
    return id;
  }
  clearTimeout(handle: unknown) {
    this.pending = this.pending.filter((timer) => timer.id !== handle);
  }
  /** Runs a timer as the browser would: it is no longer pending. */
  fire(timer: { handler: () => void; id: number }) {
    this.pending = this.pending.filter((candidate) => candidate.id !== timer.id);
    timer.handler();
  }
}

beforeEach(() => {
  useHoursStore.setState(INITIAL_HOURS, true);
});

afterEach(() => {
  useHoursStore.setState(INITIAL_HOURS, true);
});

describe("service hours adapter", () => {
  it("decodes the server's clock, services and each dish's hours without a session", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/service-hours", () => json(200, wireHours()));
    const snapshot = await services(fake).hours.getServiceHours();
    expect(fake.calls.map((call) => call.url)).toEqual(["/api/service-hours"]);
    expect(snapshot.clock).toMatchObject({ instant: ms("2026-12-30T09:00:00Z"), phase: "ordering", period: "afternoon", periodUntil: "4:00 PM" });
    expect(snapshot.periods.map((period) => period.id)).toEqual(["morning", "afternoon", "evening", "night"]);
    expect(snapshot.dishes.pongal).toMatchObject({ servedNow: false, nextServedAt: ms(ist("07:00", 31)), nextText: "7:00 AM tomorrow" });
    expect(snapshot.simulated).toBe(false);
  });

  it("refuses a reading that does not fit: another time zone, a phase that contradicts itself, unknown services", async () => {
    const fake = createFakeFetch();
    const broken = [
      wireHours({ clock: { timezone: "UTC" } }),
      wireHours({ clock: { orderingOpen: false } }),
      wireHours({ clock: { ...CLOSED, nextOpening: null } }),
      wireHours({ clock: { instant: "2026-12-30 09:00" } }),
      wireHours({ clock: { period: "brunch" } }),
      wireHours({ items: [{ foodId: "idli", periods: ["brunch"], servedNow: true, hoursText: "x", nextPeriod: null, nextServedAt: null, nextText: null, servedUntil: null }] }),
      { ...wireHours(), periods: [] },
    ];
    for (const body of broken) {
      fake.on("GET /api/service-hours", () => json(200, body));
      await expect(services(fake).hours.getServiceHours()).rejects.toMatchObject({ kind: "protocol", code: "invalid_response" });
    }
  });

  it("reads the session's stock with the hours combined", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    fake.on("GET /api/sessions/current/inventory", () =>
      json(200, {
        simulated: true,
        service: wireHours().clock,
        items: [
          { foodId: "medu-vada", piecesPerServing: 1, readyPieces: 0, makeablePieces: 0, availability: "available", orderableNow: false },
          { foodId: "idli", piecesPerServing: 2, readyPieces: 5, makeablePieces: 24, availability: "available", orderableNow: true },
          { foodId: "prawn-pepper-fry", piecesPerServing: 1, readyPieces: 0, makeablePieces: 9, availability: "temporarily_unavailable" },
        ],
      }),
    );
    const api = services(fake);
    await api.session.ensure();
    const stock = await api.hours.getStock();
    expect(stock.clock?.period).toBe("afternoon");
    expect(stock.dishes["medu-vada"]).toEqual({ availability: "available", inStock: false, orderableNow: false });
    expect(stock.dishes.idli.orderableNow).toBe(true);
    // An older backend without `orderableNow`: stock and pause only.
    expect(stock.dishes["prawn-pepper-fry"]).toEqual({ availability: "temporarily_unavailable", inStock: true, orderableNow: false });
  });
});

/** The real schedule at 11:15 PM IST: the overnight demo hours, the night menu. */
function wireOvernight() {
  const base = wireHours();
  return {
    ...base,
    clock: {
      ...base.clock,
      instant: "2026-12-30T17:45:00Z",
      localTime: ist("23:15"),
      timeText: "11:15 PM",
      period: "overnight",
      periodLabel: "Overnight",
      periodUntil: "7:00 AM tomorrow",
      periodEndsAt: ist("07:00", 31),
      periodDemo: true,
      alwaysOpen: true,
      firstOrder: "7:00 AM",
      lastOrders: "6:59 AM",
      diningCloses: "12:00 AM",
    },
    periods: [
      ...base.periods.map((period) => (period.id === "night" ? { ...period, ends: "22:30", lastOrder: "22:29" } : period)),
      { id: "overnight", label: "Overnight", starts: "22:30", ends: "07:00", lastOrder: "06:59", foodIds: ["idli", "chicken-biryani"], demo: true },
    ],
    diningOpens: "00:00",
    diningCloses: "00:00",
    items: [
      { foodId: "idli", periods: ["morning", "afternoon", "evening", "night", "overnight"], servedNow: true, hoursText: "every menu (open 24 hours)", nextPeriod: null, nextServedAt: null, nextText: null, servedUntil: null },
      { foodId: "pongal", periods: ["morning"], servedNow: false, hoursText: "the morning menu (7:00 AM to 11:00 AM)", nextPeriod: "morning", nextServedAt: ist("07:00", 31), nextText: "7:00 AM tomorrow", servedUntil: null },
      { foodId: "chicken-biryani", periods: ["afternoon", "night", "overnight"], servedNow: true, hoursText: "the afternoon, night and overnight menus (11:00 AM to 4:00 PM and 7:00 PM to 7:00 AM)", nextPeriod: null, nextServedAt: null, nextText: null, servedUntil: ist("07:00", 31) },
    ],
  };
}

describe("overnight demo hours", () => {
  it("decodes a service across midnight as demo hours, open around the clock", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/service-hours", () => json(200, wireOvernight()));
    const snapshot = await services(fake).hours.getServiceHours();
    expect(snapshot.clock).toMatchObject({ period: "overnight", periodDemo: true, alwaysOpen: true, periodUntil: "7:00 AM tomorrow", periodEndsAt: ms(ist("07:00", 31)) });
    expect(snapshot.periods.at(-1)).toEqual({ id: "overnight", label: "Overnight", starts: "22:30", ends: "07:00", lastOrder: "06:59", foodIds: ["idli", "chicken-biryani"], demo: true });
    expect(snapshot.periods[0].demo).toBe(false);
    expect(nextBoundary(snapshot)).toBe(ms(ist("07:00", 31)));
  });

  it("refuses demo hours or around-the-clock ordering that contradict the phase", async () => {
    const fake = createFakeFetch();
    for (const clock of [{ ...CLOSED, alwaysOpen: true }, { ...CLOSED, periodDemo: true }]) {
      const body = wireHours({ clock });
      fake.on("GET /api/service-hours", () => json(200, body));
      await expect(services(fake).hours.getServiceHours()).rejects.toMatchObject({ code: "invalid_response" });
    }
  });

  it("refreshes when the night service hands over to the overnight one, though its dishes stay served", async () => {
    const fake = createFakeFetch();
    const overnight = wireOvernight();
    const night = {
      ...overnight,
      clock: { ...overnight.clock, instant: "2026-12-30T16:30:00Z", localTime: ist("22:00"), timeText: "10:00 PM", period: "night", periodLabel: "Night", periodUntil: "10:30 PM", periodEndsAt: ist("22:30"), periodDemo: false },
      items: overnight.items.filter((item) => item.foodId !== "pongal"),
    };
    fake.on("GET /api/service-hours", () => json(200, night));
    const timers = new FakeTimers();
    const controller = new ServiceHoursController({ hours: services(fake).hours, timers, monotonic: () => 0, pollMs: 300_000 });
    await controller.refresh();
    expect(nextBoundary(useHoursStore.getState().snapshot!)).toBe(ms(ist("22:30")));
    expect(timers.pending.find((timer) => timer.ms !== 300_000)!.ms).toBe(30 * 60_000 + BOUNDARY_GRACE_MS);
    // The dish is not refused at the handover: it is served without a break until 7:00 AM.
    expect(canAddNow("chicken-biryani")).toBe(true);
    controller.stop();
  });
});

describe("service hours in the browser", () => {
  it("finds the next boundary the server reported and refreshes just after it", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/service-hours", () => json(200, wireHours()));
    const timers = new FakeTimers();
    let monotonic = 1_000;
    const controller = new ServiceHoursController({ hours: services(fake).hours, timers, monotonic: () => monotonic, pollMs: 300_000 });
    await controller.refresh();
    const snapshot = useHoursStore.getState().snapshot!;
    // 4:00 PM is when the afternoon menu ends; the closing of the kitchen comes later.
    expect(nextBoundary(snapshot)).toBe(ms(ist("16:00")));
    const boundary = timers.pending.find((timer) => timer.ms !== 300_000)!;
    expect(boundary.ms).toBe(90 * 60_000 + BOUNDARY_GRACE_MS);

    // The page's own clock is never read: the estimate moves only with elapsed time.
    monotonic += 60_000;
    expect(serverNow(useHoursStore.getState(), monotonic)).toBe(ms("2026-12-30T09:01:00Z"));

    fake.on("GET /api/service-hours", () => json(200, wireHours({ clock: { instant: "2026-12-30T10:30:05Z", period: "evening", periodLabel: "Evening", periodUntil: "7:00 PM" } })));
    timers.fire(boundary);
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(useHoursStore.getState().snapshot?.clock.period).toBe("evening");
    expect(fake.count("GET /api/service-hours")).toBe(2);
    controller.stop();
    expect(timers.pending).toEqual([]);
  });

  it("reads again when another answer shows another service, and not for the same one", async () => {
    const fake = createFakeFetch();
    fake.on("GET /api/service-hours", () => json(200, wireHours()));
    const controller = new ServiceHoursController({ hours: services(fake).hours, timers: new FakeTimers() });
    await controller.refresh();
    const same = useHoursStore.getState().snapshot!.clock;
    controller.noteClock({ ...same, instant: same.instant + 5_000, timeText: "2:30 PM" });
    expect(fake.count("GET /api/service-hours")).toBe(1);
    controller.noteClock({ ...same, phase: "last_orders_passed", period: null, orderingOpen: false });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(fake.count("GET /api/service-hours")).toBe(2);
    controller.stop();
  });

  it("keeps nothing blocked while the hours are unknown, and refuses additions the reading rules out", async () => {
    useRestaurantStore.setState({ ...initialSessionState, tableId: "T3" });
    expect(canAddNow("pongal")).toBe(true);
    const fake = createFakeFetch();
    fake.on("GET /api/service-hours", () => json(200, wireHours()));
    const controller = new ServiceHoursController({ hours: services(fake).hours, timers: new FakeTimers() });
    await controller.refresh();
    expect(canAddNow("pongal")).toBe(false);
    expect(canAddNow("idli")).toBe(true);

    const store = useRestaurantStore.getState();
    store.addItem("pongal");
    store.addItem("idli");
    store.changeQuantity("pongal", 1);
    expect(useRestaurantStore.getState().cart).toEqual([{ foodId: "idli", quantity: 1 }]);

    // A dish already in the order (added at breakfast) can be lowered and removed, never raised.
    useRestaurantStore.setState({ cart: [{ foodId: "pongal", quantity: 2 }] });
    useRestaurantStore.getState().changeQuantity("pongal", 1);
    useRestaurantStore.getState().changeQuantity("pongal", -1);
    expect(useRestaurantStore.getState().cart).toEqual([{ foodId: "pongal", quantity: 1 }]);
    useRestaurantStore.getState().removeItem("pongal");
    expect(useRestaurantStore.getState().cart).toEqual([]);
    controller.stop();
  });

  it("labels dishes that are not served now, also after closing", () => {
    const pongal = { periods: ["morning"], servedNow: false, hoursText: "the morning menu (7:00 AM to 11:00 AM)", nextPeriod: "morning", nextServedAt: 1, nextText: "7:00 AM tomorrow", servedUntil: null };
    expect(notServedLabel(pongal, null)).toBe("Not served now · from 7:00 AM tomorrow");
    const closed = { ...mockServiceHours(0).clock, orderingOpen: false, phase: "closed" as const, period: null };
    expect(notServedLabel(pongal, closed)).toBe("Kitchen closed · from 7:00 AM tomorrow");
  });

  it("mock builds serve every dish all day and say they are simulated", () => {
    const snapshot: ServiceHoursSnapshot = mockServiceHours(ms("2026-12-30T17:30:00Z"));
    expect(snapshot.simulated).toBe(true);
    expect(snapshot.clock).toMatchObject({ orderingOpen: true, timeText: "11:00 PM", dayText: "Wednesday 30 December" });
    expect(Object.values(snapshot.dishes).every((hours) => hours.servedNow)).toBe(true);
    expect(nextBoundary(snapshot)).toBeNull();
  });
});

describe("chat and orders with dishes that are not served now", () => {
  function chatSetup() {
    const fake = createFakeFetch();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    const noted: string[] = [];
    const app = createLiveApp(services(fake), {
      newKey: (purpose) => `${purpose}-${String(Math.random()).slice(2, 18).padEnd(16, "0")}`,
      clock: { noteClock: (clock) => noted.push(`clock:${clock.period}`), serviceChanged: () => noted.push("changed") },
    });
    useChatStore.setState({ busy: false, selecting: null, retryAfterSeconds: null, canRetry: false, services: {} });
    useRestaurantStore.setState({
      ...initialSessionState,
      tableId: "T3",
      guestCount: 2,
      cart: [
        { foodId: "pongal", quantity: 2 },
        { foodId: "idli", quantity: 1 },
      ],
    });
    return { fake, app, noted };
  }

  const draftOf = (items: { foodId: string; quantity: number }[], revision: number) => ({
    revision,
    currency: "INR",
    lines: items.map((item) => ({ ...item, name: item.foodId, servingUnit: "Plate", unitPricePaise: 3000, subtotalPaise: 3000 * item.quantity })),
    totalServings: items.reduce((sum, item) => sum + item.quantity, 0),
    totalPaise: items.reduce((sum, item) => sum + 3000 * item.quantity, 0),
    specialInstructions: "",
    reviewed: false,
  });

  it("leaves dishes outside their service out of the server draft, keeps them in the order and says so", async () => {
    const hours = createFakeFetch();
    hours.on("GET /api/service-hours", () => json(200, wireHours()));
    const controller = new ServiceHoursController({ hours: services(hours).hours, timers: new FakeTimers() });
    await controller.refresh();
    const { fake, app, noted } = chatSetup();
    expect(offHoursItems(useRestaurantStore.getState().cart)).toEqual([{ foodId: "pongal", quantity: 2 }]);
    fake.on("PUT /api/assistant/draft", (call) => json(200, draftOf((call.body as { items: { foodId: string; quantity: number }[] }).items, 1)));
    fake.on("POST /api/assistant/message", () =>
      json(200, wireTurn({ recommendation: null, suggestedActions: [], draft: draftOf([{ foodId: "idli", quantity: 3 }], 2), service: wireHours().clock })),
    );

    await app.chat.sendMessage("make the idli 3");

    expect(fake.bodies("PUT /api/assistant/draft")[0]).toMatchObject({ items: [{ foodId: "idli", quantity: 1 }] });
    // The chat's change is applied and the dish that is not served now stays in the order.
    expect(useRestaurantStore.getState().cart).toEqual([
      { foodId: "idli", quantity: 3 },
      { foodId: "pongal", quantity: 2 },
    ]);
    const reply = useRestaurantStore.getState().messages.find((m): m is ChatReplyMessage => m.kind === "reply")!;
    expect(reply.hoursNotice).toBe(
      "pongal (on the morning menu (7:00 AM to 11:00 AM), next from 7:00 AM tomorrow) isn't served right now, so I left it out of this answer. It stays in your order until you remove it.",
    );
    expect(noted).toEqual(["clock:afternoon"]);
    controller.stop();
  });

  it("retries the sync once without a dish a newer reading refuses (not_served_now), and refreshes the hours", async () => {
    const { fake, app, noted } = chatSetup();
    const refused = json(422, {
      error: {
        code: "validation_error",
        message: "The request is not valid.",
        requestId: "req-1",
        details: [{ location: ["body", "items", 0, "foodId"], message: "Ven Pongal is on the morning menu.", type: "not_served_now" }],
      },
    });
    fake.on("PUT /api/assistant/draft", () => refused, (call) => json(200, draftOf((call.body as { items: { foodId: string; quantity: number }[] }).items, 1)));
    fake.on("POST /api/assistant/message", () => json(200, wireTurn({ recommendation: null, suggestedActions: [], draft: null })));

    await app.chat.sendMessage("what's good now?");

    const puts = fake.bodies("PUT /api/assistant/draft") as { items: { foodId: string }[] }[];
    expect(puts.map((body) => body.items.map((item) => item.foodId))).toEqual([["pongal", "idli"], ["idli"]]);
    expect(noted).toEqual(["changed"]);
    expect(useRestaurantStore.getState().cart).toEqual([
      { foodId: "pongal", quantity: 2 },
      { foodId: "idli", quantity: 1 },
    ]);
    expect(useRestaurantStore.getState().messages.at(-1)?.kind).toBe("reply");
  });

  it("names refused dishes only from not_served_now details", () => {
    const sent = [{ foodId: "pongal", quantity: 1 }];
    const detail = (type: string) => new ApiError({ kind: "http", code: "validation_error", message: "x", details: [{ location: ["body", "items", 0, "foodId"], message: "x", type }] });
    expect(refusedDishes(detail("not_served_now"), sent)).toEqual(["pongal"]);
    expect(refusedDishes(detail("unknown_menu_item"), sent)).toEqual([]);
    expect(refusedDishes(new Error("x"), sent)).toEqual([]);
  });

  it("tells an hours refusal of a confirmation from other changes", () => {
    const changed = (type: string) => new ApiError({ kind: "http", code: "review_changed", message: "x", details: [{ location: ["body", "version"], message: "x", type }] });
    expect(hoursChange(changed("service_hours_changed"))).toBe("service_hours_changed");
    expect(hoursChange(changed("ordering_closed"))).toBe("ordering_closed");
    expect(hoursChange(changed("kitchen_changed"))).toBeNull();
    expect(hoursChange(new ApiError({ kind: "http", code: "ordering_closed", message: "x" }))).toBe("ordering_closed");
    expect(hoursChange(apiError)).toBeNull();
  });

  it("explains a review line outside its service with its hours", () => {
    const line = {
      unavailableReason: "outside_service_hours" as const,
      serviceHours: { periods: ["morning"], servedNow: false, hoursText: "the morning menu (7:00 AM to 11:00 AM)", nextPeriod: "morning", nextServedAt: 1, nextText: "7:00 AM tomorrow", servedUntil: null },
    };
    expect(hoursNoteOf(line as never)).toBe("On the morning menu (7:00 AM to 11:00 AM) · next from 7:00 AM tomorrow");
    expect(hoursNoteOf({ unavailableReason: null, serviceHours: null } as never)).toBeNull();
  });
});
