import type { Page } from "@playwright/test";
import { expect, test } from "./support/fixtures";
import {
  AVAILABLE_MESSAGE,
  conversation,
  expectPath,
  minutesIn,
  mockServiceRequests,
  openAssistant,
  openWaiterTab,
  orderCard,
  prepareOrder,
  recordWaiterActivity,
  serviceButton,
  serviceNotice,
  storedOrder,
  waiterScene,
  waiterSceneState,
} from "./support/journey";

const DISHES = [
  { name: "Idli", quantity: 3 },
  { name: "Masala Dosa", quantity: 2 },
];

/** Confirms the order for `table` · `guests` with the simulated kitchen and opens Watch Your Order. */
async function watchOrder(page: Page, table: number, guests: number) {
  await prepareOrder(page, { scenario: "available", table, guests, dishes: DISHES });
  await openAssistant(page);
  await minutesIn(conversation(page), AVAILABLE_MESSAGE);
  await page.getByRole("button", { name: "Confirm Order", exact: true }).click();
  await expect(orderCard(conversation(page), "Order Confirmed!")).toBeVisible();
  await page.getByRole("link", { name: "Watch Your Order" }).click();
  await expectPath(page, "/experience");
}

test("the waiter serves the confirmed dishes at the confirmed table, and each service is confirmed once without touching the order", async ({ page }) => {
  await watchOrder(page, 6, 3);
  const order = await storedOrder(page);
  await openWaiterTab(page);

  // The party is seated at the order's table by the restaurant's seating engine.
  const panel = page.getByRole("tabpanel", { name: "Waiter" });
  await expect(panel).toContainText("Table 6 · 3 Guests");
  await expect(page.getByTestId("waiter-seating").filter({ visible: true })).toHaveText("3 guests are seated at Table 6.");
  // Reduced motion (the suite's default): the finished result, no autoplay.
  await expect(page.getByTestId("waiter-caption").filter({ visible: true })).toHaveText("Your dishes are served at Table 6.");
  await expect(page.getByRole("button", { name: "Play animation" })).toBeVisible();
  expect(await waiterSceneState(page)).toMatchObject({
    table: "T6",
    guests: 3,
    activity: "none",
    onTable: [
      { item: "dish-0", foodId: "idli" },
      { item: "dish-1", foodId: "masala-dosa" },
    ],
  });

  // Water: recorded once (simulated in the tab), confirmed, and brought.
  await serviceButton(page, "Bring water").click();
  await expect(serviceNotice(page)).toContainText("Water requested for Table 6");
  await expect(page.getByTestId("waiter-caption").filter({ visible: true })).toHaveText("Water poured for everyone at Table 6.");
  const glasses = (await waiterSceneState(page)).onTable.filter((item) => item.item.startsWith("glass"));
  expect(glasses).toEqual([
    { item: "glass-0", foodId: null, fill: "full" },
    { item: "glass-1", foodId: null, fill: "full" },
    { item: "glass-2", foodId: null, fill: "full" },
  ]);
  const log = page.getByRole("list", { name: "Service requests this visit" });
  await expect(log.getByRole("listitem")).toHaveCount(1);
  await expect(log).toContainText("Water · Table 6");

  // Asking again moments later is not a new request, and is not said to be one.
  await serviceButton(page, "Bring water").click();
  await expect(serviceNotice(page)).toContainText("Water was already requested for Table 6");
  await expect(serviceNotice(page)).toContainText("It wasn't requested again.");
  expect(await mockServiceRequests(page)).toEqual([expect.objectContaining({ kind: "water", tableId: "T6" })]);
  await expect(log.getByRole("listitem")).toHaveCount(1);

  // The other services, each recorded once and shown on the table.
  for (const [action, caption] of [
    ["Bring tissues", "Tissues are on Table 6."],
    ["Provide cutlery", "Cutlery is set at Table 6."],
    ["Bring bill", "The bill is on Table 6."],
    ["Clean table", "Table 6 is clean."],
  ] as const) {
    await serviceButton(page, action).click();
    await expect(page.getByTestId("waiter-caption").filter({ visible: true })).toHaveText(caption);
  }
  const items = (await waiterSceneState(page)).onTable.map((item) => item.item);
  // Cleaning cleared the plates and kept everything else.
  expect(items).toEqual(["glass-0", "glass-1", "glass-2", "cutlery-0", "cutlery-1", "cutlery-2", "tissues", "bill"]);
  expect((await mockServiceRequests(page)).map((r) => r.kind)).toEqual(["water", "tissues", "cutlery", "bill", "cleaning"]);
  await expect(log.getByRole("listitem")).toHaveCount(5);

  // Reload, Back and Forward send nothing again, and the order never changed.
  await page.reload();
  await openWaiterTab(page);
  await expect(log.getByRole("listitem")).toHaveCount(5);
  await page.goBack();
  await expectPath(page, "/assistant");
  await expect(conversation(page).getByText("Water requested for Table 6")).toBeVisible();
  await page.goForward();
  await expectPath(page, "/experience");
  expect(await mockServiceRequests(page)).toHaveLength(5);
  expect(await storedOrder(page)).toEqual(order);
});

test.describe("with motion", () => {
  test.use({ reducedMotion: "no-preference" });

  test("plays the delivery at once, queues requests behind it one at a time, and replays without sending anything", async ({ page }) => {
    test.setTimeout(150_000);
    const recorder = await recordWaiterActivity(page);
    await watchOrder(page, 2, 2);
    await openWaiterTab(page);
    const root = page.locator(".waiter-scene").filter({ visible: true });
    await expect(root).toHaveAttribute("data-activity", "delivery");
    await expect(page.getByTestId("waiter-activity").filter({ visible: true })).toHaveText("Now: Serving your order");

    // Requests during the delivery wait their turn; the same one cannot be sent twice.
    await serviceButton(page, "Bring bill").click();
    await expect(serviceNotice(page)).toContainText("The bill requested for Table 2");
    await expect(serviceNotice(page)).toContainText("Your waiter brings it after his current task.");
    await expect(serviceButton(page, "Bring bill")).toHaveAccessibleName("Bring bill (queued)");
    await expect(serviceButton(page, "Bring bill")).toBeDisabled();
    await serviceButton(page, "Bring water").click();
    await expect(page.getByTestId("waiter-activity").filter({ visible: true })).toHaveText("Now: Serving your order · Next: The bill, Water");
    await expect(page.getByRole("button", { name: "Replay delivery" })).toBeDisabled();

    // Depth: while serving, the waiter stands behind the table top.
    await expect(root).toHaveAttribute("data-step", "serve", { timeout: 20_000 });
    const [waiterZ, tableZ] = await root.evaluate((el) => [
      Number((el.querySelector(".waiter-agent") as HTMLElement).style.zIndex),
      Number((el.querySelector(".w-table-item") as HTMLElement).parentElement!.style.zIndex),
    ]);
    expect(waiterZ).toBeLessThan(tableZ);

    await expect(root).toHaveAttribute("data-activity", "bill", { timeout: 20_000 });
    await expect(serviceButton(page, "Bring bill")).toHaveAccessibleName("Bring bill (on the way)");
    await expect(root).toHaveAttribute("data-activity", "water", { timeout: 25_000 });
    await expect(root).toHaveAttribute("data-activity", "none", { timeout: 25_000 });
    // One job at a time, in order, each from the notification back to the waiting area.
    expect(await recorder.activities()).toEqual(["delivery", "bill", "water", "none"]);
    expect(await recorder.steps("delivery")).toEqual(["notify", "fetch", "carry", "serve", "return"]);
    expect(await recorder.steps("bill")).toEqual(["notify", "fetch", "carry", "serve", "return"]);
    expect((await waiterSceneState(page)).onTable.map((item) => item.item)).toEqual(["dish-0", "dish-1", "glass-0", "glass-1", "bill"]);

    // Replay: the delivery again, nothing sent, the services' results stay on the table.
    await recorder.clear();
    await page.getByRole("button", { name: "Replay delivery" }).click();
    await expect(root).toHaveAttribute("data-activity", "delivery");
    expect((await waiterSceneState(page)).onTable.map((item) => item.item)).toEqual(["glass-0", "glass-1", "bill"]);
    // Switching tabs pauses it; it carries on from where it was.
    await page.getByRole("tab", { name: "Kitchen" }).click();
    await page.getByRole("tab", { name: "Waiter" }).click();
    await expect(root).toHaveAttribute("data-activity", "delivery");
    await expect(root).toHaveAttribute("data-activity", "none", { timeout: 25_000 });
    expect(await recorder.activities()).toEqual(["delivery", "none"]);
    expect((await mockServiceRequests(page)).map((r) => r.kind)).toEqual(["bill", "water"]);
    await expect(waiterScene(page)).toBeVisible();
  });
});
