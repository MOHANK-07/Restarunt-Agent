import type { Page } from "@playwright/test";
import { expect, test } from "../e2e/support/fixtures";
import { expectPath, kitchenScene, orderCard, scenePlates } from "../e2e/support/journey";
import { confirmButton, endSessionOnServer, liveOrder, placedOrders, reviewWithAaru, trackApi, type ApiTracker } from "./support/live";

/** Four idlis are ready in a new session's kitchen; masala dosas are made fresh. */
const DISHES = [
  { name: "Idli", quantity: 2 },
  { name: "Masala Dosa", quantity: 2 },
];

/** Requests that could change anything on the server (watching must send none). */
function writesSince(calls: ApiTracker, index: number) {
  return calls.calls.slice(index).filter((call) => call.method !== "GET");
}

async function expectWatching(page: Page, orderId: string, minutes: string) {
  await expectPath(page, "/experience");
  await expect(page.getByRole("heading", { level: 1, name: "Watch your order" })).toBeVisible();
  await expect(page.getByText(`Order #${orderId} confirmed`).filter({ visible: true })).toBeVisible();
  await expect(page.getByText(`Estimated preparation time: ${minutes} minutes.`).filter({ visible: true })).toBeVisible();
  await expect(kitchenScene(page)).toHaveAccessibleName(/4 idlis and 2 masala dosas/);
  expect(await scenePlates(page)).toEqual([
    ["idli", 4, "placed"],
    ["masala-dosa", 2, "placed"],
  ]);
}

test("the confirmed order's dishes and server estimate are watched without sending anything; reload and Back keep it, an ended visit does not", async ({ page, context }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: DISHES });
  const log = await reviewWithAaru(page);
  await expect(confirmButton(page)).toBeVisible();
  const minutes = (await orderCard(log, "Ready to place your order?").textContent())?.match(/(\d+) minutes/)?.[1];
  expect(minutes, "the server's estimate").toBeTruthy();
  await confirmButton(page).click();

  const confirmed = orderCard(log, "Order Confirmed!");
  await expect(confirmed).toContainText("Your order has been confirmed.");
  await expect(confirmed).toContainText(`Estimated preparation time: ${minutes} minutes.`);
  await expect(confirmed).toContainText("Demo kitchen · stock and timings are simulated");
  const orderId = (await confirmed.getByText(/^#BR[0-9A-F]{10}$/).textContent())!.slice(1);

  let mark = calls.calls.length;
  await page.getByRole("link", { name: "Watch Your Order" }).click();
  await expectWatching(page, orderId!, minutes!);
  await expect(page.getByText("Demo kitchen · stock and timings are simulated").filter({ visible: true })).toBeVisible();
  await expect(page.getByRole("tabpanel", { name: "Kitchen" })).toBeVisible();
  expect(writesSince(calls, mark)).toEqual([]);

  // Reload: the session is confirmed with the server before the order is shown again.
  mark = calls.calls.length;
  await page.reload();
  await expectWatching(page, orderId!, minutes!);
  expect(calls.calls.slice(mark).some((call) => call.method === "GET" && call.path === "/api/sessions/current")).toBe(true);
  expect(writesSince(calls, mark)).toEqual([]);

  await page.goBack();
  await expectPath(page, "/assistant");
  await expect(orderCard(log, "Order Confirmed!")).toBeVisible();
  await page.goForward();
  await expectWatching(page, orderId!, minutes!);
  // Exactly one order, placed by the explicit confirmation.
  expect(calls.count("POST", "/api/orders/confirm")).toBe(1);
  expect(await placedOrders(page)).toHaveLength(1);

  // The visit ends on the server: after a reload its order is not presented as current.
  await endSessionOnServer(page, context);
  await page.reload();
  await expect(page.getByRole("status").filter({ hasText: "Your earlier visit had ended, so we started a new one." })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "No confirmed order yet" })).toBeVisible();
  await expect(kitchenScene(page)).toHaveCount(0);
  await expect(page.getByText(`#${orderId}`)).toHaveCount(0);
  // The confirmed dishes left the cart; the table is kept.
  await expect(page.getByRole("link", { name: "Browse the menu" })).toBeVisible();
});

test("an unconfirmed visit has nothing to watch, and opening the page starts no review", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: [{ name: "Filter Coffee", quantity: 1 }] });
  const mark = calls.calls.length;
  await page.goto("/experience");
  await expect(page.getByRole("heading", { level: 1, name: "No confirmed order yet" })).toBeVisible();
  await expect(kitchenScene(page)).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Review my order with Aaru" })).toBeVisible();
  expect(calls.calls.slice(mark).filter((call) => call.path.startsWith("/api/orders"))).toEqual([]);
});
