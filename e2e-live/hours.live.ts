import type { Page } from "@playwright/test";
import { expect, test } from "../e2e/support/fixtures";
import { addDish, conversation, dishCard, exploreMenu, openWelcome, orderCard, orderPanel, reviewButton, seatParty } from "../e2e/support/journey";
import { hoursStatus, ist, returnToPage, serveAt, setServiceClock, withServiceClock } from "./support/hours";
import { confirmButton, liveOrder, trackApi } from "./support/live";

/**
 * Service hours against the real backend, on Baratie's real schedule at fixed
 * restaurant times set on the isolated backend's test clock (never the machine's
 * clock): the tab icon, the current menu and the four menus of the day, open and
 * closed kitchens, a service changing while the guest is on the page, chat with
 * dishes that are not served now, a confirmation refused across a boundary, and
 * questions Aaru answers from the clock and the stored facts.
 */

withServiceClock(ist("14:30"));

async function askAaru(page: Page) {
  await page.getByRole("button", { name: "Ask Aaru, the AI dining assistant" }).click();
  await expect(page).toHaveURL((url) => url.pathname === "/assistant");
}

async function chat(page: Page, text: string) {
  const answered = page.waitForResponse((response) => response.url().endsWith("/api/assistant/message") && response.request().method() === "POST");
  const box = page.getByRole("textbox", { name: "Message Aaru" });
  await box.fill(text);
  await box.press("Enter");
  const response = await answered;
  expect(response.status()).toBe(200);
  return (await response.json()) as {
    reply: { text: string; citations: { id: string; label: string }[] };
    recommendation: { choices: unknown[] } | null;
    service: { period: string | null; phase: string } | null;
    execution: { steps: { name: string; kind: string; detail: string }[] };
  };
}

async function seatedMenu(page: Page) {
  await openWelcome(page);
  await seatParty(page, 3, 2);
  await exploreMenu(page);
}

const addButton = (page: Page, name: string) => dishCard(page, name).getByRole("button", { name: `Add ${name} to order`, exact: true });

test("the browser tab shows Baratie's own vector icon, set in the head only", async ({ page }) => {
  await page.goto("/");
  const icons = page.locator('head link[rel="icon"]');
  await expect(icons).toHaveCount(2);
  const hrefs = await icons.evaluateAll((links) => links.map((link) => [link.getAttribute("href"), link.getAttribute("type"), link.getAttribute("sizes")]));
  const ico = hrefs.find(([href]) => href?.startsWith("/favicon.ico"))!;
  const vector = hrefs.find(([href]) => href?.startsWith("/icon.svg"))!;
  expect([ico[1], vector[1], vector[2]]).toEqual(["image/x-icon", "image/svg+xml", "any"]);
  const svg = await page.request.get(vector[0]!);
  expect(svg.headers()["content-type"]).toContain("image/svg+xml");
  const text = await svg.text();
  expect(text).toContain("#E64A35");
  expect(text).not.toMatch(/<image|<script|href=/);
  // The fallback is Baratie's icon drawn at 16, 32 and 48 px, not Next's default favicon.
  const body = await (await page.request.get(ico[0]!)).body();
  expect([body.readUInt16LE(2), body.readUInt16LE(4), body[6], body[22], body[38]]).toEqual([1, 3, 16, 32, 48]);
  // Nothing new in the page itself: no element refers to the icon files.
  await expect(page.locator('body [src*="icon.svg"], body [href*="icon.svg"], body [src*="favicon"], body [href*="favicon"]')).toHaveCount(0);
});

test("open: the afternoon menu and IST time, dishes of other menus marked and not addable, and all four menus to browse", async ({ page }) => {
  await seatedMenu(page);
  const status = hoursStatus(page);
  await expect(status).toHaveAttribute("data-period", "afternoon");
  await expect(status).toContainText(/Afternoon menu · 2:3\d PM IST/);
  await expect(status).toContainText("Served until 4:00 PM · open 24 hours");

  await expect(dishCard(page, "Ven Pongal")).toContainText("Not served now · from 7:00 AM tomorrow");
  await expect(addButton(page, "Ven Pongal")).toHaveCount(0);
  await expect(dishCard(page, "Ven Pongal")).toHaveAttribute("data-served-now", "false");
  await expect(dishCard(page, "Chicken Biryani")).toHaveAttribute("data-served-now", "true");
  await addDish(page, { name: "Chicken Biryani", quantity: 1 });

  const menus = page.getByRole("group", { name: "Menus of the day" });
  await expect(menus.getByRole("button")).toHaveText([
    /All dishes/,
    /Morning.*7:00 AM – 11:00 AM/,
    /Afternoon.*Now/,
    /Evening/,
    /^Night.*7:00 PM – 10:30 PM$/,
    /Overnight.*10:30 PM – 7:00 AM.*Demo/,
  ]);
  await menus.getByRole("button", { name: /^Night menu/ }).click();
  await expect(menus.getByRole("button", { name: /^Night menu/ })).toHaveAttribute("aria-pressed", "true");
  await expect(menus.getByRole("button", { name: "All dishes" })).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByTestId("meal-window-note")).toHaveText(/Night menu · Starts 7:00 PM today · you can browse it now and order once it starts/);
  await expect(page.getByText(/^\d+ dishes on the night menu$/)).toBeVisible();
  // On the night menu and also on the evening one, so it is next served at 4:00 PM.
  await expect(dishCard(page, "Parotta")).toContainText("Not served now · from 4:00 PM today");
  await expect(dishCard(page, "Veg Meals")).toHaveCount(0); // lunch only
  await menus.getByRole("button", { name: /^Morning menu/ }).click();
  await expect(dishCard(page, "Ven Pongal")).toBeVisible();
  await expect(dishCard(page, "Chicken Biryani")).toHaveCount(0);
  await menus.getByRole("button", { name: "All dishes" }).click();
  await expect(page.getByText("36 dishes on the menu")).toBeVisible();
});

test("the service changes while the guest is on the page: the boundary refresh and a return mark the dish, the cart blocks review until it is removed", async ({ page }) => {
  await serveAt(ist("10:59:56"));
  await seatedMenu(page);
  await addDish(page, { name: "Ven Pongal", quantity: 1 });
  await addDish(page, { name: "Idli", quantity: 1 });
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");

  // The server's clock passes 11:00 AM; the app asks again at the boundary it was told.
  await serveAt(ist("11:00:05"));
  await expect(hoursStatus(page)).toHaveAttribute("data-period", "afternoon", { timeout: 15_000 });
  const panel = orderPanel(page);
  await expect(panel.getByTestId("cart-not-served")).toContainText("Not served now: it's on the morning menu (7:00 AM to 11:00 AM), next from 7:00 AM tomorrow.");
  await expect(panel).toContainText("Remove the dish that isn't served now to continue.");
  await expect(reviewButton(page)).toHaveAttribute("aria-disabled", "true");
  // A serving can be taken away, never added.
  await expect(panel.getByRole("button", { name: "Increase Ven Pongal" })).toBeDisabled();
  await panel.getByRole("button", { name: "Remove Ven Pongal from order" }).click();
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");

  // Coming back to the page reads the clock again (here: the overnight demo hours began).
  await serveAt(ist("22:45"));
  await returnToPage(page);
  await expect(hoursStatus(page)).toHaveAttribute("data-period", "overnight");
  await expect(hoursStatus(page)).toContainText(/Overnight menu \(demo hours\) · 10:4\d PM IST/);
  await expect(hoursStatus(page)).toContainText("Night dishes, served until 7:00 AM tomorrow · open 24 hours");
  await expect(panel).not.toContainText("isn't taking orders");
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");
});

test("closed (test-only day schedule without overnight hours): every dish shows when it is served next, and chat still answers from the server's clock", async ({ page }) => {
  await setServiceClock({ schedule: "day_only", at: ist("23:30") });
  await seatedMenu(page);
  await expect(hoursStatus(page)).toHaveAttribute("data-phase", "closed");
  await expect(hoursStatus(page)).toContainText("Kitchen closed · 11:30 PM IST");
  await expect(hoursStatus(page)).toContainText("Orders start again at 7:00 AM tomorrow.");
  await expect(dishCard(page, "Idli")).toContainText("Kitchen closed · from 7:00 AM tomorrow");
  await expect(addButton(page, "Idli")).toHaveCount(0);
  // The menus of the day can still be browsed after closing.
  await page.getByRole("group", { name: "Menus of the day" }).getByRole("button", { name: /^Morning menu/ }).click();
  await expect(page.getByTestId("meal-window-note")).toContainText("Starts 7:00 AM tomorrow");

  await askAaru(page);
  const answer = await chat(page, "What time is it?");
  expect(answer.reply.text).toMatch(/^It's 11:30 PM on Wednesday 30 December at Baratie \(India Standard Time\)\./);
  expect(answer.service?.phase).toBe("closed");
  expect(answer.execution.steps.filter((step) => step.kind === "tool").map((step) => step.name)).toEqual(["clock"]);
  await expect(conversation(page)).toContainText("Baratie is closed now");
  await expect(hoursStatus(page)).toHaveAttribute("data-phase", "closed");
});

test("chat with a dish that is not served now: Aaru answers without it, says so, and it stays in the order to remove", async ({ page }) => {
  await serveAt(ist("10:58"));
  const calls = trackApi(page);
  await seatedMenu(page);
  await addDish(page, { name: "Ven Pongal", quantity: 2 });
  await addDish(page, { name: "Idli", quantity: 1 });
  await serveAt(ist("14:30"));
  await returnToPage(page);
  await askAaru(page);

  const answer = await chat(page, "What can I order now?");
  expect(answer.service?.period).toBe("afternoon");
  const synced = calls.bodies<{ items: { foodId: string }[] }>("PUT", "/api/assistant/draft").at(-1)!;
  expect(synced.items.map((item) => item.foodId)).toEqual(["idli"]);
  await expect(conversation(page)).toContainText("Ven Pongal (on the morning menu (7:00 AM to 11:00 AM), next from 7:00 AM tomorrow) isn't served right now, so I left it out of this answer.");
  await expect(page.getByRole("region", { name: "Your order" })).toContainText("3 items");

  // Questions about the restaurant and its menus come from the stored facts and the clock.
  const specials = await chat(page, "What are your special dishes?");
  expect(specials.reply.citations.map((citation) => citation.id)).toContain("restaurant_history#special-dishes");
  await expect(conversation(page)).toContainText("signature dishes");
  const story = await chat(page, "How did Baratie begin?");
  expect(story.reply.text).toContain("tiffin stall");
  const night = await chat(page, "What's on the night menu?");
  expect(night.reply.text).toContain("From the night menu (7:00 PM to 10:30 PM):");
  expect(night.reply.text).not.toContain("Ven Pongal");
});

test("a later meal: Aaru lists that menu with its start time and offers nothing from the menu served now", async ({ page }) => {
  await serveAt(ist("09:00"));
  await seatedMenu(page);
  await askAaru(page);
  const answer = await chat(page, "Suggest something for dinner");
  expect(answer.recommendation).toBeNull();
  expect(answer.reply.text).toMatch(/^I suggest dishes only from the morning menu, and the night menu starts at 7:00 PM today/);
  const listed = answer.reply.text.split("\n").filter((line) => line.includes(": ₹"));
  expect(listed.length).toBeGreaterThan(0);
  for (const morningOnly of ["Ven Pongal", "Poori Masala"]) expect(answer.reply.text).not.toContain(morningOnly);
  await expect(conversation(page).getByText("Suggestions · one serving each")).toHaveCount(0);
});

test("a confirmation sent after the dish's service ended is refused: nothing is placed and the dish must be replaced or removed", async ({ page }) => {
  await serveAt(ist("10:57"));
  await liveOrder(page, { dishes: [{ name: "Ven Pongal", quantity: 1 }, { name: "Filter Coffee", quantity: 1 }] });
  await reviewButton(page).click();
  const log = conversation(page);
  await expect(confirmButton(page)).toBeVisible();

  await serveAt(ist("11:01"));
  const confirmed = page.waitForResponse((response) => response.url().endsWith("/api/orders/confirm"));
  await confirmButton(page).click();
  const response = await confirmed;
  expect(response.status()).toBe(409);
  expect(((await response.json()) as { error: { details: { type: string }[] } }).error.details[0].type).toBe("service_hours_changed");
  await expect(log).toContainText("The menu changed for the next part of the day before this reached the kitchen, so nothing was placed.");
  await expect(log).toContainText("Sorry, Ven Pongal isn't served at this time of day. It's on the morning menu (7:00 AM to 11:00 AM) and is next served from 7:00 AM tomorrow.");
  await expect(log).toContainText("On the morning menu (7:00 AM to 11:00 AM) · next from 7:00 AM tomorrow");
  await expect(orderCard(log, "Order Confirmed!")).toHaveCount(0);
  await expect(hoursStatus(page)).toHaveAttribute("data-period", "afternoon");
});

// --- Overnight demo hours: 10:30 PM to 7:00 AM, exactly the night menu ---------------------

const soundControls = (page: Page) => page.getByRole("button", { name: /sound/i });

test("overnight: the demo hours are shown, a night dish is ordered and confirmed, a breakfast dish waits for the morning", async ({ page }) => {
  await serveAt(ist("23:30"));
  await seatedMenu(page);
  const status = hoursStatus(page);
  await expect(status).toHaveAttribute("data-period", "overnight");
  await expect(status).toHaveAttribute("data-phase", "ordering");
  await expect(status).toContainText(/Overnight menu \(demo hours\) · 11:3\d PM IST/);
  await expect(status).toContainText("Night dishes, served until 7:00 AM tomorrow · open 24 hours");
  await expect(page.getByText(/Kitchen closed|isn't taking orders/)).toHaveCount(0);
  const menus = page.getByRole("group", { name: "Menus of the day" });
  await expect(menus.getByRole("button", { name: "Overnight menu, 10:30 PM – 7:00 AM, demo hours, being served now" })).toBeVisible();

  await expect(dishCard(page, "Ven Pongal")).toContainText("Not served now · from 7:00 AM tomorrow");
  await expect(addButton(page, "Ven Pongal")).toHaveCount(0);
  await expect(dishCard(page, "Veg Meals")).toContainText("Not served now · from 11:00 AM tomorrow");
  await addDish(page, { name: "Chicken Biryani", quantity: 1 });
  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  await reviewButton(page).click();
  const log = conversation(page);
  await expect(confirmButton(page)).toBeVisible();
  const confirmed = page.waitForResponse((response) => response.url().endsWith("/api/orders/confirm"));
  await confirmButton(page).click();
  expect((await confirmed).status()).toBe(201);
  await expect(orderCard(log, "Order Confirmed!")).toBeVisible();
});

test("night to overnight: an order reviewed at 10:29 PM is confirmed after 10:30 PM, its dishes still served", async ({ page }) => {
  await serveAt(ist("22:29:50"));
  await liveOrder(page, { dishes: [{ name: "Chicken Biryani", quantity: 1 }, { name: "Parotta", quantity: 1 }] });
  await expect(hoursStatus(page)).toHaveAttribute("data-period", "night");
  await reviewButton(page).click();
  await expect(confirmButton(page)).toBeVisible();

  await serveAt(ist("22:30:10"));
  await returnToPage(page);
  await expect(hoursStatus(page)).toHaveAttribute("data-period", "overnight");
  const confirmed = page.waitForResponse((response) => response.url().endsWith("/api/orders/confirm"));
  await confirmButton(page).click();
  expect((await confirmed).status()).toBe(201);
  await expect(orderCard(conversation(page), "Order Confirmed!")).toBeVisible();
  await expect(conversation(page)).not.toContainText("nothing was placed");
});

test("overnight chat: Aaru names the demo hours from the server's clock and lists the night menu as served now", async ({ page }) => {
  await serveAt(ist("01:15", 31));
  await seatedMenu(page);
  await askAaru(page);
  await expect(hoursStatus(page)).toContainText("Night dishes, served until 7:00 AM · open 24 hours");
  const now = await chat(page, "What time is it?");
  expect(now.reply.text).toMatch(/^It's 1:15 AM on Thursday 31 December at Baratie \(India Standard Time\)\. The overnight menu \(demo hours/);
  expect(now.service?.period).toBe("overnight");
  const menu = await chat(page, "What's on the overnight menu?");
  expect(menu.reply.text).toContain("From the overnight menu (10:30 PM to 7:00 AM):");
  // Night dishes are served now (the first listed), and nothing from other menus is listed.
  expect(menu.reply.text).toContain("Idli (veg, plate of 2): ₹30, available now.");
  expect(menu.reply.text).not.toContain("not served now");
  expect(menu.reply.text).not.toContain("Ven Pongal");
  const breakfast = await chat(page, "When is pongal served?");
  expect(breakfast.reply.text).toContain("Next served from 7:00 AM today.");
  await expect(conversation(page)).not.toContainText("Baratie is closed");
});

test("no sound controls in any header", async ({ page }) => {
  await openWelcome(page);
  await expect(soundControls(page)).toHaveCount(0);
  await seatParty(page, 3, 2);
  await exploreMenu(page);
  await expect(soundControls(page)).toHaveCount(0);
  await addDish(page, { name: "Idli", quantity: 1 });
  await askAaru(page);
  await expect(page.getByRole("textbox", { name: "Message Aaru" })).toBeVisible();
  await expect(soundControls(page)).toHaveCount(0);
  await page.goto("/credits");
  await expect(soundControls(page)).toHaveCount(0);
});
