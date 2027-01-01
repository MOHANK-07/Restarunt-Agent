import type { Locator } from "@playwright/test";
import { expect, test } from "./support/fixtures";
import {
  addDish,
  expectMenuPage,
  expectPath,
  menuButton,
  openAssistant,
  openWelcome,
  reviewButton,
  seatParty,
} from "./support/journey";

/** Pending navigation shows a spinner (aria-busy) and blocks the button (aria-disabled). */
async function expectIdle(button: Locator) {
  await expect(button).toBeVisible();
  await expect(button).not.toHaveAttribute("aria-busy");
  await expect(button).not.toHaveAttribute("aria-disabled");
}

// Next keeps pages you leave mounted but hidden, so a pending flag that is not
// tied to the navigation itself would still show a spinner after Back.
test("browser Back leaves no stuck spinner on Explore Menu or Review with AI Assistant", async ({ page }) => {
  await openWelcome(page, "available");
  await seatParty(page, 5, 2);
  await menuButton(page).click();
  await expectMenuPage(page);

  await page.goBack();
  await expectPath(page, "/");
  await expect(menuButton(page)).toHaveText("Explore Menu");
  await expectIdle(menuButton(page));
  await menuButton(page).click();
  await expectMenuPage(page);

  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  await openAssistant(page);

  await page.goBack();
  await expectMenuPage(page);
  await expectIdle(reviewButton(page));

  await page.goBack();
  await expectPath(page, "/");
  await expect(menuButton(page)).toHaveText("Back to Menu");
  await expectIdle(menuButton(page));

  await page.goForward();
  await expectMenuPage(page);
  await expectIdle(reviewButton(page));
  await reviewButton(page).click();
  await expectPath(page, "/assistant");
});
