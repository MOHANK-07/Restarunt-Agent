import { expect, test } from "@playwright/test";
import {
  AVAILABLE_MESSAGE,
  addDish,
  chooseGuests,
  conversation,
  expectMenuPage,
  expectNoHorizontalOverflow,
  expectPath,
  expectTotal,
  itemCount,
  kitchenScene,
  menuButton,
  mockServiceRequests,
  openWaiterTab,
  serviceButton,
  serviceNotice,
  waiterScene,
  waiterSceneState,
  minutesIn,
  openWelcome,
  orderCard,
  reviewButton,
  scenePlates,
  seatParty,
  seatedText,
  seatingStatus,
  storedSession,
} from "./support/journey";

// Runs only in the "mobile" project (360×740 touch phone).
test("narrow phone: bottom sheets, View Order bar and the assistant fit the screen", async ({ page }) => {
  await openWelcome(page, "available");
  await expectNoHorizontalOverflow(page);

  // On phones the selects open as bottom sheets.
  await page.getByRole("button", { name: /^Select Your Table/ }).click();
  const tableSheet = page.getByRole("dialog", { name: "Select Your Table" });
  await expect(tableSheet).toBeInViewport();
  await tableSheet.getByRole("option").filter({ hasText: "Table 2" }).click();
  await expect(tableSheet).toBeHidden();
  await chooseGuests(page, 3);
  await expect(seatingStatus(page)).toHaveText(seatedText(2, 3));

  await menuButton(page).click();
  await expectMenuPage(page);
  await expectNoHorizontalOverflow(page);
  await expect(page.getByRole("button", { name: "View order (empty)" })).toBeVisible();

  await addDish(page, { name: "Masala Dosa", quantity: 2 });
  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  await expect(page.getByRole("button", { name: `View order, ${itemCount(3)}` })).toBeVisible();
  const viewOrderBar = page.getByRole("button", { name: /View Order$/ });
  await expect(viewOrderBar).toBeInViewport();
  await expect(viewOrderBar).toContainText(itemCount(3));
  await expect(viewOrderBar).toContainText("₹165");
  await expectNoHorizontalOverflow(page);

  await viewOrderBar.click();
  const sheet = page.getByRole("dialog", { name: "Your order" });
  await expect(sheet).toHaveAccessibleDescription("Table 2 · 3 guests");
  await expectTotal(sheet, "₹165");
  await sheet.getByRole("button", { name: "Increase Filter Coffee" }).click();
  await expectTotal(sheet, "₹190");
  await expect(sheet.getByText(itemCount(4), { exact: true })).toBeVisible();
  await expect(reviewButton(page)).toBeInViewport();

  await reviewButton(page).click();
  await expectPath(page, "/assistant");
  const log = conversation(page);
  await expect(log).toContainText("I've got your order for Table 2 · 3 Guests.");
  await expect(page.getByRole("list", { name: "Order progress" })).toBeInViewport();
  await expect(page.getByPlaceholder("Ask Aaru about your order…")).toBeInViewport();
  await minutesIn(log, AVAILABLE_MESSAGE);
  await expectNoHorizontalOverflow(page);

  await page.getByRole("button", { name: "Confirm Order", exact: true }).click();
  const confirmed = orderCard(log, "Order Confirmed!");
  await expectTotal(confirmed, "₹190");
  const viewOrder = page.getByRole("button", { name: "View Order", exact: true });
  await viewOrder.click();
  await expect(log.getByText("Order status", { exact: true })).toBeVisible();
  await expectNoHorizontalOverflow(page);
});

test("narrow phone: Watch Your Order fits the screen and the camera keeps the kitchen inside the frame", async ({ page }) => {
  await openWelcome(page, "available");
  await seatParty(page, 4, 2);
  await menuButton(page).click();
  await expectMenuPage(page);
  await addDish(page, { name: "Idli", quantity: 3 });
  await addDish(page, { name: "Masala Dosa", quantity: 2 });
  await page.getByRole("button", { name: /View Order$/ }).click();
  await reviewButton(page).click();
  const log = conversation(page);
  const minutes = await minutesIn(log, AVAILABLE_MESSAGE);
  await page.getByRole("button", { name: "Confirm Order", exact: true }).click();
  const watch = page.getByRole("link", { name: "Watch Your Order" });
  await watch.scrollIntoViewIfNeeded();
  await expect(watch).toBeInViewport();
  const before = await storedSession(page);

  await watch.click();
  await expectPath(page, "/experience");
  await expect(page.getByText(`Estimated preparation time: ${minutes} minutes.`).filter({ visible: true })).toBeVisible();
  const tabs = page.getByRole("tablist", { name: "Your order behind the scenes" });
  await expect(tabs).toBeInViewport();
  for (const tab of await tabs.getByRole("tab").all()) await expect(tab).toBeInViewport();
  const scene = kitchenScene(page);
  await expect(scene).toBeVisible();
  // The scene fills the content width and nothing scrolls sideways.
  const box = (await scene.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(360);
  expect(box.width).toBeGreaterThan(300);
  await expectNoHorizontalOverflow(page);
  expect(await scenePlates(page)).toEqual([
    ["idli", 6, "placed"],
    ["masala-dosa", 2, "placed"],
  ]);
  // Narrow screens pan over part of the kitchen; the finished frame shows the serving counter.
  await expect(page.locator(".kitchen")).toHaveCSS("aspect-ratio", "700 / 640");
  const servingCounter = await page.locator(".k-plate").first().boundingBox();
  expect(servingCounter!.x).toBeGreaterThanOrEqual(box.x);
  expect(servingCounter!.x + servingCounter!.width).toBeLessThanOrEqual(box.x + box.width + 1);

  await page.getByRole("tab", { name: "AI Workflow" }).click();
  await expect(page.getByRole("tabpanel", { name: "AI Workflow" }).getByRole("heading", { name: "No recorded workflow in this preview" })).toBeInViewport();
  await expectNoHorizontalOverflow(page);
  await page.getByRole("tab", { name: "Kitchen" }).click();
  await page.getByRole("button", { name: "Play animation" }).scrollIntoViewIfNeeded();
  await expect(page.getByRole("button", { name: "Play animation" })).toBeInViewport();
  await expectNoHorizontalOverflow(page);
  expect(await storedSession(page)).toBe(before);
});

test("narrow phone: the Waiter tab and its service buttons fit the screen, and the camera keeps the guests' table in frame", async ({ page }) => {
  await openWelcome(page, "available");
  await seatParty(page, 7, 4);
  await menuButton(page).click();
  await expectMenuPage(page);
  await addDish(page, { name: "Plain Dosa", quantity: 1 });
  await addDish(page, { name: "Filter Coffee", quantity: 2 });
  await page.getByRole("button", { name: /View Order$/ }).click();
  await reviewButton(page).click();
  await minutesIn(conversation(page), AVAILABLE_MESSAGE);
  await page.getByRole("button", { name: "Confirm Order", exact: true }).click();
  const watch = page.getByRole("link", { name: "Watch Your Order" });
  await watch.scrollIntoViewIfNeeded();
  await watch.click();
  await expectPath(page, "/experience");
  await openWaiterTab(page);

  const scene = waiterScene(page);
  const box = (await scene.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(360);
  expect(box.width).toBeGreaterThan(300);
  await expectNoHorizontalOverflow(page);
  expect(await waiterSceneState(page)).toMatchObject({ table: "T7", guests: 4, onTable: [{ item: "dish-0", foodId: "plain-dosa" }, { item: "dish-1", foodId: "filter-coffee" }] });
  // On a phone the camera shows part of the floor: the guests' table is inside it.
  const dish = (await page.locator(".waiter-scene .w-table-item[data-state='on'] svg").filter({ visible: true }).first().boundingBox())!;
  expect(dish.x).toBeGreaterThanOrEqual(box.x);
  expect(dish.x + dish.width).toBeLessThanOrEqual(box.x + box.width);
  expect(dish.y).toBeGreaterThanOrEqual(box.y);
  expect(dish.y + dish.height).toBeLessThanOrEqual(box.y + box.height);

  for (const action of ["Bring water", "Bring tissues", "Provide cutlery", "Clean table", "Bring bill"]) {
    const button = serviceButton(page, action);
    await button.scrollIntoViewIfNeeded();
    await expect(button).toBeInViewport();
    const size = (await button.boundingBox())!;
    expect(size.height).toBeGreaterThanOrEqual(44);
  }
  await serviceButton(page, "Bring tissues").click();
  await expect(serviceNotice(page)).toContainText("Tissues requested for Table 7");
  await expect(serviceNotice(page)).toBeInViewport();
  expect(await mockServiceRequests(page)).toHaveLength(1);
  await expectNoHorizontalOverflow(page);
});
