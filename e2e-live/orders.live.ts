import { expect, test } from "../e2e/support/fixtures";
import { expectMenuPage, expectPath, expectTotal, orderCard, orderPanel, reviewButton } from "../e2e/support/journey";
import { api, confirmButton, dropAnswerOnce, liveOrder, placedOrders, reviewWithAaru, testKey, trackApi } from "./support/live";

const COFFEE = [{ name: "Filter Coffee", quantity: 1 }];

test("several kitchen questions one at a time (sold out, partly ready), Back and Forward, then an explicit confirmation and status", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: [{ name: "Idli", quantity: 3 }, { name: "Medu Vada", quantity: 2 }] });
  const stream = page.waitForResponse((response) => response.url().endsWith("/api/orders/review"));
  const log = await reviewWithAaru(page);
  expect((await stream).headers()["content-type"]).toContain("text/event-stream");
  await expect(log.getByText("Kitchen check complete")).toBeVisible();

  // First question: the sold-out dish, with replacements from this session's kitchen.
  await expect(log).toContainText("Sorry, Medu Vada is sold out for today.");
  await expect(log.getByText("One more question after this.")).toBeVisible();

  // Back to the menu and forward again: the same review continues, nothing is sent twice.
  await page.goBack();
  await expectMenuPage(page);
  await page.goForward();
  await expectPath(page, "/assistant");
  await expect(log.getByText("Sold out for today", { exact: true })).toBeVisible();
  expect(calls.count("POST", "/api/orders/review")).toBe(1);

  const offered = log.getByRole("listitem").filter({ has: page.getByRole("button", { name: "Replace" }) }).first();
  const replacement = (await offered.getByRole("paragraph").first().textContent())?.trim() ?? "";
  expect(replacement.length).toBeGreaterThan(0);
  await offered.getByRole("button", { name: "Replace" }).click();
  await expect(log).toContainText(`Replace Medu Vada with ${replacement}.`);
  await expect(log).toContainText("Thanks! I've updated your order and checked it with the kitchen again.");
  await expect(orderCard(log, "Updated Order")).not.toContainText("Medu Vada");

  // Second question: the partly ready idli.
  const options = log.getByRole("group", { name: "Serving options" }).last();
  await options.getByRole("button", { name: /^Serve 5 now, 1 later/ }).click();
  await expect(log).toContainText("Done. 5 idlis will come out with your order");
  const confirmation = orderCard(log, "Ready to place your order?");
  await expect(confirmation).toContainText("5 idlis now, 1 more in ~17 min");

  expect(calls.bodies("POST", "/api/orders/decision").map((body) => [body.version, (body.decision as { kind: string }).kind])).toEqual([
    [1, "replace"],
    [2, "serve"],
  ]);
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);

  await confirmButton(page).click();
  const confirmed = orderCard(log, "Order Confirmed!");
  await expect(confirmed).toContainText("Table 3 · 2 Guests");
  await expect(confirmed).toContainText("Demo kitchen · stock and timings are simulated");
  const [confirm] = calls.bodies("POST", "/api/orders/confirm");
  expect(Object.keys(confirm).sort()).toEqual(["idempotencyKey", "reviewId", "version"]);
  expect(confirm.version).toBe(3);

  await page.getByRole("button", { name: "View Order", exact: true }).click();
  await expect(log.getByText("Order status", { exact: true })).toBeVisible();
  await expect(log.getByText("Order received", { exact: true })).toBeVisible();
  expect(calls.count("GET", /^\/api\/orders\/BR[0-9A-F]{10}$/)).toBeGreaterThanOrEqual(1);
  expect(await placedOrders(page)).toHaveLength(1);
});

test("Edit and Cancel never send a confirmation; a review replaced elsewhere is settled by the read-only lookup", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: COFFEE });
  let log = await reviewWithAaru(page);
  await expect(confirmButton(page)).toBeVisible();

  // Edit: the server closes the review for editing.
  await orderCard(log, "Ready to place your order?").getByRole("link", { name: "Edit order" }).click();
  await expectMenuPage(page);
  await expect.poll(() => calls.bodies("POST", "/api/orders/decision").map((body) => (body.decision as { kind: string }).kind)).toEqual(["edit"]);

  // Cancel: the server cancels it.
  log = await reviewWithAaru(page);
  await expect(confirmButton(page)).toBeVisible();
  await page.getByRole("button", { name: "Cancel Order", exact: true }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Yes, Cancel" }).click();
  await expect(log.getByRole("heading", { name: "Order Cancelled" })).toBeVisible();
  expect(calls.count("POST", "/api/orders/cancel")).toBe(1);

  // A review replaced in another tab is gone: the lookup proves it has no order before "Cancelled".
  await page.getByRole("button", { name: "Return to Menu" }).click();
  await expectMenuPage(page);
  await liveOrderAgain(page);
  log = await reviewWithAaru(page);
  await expect(confirmButton(page)).toBeVisible();
  const replaced = await api(page, "POST", "/api/orders/review", { requestKey: testKey("other-tab"), items: [{ foodId: "filter-coffee", quantity: 2 }] });
  expect(replaced.status).toBe(201);
  await page.getByRole("button", { name: "Cancel Order", exact: true }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Yes, Cancel" }).click();
  await expect(log).toContainText("That order review had already ended in the kitchen, and no order was placed from it.");
  await expect(log.getByRole("heading", { name: "Order Cancelled" }).last()).toBeVisible();
  expect(calls.count("GET", /^\/api\/orders\/reviews\/[0-9a-f]{32}$/)).toBe(1);

  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);
  expect(await placedOrders(page)).toHaveLength(0);
});

/** Adds the coffee again from the menu (after a cancelled order). */
async function liveOrderAgain(page: import("@playwright/test").Page) {
  await page.getByRole("article", { name: "Filter Coffee", exact: true }).getByRole("button", { name: "Add Filter Coffee to order", exact: true }).click();
  await expect(reviewButton(page)).toBeVisible();
}

test("a lost confirmation answer: after a reload, Confirm again returns the same single order", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: COFFEE });
  const log = await reviewWithAaru(page);
  const lost = await dropAnswerOnce(page, "**/api/orders/confirm");
  await confirmButton(page).click();
  await expect(log).toContainText("I couldn't hear back from the kitchen, so I don't know yet whether your order went through.");
  // The server did place it; the browser never heard.
  expect(await lost.served).toMatchObject({ orderId: expect.stringMatching(/^BR/) });
  await expect(log.getByRole("heading", { name: "Order Confirmed!" })).toHaveCount(0);

  await page.reload();
  await expect(log).toContainText("We didn't hear back after you confirmed.");
  await confirmButton(page).click();
  await expect(orderCard(log, "Order Confirmed!")).toBeVisible();

  const keys = calls.bodies("POST", "/api/orders/confirm").map((body) => body.idempotencyKey);
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBe(keys[1]);
  expect(await placedOrders(page)).toHaveLength(1);
});

test("a lost confirmation answer, then Edit order: the placed order is shown and nothing is ordered twice", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: COFFEE });
  const log = await reviewWithAaru(page);
  await dropAnswerOnce(page, "**/api/orders/confirm");
  await confirmButton(page).click();
  await expect(log).toContainText("I couldn't hear back from the kitchen");

  await orderCard(log, "Ready to place your order?").getByRole("link", { name: "Edit order" }).click();
  await expectMenuPage(page);
  await expect(page.getByRole("status").filter({ hasText: /Your earlier confirmation went through: order #BR[0-9A-F]{10} is with the kitchen/ })).toBeVisible();
  expect(calls.count("POST", "/api/orders/confirm")).toBe(1);
  expect(await placedOrders(page)).toHaveLength(1);
});

test("a dropped review stream: Retry gets the same review back from the server", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: COFFEE });
  let dropped = false;
  await page.route("**/api/orders/review", async (route) => {
    if (dropped) return route.fallback();
    dropped = true;
    const response = await route.fetch();
    const body = await response.text();
    // The connection breaks after the steps, before the result.
    await route.fulfill({ status: 200, headers: { "content-type": "text/event-stream" }, body: body.slice(0, body.indexOf("event: result")) });
  });
  const log = await reviewWithAaru(page);
  await expect(log.getByText("Kitchen check paused")).toBeVisible();
  await expect(log).toContainText("I couldn't reach the kitchen. Please check your connection and try again. Your order is safe.");
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(log).toContainText("Let me try the kitchen again.");
  await expect(confirmButton(page)).toBeVisible();

  const keys = calls.bodies("POST", "/api/orders/review").map((body) => body.requestKey);
  expect(keys).toHaveLength(2);
  expect(keys[1]).toBe(keys[0]);
});

test("a sold-out dish is removed through the server: the order is checked again without it, and nothing is placed by itself", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: [{ name: "Medu Vada", quantity: 2 }, ...COFFEE] });
  const log = await reviewWithAaru(page);
  await expect(log).toContainText("Sorry, Medu Vada is sold out for today.");
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);

  await log.getByRole("button", { name: "Remove item" }).click();
  await expect(log).toContainText("Remove Medu Vada from my order.");
  await expect(log.getByText("Removed from your order")).toBeVisible();
  const ready = orderCard(log, "Ready to place your order?");
  await expect(ready).toContainText("Filter Coffee");
  await expect(ready).not.toContainText("Medu Vada");
  await expectTotal(ready, "₹25");
  await expect(confirmButton(page)).toBeVisible();

  expect(calls.bodies("POST", "/api/orders/decision").map((body) => [body.version, body.decision])).toEqual([[1, { kind: "remove", foodId: "medu-vada" }]]);
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);
  expect(await placedOrders(page)).toHaveLength(0);
  // The cart follows the server's order.
  await ready.getByRole("link", { name: "Edit order" }).click();
  await expectMenuPage(page);
  await expectTotal(orderPanel(page), "₹25");
});
