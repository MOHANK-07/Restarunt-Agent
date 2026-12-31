import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end journeys against one local production server.
 *
 * - Playwright first checks that the port is free (any TCP listener on
 *   127.0.0.1 or ::1 fails the run before building), then runs `next build`
 *   and `next start`, and stops the server after the run.
 * - One worker, installed Google Chrome (`channel: "chrome"`), and a fresh
 *   browser context per test, so sessionStorage (cart, mock kitchen) never
 *   leaks between tests.
 * - Reduced motion is on: guests are seated instantly instead of walking.
 *
 * Env: E2E_PORT (default 3100). E2E_SKIP_BUILD=1 reuses the existing `.next`
 * build; only use it when the build is current and was made in mock mode
 * (`npm run build:mock`).
 */
const port = Number(process.env.E2E_PORT ?? 3100);
const host = "127.0.0.1";
const baseURL = `http://${host}:${port}`;
const start = `npm run start -- --hostname ${host} --port ${port}`;

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.spec.ts",
  outputDir: "test-results",
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [["list"], ["html", { open: "never" }]],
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
      testIgnore: "**/mobile.spec.ts",
      use: devices["Desktop Chrome"],
    },
    {
      name: "mobile",
      testMatch: "**/mobile.spec.ts",
      // 360×740 touch phone: below the 380 px and 640 px breakpoints, so the
      // bottom sheets, basket button and sticky View Order bar are in use.
      use: devices["Galaxy S8"],
    },
  ],
  webServer: {
    command: process.env.E2E_SKIP_BUILD === "1" ? start : `npm run build && ${start}`,
    port,
    reuseExistingServer: false,
    // Covers `next build` on a busy machine.
    timeout: 300_000,
    stdout: "pipe",
    stderr: "pipe",
    gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
    // The journeys run against the in-browser mock kitchen. NEXT_PUBLIC_ values are
    // fixed at build time, so an E2E_SKIP_BUILD run needs a build made in mock mode.
    env: { NEXT_TELEMETRY_DISABLED: "1", NEXT_PUBLIC_BARATIE_MODE: "mock" },
  },
});
