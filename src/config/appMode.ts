/**
 * Which services the app talks to, fixed at build time.
 *
 * - `live` (default): the real Baratie backend under same-origin `/api`. Nothing
 *   is simulated in the browser and nothing falls back to mock data.
 * - `mock`: the deterministic in-browser kitchen, for the Playwright journeys
 *   and UI work without a backend. Build or run with
 *   `NEXT_PUBLIC_BARATIE_MODE=mock` (see `npm run dev:mock`).
 *
 * next.config.ts refuses any other value, so a typo cannot silently pick a mode.
 */
export type AppMode = "live" | "mock";

export const APP_MODE: AppMode = process.env.NEXT_PUBLIC_BARATIE_MODE === "mock" ? "mock" : "live";

export const IS_MOCK = APP_MODE === "mock";
export const IS_LIVE = APP_MODE === "live";
