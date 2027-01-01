import type { Page } from "@playwright/test";
import { expect, test } from "../e2e/support/fixtures";
import { addDish, expectMenuPage, expectPath, exploreMenu, openWelcome, reviewButton, seatParty } from "../e2e/support/journey";
import { expectLiveBuild, trackApi } from "./support/live";

/**
 * The static export served by the backend on one origin (the single Render service):
 * `E2E_LIVE_FRONTEND_DIR=out npm run test:e2e:live`. Direct loads and refreshes of every
 * page, client navigation from the exported RSC payloads, assets, the 404 page, private
 * paths and /api side by side. Skipped for the usual Next server build.
 */
test.skip(process.env.E2E_LIVE_STATIC !== "1", "only for the static export served by the backend");

const PAGES: [string, RegExp][] = [
  ["/", /^Welcome to Baratie$/],
  ["/menu", /^(Let's find you a table first|What would you like to eat\?)$/],
  ["/assistant", /^Let's find you a table first$/],
  ["/experience", /^No confirmed order yet$/],
  ["/credits", /^Photo credits$/],
];

/** Fails the test on any failed same-origin request or page error while it runs. */
function watchFailures(page: Page) {
  const failures: string[] = [];
  const origin = new URL(test.info().project.use.baseURL!).origin;
  page.on("pageerror", (error) => failures.push(`pageerror: ${error.message}`));
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.origin === origin && response.status() >= 400 && !url.pathname.startsWith("/api/")) {
      failures.push(`${response.status()} ${url.pathname}`);
    }
  });
  page.on("requestfailed", (request) => {
    const failure = request.failure()?.errorText ?? "";
    if (!failure.includes("ERR_ABORTED")) failures.push(`failed ${new URL(request.url()).pathname}: ${failure}`);
  });
  return failures;
}

test("every page loads directly and on refresh, with its assets, fonts and icons", async ({ page }) => {
  const failures = watchFailures(page);
  for (const [path, heading] of PAGES) {
    const response = await page.goto(path);
    expect(response?.status(), path).toBe(200);
    expect(response?.headers()["content-type"]).toBe("text/html; charset=utf-8");
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
    await page.reload();
    await expectPath(page, path);
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
  }
  await page.goto("/");
  await expect(page.locator('link[rel="icon"]').first()).toHaveAttribute("href", /^\/(favicon\.ico|icon\.svg)/);
  for (const href of await page.locator('link[rel="icon"]').evaluateAll((links) => links.map((l) => (l as HTMLLinkElement).href))) {
    expect((await page.request.get(href)).status(), href).toBe(200);
  }
  // Fonts are self-hosted under /_next/static and load.
  const fontsLoaded = await page.evaluate(async () => {
    await document.fonts.ready;
    return [...document.fonts].some((font) => font.status === "loaded");
  });
  expect(fontsLoaded).toBe(true);
  await expectLiveBuild(page);
  expect(failures).toEqual([]);
});

test("a whole visit navigates on the client from the exported payloads, and deep links survive a refresh", async ({ page }) => {
  const failures = watchFailures(page);
  const calls = trackApi(page);
  const documents: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "document") documents.push(new URL(request.url()).pathname);
  });
  await openWelcome(page);
  await page.evaluate(() => ((window as unknown as { __sameDocument: boolean }).__sameDocument = true));
  await seatParty(page, 3, 2);
  await exploreMenu(page);
  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  // Dish photos load (served as they are; the export has no image optimizer).
  const photo = page.getByRole("article", { name: "Filter Coffee", exact: true }).locator("img").first();
  await expect(photo).toHaveJSProperty("complete", true);
  expect(await photo.evaluate((img) => (img as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  await reviewButton(page).click();
  await expectPath(page, "/assistant");
  await expect(page.getByRole("log", { name: "Conversation with Aaru" })).toContainText("Hello, and welcome to Baratie! I'm Aaru.");
  // No full page load since the welcome page: the router fetched RSC payloads instead.
  expect(await page.evaluate(() => (window as unknown as { __sameDocument?: boolean }).__sameDocument)).toBe(true);
  expect(documents).toEqual(["/"]);
  expect(calls.count("POST", "/api/orders/review")).toBe(1); // the streamed review reached the backend

  // A refresh of the deep link keeps the visit (table, guests, dishes) and the page.
  await page.reload();
  await expectPath(page, "/assistant");
  await expect(page.getByText("Table 3 · 2 Guests").filter({ visible: true }).first()).toBeVisible();
  await page.goto("/menu");
  await expectMenuPage(page);
  await page.goBack();
  await expectPath(page, "/assistant");
  expect(failures).toEqual([]);
});

test("unknown pages get the app's 404 page; private paths and source are never served; /api stays JSON", async ({ page, request }) => {
  const missing = await page.goto("/no-such-page");
  expect(missing?.status()).toBe(404);
  await expect(page.getByRole("heading", { name: /404|could not be found/i }).first()).toBeVisible();
  await page.goto("/menu/");
  await expectPath(page, "/menu");

  for (const path of [
    "/package.json",
    "/next.config.ts",
    "/backend/.env",
    "/backend/app/main.py",
    "/src/app/page.tsx",
    "/.env",
    "/..%2fpackage.json",
    "/_next/static/../../package.json",
    "/.next/BUILD_ID",
  ]) {
    const response = await request.get(path);
    expect(response.status(), path).toBe(404);
    expect(response.headers()["content-type"], path).toBe("text/html; charset=utf-8");
  }
  const maps = await request.get("/_next/static/chunks/does-not-exist.js.map");
  expect(maps.status()).toBe(404);

  const api = await request.get("/api/no-such-route");
  expect(api.status()).toBe(404);
  expect((await api.json()).error.code).toBe("not_found");
  expect((await request.get("/api/ready")).status()).toBe(200);
  expect((await request.post("/menu")).status()).toBe(405);
  const script = await page.goto("/").then(() => page.locator("script[src^='/_next/static/']").first().getAttribute("src"));
  const asset = await request.get(script!);
  expect(asset.headers()["cache-control"]).toBe("public, max-age=31536000, immutable");
  expect((await request.get("/menu")).headers()["cache-control"]).toBe("no-cache");
});
