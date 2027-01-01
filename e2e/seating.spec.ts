import { expect, test } from "./support/fixtures";
import {
  addDish,
  chooseGuests,
  expectMenuPage,
  expectPath,
  expectTotal,
  guestSelect,
  itemCount,
  menuButton,
  openWelcome,
  orderPanel,
  sceneTable,
  seatParty,
  seatedText,
  seatingStatus,
} from "./support/journey";

test("Explore Menu stays soft-disabled until a table is chosen, then seats the party", async ({ page }) => {
  await openWelcome(page);
  await expect(seatingStatus(page)).toHaveText("1 guest is waiting at the entrance. Choose a table.");

  const explore = menuButton(page);
  await expect(explore).toHaveText("Explore Menu");
  await expect(explore).toHaveAttribute("aria-disabled", "true");
  // aria-disabled keeps the button operable so it can explain itself.
  // Playwright refuses to click aria-disabled elements, so use the keyboard.
  await explore.press("Enter");
  await expect(page.getByText("Please choose a table first")).toBeVisible();
  await expectPath(page, "/");

  await sceneTable(page, 4).click();
  await expect(sceneTable(page, 4)).toHaveAttribute("aria-pressed", "true");
  await expect(seatingStatus(page)).toHaveText(seatedText(4, 1));

  await chooseGuests(page, 3);
  await expect(guestSelect(page)).toHaveAccessibleName("Number of Guests 3 People");
  await expect(seatingStatus(page)).toHaveText(seatedText(4, 3));
  await expect(page.getByText("Table 4 · 3 Guests", { exact: true })).toBeVisible();
  await expect(explore).not.toHaveAttribute("aria-disabled");

  await explore.click();
  await expectMenuPage(page);
  await expect(page.getByRole("link", { name: /^Change table or guests/ })).toContainText("Table 4 · 3 Guests");
});

test("changing table and guests after seating keeps the order", async ({ page }) => {
  await openWelcome(page);
  await seatParty(page, 3, 2);
  await menuButton(page).click();
  await expectMenuPage(page);
  await addDish(page, { name: "Filter Coffee", quantity: 1 });

  await page.getByRole("link", { name: /^Change table or guests/ }).click();
  await expectPath(page, "/");
  await expect(seatingStatus(page)).toHaveText(seatedText(3, 2));
  await expect(page.getByText(`Your order is saved: ${itemCount(1)}. Changing your table keeps it.`)).toBeVisible();

  await sceneTable(page, 6).click();
  await expect(seatingStatus(page)).toHaveText(seatedText(6, 2));
  await expect(sceneTable(page, 3)).toHaveAttribute("aria-pressed", "false");
  await chooseGuests(page, 4);
  await expect(seatingStatus(page)).toHaveText(seatedText(6, 4));

  await expect(menuButton(page)).toHaveText("Back to Menu");
  await menuButton(page).click();
  await expectMenuPage(page);
  await expect(page.getByRole("link", { name: /^Change table or guests/ })).toContainText("Table 6 · 4 Guests");
  await expectTotal(orderPanel(page), "₹25");
});

test.describe("with motion", () => {
  test.use({ reducedMotion: "no-preference" });

  test("changing the table while the party is still walking sends all four guests to the new table, once each", async ({ page }) => {
    const guests = page.locator(".scene .guest");
    await openWelcome(page);
    await sceneTable(page, 3).click();
    await chooseGuests(page, 4);
    await expect(guests).toHaveCount(4);
    // Mid-walk: guests are on their way and nobody is seated at Table 3 yet.
    await expect(page.locator('.scene .guest[data-pose="walk"]').first()).toBeAttached();
    await expect(seatingStatus(page)).toHaveText("");

    await sceneTable(page, 6).click();
    await expect(sceneTable(page, 6)).toHaveAttribute("aria-pressed", "true");
    await expect(sceneTable(page, 3)).toHaveAttribute("aria-pressed", "false");
    await expect(seatingStatus(page)).toHaveText(seatedText(6, 4), { timeout: 20_000 });
    await expect(guests).toHaveCount(4);
    await expect(page.locator('.scene .guest[data-pose="sit"]')).toHaveCount(4);
    await expect(page.locator('.scene .guest[data-pose="walk"]')).toHaveCount(0);
    await expect(page.getByText("Table 6 · 4 Guests", { exact: true })).toBeVisible();
  });
});
