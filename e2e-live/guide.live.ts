import type { Page } from "@playwright/test";
import { expect, LEGACY_GUIDE_KEY, test } from "../e2e/support/fixtures";
import { conversation, expectPath, exploreMenu, openWelcome, orderCard, seatParty } from "../e2e/support/journey";
import { chooseExample, expectAllExamples, guideButton, guideDialog, messageBox, storedGuideSeen } from "../e2e/support/guide";
import { entranceProblems, recordGuideMotion } from "../e2e/support/guideMotion";
import { api, expectLiveBuild, liveOrder, reviewWithAaru, trackApi } from "./support/live";

// The "Try asking" guide against the real backend, as a first-time guest.
test.use({ returningGuest: false });

async function askAaru(page: Page) {
  await page.getByRole("button", { name: "Ask Aaru, the AI dining assistant" }).click();
  await expectPath(page, "/assistant");
}

test("first visit with an empty order: the guide opens once, lists every example, and choosing one sends nothing", async ({ page }) => {
  const calls = trackApi(page);
  await openWelcome(page);
  await seatParty(page, 3, 2);
  await exploreMenu(page);
  await askAaru(page);
  await expectLiveBuild(page);

  const guide = guideDialog(page);
  await expect(guide).toBeVisible();
  await expect.poll(() => storedGuideSeen(page)).toBe(true);
  await expectAllExamples(guide);

  const before = { messages: calls.count("POST", "/api/assistant/message"), services: calls.count("POST", "/api/services/request") };
  await guide.getByRole("tab", { name: "Tool calling" }).click();
  await guide.getByRole("button", { name: "Bring me some water", exact: true }).click();
  await expect(guide).toBeHidden();
  const box = messageBox(page);
  await expect(box).toHaveValue("Bring me some water");
  await expect(box).toBeFocused();
  await page.waitForTimeout(800);
  expect(calls.count("POST", "/api/assistant/message")).toBe(before.messages);
  expect(calls.count("POST", "/api/services/request")).toBe(before.services);
  await expect(conversation(page)).not.toContainText("Bring me some water");

  // Not repeated on a reload; the header button still opens it.
  await page.reload();
  await expectPath(page, "/assistant");
  await expect(guideButton(page)).toBeVisible();
  await page.waitForTimeout(800);
  await expect(guide).toBeHidden();
  await guideButton(page).click();
  await expect(guide).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(guide).toBeHidden();
});

test("first visit with a cart: chosen during the kitchen review it waits as a draft, and the guest sends it", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: [{ name: "Masala Dosa", quantity: 1 }] });
  const log = await reviewWithAaru(page);
  const guide = guideDialog(page);
  await expect(guide).toBeVisible();

  // An order change from the guide is only text until the guest sends it.
  await chooseExample(page, "Tool calling", "Add two idlis");
  const box = messageBox(page);
  await expect(box).toHaveValue("Add two idlis");
  await expect(box).toBeFocused();
  const ready = orderCard(log, "Ready to place your order?");
  await expect(ready).toBeVisible();
  await expect(ready).not.toContainText("Idli");
  expect(calls.count("POST", "/api/assistant/message")).toBe(0);

  // Swapped for a read-only question, then sent by the guest.
  await box.fill("");
  await chooseExample(page, "Tool calling", "Where is my order?");
  await expect(box).toHaveValue("Where is my order?");
  const send = page.getByRole("button", { name: "Send message" });
  await expect(send).toBeEnabled();
  const answered = page.waitForResponse((response) => response.url().endsWith("/api/assistant/message") && response.request().method() === "POST");
  await send.click();
  expect((await answered).status()).toBe(200);
  await expect(log.getByText("Where is my order?", { exact: true })).toBeVisible();
  await expect(box).toHaveValue("");
  expect(calls.bodies<{ message?: string }>("POST", "/api/assistant/message").map((body) => body.message)).toEqual(["Where is my order?"]);
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);
});

interface TurnAnswer {
  turnId: string;
  route: string;
  reply: { text: string };
}

/** Sends what is in the message box with Enter and returns the server's answer. */
async function sendBox(page: Page): Promise<TurnAnswer> {
  const answered = page.waitForResponse((response) => response.url().endsWith("/api/assistant/message") && response.request().method() === "POST");
  await messageBox(page).press("Enter");
  const response = await answered;
  expect(response.status()).toBe(200);
  return (await response.json()) as TurnAnswer;
}

/** The tools the backend recorded for one assistant turn. */
async function toolsOfTurn(page: Page, turnId: string): Promise<string[]> {
  const { body } = await api<{ runs: { correlation: { turnId: string | null }; metrics: { tools: string[] } }[] }>(page, "GET", "/api/workflow/runs");
  const run = body.runs.find((candidate) => candidate.correlation.turnId === turnId);
  expect(run, `a recorded run for turn ${turnId}`).toBeTruthy();
  return run!.metrics.tools;
}

test("the weather examples, sent by the guest, call the weather tool and say where the weather came from", async ({ page }) => {
  const calls = trackApi(page);
  await openWelcome(page);
  await seatParty(page, 3, 2);
  await exploreMenu(page);
  await askAaru(page);
  const guide = guideDialog(page);
  await expect(guide).toBeVisible();
  const log = conversation(page);
  const box = messageBox(page);

  // Current conditions: the weather tool alone, labelled with its source. The isolated
  // backend uses scripted demo weather (sunny) and never reaches Open-Meteo, so the
  // reply must not claim a live reading.
  await chooseExample(page, "Tool calling", "What's the weather like?");
  await expect(box).toHaveValue("What's the weather like?");
  await expect(box).toBeFocused();
  expect(calls.count("POST", "/api/assistant/message")).toBe(0);
  const asked = await sendBox(page);
  expect(asked.reply.text).toBe("The weather is sunny (scripted demo weather).");
  expect(await toolsOfTurn(page, asked.turnId)).toContain("weather");
  await expect(log.getByText("What's the weather like?", { exact: true })).toBeVisible();
  await expect(log.getByText("The weather is sunny (scripted demo weather).")).toBeVisible();
  await expect(log).not.toContainText("Open-Meteo");

  // "This weather": the weather tool beside the kitchen, then suggestions that name the
  // source. Nothing is added to the order by itself.
  await chooseExample(page, "Tool calling", "Suggest something for this weather");
  await expect(box).toHaveValue("Suggest something for this weather");
  const suggested = await sendBox(page);
  expect(suggested.reply.text).toContain("The weather is sunny (scripted demo weather).");
  expect(await toolsOfTurn(page, suggested.turnId)).toEqual(expect.arrayContaining(["weather", "kitchen"]));
  await expect(log.getByText("Suggest something for this weather", { exact: true })).toBeVisible();
  await expect(log.getByText(/The weather is sunny \(scripted demo weather\)\./).last()).toBeVisible();
  await expect(log).not.toContainText("Open-Meteo");
  await expect(page.getByRole("region", { name: "Your order" })).toHaveCount(0);
  const draft = await api<{ lines: unknown[] }>(page, "GET", "/api/assistant/draft");
  expect(draft.body.lines).toEqual([]);

  // A named condition is used as stated: no weather reading.
  await chooseExample(page, "Tool calling", "Suggest something for rainy weather");
  const rainy = await sendBox(page);
  expect(rainy.reply.text).toContain("For rainy weather, as you asked.");
  expect(await toolsOfTurn(page, rainy.turnId)).not.toContain("weather");

  expect(calls.bodies<{ message?: string }>("POST", "/api/assistant/message").map((body) => body.message)).toEqual([
    "What's the weather like?",
    "Suggest something for this weather",
    "Suggest something for rainy weather",
  ]);
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);
});

test("once per visit against the real backend: an old browser-wide marker is ignored, and a new visit shows it again", async ({ page }) => {
  await page.addInitScript((key) => window.localStorage.setItem(key, "seen"), LEGACY_GUIDE_KEY);
  await liveOrder(page, { dishes: [{ name: "Masala Dosa", quantity: 1 }] });
  await page.waitForTimeout(500);
  expect(await storedGuideSeen(page)).toBe(false);
  await reviewWithAaru(page);
  const guide = guideDialog(page);
  await expect(guide).toBeVisible();
  await expect.poll(() => storedGuideSeen(page)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(guide).toBeHidden();

  // Same visit: a reload and Back/Forward do not repeat it.
  await page.reload();
  await expectPath(page, "/assistant");
  await expect(guideButton(page)).toBeVisible();
  await page.waitForTimeout(800);
  await expect(guide).toBeHidden();
  await page.goBack();
  await page.goForward();
  await expectPath(page, "/assistant");
  await page.waitForTimeout(800);
  await expect(guide).toBeHidden();

  // A new visit (fresh backend session): chat first this time, and the guide opens once more.
  await page.goto("/");
  await page.getByRole("button", { name: "Start a new visit" }).click();
  await page.getByRole("alertdialog", { name: "Start a new visit?" }).getByRole("button", { name: "Start over" }).click();
  await expect.poll(() => storedGuideSeen(page)).toBe(false);
  await seatParty(page, 2, 2);
  await exploreMenu(page);
  await askAaru(page);
  await expect(guide).toBeVisible();
  await expect.poll(() => storedGuideSeen(page)).toBe(true);
});

test.describe("with motion", () => {
  test.use({ reducedMotion: "no-preference" });

  test("chat first: the automatic guide is one dialog with one entrance, after the page transition", async ({ page }) => {
    const motion = await recordGuideMotion(page);
    await openWelcome(page);
    await seatParty(page, 3, 2);
    await exploreMenu(page);
    await askAaru(page);
    const record = await motion.settled();
    expect(entranceProblems(record)).toEqual([]);
    await expect(guideDialog(page)).toBeVisible();
    await expect.poll(() => storedGuideSeen(page)).toBe(true);
  });

  test("with a cart during the live kitchen review: one dialog with one entrance", async ({ page }) => {
    const motion = await recordGuideMotion(page);
    await liveOrder(page, { dishes: [{ name: "Masala Dosa", quantity: 1 }] });
    await reviewWithAaru(page);
    const record = await motion.settled();
    expect(entranceProblems(record)).toEqual([]);
    await expect(guideDialog(page)).toBeVisible();
  });
});
