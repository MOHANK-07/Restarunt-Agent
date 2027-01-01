/** Example questions for the "Try asking" guide on the order review page. */

export interface GuidePrompt {
  text: string;
  /** Tool calling only: the restaurant tool (or tools) the question maps to. */
  tool?: string;
  /** A few words on what the example reads, where that is not obvious. */
  detail?: string;
}

export interface GuideSection {
  id: "llm" | "rag" | "tools";
  label: string;
  title: string;
  note: string;
  prompts: readonly GuidePrompt[];
}

export const GUIDE_SECTIONS: readonly GuideSection[] = [
  {
    id: "llm",
    label: "LLM",
    title: "Open conversation",
    note: "The language model (LLM) writes the answer itself, in its own words. Good for taste, cooking and mood.",
    prompts: [
      { text: "What makes your Chicken Biryani special?" },
      { text: "Can you explain how your biryani is prepared?" },
      { text: "I'm looking for something comforting but not too heavy." },
    ],
  },
  {
    id: "rag",
    label: "RAG",
    title: "Answers from Baratie's notes",
    note: "Retrieval (RAG): Aaru first looks up Baratie's own menu notes and house policies, then answers from what it found.",
    prompts: [
      { text: "Are pets allowed inside?" },
      { text: "What ingredients are used in Masala Dosa?" },
      { text: "Do you have a cancellation policy?" },
      { text: "Is your food suitable for someone with a gluten allergy?" },
    ],
  },
  {
    id: "tools",
    label: "Tool calling",
    title: "Performing restaurant operations",
    note: "Tool calling: Aaru uses the restaurant's tools to read live data or ask for a service. The tools are shown with each example.",
    prompts: [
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
  },
];

/** How a question is handled, in plain words. */
export const GUIDE_ROUTING_NOTE =
  "Aaru picks the route with simple rules or with the model, so a question may be answered without the LLM. Your order only changes when you clearly ask for it, and you still check it before anything is placed.";
