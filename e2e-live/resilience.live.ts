import { expect, test } from "../e2e/support/fixtures";
import { expectMenuPage, expectTotal, openWelcome, orderCard, orderPanel, reviewButton, sceneTable, seatParty } from "../e2e/support/journey";
import { confirmButton, currentSession, endSessionOnServer, kitchenNote, liveOrder, placedOrders, reviewWithAaru, trackApi } from "./support/live";

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

test("a slow first start says the kitchen is waking up, then carries on", async ({ page }) => {
  let slowSession = true;
  let slowMenu = true;
  // The backend answers as usual, only late (as after a free host's spin-down).
  await page.route("**/api/sessions/current", async (route) => {
    if (slowSession) {
      slowSession = false;
      await wait(6000);
    }
    await route.continue();
  });
  await page.route("**/api/menu", async (route) => {
    if (slowMenu) {
      slowMenu = false;
      await wait(6000);
    }
    await route.continue();
  });
  await openWelcome(page);
  await sceneTable(page, 4).click();
  const waking = page.getByRole("status").filter({ hasText: "Waking up the kitchen…" });
  await expect(waking).toBeVisible();
  await expect(waking).toBeHidden({ timeout: 15_000 });
  await expect.poll(async () => (await currentSession(page)).body.tableId).toBe("T4");

  await page.getByRole("button", { name: /^(Explore Menu|Back to Menu)$/ }).click();
  await expect(page.getByRole("status").filter({ hasText: "The first visit can take up to a minute" })).toBeVisible();
  await expectMenuPage(page);
});

test("a failing backend: the menu and the prices offer Try again, and nothing is reviewed without server prices", async ({ page }) => {
  let down = true;
  const badGateway = { status: 502, headers: { "content-type": "text/html" }, body: "<html><body>502 Bad Gateway</body></html>" };
  await page.route("**/api/menu", (route) => (down ? route.fulfill(badGateway) : route.continue()));
  await openWelcome(page);
  await seatParty(page, 2, 2);
  await page.getByRole("button", { name: /^(Explore Menu|Back to Menu)$/ }).click();
  const failed = page.getByRole("alert").filter({ hasText: "We couldn't load the menu" });
  await expect(failed).toBeVisible();
  await expect(failed).toContainText("Baratie is not available right now. Please try again in a moment.");
  down = false;
  await failed.getByRole("button", { name: "Try again" }).click();
  await expectMenuPage(page);

  // The cart's prices: a failed quote blocks the review until the server prices the cart.
  let quoteDown = true;
  await page.route("**/api/cart/quote", (route) => (quoteDown ? route.fulfill(badGateway) : route.continue()));
  await page.getByRole("article", { name: "Masala Dosa", exact: true }).getByRole("button", { name: "Add Masala Dosa to order", exact: true }).click();
  const priceError = orderPanel(page).getByRole("alert");
  await expect(priceError).toContainText("Baratie is not available right now.");
  await expect(reviewButton(page)).toHaveAttribute("aria-disabled", "true");
  quoteDown = false;
  await priceError.getByRole("button", { name: "Retry" }).click();
  await expectTotal(orderPanel(page), "₹70");
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");
});

test("an ended session: Continue my visit keeps the table, guests, dishes and kitchen note, and the order can be placed once", async ({ page, context }) => {
  const calls = trackApi(page);
  await liveOrder(page, { table: 6, guests: 3, dishes: [{ name: "Filter Coffee", quantity: 2 }] });
  await kitchenNote(page).fill("No sugar, please");
  const log = await reviewWithAaru(page);
  await expect(orderCard(log, "Ready to place your order?")).toContainText("No sugar, please");
  const before = (await currentSession(page)).body.sessionId;

  await endSessionOnServer(page, context);
  await confirmButton(page).click();
  const timedOut = page.getByRole("alert").filter({ hasText: "Your visit timed out." });
  await expect(timedOut).toBeVisible();
  await expect(log.getByRole("heading", { name: "Order Confirmed!" })).toHaveCount(0);

  await timedOut.getByRole("button", { name: "Continue my visit" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Welcome back! We started a fresh visit and kept your table, guests and dishes." })).toBeVisible();
  const after = (await currentSession(page)).body;
  expect(after).toMatchObject({ tableId: "T6", guestCount: 3 });
  expect(after.sessionId).not.toBe(before);
  // The old visit's review is gone with it: the order is checked again in the new session.
  const again = orderCard(log, "Ready to place your order?");
  await expect(again).toContainText("2 ×");
  await expect(again).toContainText("No sugar, please");
  await confirmButton(page).click();
  await expect(orderCard(log, "Order Confirmed!")).toContainText("Table 6 · 3 Guests");

  const confirms = calls.bodies("POST", "/api/orders/confirm");
  expect(confirms).toHaveLength(2);
  expect(confirms[0].idempotencyKey).not.toBe(confirms[1].idempotencyKey);
  expect(await placedOrders(page)).toHaveLength(1);
  await page.getByRole("link", { name: "Order something else" }).click();
  await expectMenuPage(page);
  await expect(page.getByRole("link", { name: /Currently table 6, 3 guests/ })).toBeVisible();
});
