import { request, type Page } from "@playwright/test";
import { expect, test } from "../../e2e/support/fixtures";

/**
 * The isolated backend's test-only service clock (backend/scripts/e2e_server.py,
 * `PUT /__e2e/service-clock`). Only the test runner can reach it: it is on the
 * backend's own port, outside /api, and the app's proxy never forwards it. The app
 * only ever sees the server's answers, exactly as in production.
 *
 * Journeys written before service hours run on the backend's default `all_day`
 * schedule. Every service-hours journey sets Baratie's real schedule and a fixed
 * restaurant time, and `withServiceClock` puts `all_day` back after each test.
 */
const API_URL = process.env.E2E_LIVE_API_URL;

/** A restaurant time on Wednesday 30 December 2026 (India Standard Time, +05:30). */
export function ist(hhmmss: string, day = 30): string {
  return `2026-12-${String(day).padStart(2, "0")}T${hhmmss.length === 5 ? `${hhmmss}:00` : hhmmss}+05:30`;
}

/**
 * `day_only` is a test-only schedule without the overnight demo hours (the kitchen closes
 * at night), for the closed-kitchen journeys.
 */
export async function setServiceClock(setting: { schedule: "baratie" | "all_day" | "day_only"; at: string | null }): Promise<void> {
  if (!API_URL) throw new Error("E2E_LIVE_API_URL is not set: run the live journeys with `npm run test:e2e:live`.");
  const context = await request.newContext({ baseURL: API_URL });
  try {
    const response = await context.put("/__e2e/service-clock", { data: setting });
    expect(response.status(), "the test service clock accepted the setting").toBe(200);
    const body = (await response.json()) as { schedule: string; at: string | null };
    expect(body.schedule).toBe(setting.schedule);
  } finally {
    await context.dispose();
  }
}

/** Baratie's real schedule at a fixed restaurant time. */
export const serveAt = (at: string) => setServiceClock({ schedule: "baratie", at });

/** Every test of the file starts on `at` (Baratie's schedule) and leaves `all_day` behind. */
export function withServiceClock(at: string): void {
  test.beforeEach(async () => serveAt(at));
  test.afterEach(async () => setServiceClock({ schedule: "all_day", at: null }));
}

/** What a page does when the guest comes back to it: the app reads the hours again. */
export async function returnToPage(page: Page): Promise<void> {
  const read = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/service-hours");
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  expect((await read).status()).toBe(200);
}

export function hoursStatus(page: Page) {
  return page.getByRole("region", { name: "Kitchen hours" }).filter({ visible: true });
}
