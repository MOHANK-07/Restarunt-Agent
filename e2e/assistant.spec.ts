import { expect, test } from "./support/fixtures";
import {
  AVAILABLE_MESSAGE,
  STANDARD_TOTAL,
  confirmationCard,
  dishCard,
  expectLine,
  expectMenuPage,
  expectPath,
  expectStandardLines,
  expectTotal,
  menuButton,
  minutesIn,
  orderCard,
  orderPanel,
  startStandardReview,
} from "./support/journey";

test("reviews the order with the kitchen and confirms it", async ({ page }) => {
  const log = await startStandardReview(page, "available");
  await expect(log).toContainText("I've got your order for Table 3 · 2 Guests.");

  const received = orderCard(log, "Your Order");
  await expectStandardLines(received);
  await expectTotal(received, STANDARD_TOTAL);

  await expect(log.getByText("Kitchen check complete")).toBeVisible();
  const minutes = await minutesIn(log, AVAILABLE_MESSAGE);
  await expect(log).toContainText("Would you like me to place this order?");
  const progress = page.getByRole("list", { name: "Order progress" });
  await expect(progress.getByRole("listitem").filter({ hasText: "Kitchen check" })).toContainText("(done)");
  await expect(progress.getByRole("listitem").filter({ hasText: "Confirm" })).toContainText("(current)");

  const confirmation = confirmationCard(page);
  await expect(confirmation).toContainText(`${minutes} minutes`);
  await expectStandardLines(confirmation);
  await expectTotal(confirmation, STANDARD_TOTAL);

  await page.getByRole("button", { name: "Confirm Order", exact: true }).click();
  const confirmed = orderCard(log, "Order Confirmed!");
  await expect(confirmed).toContainText("Your order has been confirmed.");
  await expect(confirmed).toContainText(`Estimated preparation time: ${minutes} minutes.`);
  await expect(confirmed).toContainText("Table 3 · 2 Guests");
  await expect(confirmed).toContainText(`${minutes} minutes`);
  await expectTotal(confirmed, STANDARD_TOTAL);
  await expect(log.getByText("Order placed.")).toBeVisible();
  const orderId = (await confirmed.getByText(/^#BR\d+$/).textContent())!.slice(1);

  const viewOrder = page.getByRole("button", { name: "View Order", exact: true });
  await viewOrder.click();
  await expect(log.getByText("Order status", { exact: true })).toBeVisible();
  await expect(log.getByText("Order received", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Hide Order", exact: true })).toHaveAttribute("aria-expanded", "true");

  await page.getByRole("link", { name: "Order something else" }).click();
  await expectMenuPage(page);
  await expect(orderPanel(page)).toContainText("Your order is empty");
  await page.getByRole("link", { name: "Back to table selection" }).click();
  await expectPath(page, "/");
  await expect(page.getByRole("link", { name: `Order #${orderId} is with the kitchen · View status` })).toBeVisible();
  await expect(menuButton(page)).toHaveText("Explore Menu");
});

test("cancelling asks first, then clears the order", async ({ page }) => {
  const log = await startStandardReview(page, "available");
  await expect(confirmationCard(page)).toBeVisible();
  const cancelOrder = page.getByRole("button", { name: "Cancel Order", exact: true });
  const dialog = page.getByRole("alertdialog", { name: "Are you sure you want to cancel this order?" });

  await cancelOrder.click();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Keep Order" })).toBeFocused();
  await dialog.getByRole("button", { name: "Keep Order" }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("button", { name: "Confirm Order", exact: true })).toBeVisible();

  await cancelOrder.click();
  await dialog.getByRole("button", { name: "Yes, Cancel" }).click();
  await expect(log.getByRole("heading", { name: "Order Cancelled" })).toBeVisible();
  await expect(log.getByText("This order was cancelled.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm Order", exact: true })).toBeHidden();

  await page.getByRole("button", { name: "Return to Menu" }).click();
  await expectMenuPage(page);
  await expect(orderPanel(page)).toContainText("Your order is empty");
});

test("partial availability: serve what is ready now, the rest later", async ({ page }) => {
  const log = await startStandardReview(page, "partial");
  await expect(log).toContainText("We have 1 dosa ready right now. The remaining one needs a fresh batch");

  const options = log.getByRole("group", { name: "Serving options" });
  const split = options.getByRole("button", { name: /^Serve 1 now, 1 later/ });
  await split.click();
  await expect(split).toHaveAttribute("aria-pressed", "true");
  await expect(options.getByRole("button", { name: /^Wait and serve all 2 together/ })).toBeDisabled();

  await expect(log).toContainText("Serve 1 now and the remaining 1 later.");
  await expect(log).toContainText("Done. 1 dosa will come out with your order");
  const confirmation = confirmationCard(page);
  await expect(confirmation.getByRole("listitem").filter({ hasText: "Masala Dosa" })).toContainText("1 dosa now, 1 more in ~15 min");
  // Only the serving changes, never quantities or prices.
  await expectStandardLines(confirmation);
  await expectTotal(confirmation, STANDARD_TOTAL);
});

test("sold out: swapping the dish re-checks the updated order", async ({ page }) => {
  const log = await startStandardReview(page, "sold_out");
  await expect(log).toContainText("Sorry, Medu Vada is sold out for today. Would you like to replace it with another dish?");
  await expect(log.getByText("Sold out for today", { exact: true })).toBeVisible();

  await log.getByRole("listitem").filter({ hasText: "Idli" }).getByRole("button", { name: "Replace" }).click();
  await expect(log).toContainText("Replace Medu Vada with Idli.");
  await expect(log.getByText("Replaced with Idli")).toBeVisible();
  await expect(log).toContainText("Thanks! Let me quickly re-check your updated order with the kitchen.");

  const updated = orderCard(log, "Updated Order");
  await expectLine(updated, { name: "Idli", quantity: 2 }, "₹60");
  await expect(updated).not.toContainText("Medu Vada");
  await expectTotal(updated, "₹225");

  await minutesIn(log, AVAILABLE_MESSAGE);
  await expectTotal(confirmationCard(page), "₹225");

  // The menu now shows the dish as sold out for the rest of the visit.
  await confirmationCard(page).getByRole("link", { name: "Edit order" }).click();
  await expectMenuPage(page);
  await expect(dishCard(page, "Medu Vada")).toContainText("Sold out today");
  await expect(dishCard(page, "Medu Vada").getByRole("button", { name: "Add Medu Vada to order" })).toBeHidden();
  await expectTotal(orderPanel(page), "₹225");
});

test("busy kitchen: continuing keeps the longer estimate", async ({ page }) => {
  const log = await startStandardReview(page, "busy");
  const minutes = await minutesIn(
    log,
    /^Our kitchen is currently handling several orders\. Your estimated preparation time is approximately \d+ minutes\.$/,
  );
  await expect(log.getByText(`~${minutes} min`, { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Continue Anyway" }).click();
  await expect(log).toContainText("Continue anyway, I don't mind the wait.");
  await expect(log.getByText("You chose to continue")).toBeVisible();
  await expect(log).toContainText(`Expect it in about ${minutes} minutes.`);
  await expect(confirmationCard(page)).toContainText(`${minutes} minutes`);
  await expectTotal(confirmationCard(page), STANDARD_TOTAL);
});

test("temporary error: the first check fails and Retry succeeds", async ({ page }) => {
  const log = await startStandardReview(page, "error");
  await expect(log).toContainText("I couldn't check with the kitchen right now. Please try again.");
  await expect(log.getByText("Your order is safe and unchanged.")).toBeVisible();
  await expect(log.getByText("Kitchen check paused")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm Order", exact: true })).toBeHidden();

  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(log.getByText("Retrying…")).toBeVisible();
  await expect(log).toContainText("Let me try the kitchen again.");
  await expect(log.getByText("Kitchen check complete")).toBeVisible();
  await minutesIn(log, AVAILABLE_MESSAGE);
  await expectTotal(confirmationCard(page), STANDARD_TOTAL);
  await expect(page.getByRole("button", { name: "Confirm Order", exact: true })).toBeVisible();
});
