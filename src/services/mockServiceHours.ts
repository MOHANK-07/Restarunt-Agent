/**
 * Mock builds only (`NEXT_PUBLIC_BARATIE_MODE=mock`): the in-browser demo kitchen
 * serves every dish all day and enforces no service hours. The snapshot says so
 * (`simulated: true`, one "All day" service) and the UI labels it as the demo
 * kitchen. The time shown is the browser's own clock in India Standard Time; no
 * fixed demo time exists anywhere in the app. Live builds never import this.
 */
import { MENU } from "@/data/menu";
import type { HoursSource } from "@/features/hours/serviceHours";
import type { DishHours, ServiceHoursSnapshot } from "@/types/serviceHours";

const TIME = new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit", hour12: true });
const DAY = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "long", day: "numeric", month: "long" });

export function mockServiceHours(now: number = Date.now()): ServiceHoursSnapshot {
  const date = new Date(now);
  const allDay: DishHours = {
    periods: ["all_day"],
    servedNow: true,
    hoursText: "the demo kitchen's menu, all day",
    nextPeriod: null,
    nextServedAt: null,
    nextText: null,
    servedUntil: null,
  };
  return {
    clock: {
      timezone: "Asia/Kolkata",
      instant: now,
      timeText: TIME.format(date),
      dayText: DAY.format(date).replace(",", ""),
      phase: "ordering",
      period: "all_day",
      periodLabel: "All day",
      periodUntil: null,
      periodEndsAt: null,
      periodDemo: false,
      alwaysOpen: true,
      orderingOpen: true,
      diningOpen: true,
      firstOrder: "12:00 AM",
      lastOrders: "11:59 PM",
      diningCloses: "12:00 AM",
      nextPeriod: null,
      nextOpening: null,
      nextOpeningText: null,
    },
    periods: [{ id: "all_day", label: "All day", starts: "00:00", ends: "00:00", lastOrder: "23:59", foodIds: MENU.map((item) => item.id), demo: false }],
    diningOpens: "00:00",
    diningCloses: "00:00",
    dishes: Object.fromEntries(MENU.map((item) => [item.id, allDay])),
    simulated: true,
  };
}

export const mockHoursSource: HoursSource = {
  getServiceHours: async () => mockServiceHours(),
};
