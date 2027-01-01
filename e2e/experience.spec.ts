import type { Page } from "@playwright/test";
import { expect, test } from "./support/fixtures";
import {
  AVAILABLE_MESSAGE,
  KITCHEN_STEPS,
  conversation,
  expectMenuPage,
  expectPath,
  kitchenScene,
  minutesIn,
  openAssistant,
  openWelcome,
  orderCard,
  prepareOrder,
  recordKitchenSteps,
  scenePlates,
  storedSession,
} from "./support/journey";

/** The brief's example: six idlis (three plates of two) and two masala dosas. */
const IDLI_AND_DOSA = [
  { name: "Idli", quantity: 3 },
  { name: "Masala Dosa", quantity: 2 },
];

/** Places the example order with the simulated kitchen; returns its number and estimate. */
async function confirmExampleOrder(page: Page) {
  await prepareOrder(page, { scenario: "available", dishes: IDLI_AND_DOSA });
  await openAssistant(page);
  const log = conversation(page);
  const minutes = await minutesIn(log, AVAILABLE_MESSAGE);
  await page.getByRole("button", { name: "Confirm Order", exact: true }).click();
  const confirmed = orderCard(log, "Order Confirmed!");
  await expect(confirmed).toBeVisible();
  const orderId = (await confirmed.getByText(/^#BR\d+$/).textContent())!.slice(1);
  return { log, confirmed, minutes, orderId };
}

function watchLink(page: Page) {
  return page.getByRole("link", { name: "Watch Your Order" });
}

async function expectExperience(page: Page, orderId: string, minutes: string) {
  await expectPath(page, "/experience");
  await expect(page.getByRole("heading", { level: 1, name: "Watch your order" })).toBeVisible();
  await expect(page.getByText(`Order #${orderId} confirmed`).filter({ visible: true })).toBeVisible();
  await expect(page.getByText(`Estimated preparation time: ${minutes} minutes.`).filter({ visible: true })).toBeVisible();
}

test("confirmation shows the real estimate and opens the kitchen with the confirmed dishes", async ({ page }) => {
  const { confirmed, minutes, orderId } = await confirmExampleOrder(page);
  await expect(confirmed).toContainText("Your order has been confirmed.");
  await expect(confirmed).toContainText(`Estimated preparation time: ${minutes} minutes.`);
  // Watch Your Order is the primary action; View Order stays available.
  await expect(watchLink(page)).toBeVisible();
  await expect(confirmed.getByRole("button", { name: "View Order" })).toBeVisible();
  const before = await storedSession(page);

  await watchLink(page).click();
  await expectExperience(page, orderId, minutes);

  const tabs = page.getByRole("tablist", { name: "Your order behind the scenes" });
  await expect(tabs.getByRole("tab")).toHaveText(["Kitchen", "Waiter", "AI Workflow"]);
  await expect(tabs.getByRole("tab", { name: "Kitchen" })).toHaveAttribute("aria-selected", "true");

  // Reduced motion (the suite's default): no autoplay, the finished counter is shown.
  const scene = kitchenScene(page);
  await expect(scene).toBeVisible();
  await expect(scene).toHaveAccessibleName(/6 idlis and 2 masala dosas/);
  await expect(page.locator(".kitchen")).toHaveAttribute("data-playback", "finished");
  await expect(page.getByTestId("kitchen-caption")).toHaveText("Your dishes are on the serving counter.");
  await expect(page.getByRole("button", { name: "Play animation" })).toBeVisible();
  await expect(page.getByText("Your device asks for reduced motion, so the finished counter is shown.")).toBeVisible();
  expect(await scenePlates(page)).toEqual([
    ["idli", 6, "placed"],
    ["masala-dosa", 2, "placed"],
  ]);

  const ticket = page.getByRole("list", { name: "Dishes on this order" });
  await expect(ticket.getByRole("listitem")).toHaveCount(2);
  await expect(ticket.getByRole("listitem").first()).toHaveText(/3 ×\s*Idli\s*6 idlis/);
  await expect(ticket.getByRole("listitem").last()).toHaveText(/2 ×\s*Masala Dosa/);

  // Informational only: no countdown, timer or speed control.
  await expect(page.getByText(/\b\d{1,2}:\d{2}\b/)).toHaveCount(0);
  await expect(page.getByRole("slider")).toHaveCount(0);
  await expect(page.getByText(/speed/i)).toHaveCount(0);
  // Watching changes nothing in the order.
  expect(await storedSession(page)).toBe(before);
});

test.describe("with motion", () => {
  test.use({ reducedMotion: "no-preference" });

  test("plays immediately from ticket to serving counter, and Replay runs it again without touching the order", async ({ page }) => {
    test.setTimeout(120_000);
    const recorder = await recordKitchenSteps(page);
    const { minutes, orderId } = await confirmExampleOrder(page);
    const before = await storedSession(page);
    await watchLink(page).click();
    await expectExperience(page, orderId, minutes);

    const root = page.locator(".kitchen");
    await expect(root).toHaveAttribute("data-playback", "playing");
    await expect(page.getByRole("button", { name: "Replay" })).toBeVisible();
    // Cooking before plating: nothing is on the counter while the cooks work.
    await expect(root).toHaveAttribute("data-step", "cook", { timeout: 10_000 });
    expect((await scenePlates(page)).filter(([, , state]) => state === "placed")).toEqual([]);
    await expect(page.locator('.k-station[data-station="steamer"]')).toHaveAttribute("data-state", "cooking");
    await expect(page.locator('.k-station[data-station="tawa"]')).toHaveAttribute("data-state", "cooking");
    await expect(page.locator('.k-station[data-station="fryer"]')).toHaveAttribute("data-state", "off");
    // Back and Forward mid-way: the scene waits while hidden and carries on, it does not restart.
    await page.goBack();
    await expectPath(page, "/assistant");
    await page.goForward();
    await expectPath(page, "/experience");
    await expect(root).toHaveAttribute("data-playback", "playing");
    // A short demonstration, not the real preparation time.
    await expect(root).toHaveAttribute("data-playback", "finished", { timeout: 25_000 });
    expect(await recorder.steps()).toEqual(KITCHEN_STEPS);
    expect(await scenePlates(page)).toEqual([
      ["idli", 6, "placed"],
      ["masala-dosa", 2, "placed"],
    ]);
    await expect(page.getByTestId("kitchen-caption")).toHaveText("Your dishes are on the serving counter.");

    await recorder.clear();
    await page.getByRole("button", { name: "Replay" }).click();
    await expect(root).toHaveAttribute("data-playback", "playing");
    expect((await scenePlates(page)).every(([, , state]) => state === "hidden")).toBe(true);
    await expect(root).toHaveAttribute("data-playback", "finished", { timeout: 25_000 });
    expect(await recorder.steps()).toEqual(KITCHEN_STEPS);

    // Following Watch Your Order again starts from the ticket.
    await page.goBack();
    await expectPath(page, "/assistant");
    await watchLink(page).click();
    await expectPath(page, "/experience");
    await expect(page.locator(".kitchen")).toHaveAttribute("data-playback", "playing");
    await expect(page.locator(".kitchen")).toHaveAttribute("data-step", /^(ticket|acknowledge)$/);
    expect(await storedSession(page)).toBe(before);
  });
});

test("guards an unconfirmed visit, and Back, Forward, reload and the tabs keep the confirmed order", async ({ page }) => {
  // Nothing confirmed yet: nothing to watch.
  await openWelcome(page, "available");
  await page.goto("/experience");
  await expect(page.getByRole("heading", { level: 1, name: "No confirmed order yet" })).toBeVisible();
  await expect(kitchenScene(page)).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Choose a table" })).toBeVisible();

  const { minutes, orderId } = await confirmExampleOrder(page);
  const apiCalls: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) apiCalls.push(request.url());
  });
  await watchLink(page).click();
  await expectExperience(page, orderId, minutes);

  // Tabs: arrow keys, Home and End; the workflow view says plainly that the preview recorded nothing.
  const kitchenTab = page.getByRole("tab", { name: "Kitchen" });
  await kitchenTab.focus();
  await page.keyboard.press("ArrowRight");
  const waiterTab = page.getByRole("tab", { name: "Waiter" });
  await expect(waiterTab).toBeFocused();
  await expect(waiterTab).toHaveAttribute("aria-selected", "true");
  const waiterPanel = page.getByRole("tabpanel", { name: "Waiter" });
  await expect(waiterPanel.getByRole("img", { name: /^Illustration of the restaurant floor/ })).toBeVisible();
  await expect(kitchenScene(page)).toBeHidden();
  await page.keyboard.press("End");
  const workflowPanel = page.getByRole("tabpanel", { name: "AI Workflow" });
  await expect(workflowPanel.getByRole("heading", { name: "No recorded workflow in this preview" })).toBeVisible();
  await expect(workflowPanel).toContainText("nothing is shown or simulated here");
  await expect(workflowPanel).toContainText("Preview build");
  // Nothing is invented: no graph, no runs, no live badge, and no request anywhere.
  await expect(workflowPanel.getByRole("button")).toHaveCount(0);
  await expect(workflowPanel.getByText(/Live updates|Recorded run|Replay/)).toHaveCount(0);
  expect(apiCalls).toEqual([]);
  await page.keyboard.press("Home");
  await expect(kitchenTab).toHaveAttribute("aria-selected", "true");
  await expect(kitchenScene(page)).toBeVisible();

  // Reload: still this order.
  const before = await storedSession(page);
  await page.reload();
  await expectExperience(page, orderId, minutes);
  expect(await scenePlates(page)).toEqual([
    ["idli", 6, "placed"],
    ["masala-dosa", 2, "placed"],
  ]);

  // Back to the conversation and forward again.
  await page.goBack();
  await expectPath(page, "/assistant");
  await expect(orderCard(conversation(page), "Order Confirmed!")).toBeVisible();
  await page.goForward();
  await expectExperience(page, orderId, minutes);
  await expect(kitchenScene(page)).toBeVisible();
  expect(await storedSession(page)).toBe(before);

  // Order more keeps the confirmed order watchable while a new one is drafted.
  await page.getByRole("link", { name: "Order more" }).click();
  await expectMenuPage(page);
  await page.getByRole("article", { name: "Filter Coffee", exact: true }).getByRole("button", { name: "Add Filter Coffee to order", exact: true }).click();
  await page.goto("/experience");
  await expectExperience(page, orderId, minutes);

  // A new visit forgets the order.
  await page.goto("/");
  await page.getByRole("button", { name: "Start a new visit" }).click();
  await page.getByRole("alertdialog", { name: "Start a new visit?" }).getByRole("button", { name: "Start over" }).click();
  await page.goto("/experience");
  await expect(page.getByRole("heading", { level: 1, name: "No confirmed order yet" })).toBeVisible();
});
