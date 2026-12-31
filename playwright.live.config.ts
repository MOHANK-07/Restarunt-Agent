import { defineConfig, devices } from "@playwright/test";

/**
 * Live browser journeys against the real backend. Run them with
 * `npm run test:e2e:live`: scripts/e2e-live.mjs starts one isolated FastAPI
 * backend and one production build of the app (live mode, /api proxied to that
 * backend), passes the app's URL in E2E_LIVE_BASE_URL and stops both afterwards.
 *
 * - One worker and installed Google Chrome, a fresh browser context (cookie,
 *   sessionStorage) per test, so every test is a new visit with its own backend
 *   session and kitchen stock.
 * - Network faults (a lost answer, a dropped stream, a slow or failing backend)
 *   are injected per test with page.route on real requests; nothing is mocked.
 * - The mock journeys (playwright.config.ts, e2e/) are separate and unaffected.
 */
const baseURL = process.env.E2E_LIVE_BASE_URL;
if (!baseURL) {
  throw new Error("Run the live journeys with `npm run test:e2e:live`: it starts the backend and the app first.");
}

export default defineConfig({
  testDir: "./e2e-live",
  testMatch: "**/*.live.ts",
  outputDir: "test-results/live",
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { open: "never", outputFolder: "playwright-report/live" }]],
  use: {
    baseURL,
    channel: "chrome",
    reducedMotion: "reduce",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  projects: [
    {
      name: "desktop",
      testIgnore: "**/mobile*.live.ts",
      use: devices["Desktop Chrome"],
    },
    {
      name: "mobile",
      testMatch: "**/mobile*.live.ts",
      // 360×740 touch phone, as in the mock journeys.
      use: devices["Galaxy S8"],
    },
  ],
});
