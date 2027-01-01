import { expect, type Locator, type Page } from "@playwright/test";

interface GuideExample {
  text: string;
  tool?: string;
  detail?: string;
}

/** The "Try asking" guide's examples, verbatim, by tab, in the order shown. */
export const GUIDE_EXAMPLES = {
  LLM: [
    { text: "What makes your Chicken Biryani special?" },
    { text: "Can you explain how your biryani is prepared?" },
    { text: "I'm looking for something comforting but not too heavy." },
  ],
  RAG: [
    { text: "Are pets allowed inside?" },
    { text: "What ingredients are used in Masala Dosa?" },
    { text: "Do you have a cancellation policy?" },
    { text: "Is your food suitable for someone with a gluten allergy?" },
  ],
  "Tool calling": [
    { text: "What's the weather like?", tool: "Weather", detail: "Current conditions near the restaurant" },
    { text: "Suggest something for this weather", tool: "Weather + Kitchen", detail: "Current weather near the restaurant, with the kitchen's dishes" },
    { text: "Is Chicken Biryani available?", tool: "Availability" },
    { text: "Suggest vegetarian dishes under ₹150", tool: "Kitchen recommendation" },
    { text: "How much is Masala Dosa?", tool: "Menu" },
    { text: "Add two idlis", tool: "Draft management" },
    { text: "Bring me some water", tool: "Waiter service" },
    { text: "Where is my order?", tool: "Order status" },
    { text: "Suggest something for rainy weather", tool: "Recommendation", detail: "Uses the weather you name, without checking it" },
    { text: "What are your restaurant policies?", tool: "Knowledge retrieval" },
  ],
} as const satisfies Record<string, readonly GuideExample[]>;

export type GuideTab = keyof typeof GUIDE_EXAMPLES;
export const GUIDE_EXAMPLE_COUNT = 17;

/** What each tab's note must explain. */
const TAB_NOTES: Record<GuideTab, RegExp> = {
  LLM: /language model \(LLM\)/,
  RAG: /Retrieval \(RAG\)/,
  "Tool calling": /Tool calling: .*tools/,
};

export function guideDialog(page: Page): Locator {
  return page.getByRole("dialog", { name: "Try asking Aaru" });
}

/** The header button (icon only on narrow phones, same accessible name). */
export function guideButton(page: Page): Locator {
  return page.getByRole("button", { name: "Try asking", exact: true });
}

/** Whether this tab's dining visit has shown the guide (`guideSeen` in the stored visit). */
export function storedGuideSeen(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    for (const key of ["baratie:session", "baratie:live-session"]) {
      const raw = window.sessionStorage.getItem(key);
      if (raw && (JSON.parse(raw) as { state?: { guideSeen?: unknown } }).state?.guideSeen === true) return true;
    }
    return false;
  });
}

export function messageBox(page: Page): Locator {
  return page.getByRole("textbox", { name: "Message Aaru" });
}

/** Opens the guide from the header unless it is already open, then picks an example. */
export async function chooseExample(page: Page, tab: GuideTab, text: string) {
  const guide = guideDialog(page);
  if (!(await guide.isVisible())) await guideButton(page).click();
  await expect(guide).toBeVisible();
  await guide.getByRole("tab", { name: tab, exact: true }).click();
  await guide.getByRole("button", { name: text, exact: true }).click();
  await expect(guide).toBeHidden();
}

/** Every tab shows its note and exactly its examples, operations with their tools and details. */
export async function expectAllExamples(guide: Locator) {
  await expect(guide.getByRole("tab")).toHaveText(Object.keys(GUIDE_EXAMPLES));
  let total = 0;
  for (const [tab, examples] of Object.entries(GUIDE_EXAMPLES) as [GuideTab, readonly GuideExample[]][]) {
    await guide.getByRole("tab", { name: tab, exact: true }).click();
    const panel = guide.getByRole("tabpanel", { name: tab, exact: true });
    await expect(panel).toBeVisible();
    await expect(panel).toContainText(TAB_NOTES[tab]);
    const buttons = panel.getByRole("button");
    await expect(buttons).toHaveCount(examples.length);
    for (const [index, example] of examples.entries()) {
      const button = buttons.nth(index);
      await expect(button).toHaveAccessibleName(example.text);
      const description = [example.tool && `Tool: ${example.tool}`, example.detail].filter(Boolean).join(" ");
      if (description) await expect(button).toHaveAccessibleDescription(description);
      if (example.tool) await expect(button).toContainText(example.tool);
      if (example.detail) await expect(button).toContainText(example.detail);
    }
    total += examples.length;
  }
  expect(total).toBe(GUIDE_EXAMPLE_COUNT);
  await expect(guide).toContainText("Aaru picks the route with simple rules or with the model, so a question may be answered without the LLM.");
  await expect(guide).toContainText("Your order only changes when you clearly ask for it");
}
