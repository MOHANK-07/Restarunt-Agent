import { expect, test } from "@playwright/test";
import {
  AVAILABLE_MESSAGE,
  addDish,
  chooseGuests,
  conversation,
  expectMenuPage,
  expectNoHorizontalOverflow,
  expectPath,
  expectTotal,
  itemCount,
  menuButton,
  minutesIn,
  openWelcome,
  orderCard,
  reviewButton,
  seatedText,
  seatingStatus,
} from "./support/journey";

// Runs only in the "mobile" project (360×740 touch phone).
test("narrow phone: bottom sheets, View Order bar and the assistant fit the screen", async ({ page }) => {
  await openWelcome(page, "available");
  await expectNoHorizontalOverflow(page);

  // On phones the selects open as bottom sheets.
  await page.getByRole("button", { name: /^Select Your Table/ }).click();
  const tableSheet = page.getByRole("dialog", { name: "Select Your Table" });
  await expect(tableSheet).toBeInViewport();
  await tableSheet.getByRole("option").filter({ hasText: "Table 2" }).click();
  await expect(tableSheet).toBeHidden();
  await chooseGuests(page, 3);
  await expect(seatingStatus(page)).toHaveText(seatedText(2, 3));

  await menuButton(page).click();
  await expectMenuPage(page);
  await expectNoHorizontalOverflow(page);
  await expect(page.getByRole("button", { name: "View order (empty)" })).toBeVisible();

  await addDish(page, { name: "Masala Dosa", quantity: 2 });
  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  await expect(page.getByRole("button", { name: `View order, ${itemCount(3)}` })).toBeVisible();
  const viewOrderBar = page.getByRole("button", { name: /View Order$/ });
  await expect(viewOrderBar).toBeInViewport();
  await expect(viewOrderBar).toContainText(itemCount(3));
  await expect(viewOrderBar).toContainText("₹165");
  await expectNoHorizontalOverflow(page);

  await viewOrderBar.click();
  const sheet = page.getByRole("dialog", { name: "Your order" });
  await expect(sheet).toHaveAccessibleDescription("Table 2 · 3 guests");
  await expectTotal(sheet, "₹165");
  await sheet.getByRole("button", { name: "Increase Filter Coffee" }).click();
  await expectTotal(sheet, "₹190");
  await expect(sheet.getByText(itemCount(4), { exact: true })).toBeVisible();
  await expect(reviewButton(page)).toBeInViewport();

  await reviewButton(page).click();
  await expectPath(page, "/assistant");
  const log = conversation(page);
  await expect(log).toContainText("I've got your order for Table 2 · 3 Guests.");
  await expect(page.getByRole("list", { name: "Order progress" })).toBeInViewport();
  await expect(page.getByPlaceholder("Ask Aaru about your order…")).toBeInViewport();
  await minutesIn(log, AVAILABLE_MESSAGE);
  await expectNoHorizontalOverflow(page);

  await page.getByRole("button", { name: "Confirm Order", exact: true }).click();
  const confirmed = orderCard(log, "Order Confirmed!");
  await expectTotal(confirmed, "₹190");
  const viewOrder = page.getByRole("button", { name: "View Order", exact: true });
  await viewOrder.click();
  await expect(log.getByText("Order status", { exact: true })).toBeVisible();
  await expectNoHorizontalOverflow(page);
});
