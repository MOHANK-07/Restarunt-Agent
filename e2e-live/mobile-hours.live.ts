import { expect, test } from "../e2e/support/fixtures";
import { addDish, dishCard, expectMenuPage, expectNoHorizontalOverflow, menuButton, openWelcome, reviewButton, seatParty } from "../e2e/support/journey";
import { hoursStatus, ist, serveAt, withServiceClock } from "./support/hours";

// Runs only in the "mobile" project (360×740 touch phone), on Baratie's real schedule.
withServiceClock(ist("10:59:56"));

test("narrow phone: the kitchen hours, the menus of the day and an order that crosses a service boundary fit the screen", async ({ page }) => {
  await openWelcome(page);
  await seatParty(page, 2, 1);
  await menuButton(page).click();
  await expectMenuPage(page);
  const status = hoursStatus(page);
  await expect(status).toBeInViewport();
  await expect(status).toContainText(/Morning menu · 10:5\d AM IST|Morning menu · 11:0\d AM IST/);
  await expectNoHorizontalOverflow(page);

  const menus = page.getByRole("group", { name: "Menus of the day" });
  await expect(menus.getByRole("button", { name: /^Night menu/ })).toBeAttached();
  await menus.getByRole("button", { name: /^Night menu/ }).scrollIntoViewIfNeeded();
  await expectNoHorizontalOverflow(page);

  await addDish(page, { name: "Ven Pongal", quantity: 1 });
  await addDish(page, { name: "Idli", quantity: 1 });
  // The server's clock passes 11:00 AM while the guest is on the page.
  await serveAt(ist("11:00:05"));
  await expect(status).toHaveAttribute("data-period", "afternoon", { timeout: 15_000 });
  await expect(dishCard(page, "Ven Pongal")).toContainText("Not served now · from 7:00 AM tomorrow");

  await page.getByRole("button", { name: /View Order/ }).click();
  const sheet = page.getByRole("dialog", { name: "Your order" });
  await expect(sheet.getByTestId("cart-not-served")).toContainText("Not served now");
  await expect(sheet).toContainText("Remove the dish that isn't served now to continue.");
  await expect(reviewButton(page)).toHaveAttribute("aria-disabled", "true");
  await sheet.getByRole("button", { name: "Remove Ven Pongal from order" }).click();
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");
  await expectNoHorizontalOverflow(page);
});

test("narrow phone overnight: the demo hours fit the header area and no sound control is shown", async ({ page }) => {
  await serveAt(ist("23:45"));
  await openWelcome(page);
  await expect(page.getByRole("button", { name: /sound/i })).toHaveCount(0);
  await seatParty(page, 2, 1);
  await menuButton(page).click();
  await expectMenuPage(page);
  await expect(page.getByRole("button", { name: /sound/i })).toHaveCount(0);
  const status = hoursStatus(page);
  await expect(status).toBeInViewport();
  await expect(status).toContainText(/Overnight menu \(demo hours\) · 11:4\d PM IST/);
  const overnight = page.getByRole("group", { name: "Menus of the day" }).getByRole("button", { name: /^Overnight menu/ });
  await overnight.scrollIntoViewIfNeeded();
  await overnight.click();
  await expect(page.getByTestId("meal-window-note")).toContainText("demo hours");
  await addDish(page, { name: "Chicken Biryani", quantity: 1 });
  await expect(page.getByRole("button", { name: /View Order/ })).toBeInViewport();
  await expectNoHorizontalOverflow(page);
});
