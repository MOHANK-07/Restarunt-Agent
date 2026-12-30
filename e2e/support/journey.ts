import { expect, type Locator, type Page } from "@playwright/test";

/**
 * Shared steps for the dine-in journeys.
 *
 * Locators go through roles where possible. With Cache Components, pages you
 * navigated away from stay in the DOM but hidden; `getByRole` skips hidden
 * elements, and the few CSS/text locators below filter for visibility.
 */

export type KitchenScenario = "auto" | "available" | "partial" | "sold_out" | "busy" | "error";

export interface Dish {
  name: string;
  quantity: number;
}

/** 2 × Masala Dosa (₹140) + 2 × Medu Vada (₹40) + 1 × Filter Coffee (₹25). */
export const STANDARD_ORDER: readonly Dish[] = [
  { name: "Masala Dosa", quantity: 2 },
  { name: "Medu Vada", quantity: 2 },
  { name: "Filter Coffee", quantity: 1 },
];
export const STANDARD_TOTAL = "₹205";

export async function expectPath(page: Page, pathname: string) {
  await expect(page).toHaveURL((url) => url.pathname === pathname);
}

/** Opens the welcome page. A scenario is remembered by the mock kitchen for the rest of the tab session. */
export async function openWelcome(page: Page, scenario?: KitchenScenario) {
  await page.goto(scenario ? `/?kitchen=${scenario}` : "/");
  await expect(page.getByRole("heading", { level: 1, name: "Welcome to Baratie" })).toBeVisible();
  if (scenario) {
    // Later pages are reached by client navigation without the query, so wait
    // until the app has stored the scenario for this session.
    await expect
      .poll(() => page.evaluate(() => window.sessionStorage.getItem("baratie:kitchen-scenario")))
      .toBe(scenario);
  }
}

// ---------------------------------------------------------------------------
// Welcome: table and guests

/** Screen-reader status of the restaurant scene, e.g. "2 guests are seated at Table 3." */
export function seatingStatus(page: Page): Locator {
  return page.locator(".scene p[aria-live]").filter({ visible: true });
}

export function seatedText(table: number, guests: number): string {
  return `${guests} ${guests === 1 ? "guest is" : "guests are"} seated at Table ${table}.`;
}

export function guestOption(guests: number): string {
  return guests === 1 ? "1 Person" : `${guests} People`;
}

/** A table in the restaurant scene. */
export function sceneTable(page: Page, table: number): Locator {
  return page.getByRole("button", { name: `Table ${table}, seats up to 4`, exact: true });
}

export function guestSelect(page: Page): Locator {
  return page.getByRole("button", { name: /^Number of Guests/ });
}

export async function chooseGuests(page: Page, guests: number) {
  await guestSelect(page).click();
  await page.getByRole("option", { name: guestOption(guests), exact: true }).click();
}

/** Picks a table in the scene and a party size, then waits until everyone is seated. */
export async function seatParty(page: Page, table: number, guests: number) {
  await sceneTable(page, table).click();
  await chooseGuests(page, guests);
  await expect(seatingStatus(page)).toHaveText(seatedText(table, guests));
}

/** The welcome page's main action: "Explore Menu", or "Back to Menu" once dishes are in the order. */
export function menuButton(page: Page): Locator {
  return page.getByRole("button", { name: /^(Explore Menu|Back to Menu)$/ });
}

export async function expectMenuPage(page: Page) {
  await expectPath(page, "/menu");
  await expect(page.getByRole("heading", { level: 1, name: "What would you like to eat?" })).toBeVisible();
}

export async function exploreMenu(page: Page) {
  await menuButton(page).click();
  await expectMenuPage(page);
}

// ---------------------------------------------------------------------------
// Menu and order

export function dishCard(page: Page, name: string): Locator {
  return page.getByRole("article", { name, exact: true });
}

/** The − n + stepper on a dish card (only present once the dish is in the order). */
export function dishStepper(page: Page, name: string): Locator {
  return dishCard(page, name).getByRole("group", { name: `${name} quantity`, exact: true });
}

export async function addDish(page: Page, { name, quantity }: Dish) {
  await dishCard(page, name).getByRole("button", { name: `Add ${name} to order`, exact: true }).click();
  const stepper = dishStepper(page, name);
  for (let n = 2; n <= quantity; n++) {
    await stepper.getByRole("button", { name: `Increase ${name}`, exact: true }).click();
  }
  await expect(stepper).toHaveText(String(quantity));
}

export async function addDishes(page: Page, dishes: readonly Dish[]) {
  for (const dish of dishes) await addDish(page, dish);
}

/** Desktop order panel beside the menu. */
export function orderPanel(page: Page): Locator {
  return page.getByRole("complementary", { name: "Your order" });
}

/** The "Total ₹…" line inside `scope` (cart summary or one order card). */
export function totalLine(scope: Locator): Locator {
  return scope.getByText("Total", { exact: true }).locator("xpath=..");
}

export async function expectTotal(scope: Locator, amount: string) {
  // Retries past the brief moment when the old and new amounts are both animating.
  await expect(totalLine(scope)).toHaveText(new RegExp(`^\\s*Total\\s*${amount}\\s*$`));
}

export function itemCount(count: number): string {
  return `${count} ${count === 1 ? "item" : "items"}`;
}

export function reviewButton(page: Page): Locator {
  return page.getByRole("button", { name: "Review with AI Assistant", exact: true });
}

/** Seats the party, opens the menu and adds the dishes. */
export async function prepareOrder(
  page: Page,
  { scenario, table = 3, guests = 2, dishes = STANDARD_ORDER }: { scenario?: KitchenScenario; table?: number; guests?: number; dishes?: readonly Dish[] } = {},
) {
  await openWelcome(page, scenario);
  await seatParty(page, table, guests);
  await exploreMenu(page);
  await addDishes(page, dishes);
}

// ---------------------------------------------------------------------------
// Assistant

export function conversation(page: Page): Locator {
  return page.getByRole("log", { name: "Conversation with Aaru" });
}

export async function openAssistant(page: Page) {
  await reviewButton(page).click();
  await expectPath(page, "/assistant");
  await expect(conversation(page)).toContainText("Hello, and welcome to Baratie! I'm Aaru.");
}

/** Standard order for Table 3 · 2 Guests, sent to the assistant under `scenario`. */
export async function startStandardReview(page: Page, scenario: KitchenScenario): Promise<Locator> {
  await prepareOrder(page, { scenario });
  await expectTotal(orderPanel(page), STANDARD_TOTAL);
  await openAssistant(page);
  return conversation(page);
}

/**
 * One card in the conversation: the innermost element holding both the
 * heading and a "Total" line.
 */
export function orderCard(scope: Locator, heading: string): Locator {
  const page = scope.page();
  return scope
    .locator("div")
    .filter({ has: page.getByRole("heading", { name: heading, exact: true }) })
    .filter({ has: page.getByText("Total", { exact: true }) })
    .last();
}

/** Checks one dish line ("2 × Masala Dosa … ₹140") inside an order card. */
export async function expectLine(card: Locator, { name, quantity }: Dish, subtotal: string) {
  const line = card.getByRole("listitem").filter({ hasText: name });
  await expect(line).toContainText(`${quantity} ×`);
  await expect(line).toContainText(subtotal);
}

export async function expectStandardLines(card: Locator) {
  await expectLine(card, STANDARD_ORDER[0], "₹140");
  await expectLine(card, STANDARD_ORDER[1], "₹40");
  await expectLine(card, STANDARD_ORDER[2], "₹25");
}

/** Waits for a message matching `pattern` and returns its first number (an estimate in minutes). */
export async function minutesIn(scope: Locator, pattern: RegExp): Promise<string> {
  const message = scope.getByText(pattern);
  await expect(message).toBeVisible();
  const minutes = (await message.textContent())?.match(/(\d+) minutes/)?.[1];
  expect(minutes, `minutes in "${pattern}"`).toBeTruthy();
  return minutes!;
}

export const AVAILABLE_MESSAGE =
  /^Great news! All your selected dishes are available\. Your order should be ready in approximately \d+ minutes\.$/;

export function confirmationCard(page: Page): Locator {
  return orderCard(conversation(page), "Ready to place your order?");
}

// ---------------------------------------------------------------------------
// Layout

/** The document must not scroll sideways on narrow screens. */
export async function expectNoHorizontalOverflow(page: Page) {
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth))
    .toBeLessThanOrEqual(0);
}
