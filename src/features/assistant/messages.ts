/** Conversation helpers shared by the live order flow: add and update messages in the store. */
import { useRestaurantStore } from "@/store/restaurantStore";
import type { AssistantMessage, DecisionMessage, ProgressMessage, QuickAction } from "@/types/assistant";

let messageCounter = 0;
export const newMessageId = () => `m${Date.now().toString(36)}${(messageCounter++).toString(36)}`;

const get = useRestaurantStore.getState;

/** A message without its generated id and timestamp (distributes over the union). */
export type NewMessage = AssistantMessage extends infer M ? (M extends AssistantMessage ? Omit<M, "id" | "createdAt"> : never) : never;

export function push(message: NewMessage): string {
  const id = newMessageId();
  get().pushMessage({ ...message, id, createdAt: Date.now() } as AssistantMessage);
  return id;
}

export function say(text: string, actions?: QuickAction[]): string {
  return push({ kind: "text", role: "assistant", text, actions });
}

export function customerSays(text: string): string {
  return push({ kind: "text", role: "customer", text });
}

export function finishProgress(progressId: string, state: ProgressMessage["state"]): void {
  get().updateMessage(progressId, (m) =>
    m.kind === "progress"
      ? {
          ...m,
          state,
          steps: m.steps.map((step) => (state === "done" ? { ...step, state: "done" } : step.state === "active" ? { ...step, state: "pending" } : step)),
        }
      : m,
  );
}

export function markStep(progressId: string, stepId: string, state: "active" | "done"): void {
  get().updateMessage(progressId, (m) =>
    m.kind === "progress" ? { ...m, steps: m.steps.map((step) => (step.id === stepId && step.state !== "done" ? { ...step, state } : step)) } : m,
  );
}

export function resolveDecision(messageId: string, resolution: DecisionMessage["resolution"]): void {
  get().updateMessage(messageId, (m) => (m.kind === "decision" ? { ...m, resolution } : m));
}
