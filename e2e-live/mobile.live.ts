import { expect, test } from "../e2e/support/fixtures";
import {
  addDish,
  conversation,
  expectMenuPage,
  expectNoHorizontalOverflow,
  expectPath,
  kitchenScene,
  menuButton,
  openWaiterTab,
  openWelcome,
  orderCard,
  reviewButton,
  scenePlates,
  seatParty,
  serviceButton,
  serviceNotice,
} from "../e2e/support/journey";
import { confirmButton } from "./support/live";

// Runs only in the "mobile" project (360×740 touch phone).
test("narrow phone: the visit banner sits in the header, and the live assistant controls fit the screen", async ({ page, context }) => {
  await openWelcome(page);
  await seatParty(page, 2, 1);
  await menuButton(page).click();
  await expectMenuPage(page);
  const askAaru = page.getByRole("button", { name: "Ask Aaru, the AI dining assistant" });
  await expect(askAaru).toBeInViewport();
  await expectNoHorizontalOverflow(page);

  // Offline: the banner is part of the sticky header, so it never covers the filters.
  await context.setOffline(true);
  const offline = page.getByRole("status").filter({ hasText: "You're offline." });
  await expect(offline).toBeVisible();
  const header = page.locator("header").filter({ visible: true }).first();
  const filters = page.getByRole("group", { name: /filter/i }).filter({ visible: true }).first();
  const [headerBox, bannerBox, backBox] = await Promise.all([
    header.boundingBox(),
    offline.boundingBox(),
    page.getByRole("link", { name: "Back to table selection" }).boundingBox(),
  ]);
  expect(bannerBox!.y).toBeGreaterThanOrEqual(backBox!.y + backBox!.height);
  expect(bannerBox!.y + bannerBox!.height).toBeLessThanOrEqual(headerBox!.y + headerBox!.height + 1);
  if (await filters.count()) {
    const filterBox = await filters.boundingBox();
    expect(filterBox!.y).toBeGreaterThanOrEqual(headerBox!.y + headerBox!.height - 1);
  }
  await expectNoHorizontalOverflow(page);
  await context.setOffline(false);
  await expect(offline).toBeHidden();

  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  await page.getByRole("button", { name: /View Order$/ }).click();
  await expect(reviewButton(page)).toBeInViewport();
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");
  await reviewButton(page).click();
  await expectPath(page, "/assistant");
  const log = conversation(page);
  await expect(orderCard(log, "Ready to place your order?")).toBeVisible();
  await expect(page.getByRole("group", { name: "Table service" })).toBeInViewport();
  await expect(page.getByRole("textbox", { name: "Message Aaru" })).toBeInViewport();
  await expectNoHorizontalOverflow(page);
  await confirmButton(page).scrollIntoViewIfNeeded();
  await expect(confirmButton(page)).toBeInViewport();
  await confirmButton(page).click();
  await expect(orderCard(log, "Order Confirmed!")).toBeVisible();
  await expectNoHorizontalOverflow(page);
});

test("narrow phone: watching a confirmed live order fits the screen", async ({ page }) => {
  await openWelcome(page);
  await seatParty(page, 5, 2);
  await menuButton(page).click();
  await expectMenuPage(page);
  await addDish(page, { name: "Filter Coffee", quantity: 2 });
  await page.getByRole("button", { name: /View Order$/ }).click();
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");
  await reviewButton(page).click();
  const log = conversation(page);
  await expect(orderCard(log, "Ready to place your order?")).toBeVisible();
  await confirmButton(page).scrollIntoViewIfNeeded();
  await confirmButton(page).click();
  const watch = page.getByRole("link", { name: "Watch Your Order" });
  await watch.scrollIntoViewIfNeeded();
  await watch.click();
  await expectPath(page, "/experience");
  await expect(page.getByRole("tablist", { name: "Your order behind the scenes" })).toBeInViewport();
  const scene = kitchenScene(page);
  await expect(scene).toBeVisible();
  const box = (await scene.boundingBox())!;
  expect(box.x + box.width).toBeLessThanOrEqual(360);
  expect(await scenePlates(page)).toEqual([["filter-coffee", 2, "placed"]]);
  await expectNoHorizontalOverflow(page);

  // The Waiter tab: a table service request is recorded and confirmed within the screen.
  await openWaiterTab(page);
  await serviceButton(page, "Bring water").scrollIntoViewIfNeeded();
  await serviceButton(page, "Bring water").click();
  await expect(serviceNotice(page)).toContainText("Water requested for Table 5");
  await expect(serviceNotice(page)).toBeInViewport();
  await expectNoHorizontalOverflow(page);
});

test("narrow phone: the AI workflow of a confirmed live order fits the screen, and its steps can be inspected and replayed", async ({ page }) => {
  test.setTimeout(120_000);
  await openWelcome(page);
  await seatParty(page, 4, 2);
  await menuButton(page).click();
  await expectMenuPage(page);
  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  await page.getByRole("button", { name: /View Order$/ }).click();
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");
  await reviewButton(page).click();
  const log = conversation(page);
  await expect(orderCard(log, "Ready to place your order?")).toBeVisible();
  await confirmButton(page).scrollIntoViewIfNeeded();
  await confirmButton(page).click();
  const watch = page.getByRole("link", { name: "Watch Your Order" });
  await watch.scrollIntoViewIfNeeded();
  await watch.click();
  await expectPath(page, "/experience");
  await page.getByRole("tab", { name: "AI Workflow" }).click();
  const panel = page.getByRole("tabpanel", { name: "AI Workflow" });
  await expect(panel.getByTestId("workflow-live")).toHaveAttribute("data-status", "live");
  const graph = panel.getByRole("list", { name: /^Workflow of / });
  await expect(graph.getByRole("button")).toHaveCount(3);
  for (const node of await graph.getByRole("button").all()) {
    const box = (await node.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(360);
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  await expectNoHorizontalOverflow(page);

  // The review's three kitchen checks sit side by side within the screen.
  await panel.getByRole("list", { name: "Runs of this order" }).getByRole("button").first().click();
  await expect(graph.getByRole("button", { name: /^Timing check/ })).toBeVisible();
  for (const name of ["Inventory check", "Kitchen load check", "Timing check"]) {
    const box = (await graph.getByRole("button", { name: new RegExp(`^${name}`) }).boundingBox())!;
    expect(box.x + box.width).toBeLessThanOrEqual(360);
  }
  await expectNoHorizontalOverflow(page);

  await graph.getByRole("button", { name: /^Human approval/ }).click();
  const inspector = panel.getByTestId("workflow-inspector");
  await inspector.scrollIntoViewIfNeeded();
  await expect(inspector.getByRole("heading", { level: 3 })).toHaveText("Human approval");
  await expect(inspector).toBeInViewport();
  if (process.env.WORKFLOW_SHOTS_DIR) await page.screenshot({ path: `${process.env.WORKFLOW_SHOTS_DIR}/mobile-review-inspector.png`, fullPage: true });

  const replay = panel.getByRole("button", { name: "Replay this run" });
  await replay.scrollIntoViewIfNeeded();
  await replay.click();
  await expect(panel.getByTestId("workflow-mode")).toHaveAttribute("data-mode", "replay");
  await expect(panel.getByRole("group", { name: "Replay controls" })).toBeVisible();
  await expectNoHorizontalOverflow(page);
  if (process.env.WORKFLOW_SHOTS_DIR) await page.screenshot({ path: `${process.env.WORKFLOW_SHOTS_DIR}/mobile-replay.png` });
});
