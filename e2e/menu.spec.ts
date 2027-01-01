import type { Page } from "@playwright/test";
import { expect, test } from "./support/fixtures";
import {
  STANDARD_ORDER,
  STANDARD_TOTAL,
  addDishes,
  dishCard,
  dishStepper,
  expectMenuPage,
  expectPath,
  expectTotal,
  exploreMenu,
  itemCount,
  menuButton,
  openWelcome,
  orderPanel,
  reviewButton,
  seatParty,
} from "./support/journey";

function resultsStatus(page: Page) {
  return page.getByText(/^\d+ (dish|dishes) (found|on the menu)$/).filter({ visible: true });
}

async function openMenu(page: Page) {
  await openWelcome(page);
  await seatParty(page, 3, 2);
  await exploreMenu(page);
}

test("the menu asks for a table first and links back to table selection", async ({ page }) => {
  await page.goto("/menu");
  await expect(page.getByRole("heading", { level: 1, name: "Let's find you a table first" })).toBeVisible();
  await page.getByRole("link", { name: "Choose a table" }).click();
  await expectPath(page, "/");
  await seatParty(page, 2, 1);
  await exploreMenu(page);

  await page.getByRole("link", { name: "Back to table selection" }).click();
  await expectPath(page, "/");
  await expect(menuButton(page)).toHaveText("Explore Menu");
  await exploreMenu(page);
});

test("search and filters narrow the menu and can be cleared", async ({ page }) => {
  await openMenu(page);
  await expect(resultsStatus(page)).toHaveText("36 dishes on the menu");

  const search = page.getByRole("searchbox");
  await search.fill("biryani");
  await expect(resultsStatus(page)).toHaveText("4 dishes found");
  for (const name of ["Veg Biryani", "Chicken Biryani", "Mutton Biryani", "Egg Biryani"]) {
    await expect(dishCard(page, name)).toBeVisible();
  }
  await expect(dishCard(page, "Masala Dosa")).toBeHidden();

  const filters = page.getByRole("toolbar", { name: "Filter dishes" });
  const veg = filters.getByRole("button", { name: "Vegetarian Veg", exact: true });
  await veg.click();
  await expect(veg).toHaveAttribute("aria-pressed", "true");
  await expect(filters.getByRole("button", { name: "All", exact: true })).toHaveAttribute("aria-pressed", "false");
  await expect(resultsStatus(page)).toHaveText("1 dish found");
  await expect(dishCard(page, "Veg Biryani")).toBeVisible();
  await expect(dishCard(page, "Chicken Biryani")).toBeHidden();

  await page.getByRole("button", { name: "Clear search", exact: true }).click();
  await expect(search).toHaveValue("");
  await filters.getByRole("button", { name: "Beverages", exact: true }).click();
  await expect(dishCard(page, "Filter Coffee")).toBeVisible();
  await expect(dishCard(page, "Veg Biryani")).toBeHidden();
  await expect(page.getByRole("heading", { level: 2, name: /^Beverages/ })).toBeVisible();

  await search.fill("chicken");
  await expect(page.getByText("No dishes found")).toBeVisible();
  await page.getByRole("button", { name: "Clear search and filters" }).click();
  await expect(resultsStatus(page)).toHaveText("36 dishes on the menu");
  await expect(filters.getByRole("button", { name: "All", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(filters.getByRole("button", { name: "Clear all filters" })).toBeHidden();
});

test("adding and removing dishes keeps the order total right", async ({ page }) => {
  await openMenu(page);
  const panel = orderPanel(page);
  await expect(panel).toContainText("Your order is empty");
  await expect(reviewButton(page)).toHaveAttribute("aria-disabled", "true");

  await addDishes(page, STANDARD_ORDER);
  await expect(panel.getByText(itemCount(5), { exact: true })).toBeVisible();
  await expectTotal(panel, STANDARD_TOTAL);
  await expect(panel.getByRole("listitem").filter({ hasText: "Masala Dosa" })).toContainText("₹70 × 2");
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled");

  await dishStepper(page, "Masala Dosa").getByRole("button", { name: "Decrease Masala Dosa" }).click();
  await expect(dishStepper(page, "Masala Dosa")).toHaveText("1");
  await expect(panel.getByText(itemCount(4), { exact: true })).toBeVisible();
  await expectTotal(panel, "₹135");

  // The order lives in sessionStorage, so it survives a reload.
  await page.reload();
  await expectMenuPage(page);
  await expectTotal(orderPanel(page), "₹135");

  for (const { name } of STANDARD_ORDER) {
    await orderPanel(page).getByRole("button", { name: `Remove ${name} from order` }).click();
  }
  await expect(orderPanel(page)).toContainText("Your order is empty");
  await expectTotal(orderPanel(page), "₹0");
  await expect(reviewButton(page)).toHaveAttribute("aria-disabled", "true");
  await expect(dishCard(page, "Masala Dosa").getByRole("button", { name: "Add Masala Dosa to order" })).toBeVisible();
});
