import { expect, test } from "../e2e/support/fixtures";
import {
  chooseGuests,
  exploreMenu,
  expectMenuPage,
  expectPath,
  expectTotal,
  menuButton,
  openWelcome,
  orderPanel,
  sceneTable,
  seatParty,
  seatedText,
  seatingStatus,
  STANDARD_ORDER,
  STANDARD_TOTAL,
  addDishes,
} from "../e2e/support/journey";
import { currentSession, expectLiveBuild, trackApi } from "./support/live";

test("the backend session follows the latest table and guests, and a reload reuses it", async ({ page }) => {
  const api = trackApi(page);
  await openWelcome(page);
  await expectLiveBuild(page);
  // No table yet: no session is started.
  expect(api.count("POST", "/api/sessions")).toBe(0);

  await seatParty(page, 3, 2);
  await expect.poll(async () => (await currentSession(page)).body).toMatchObject({ tableId: "T3", guestCount: 2 });
  const { sessionId } = (await currentSession(page)).body;

  await sceneTable(page, 5).click();
  await chooseGuests(page, 4);
  await expect(seatingStatus(page)).toHaveText(seatedText(5, 4));
  await expect.poll(async () => (await currentSession(page)).body).toMatchObject({ sessionId, tableId: "T5", guestCount: 4 });

  await page.reload();
  await expect(seatingStatus(page)).toHaveText(seatedText(5, 4));
  await exploreMenu(page);
  await expect.poll(async () => (await currentSession(page)).body).toMatchObject({ sessionId, tableId: "T5", guestCount: 4 });
  // One session for the whole visit; the reload resumed it from the cookie.
  expect(api.count("POST", "/api/sessions")).toBe(1);
  expect(api.count("GET", "/api/sessions/current")).toBeGreaterThanOrEqual(2);
});

test("the menu and the order total come from the backend", async ({ page }) => {
  const api = trackApi(page);
  const menu = page.waitForResponse((response) => response.url().endsWith("/api/menu") && response.status() === 200);
  await openWelcome(page);
  await seatParty(page, 2, 2);
  await exploreMenu(page);
  const catalog = (await (await menu).json()) as { items: { id: string; pricePaise: number }[] };
  await expect(page.getByText(`${catalog.items.length} dishes on the menu`)).toBeVisible();

  const quote = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/cart/quote") &&
      (response.request().postDataJSON() as { items: unknown[] }).items.length === STANDARD_ORDER.length,
  );
  await addDishes(page, STANDARD_ORDER);
  const quoted = (await (await quote).json()) as { totalPaise: number };
  expect(quoted.totalPaise).toBe(20500);
  await expectTotal(orderPanel(page), STANDARD_TOTAL);
  // Only dishes and servings are sent: no prices or totals.
  for (const body of api.bodies<{ items: Record<string, unknown>[] }>("POST", "/api/cart/quote")) {
    for (const item of body.items) expect(Object.keys(item).sort()).toEqual(["foodId", "quantity"]);
  }

  // Back to the welcome page and forward again: the order and the session are kept.
  await page.goBack();
  await expectPath(page, "/");
  await expect(menuButton(page)).toHaveText("Back to Menu");
  await page.goForward();
  await expectMenuPage(page);
  await expectTotal(orderPanel(page), STANDARD_TOTAL);
  expect(api.count("POST", "/api/sessions")).toBe(1);
});
