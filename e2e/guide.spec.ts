import type { Page } from "@playwright/test";
import { expect, LEGACY_GUIDE_KEY, test } from "./support/fixtures";
import {
  AVAILABLE_MESSAGE,
  addDishes,
  conversation,
  expectMenuPage,
  expectPath,
  exploreMenu,
  menuButton,
  minutesIn,
  mockServiceRequests,
  openAssistant,
  prepareOrder,
  reviewButton,
  seatParty,
  STANDARD_ORDER,
  storedOrder,
} from "./support/journey";
import { GUIDE_EXAMPLES, chooseExample, expectAllExamples, guideButton, guideDialog, messageBox, storedGuideSeen } from "./support/guide";
import { entranceProblems, recordGuideMotion } from "./support/guideMotion";

// The "Try asking" guide on the order review page (mock build). These journeys start
// as a guest new to this visit, so the guide opens by itself once.
test.use({ returningGuest: false });

/** Customer messages in the conversation (each is its own bubble). */
function customerBubble(page: Page, text: string) {
  return conversation(page).getByText(text, { exact: true });
}

/** The guide stays closed for a while (it would open at once if it were going to). */
async function expectNoAutomaticGuide(page: Page) {
  await expect(guideButton(page)).toBeVisible();
  await page.waitForTimeout(800);
  await expect(guideDialog(page)).toBeHidden();
}

test("first visit: the guide opens by itself once, then only from the header, through reloads, Back and table changes", async ({ page }) => {
  await prepareOrder(page, { scenario: "available" });
  // The menu prefetches the order review; nothing counts as shown before it is on screen.
  await page.waitForTimeout(500);
  expect(await storedGuideSeen(page)).toBe(false);
  await openAssistant(page);

  // Opens over the running review; marked for this visit once it is on screen.
  const guide = guideDialog(page);
  await expect(guide).toBeVisible();
  await expect(guide).toBeInViewport();
  await expect(guide).toHaveAccessibleDescription(/Tap an example to put it in the message box/);
  await expect.poll(() => storedGuideSeen(page)).toBe(true);
  await expect(guideButton(page)).toHaveAttribute("aria-expanded", "true");
  await expect(guide.getByRole("tab", { name: "LLM" })).toHaveAttribute("aria-selected", "true");

  // Escape dismisses it; the review behind it carried on.
  await page.keyboard.press("Escape");
  await expect(guide).toBeHidden();
  await minutesIn(conversation(page), AVAILABLE_MESSAGE);

  // The header button reopens it; closing hands focus back to the button.
  await guideButton(page).click();
  await expect(guide).toBeVisible();
  await expect(guide.getByRole("button", { name: "Close guide" })).toBeFocused();
  await guide.getByRole("button", { name: "Close guide" }).click();
  await expect(guide).toBeHidden();
  await expect(guideButton(page)).toBeFocused();

  // Clicking outside also closes it.
  await guideButton(page).click();
  await expect(guide).toBeVisible();
  await page.mouse.click(8, 8);
  await expect(guide).toBeHidden();

  // A reload does not repeat it.
  await page.reload();
  await expectPath(page, "/assistant");
  await expectNoAutomaticGuide(page);

  // Nor does going to the menu and coming back (the page is kept hidden, then shown).
  await page.getByRole("link", { name: "Back to menu", exact: true }).click();
  await expectMenuPage(page);
  await page.goBack();
  await expectPath(page, "/assistant");
  await expectNoAutomaticGuide(page);
  await page.goForward();
  await expectMenuPage(page);

  // Nor a new table in the same visit.
  await page.getByRole("link", { name: "Back to table selection" }).click();
  await expectPath(page, "/");
  await seatParty(page, 5, 3);
  await exploreMenu(page);
  await reviewButton(page).click();
  await expectPath(page, "/assistant");
  await expect(conversation(page)).toContainText("Table 5 · 3 Guests");
  await expectNoAutomaticGuide(page);
  expect(await storedGuideSeen(page)).toBe(true);
});

test("a guide left open is not reopened by itself after navigating away and back", async ({ page }) => {
  await prepareOrder(page, { scenario: "available" });
  await openAssistant(page);
  await expect(guideDialog(page)).toBeVisible();
  await expect.poll(() => storedGuideSeen(page)).toBe(true);
  // Leaves without closing it (browser Back): the hidden page closes it.
  await page.goBack();
  await expectMenuPage(page);
  await page.goForward();
  await expectPath(page, "/assistant");
  await expectNoAutomaticGuide(page);
});

test("a browser-wide marker from an older build no longer hides the guide", async ({ page }) => {
  await page.addInitScript((key) => window.localStorage.setItem(key, "seen"), LEGACY_GUIDE_KEY);
  await prepareOrder(page, { scenario: "available" });
  expect(await page.evaluate((key) => window.localStorage.getItem(key), LEGACY_GUIDE_KEY)).toBe("seen");
  await openAssistant(page);
  await expect(guideDialog(page)).toBeVisible();
  await expect.poll(() => storedGuideSeen(page)).toBe(true);
});

test("a new visit in the same browser shows the guide once again", async ({ page }) => {
  await prepareOrder(page, { scenario: "available" });
  await openAssistant(page);
  await expect(guideDialog(page)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(guideDialog(page)).toBeHidden();

  await page.goto("/");
  await page.getByRole("button", { name: "Start a new visit" }).click();
  await page.getByRole("alertdialog", { name: "Start a new visit?" }).getByRole("button", { name: "Start over" }).click();
  await expect(menuButton(page)).toHaveText("Explore Menu");
  expect(await storedGuideSeen(page)).toBe(false);
  await seatParty(page, 2, 2);
  await exploreMenu(page);
  await addDishes(page, STANDARD_ORDER);
  await openAssistant(page);
  await expect(guideDialog(page)).toBeVisible();
  await expect.poll(() => storedGuideSeen(page)).toBe(true);
});

test("a fresh tab is a new visit: it shows the guide once, the first tab does not again", async ({ page, context }) => {
  await prepareOrder(page, { scenario: "available" });
  await openAssistant(page);
  await expect(guideDialog(page)).toBeVisible();
  await page.keyboard.press("Escape");

  const tab = await context.newPage();
  try {
    await prepareOrder(tab, { scenario: "available", table: 4 });
    expect(await storedGuideSeen(tab)).toBe(false);
    await openAssistant(tab);
    await expect(guideDialog(tab)).toBeVisible();
    await expect.poll(() => storedGuideSeen(tab)).toBe(true);
  } finally {
    await tab.close();
  }
  await page.reload();
  await expectPath(page, "/assistant");
  await expectNoAutomaticGuide(page);
});

test("an empty order does not use up the guide: it opens once there is a message box", async ({ page }) => {
  await prepareOrder(page, { scenario: "available", dishes: [] });
  await page.goto("/assistant");
  await expect(page.getByRole("heading", { name: "Your order is empty" })).toBeVisible();
  await page.waitForTimeout(500);
  await expect(guideDialog(page)).toBeHidden();
  expect(await storedGuideSeen(page)).toBe(false);

  await page.getByRole("link", { name: "Browse the menu" }).click();
  await expectMenuPage(page);
  await addDishes(page, STANDARD_ORDER);
  await openAssistant(page);
  await expect(guideDialog(page)).toBeVisible();
});

test("the guide lists all seventeen examples in three tabs, with notes and the tools for each operation", async ({ page }, testInfo) => {
  await prepareOrder(page, { scenario: "available" });
  await openAssistant(page);
  const guide = guideDialog(page);
  await expect(guide).toBeVisible();

  await expectAllExamples(guide);
  // The two weather examples come first in Tool calling, so they are seen without scrolling.
  const tools = guide.getByRole("tabpanel", { name: "Tool calling" }).getByRole("button");
  await expect(tools.nth(0)).toHaveAccessibleName("What's the weather like?");
  await expect(tools.nth(1)).toHaveAccessibleName("Suggest something for this weather");
  await expect(tools.nth(0)).toBeInViewport({ ratio: 1 });
  await expect(tools.nth(1)).toBeInViewport({ ratio: 1 });
  await page.screenshot({ path: testInfo.outputPath("guide-desktop-tools.png") });

  // Arrow keys move between tabs.
  const llm = guide.getByRole("tab", { name: "LLM" });
  await llm.click();
  await llm.press("ArrowRight");
  await expect(guide.getByRole("tab", { name: "RAG" })).toBeFocused();
  await expect(guide.getByRole("tab", { name: "RAG" })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("End");
  await expect(guide.getByRole("tab", { name: "Tool calling" })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Home");
  await expect(llm).toHaveAttribute("aria-selected", "true");

  // Tab keeps focus inside the dialog.
  for (let i = 0; i < 12; i++) await page.keyboard.press("Tab");
  expect(await guide.evaluate((el) => el.contains(document.activeElement))).toBe(true);
});

test("an example fills the message box, never sends it or changes the order; a typed draft is kept", async ({ page }) => {
  await prepareOrder(page, { scenario: "available" });
  await openAssistant(page);
  const guide = guideDialog(page);
  await expect(guide).toBeVisible();
  const log = conversation(page);
  const box = messageBox(page);

  // Chosen while the review is still running: it waits in the box as a draft.
  await chooseExample(page, "Tool calling", "Add two idlis");
  await expect(guide).toBeHidden();
  await expect(box).toHaveValue("Add two idlis");
  await expect(box).toBeFocused();
  await minutesIn(log, AVAILABLE_MESSAGE);
  const order = await storedOrder(page);
  expect(JSON.stringify(order.cart)).not.toContain("idli");

  // Water through the guide is only text: no service request goes out.
  await box.fill("");
  await chooseExample(page, "Tool calling", "Bring me some water");
  await expect(box).toHaveValue("Bring me some water");
  await page.waitForTimeout(500);
  await expect(customerBubble(page, "Bring me some water")).toHaveCount(0);
  await expect(customerBubble(page, "Add two idlis")).toHaveCount(0);
  expect(await mockServiceRequests(page)).toEqual([]);
  expect(await storedOrder(page)).toEqual(order);

  // The weather examples are only text as well, ready to edit.
  await box.fill("");
  await chooseExample(page, "Tool calling", "Suggest something for this weather");
  await expect(box).toHaveValue("Suggest something for this weather");
  await expect(box).toBeFocused();
  await chooseExample(page, "Tool calling", "What's the weather like?");
  await expect(box).toHaveValue("Suggest something for this weather\nWhat's the weather like?");
  await page.waitForTimeout(500);
  await expect(customerBubble(page, "Suggest something for this weather")).toHaveCount(0);
  await expect(customerBubble(page, "What's the weather like?")).toHaveCount(0);

  // A draft the guest typed stays; the example goes below it and is announced.
  await box.fill("Hello Aaru,");
  await chooseExample(page, "RAG", "Are pets allowed inside?");
  await expect(box).toHaveValue("Hello Aaru,\nAre pets allowed inside?");
  await expect(page.getByRole("status").filter({ hasText: "Added below your draft." })).toBeAttached();
  // Choosing the same example again does not add it twice.
  await chooseExample(page, "RAG", "Are pets allowed inside?");
  await expect(box).toHaveValue("Hello Aaru,\nAre pets allowed inside?");

  // The guest edits and sends it themselves.
  await box.fill("");
  await chooseExample(page, "LLM", "What makes your Chicken Biryani special?");
  await box.press("End");
  await box.pressSequentially(" Thanks!");
  await expect(box).toHaveValue("What makes your Chicken Biryani special? Thanks!");
  await box.press("Enter");
  await expect(customerBubble(page, "What makes your Chicken Biryani special? Thanks!")).toBeVisible();
  await expect(box).toHaveValue("");
  expect(await storedOrder(page)).toEqual(order);
});

test.describe("returning guest", () => {
  test.use({ returningGuest: true });

  test("the guide does not open by itself in a visit that has seen it, but the header button opens it", async ({ page }) => {
    await prepareOrder(page, { scenario: "available" });
    await openAssistant(page);
    await expectNoAutomaticGuide(page);
    await guideButton(page).click();
    await expect(guideDialog(page)).toBeVisible();
    await expect(guideDialog(page).getByRole("button", { name: GUIDE_EXAMPLES.LLM[0].text, exact: true })).toBeVisible();
  });
});

// The automatic opening, frame by frame from before the page loads: one dialog, added
// once the page's view transition is over, whose entrance only ever moves forward.
for (const reducedMotion of ["no-preference", "reduce"] as const) {
  test.describe(`automatic entrance (${reducedMotion === "reduce" ? "reduced motion" : "with motion"})`, () => {
    test.use({ reducedMotion });

    test("during the busy kitchen review: one dialog and one uninterrupted entrance", async ({ page }) => {
      const motion = await recordGuideMotion(page);
      await prepareOrder(page, { scenario: "available" });
      await reviewButton(page).click();
      await expectPath(page, "/assistant");
      const record = await motion.settled();
      expect(entranceProblems(record)).toEqual([]);
      // The review was still running when the guide arrived.
      await expect(guideDialog(page)).toBeVisible();
      await expect.poll(() => storedGuideSeen(page)).toBe(true);
      await minutesIn(conversation(page), AVAILABLE_MESSAGE);
      await expect(guideDialog(page)).toBeVisible();
      if (reducedMotion === "no-preference") {
        // It really animated in (from transparent and smaller), rather than appearing at once.
        const first = record.frames.find((frame) => frame.dialogs === 1)!.panels[0];
        expect(first.opacity).toBeLessThan(0.9);
        expect(record.events.some((event) => event.type === "vt-start")).toBe(true);
      }
      const added = record.events.find((event) => event.type === "added")!;
      const transitions = record.events.filter((event) => event.type === "vt-end");
      expect(transitions.length).toBeGreaterThan(0);
      expect(added.t).toBeGreaterThanOrEqual(transitions.at(-1)!.t);
    });
  });
}
