import type { Page } from "@playwright/test";
import { expect, markReturningGuest, test } from "../e2e/support/fixtures";
import { conversation, expectMenuPage, expectPath, expectTotal, exploreMenu, openWelcome, orderCard, orderPanel, seatParty } from "../e2e/support/journey";
import { api, confirmButton, currentSession, dropAnswerOnce, expectLiveBuild, testKey, trackApi } from "./support/live";

/**
 * Dietary restrictions in the live chat against the real backend (model off):
 * a suggestion made before an allergy is refused by the server, fresh
 * suggestions leave the allergen out, conflicting requests ask instead of
 * guessing, and the visit survives reloads and direct navigation. The kitchen
 * then reviews the chat-built order from this session's real stock.
 */

const AI_OFF = "The AI model is off in this demo, so I'm answering with Baratie's built-in rules.";
const ALLERGY_NOTED = "I've noted your allergy to tree nuts for this visit.";
const STALE = "Those suggestions were made before you told me about your allergy to tree nuts";
const CONFLICT = "You asked for vegetarian and non-vegetarian food at the same time. Which would you like me to suggest?";

interface Turn {
  status: string;
  route: string;
  reply: { text: string };
  operations: Record<string, string>;
  recommendation: { choices: { lines: { foodId: string; name: string }[] }[] } | null;
}

async function askAaru(page: Page) {
  await page.getByRole("button", { name: "Ask Aaru, the AI dining assistant" }).click();
  await expectPath(page, "/assistant");
}

function nextTurn(page: Page): Promise<Turn> {
  return page
    .waitForResponse((response) => response.url().endsWith("/api/assistant/message") && response.request().method() === "POST")
    .then(async (response) => {
      expect(response.status()).toBe(200);
      return (await response.json()) as Turn;
    });
}

/** Sends a message and waits for the real assistant's answer. */
async function chat(page: Page, text: string): Promise<Turn> {
  const answered = nextTurn(page);
  const box = page.getByRole("textbox", { name: "Message Aaru" });
  await box.fill(text);
  await box.press("Enter");
  return answered;
}

const suggested = (turn: Turn) => (turn.recommendation?.choices ?? []).flatMap((choice) => choice.lines.map((line) => line.foodId));

function orderBar(page: Page) {
  return page.getByRole("region", { name: "Your order" });
}

/** The server's draft for this visitor (read only). */
async function serverDraft(page: Page): Promise<Record<string, number>> {
  const { status, body } = await api<{ lines: { foodId: string; quantity: number }[] }>(page, "GET", "/api/assistant/draft");
  expect(status).toBe(200);
  return Object.fromEntries(body.lines.map((line) => [line.foodId, line.quantity]));
}

test("an allergy makes an old suggestion stale; fresh suggestions, a conflict, reloads and direct navigation, then the kitchen reviews the real order", async ({ page }) => {
  const calls = trackApi(page);
  await openWelcome(page);
  await expectLiveBuild(page);
  await seatParty(page, 3, 4);
  await expect.poll(async () => (await currentSession(page)).body).toMatchObject({ tableId: "T3", guestCount: 4 });
  await exploreMenu(page);
  await askAaru(page);
  const log = conversation(page);

  // Suggestions before the allergy include a cashew dessert. The model is off: rules answer.
  const first = await chat(page, "Suggest a dessert");
  expect(first.route).toBe("rules");
  expect(suggested(first)).toContain("payasam");
  await expect(log.getByText(AI_OFF).first()).toBeVisible();
  const oldPayasam = log.getByRole("button", { name: "Add Payasam to my order" });
  await expect(oldPayasam).toBeEnabled();

  const allergy = await chat(page, "I'm allergic to cashews.");
  expect(allergy.reply.text).toContain(ALLERGY_NOTED);
  expect(allergy.recommendation).toBeNull();
  await expect(log).toContainText(ALLERGY_NOTED);

  // The old button is still the newest suggestion in the browser, so it is sent; the server refuses it.
  await expect(oldPayasam).toBeEnabled();
  const refused = nextTurn(page);
  await oldPayasam.click();
  const stale = await refused;
  expect(stale.operations.draft).toBe("rejected");
  expect(stale.reply.text).toContain(STALE);
  await expect(log).toContainText(STALE);
  expect(await serverDraft(page)).toEqual({});
  await expect(orderBar(page)).toHaveCount(0);
  // The refused card says so; nothing is shown as added.
  await expect(log.getByRole("status").filter({ hasText: "Not added to your order" })).toHaveCount(1);
  await expect(log.getByText("Added to your order", { exact: true })).toHaveCount(0);

  // Fresh suggestions leave the allergen out.
  const fresh = await chat(page, "Suggest a dessert");
  expect(suggested(fresh).length).toBeGreaterThan(0);
  expect(suggested(fresh)).not.toContain("payasam");
  await expect(log.getByText(/I left out dishes whose menu descriptions name it, such as Payasam/)).toBeVisible();
  const added = nextTurn(page);
  await log.getByRole("button", { name: "Add Gulab Jamun to my order" }).last().click();
  expect((await added).operations.draft).toBe("completed");
  await expect(orderBar(page)).toContainText("1 item");
  await expect(log.getByText("Added to your order", { exact: true })).toHaveCount(1);

  // Conflicting constraints: a question, nothing looked up or changed.
  const conflict = await chat(page, "Suggest something vegetarian with chicken");
  expect(conflict.reply.text).toBe(CONFLICT);
  expect(conflict.recommendation).toBeNull();
  // An unclear message without the model: an honest clarification, not a guess.
  const unclear = await chat(page, "what?");
  expect(unclear.status).toBe("needs_clarification");
  expect(unclear.reply.text).toContain("AI assistant isn't available");

  // Serving units: three plates of idli are six idlis.
  await chat(page, "please add 3 idli");
  await expect(orderBar(page)).toContainText("4 items");
  expect(await serverDraft(page)).toEqual({ "gulab-jamun": 1, idli: 3 });

  // A reload in chat mode keeps the conversation and order, and reviews nothing.
  await page.reload();
  await expectPath(page, "/assistant");
  await expect(log).toContainText(ALLERGY_NOTED);
  await expect(log).toContainText(STALE);
  await expect(orderBar(page)).toContainText("4 items");

  // Direct navigation to the menu: server prices and pieces.
  await page.goto("/menu");
  await expectMenuPage(page);
  const cart = orderPanel(page);
  await expect(cart).toContainText("6 pcs");
  await expectTotal(cart, "₹140");
  // The allergy is remembered by the server after the reload: no cashew dessert is suggested.
  const again = await api<Turn>(page, "POST", "/api/assistant/message", { requestKey: testKey("dessert"), message: "Suggest a dessert" });
  expect(again.status).toBe(200);
  expect(suggested(again.body)).not.toContain("payasam");

  // Direct navigation back to the assistant, then the kitchen reviews the chat-built order.
  await page.goto("/assistant");
  await expect(log).toContainText(ALLERGY_NOTED);
  expect(calls.count("POST", "/api/orders/review")).toBe(0);
  await orderBar(page).getByRole("button", { name: "Check with the kitchen" }).click();
  await expect(log).toContainText("Let me check your order with the kitchen.");
  // This session's stock: five idlis are ready, the sixth is cooked fresh.
  const options = log.getByRole("group", { name: "Serving options" }).last();
  await options.getByRole("button", { name: /^Serve 5 now, 1 later/ }).click();
  const ready = orderCard(log, "Ready to place your order?");
  await expect(ready).toContainText("5 idlis now, 1 more in ~17 min");
  await expect(ready).toContainText("Gulab Jamun");
  await expect(ready).not.toContainText("Payasam");
  await expect(confirmButton(page)).toBeVisible();

  // A reload resumes the same review instead of starting another.
  await page.reload();
  await expect(orderCard(log, "Ready to place your order?")).toContainText("5 idlis now, 1 more in ~17 min");
  await expect(confirmButton(page)).toBeVisible();
  expect(calls.count("POST", "/api/orders/review")).toBe(1);
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);
});

test("a choice shows as added only once the server added it: no false success while pending, one request per tap, and a lost answer is retried with its key", async ({ page }) => {
  const calls = trackApi(page);
  await openWelcome(page);
  await seatParty(page, 3, 2);
  await exploreMenu(page);
  await askAaru(page);
  const log = conversation(page);
  const selections = () => calls.bodies<{ requestKey: string; action?: { type: string } }>("POST", "/api/assistant/message").filter((body) => body.action?.type === "select_choice");

  // Pending: the server's answer is held back. The card says it is being added, nothing claims it was.
  await chat(page, "Suggest a dessert");
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let held = false;
  await page.route("**/api/assistant/message", async (route) => {
    const body = route.request().postDataJSON() as { action?: { type: string } } | null;
    if (held || body?.action?.type !== "select_choice") return route.fallback();
    held = true;
    const response = await route.fetch();
    await gate;
    await route.fulfill({ response });
  });
  await log.getByRole("button", { name: "Add Gulab Jamun to my order" }).click();
  const adding = log.getByRole("button", { name: "Adding Gulab Jamun to my order" });
  await expect(adding).toBeDisabled();
  await expect(adding).toHaveAttribute("aria-busy", "true");
  await expect(log.getByRole("button", { name: "Add Ice Cream to my order" })).toBeDisabled();
  await expect(log.getByText("Added to your order", { exact: true })).toHaveCount(0);
  await expect(orderBar(page)).toHaveCount(0);
  expect(selections()).toHaveLength(1);
  release();
  await expect(log.getByText("Added to your order", { exact: true })).toHaveCount(1);
  await expect(orderBar(page)).toContainText("1 item");
  await page.unroute("**/api/assistant/message");

  // A lost answer: the server added the drink, the browser never heard. Not shown as added;
  // the other choices wait; Retry sends the same key and the stored answer settles it.
  const drinks = await chat(page, "Suggest a drink");
  const drink = drinks.recommendation!.choices[0].lines[0].name;
  const other = drinks.recommendation!.choices[1].lines[0].name;
  const lost = await dropAnswerOnce(page, "**/api/assistant/message");
  await log.getByRole("button", { name: `Add ${drink} to my order` }).click();
  expect(await lost.served).toMatchObject({ operations: { draft: "completed" } });
  await expect(log.getByRole("status").filter({ hasText: "Not added yet: we didn't hear back." })).toBeVisible();
  await expect(log.getByText("Added to your order", { exact: true })).toHaveCount(1);
  await expect(log.getByRole("button", { name: `Add ${other} to my order` })).toBeDisabled();
  await expect(orderBar(page)).toContainText("1 item");
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(log.getByText("Added to your order", { exact: true })).toHaveCount(2);
  await expect(orderBar(page)).toContainText("2 items");
  const [, first, again] = selections();
  expect(again.requestKey).toBe(first.requestKey);
  expect(selections()).toHaveLength(3);
  expect(Object.values(await serverDraft(page)).reduce((sum, n) => sum + n, 0)).toBe(2);
});

test("two visitors at Table 3 keep separate sessions, allergies and suggestions", async ({ page, browser }) => {
  await openWelcome(page);
  await seatParty(page, 3, 4);
  await exploreMenu(page);
  await askAaru(page);
  await chat(page, "I'm allergic to cashews.");

  const other = await browser.newContext();
  await markReturningGuest(other);
  try {
    const visitor = await other.newPage();
    await openWelcome(visitor);
    await seatParty(visitor, 3, 4);
    await exploreMenu(visitor);
    await askAaru(visitor);
    const theirs = await chat(visitor, "Suggest a dessert");
    // The first visitor's allergy is not theirs.
    expect(suggested(theirs)).toContain("payasam");
    await expect(conversation(visitor)).not.toContainText(ALLERGY_NOTED);

    const mine = await chat(page, "Suggest a dessert");
    expect(suggested(mine)).not.toContain("payasam");

    const [a, b] = [(await currentSession(page)).body, (await currentSession(visitor)).body];
    expect(a).toMatchObject({ tableId: "T3", guestCount: 4 });
    expect(b).toMatchObject({ tableId: "T3", guestCount: 4 });
    expect(a.sessionId).not.toBe(b.sessionId);
  } finally {
    await other.close();
  }
});
