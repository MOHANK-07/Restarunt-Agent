import type { Page } from "@playwright/test";
import { expect, test } from "../e2e/support/fixtures";
import { conversation, expectMenuPage, expectPath, exploreMenu, openWelcome, orderCard, seatParty } from "../e2e/support/journey";
import { expectLiveBuild, kitchenNote, liveOrder, trackApi } from "./support/live";

const AI_OFF = "The AI model is off in this demo, so I'm answering with Baratie's built-in rules.";

async function askAaru(page: Page) {
  await page.getByRole("button", { name: "Ask Aaru, the AI dining assistant" }).click();
  await expectPath(page, "/assistant");
}

/** Sends a message and waits for the real assistant's answer. */
async function chat(page: Page, text: string) {
  const answered = page.waitForResponse((response) => response.url().endsWith("/api/assistant/message") && response.request().method() === "POST");
  const box = page.getByRole("textbox", { name: "Message Aaru" });
  await box.fill(text);
  await box.press("Enter");
  const response = await answered;
  expect(response.status()).toBe(200);
  return (await response.json()) as { reply: { text: string }; route: string };
}

function orderBar(page: Page) {
  return page.getByRole("region", { name: "Your order" });
}

test("Aaru before the first dish: real recommendations, a suggested action and table service", async ({ page }) => {
  const calls = trackApi(page);
  await openWelcome(page);
  await seatParty(page, 3, 2);
  await exploreMenu(page);
  await askAaru(page);
  await expect(page.getByRole("heading", { name: "Hi, I'm Aaru!" })).toBeVisible();
  await expectLiveBuild(page);
  // Opened to chat: nothing is reviewed, and only live suggestions are offered.
  expect(calls.count("POST", "/api/orders/review")).toBe(0);
  await expect(page.getByRole("button", { name: "Can you make it less spicy?" })).toHaveCount(0);

  const recommended = await chat(page, "Recommend something spicy and non-vegetarian under ₹300");
  expect(recommended.route).toBe("rules");
  const log = conversation(page);
  await expect(log.getByText("Suggestions · one serving each")).toBeVisible();
  await expect(log.getByText(AI_OFF)).toBeVisible();
  const add = log.getByRole("button", { name: /^Add .+ to my order$/ }).first();
  const dish = ((await add.getAttribute("aria-label")) ?? "").replace(/^Add (.+) to my order$/, "$1");
  await add.click();
  await expect(log).toContainText("I added suggestion 1 to your draft, one serving each.");
  await expect(orderBar(page)).toContainText("1 item");
  const select = calls.bodies<{ action: { type: string } }>("POST", "/api/assistant/message").at(-1)!;
  expect(select.action.type).toBe("select_choice");

  // A question changes nothing; the change is offered as a button that sends it.
  await chat(page, "should I add idli?");
  const suggestion = log.getByRole("button", { name: "Add 1 serving of Idli" });
  await expect(suggestion).toBeVisible();
  await expect(orderBar(page)).toContainText("1 item");
  await suggestion.click();
  await expect(orderBar(page)).toContainText("2 items");
  await expect(suggestion).toBeDisabled();

  // Table service: recorded by the server, simulated, no AI message.
  const service = page.getByRole("group", { name: "Table service" });
  await service.getByRole("button", { name: "Water" }).click();
  await expect(log.getByText("Water requested for Table 3")).toBeVisible();
  await expect(log.getByText(/Simulated in this demo: no staff member is notified/).first()).toBeVisible();
  await service.getByRole("button", { name: /^Water/ }).click();
  await expect(log.getByText("Water was already requested for Table 3")).toBeVisible();
  const services = calls.bodies<{ requestKey: string; request: string }>("POST", "/api/services/request");
  expect(services.map((body) => body.request)).toEqual(["water", "water"]);
  expect(services[0].requestKey).not.toBe(services[1].requestKey);
  expect(dish.length).toBeGreaterThan(0);
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);
});

test("chat edits work on the order the guest sees, keep the kitchen note, and the result can be reviewed", async ({ page }) => {
  const calls = trackApi(page);
  await liveOrder(page, { dishes: [{ name: "Masala Dosa", quantity: 1 }] });
  await kitchenNote(page).fill("Mild, please");
  await askAaru(page);

  await chat(page, "please add 2 idli");
  const log = conversation(page);
  await expect(log).toContainText("I updated your draft.");
  await expect(orderBar(page)).toContainText("3 items");
  // The server's draft was made the cart (and note) first.
  expect(calls.bodies("PUT", "/api/assistant/draft")[0]).toMatchObject({
    items: [{ foodId: "masala-dosa", quantity: 1 }],
    specialInstructions: "Mild, please",
  });

  // A change on the menu, then a chat edit of a dish the server only knows from the sync.
  await page.getByRole("link", { name: "Back to menu" }).first().click();
  await expectMenuPage(page);
  await page.getByRole("article", { name: "Filter Coffee", exact: true }).getByRole("button", { name: "Add Filter Coffee to order", exact: true }).click();
  await askAaru(page);
  const removed = await chat(page, "remove the masala dosa");
  expect(removed.reply.text).toContain("I updated your draft.");
  await expect(orderBar(page)).toContainText("3 items");
  expect(calls.bodies("PUT", "/api/assistant/draft").at(-1)).toMatchObject({
    items: expect.arrayContaining([{ foodId: "filter-coffee", quantity: 1 }, { foodId: "idli", quantity: 2 }, { foodId: "masala-dosa", quantity: 1 }]),
  });

  // Review the resulting order: the conversation stays, nothing is placed by itself.
  await orderBar(page).getByRole("button", { name: "Check with the kitchen" }).click();
  await expect(log).toContainText("Let me check your order with the kitchen.");
  const ready = orderCard(log, "Ready to place your order?");
  await expect(ready).toContainText("Idli");
  await expect(ready).toContainText("Filter Coffee");
  await expect(ready).not.toContainText("Masala Dosa");
  await expect(ready).toContainText("Mild, please");
  await expect(log).toContainText("please add 2 idli");
  expect(calls.count("POST", "/api/orders/confirm")).toBe(0);
});
