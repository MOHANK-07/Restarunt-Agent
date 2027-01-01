import { describe, expect, it } from "vitest";
import { GUIDE_SECTIONS } from "./assistantGuide";

const tools = () => GUIDE_SECTIONS.find((section) => section.id === "tools")!.prompts;

describe("Try asking guide", () => {
  it("has seventeen distinct examples in three sections", () => {
    const all = GUIDE_SECTIONS.flatMap((section) => section.prompts.map((prompt) => prompt.text));
    expect(GUIDE_SECTIONS.map((section) => section.id)).toEqual(["llm", "rag", "tools"]);
    expect(all).toHaveLength(17);
    expect(new Set(all).size).toBe(17);
  });

  it("opens Tool calling on the two weather examples, and every operation names its tools", () => {
    expect(tools().slice(0, 2)).toEqual([
      { text: "What's the weather like?", tool: "Weather", detail: "Current conditions near the restaurant" },
      { text: "Suggest something for this weather", tool: "Weather + Kitchen", detail: "Current weather near the restaurant, with the kitchen's dishes" },
    ]);
    expect(tools().every((prompt) => prompt.tool)).toBe(true);
  });

  it("tells a named condition apart from the current weather", () => {
    const rainy = tools().find((prompt) => prompt.text === "Suggest something for rainy weather");
    expect(rainy).toMatchObject({ tool: "Recommendation", detail: "Uses the weather you name, without checking it" });
  });
});
