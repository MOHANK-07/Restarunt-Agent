import type { Page } from "@playwright/test";
import { expect, test } from "../e2e/support/fixtures";
import { conversation, expectPath, openWaiterTab, orderCard, serviceButton, serviceNotice, waiterSceneState } from "../e2e/support/journey";
import { confirmButton, dropAnswerOnce, endSessionOnServer, liveOrder, reviewWithAaru, trackApi, type ApiTracker } from "./support/live";

/** A confirmed order for Table 4 · 2 Guests (idlis are ready in a new session's kitchen). */
async function watchLiveOrder(page: Page) {
  await liveOrder(page, { table: 4, guests: 2, dishes: [{ name: "Idli", quantity: 2 }] });
  const log = await reviewWithAaru(page);
  await confirmButton(page).click();
  await expect(orderCard(log, "Order Confirmed!")).toBeVisible();
  await page.getByRole("link", { name: "Watch Your Order" }).click();
  await expectPath(page, "/experience");
  await openWaiterTab(page);
}

const caption = (page: Page) => page.getByTestId("waiter-caption").filter({ visible: true });
const services = (calls: ApiTracker) => calls.bodies<{ requestKey: string; request: string }>("POST", "/api/services/request");
const writesSince = (calls: ApiTracker, index: number) => calls.calls.slice(index).filter((call) => call.method !== "GET");

test("each table service is recorded once by the backend and confirmed; a repeat is not a new request; reload and Back send nothing", async ({ page }) => {
  const calls = trackApi(page);
  await watchLiveOrder(page);
  expect(await waiterSceneState(page)).toMatchObject({ table: "T4", guests: 2, onTable: [{ item: "dish-0", foodId: "idli" }] });
  await expect(page.getByText("Requests are recorded by Baratie's demo backend for your table.").filter({ visible: true })).toBeVisible();
  const mark = calls.calls.length;

  for (const [action, noun, done] of [
    ["Bring water", "Water", "Water poured for everyone at Table 4."],
    ["Bring tissues", "Tissues", "Tissues are on Table 4."],
    ["Provide cutlery", "Cutlery", "Cutlery is set at Table 4."],
    ["Clean table", "Table cleaning", "Table 4 is clean."],
    ["Bring bill", "The bill", "The bill is on Table 4."],
  ] as const) {
    await serviceButton(page, action).click();
    await expect(serviceNotice(page)).toContainText(`${noun} requested for Table 4`);
    await expect(caption(page)).toHaveText(done);
  }
  const sent = services(calls);
  expect(sent.map((body) => body.request)).toEqual(["water", "tissues", "cutlery", "cleaning", "bill"]);
  expect(new Set(sent.map((body) => body.requestKey)).size).toBe(5);
  // Buttons never go through the chat or touch the order.
  expect(writesSince(calls, mark).map((call) => call.path)).toEqual(Array(5).fill("/api/services/request"));

  // Moments later the same service is the open request, said honestly and not listed twice.
  await serviceButton(page, "Bring water").click();
  await expect(serviceNotice(page)).toContainText("Water was already requested for Table 4");
  await expect(serviceNotice(page)).toContainText("It wasn't requested again.");
  const log = page.getByRole("list", { name: "Service requests this visit" });
  await expect(log.getByRole("listitem")).toHaveCount(5);
  expect(services(calls)).toHaveLength(6);

  // Reload, Back and Forward: nothing is sent again, the visit's list stays.
  const before = calls.calls.length;
  await page.reload();
  await openWaiterTab(page);
  await expect(log.getByRole("listitem")).toHaveCount(5);
  await page.goBack();
  await expectPath(page, "/assistant");
  await expect(conversation(page).getByText("Water requested for Table 4")).toBeVisible();
  await page.goForward();
  await expectPath(page, "/experience");
  expect(writesSince(calls, before)).toEqual([]);
  expect(calls.count("POST", "/api/orders/confirm")).toBe(1);
});

test("a request that failed is never confirmed; retrying reuses its key, so a lost answer is still recorded once", async ({ page }) => {
  const calls = trackApi(page);
  await watchLiveOrder(page);

  // Never reached the server.
  let blocked = true;
  await page.route("**/api/services/request", (route) => (blocked ? ((blocked = false), route.abort("connectionreset")) : route.fallback()));
  await serviceButton(page, "Bring water").click();
  await expect(serviceNotice(page)).toContainText("Water wasn't requested");
  await expect(serviceNotice(page)).toContainText("Tap it again to retry.");
  await expect(serviceButton(page, "Bring water")).toHaveAccessibleName("Bring water (not sent, tap to retry)");
  expect((await waiterSceneState(page)).onTable.some((item) => item.item.startsWith("glass"))).toBe(false);
  await serviceButton(page, "Bring water").click();
  await expect(serviceNotice(page)).toContainText("Water requested for Table 4");

  // Recorded by the server, answer lost on the way back.
  const lost = await dropAnswerOnce(page, "**/api/services/request");
  await serviceButton(page, "Bring tissues").click();
  expect(await lost.served).toMatchObject({ kind: "tissues", alreadyRequested: false });
  await expect(serviceNotice(page)).toContainText("Tissues weren't requested");
  await serviceButton(page, "Bring tissues").click();
  await expect(serviceNotice(page)).toContainText("Tissues requested for Table 4");
  await expect(caption(page)).toHaveText("Tissues are on Table 4.");

  const sent = services(calls);
  expect(sent.map((body) => body.request)).toEqual(["water", "water", "tissues", "tissues"]);
  expect(sent[1].requestKey).toBe(sent[0].requestKey);
  expect(sent[3].requestKey).toBe(sent[2].requestKey);
  await expect(page.getByRole("list", { name: "Service requests this visit" }).getByRole("listitem")).toHaveCount(2);
});

test("an ended visit: the request is refused, nothing is confirmed, and the old order is no longer presented", async ({ page, context }) => {
  const calls = trackApi(page);
  await watchLiveOrder(page);
  await endSessionOnServer(page, context);
  await serviceButton(page, "Bring bill").click();
  await expect(page.getByRole("alert").filter({ hasText: "Your visit timed out." })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "That order is from an earlier visit" })).toBeVisible();
  await expect(page.getByText(/The bill requested for Table 4/)).toHaveCount(0);
  expect(services(calls)).toHaveLength(1);
});
