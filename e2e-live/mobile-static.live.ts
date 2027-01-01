import { expect, test } from "../e2e/support/fixtures";
import { addDish, expectMenuPage, expectNoHorizontalOverflow, expectPath, menuButton, openWelcome, reviewButton, seatParty } from "../e2e/support/journey";

// Runs only in the "mobile" project (360×740 touch phone), against the static export the
// backend serves (E2E_LIVE_FRONTEND_DIR): direct loads, refresh and a visit on a phone.
test.skip(process.env.E2E_LIVE_STATIC !== "1", "only for the static export served by the backend");

test("narrow phone: the exported pages load directly, refresh and carry a visit to the assistant", async ({ page }) => {
  for (const path of ["/", "/menu", "/assistant", "/experience"]) {
    expect((await page.goto(path))?.status(), path).toBe(200);
    await expectNoHorizontalOverflow(page);
  }
  await openWelcome(page);
  await seatParty(page, 2, 1);
  await menuButton(page).click();
  await expectMenuPage(page);
  await addDish(page, { name: "Filter Coffee", quantity: 1 });
  await page.reload();
  await expectMenuPage(page);
  await page.getByRole("button", { name: /View Order$/ }).click();
  await reviewButton(page).click();
  await expectPath(page, "/assistant");
  await expect(page.getByRole("log", { name: "Conversation with Aaru" })).toContainText("Hello, and welcome to Baratie! I'm Aaru.");
  await page.reload();
  await expectPath(page, "/assistant");
  await expect(page.getByText("Table 2 · 1 Guest").filter({ visible: true }).first()).toBeVisible();
  await expectNoHorizontalOverflow(page);
});
