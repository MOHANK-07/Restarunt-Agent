/**
 * Live chat with Aaru (`POST /api/assistant/message`) and table service.
 *
 * The cart in this tab is the guest's order. The server keeps its own draft,
 * which chat turns change, so before every turn the server draft is made the
 * cart (`PUT /api/assistant/draft`, a no-op when nothing changed). The cart a
 * turn sends is context only. A turn's new draft becomes the cart only if the
 * dishes did not change while the turn ran; otherwise the guest's newer
 * dishes win and the reply says the change was not applied. The kitchen note
 * is never changed from chat.
 *
 * One turn at a time. A turn waiting for an answer is stored (sessionStorage)
 * with its request key, so a retry (also after a reload) gets the server's
 * stored answer instead of repeating its effects. Nothing here orders,
 * confirms or cancels anything.
 */
import { create } from "zustand";
import { ApiError, isAbortError, SAFE_MESSAGES } from "@/services/api/errors";
import type { KeyFactory } from "@/services/api/keys";
import type { ApiAssistantService } from "@/services/api/assistant";
import type { SessionManager } from "@/services/api/session";
import { useRestaurantStore, type ChatContent, type DraftSync, type PendingTurn } from "@/store/restaurantStore";
import type { ChatReplyMessage, ServiceMessage } from "@/types/assistant";
import type { AssistantAction, AssistantTurn, DraftOrder, ServiceKind, ServiceOutcome, ServiceRequestRecord } from "@/types/assistantTurn";
import type { ServiceClock } from "@/types/serviceHours";
import type { CartItem } from "@/types/order";
import { customerSays, push, say } from "@/features/assistant/messages";
import { notServedNow, useHoursStore } from "@/features/hours/serviceHours";
import { normalizeNote } from "./presentation";
import { quoteKey } from "./quotes";

export const SERVICE_LABELS: Record<ServiceKind, string> = {
  water: "Water",
  tissues: "Tissues",
  cleaning: "Table cleaning",
  cutlery: "Cutlery",
  bill: "The bill",
};

export interface ServiceStatus {
  state: "sending" | "requested" | "failed";
  /** Reused when a lost request is retried. */
  requestKey: string;
  at?: number;
  alreadyRequested?: boolean;
}

/** A recommendation choice the guest asked to add. */
export interface ChoiceSelection {
  recommendationId: string;
  choiceId: string;
}

export interface LiveChatUiState {
  /** A turn is being answered. */
  busy: boolean;
  /** The choice the running turn adds, while it is answered. */
  selecting: ChoiceSelection | null;
  /** Seconds the server asked to wait before retrying, when it said so. */
  retryAfterSeconds: number | null;
  /** The last turn failed and can be sent again. */
  canRetry: boolean;
  services: Partial<Record<ServiceKind, ServiceStatus>>;
}

export const useChatStore = create<LiveChatUiState>(() => ({ busy: false, selecting: null, retryAfterSeconds: null, canRetry: false, services: {} }));

/** The choice a turn adds, when it is a recommendation choice. */
export function selectionOf(content: ChatContent | undefined | null): ChoiceSelection | null {
  if (content?.kind !== "action" || content.action.type !== "select_choice") return null;
  return { recommendationId: content.action.recommendationId, choiceId: content.action.choiceId };
}

export interface LiveChatDeps {
  assistant: Pick<ApiAssistantService, "sendMessage" | "sendAction" | "syncDraft" | "requestService">;
  session: Pick<SessionManager, "snapshot" | "ensure">;
  newKey: KeyFactory;
  /** Dish names for notices (the live menu); IDs are shown when it is not loaded. */
  dishName?: (foodId: string) => string | undefined;
  /** Told when an answer carries the server's clock, or shows that the service changed. */
  clock?: { noteClock(clock: ServiceClock): void; serviceChanged(): void };
}

/** Dishes the server's last clock reading says are not served now. */
export function offHoursItems(cart: readonly CartItem[]): CartItem[] {
  const state = useHoursStore.getState();
  return cart.filter((item) => notServedNow(state, item.foodId));
}

function without(cart: readonly CartItem[], held: readonly CartItem[]): CartItem[] {
  const ids = new Set(held.map((item) => item.foodId));
  return cart.filter((item) => !ids.has(item.foodId));
}

/** The dish IDs a `not_served_now` refusal of `PUT /assistant/draft` names. */
export function refusedDishes(error: unknown, sent: readonly CartItem[]): string[] {
  if (!(error instanceof ApiError) || error.code !== "validation_error") return [];
  return error.details.flatMap((detail) => {
    if (detail.type !== "not_served_now") return [];
    const index = detail.location[2];
    return typeof index === "number" && sent[index] ? [sent[index].foodId] : [];
  });
}

const get = useRestaurantStore.getState;
const ui = useChatStore;

/** Turn failures the same request key may be sent again for. */
function retryable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  if (error.kind === "network" || error.kind === "timeout") return true;
  return error.retryable || error.code === "ai_request_in_progress";
}

/** One sentence for a failed turn, safe to show. */
export function chatFailureText(error: unknown): string {
  if (!(error instanceof ApiError)) return SAFE_MESSAGES.protocol;
  if (error.sessionLost) return "Your visit timed out, so I couldn't answer. Your table, guests and dishes are kept; tap “Continue my visit” to carry on.";
  switch (error.code) {
    case "turn_in_progress":
    case "ai_request_in_progress":
      return "I'm still answering your previous message. Please try again in a moment.";
    case "ai_request_failed":
      return "I couldn't answer that message. Please send it again.";
    case "ai_request_key_conflict":
      return "That message couldn't be matched to the earlier one. Please send it again.";
    case "validation_error":
      return "I couldn't read that request. Please try different wording.";
  }
  if (error.kind === "timeout") return "I'm taking longer than usual to answer. Please try again.";
  if (error.kind === "network") return "I couldn't reach Baratie. Check your connection and try again.";
  return error.message;
}

/** Why the AI model did not answer, said once. `null` when it did (or for buttons). */
export function aiNoticeFor(turn: AssistantTurn): string | null {
  if (turn.route === "action" || turn.execution.ai.available) return null;
  switch (turn.execution.ai.reason) {
    case "session_messages":
      return "This visit's AI messages are used up, so I'm answering with Baratie's built-in rules.";
    case "daily_calls":
      return "Today's AI limit is reached, so I'm answering with Baratie's built-in rules.";
    case "cooling_down":
      return "The AI model is taking a short break, so I'm answering with Baratie's built-in rules.";
    case "disabled":
    case "not_configured":
      return "The AI model is off in this demo, so I'm answering with Baratie's built-in rules.";
    default:
      return "I'm answering with Baratie's built-in rules right now.";
  }
}

function cartItems(draft: DraftOrder): CartItem[] {
  return draft.lines.map((line) => ({ foodId: line.foodId, quantity: line.quantity }));
}

function syncOf(sessionId: string, draft: DraftOrder): DraftSync {
  return { sessionId, revision: draft.revision, dishes: quoteKey(cartItems(draft)), note: draft.specialInstructions };
}

export class LiveChat {
  private lastAiNotice: string | null = null;
  private controller: AbortController | null = null;

  constructor(private readonly deps: LiveChatDeps) {}

  private sessionId(): string | null {
    const snapshot = this.deps.session.snapshot();
    return snapshot.status === "active" ? (snapshot.session?.sessionId ?? null) : null;
  }

  /** A typed message from the guest. */
  sendMessage(text: string): Promise<void> {
    const trimmed = text.trim();
    if (!trimmed) return Promise.resolve();
    return this.send({ kind: "message", text: trimmed });
  }

  /** A button: a suggested action, a recommendation choice, ... */
  sendAction(action: AssistantAction, label: string): Promise<void> {
    return this.send({ kind: "action", action, label });
  }

  /**
   * Sends the unanswered turn again: the same key while the dishes are unchanged,
   * else as a new turn. Only within the session it was sent in: `run` checks the
   * actual session after resuming it (after a reload the cookie may hold another).
   */
  retry(): Promise<void> {
    const pending = get().pendingTurn;
    if (!pending || ui.getState().busy) return Promise.resolve();
    const status = this.deps.session.snapshot().status;
    if (!pending.sessionId || (status === "active" && pending.sessionId !== this.sessionId())) {
      this.dropStale(pending);
      return Promise.resolve();
    }
    if (quoteKey(get().cart) === pending.basis) return this.run(pending);
    // The dishes changed since: a new turn on the current order (the old key's draft is not
    // applied), still owned by the session it was first sent in, so `run` refuses any other.
    get().setPendingTurn(null);
    return this.send(pending.content, { messageId: pending.messageId, owner: pending.sessionId });
  }

  /** Stops waiting (a new visit). The server may still finish the turn; nothing of it is applied. */
  abort(): void {
    this.controller?.abort();
    this.controller = null;
    ui.setState({ busy: false, selecting: null, canRetry: false, retryAfterSeconds: null });
  }

  /**
   * `messageId`: the guest's message already shown (a retry); otherwise it is added now.
   * `owner`: the session a retried turn belongs to; a new turn takes the session it is sent in.
   */
  private async send(content: ChatContent, options: { messageId?: string; owner?: string } = {}): Promise<void> {
    if (ui.getState().busy) return;
    if (this.deps.session.snapshot().status === "expired") {
      say(chatFailureText(new ApiError({ kind: "local", code: "session_expired", message: SAFE_MESSAGES.sessionExpired })));
      return;
    }
    const s = get();
    const messageId = options.messageId ?? customerSays(content.kind === "message" ? content.text : content.label);
    const cart = s.cart.map((item) => ({ ...item }));
    const pending: PendingTurn = {
      sessionId: options.owner ?? this.sessionId() ?? "",
      requestKey: this.deps.newKey("turn"),
      messageId,
      content,
      cart,
      basis: quoteKey(cart),
    };
    await this.run(pending);
  }

  private async run(pending: PendingTurn): Promise<void> {
    if (ui.getState().busy) return;
    const controller = new AbortController();
    this.controller = controller;
    ui.setState({ busy: true, selecting: selectionOf(pending.content), canRetry: false, retryAfterSeconds: null });
    let turn = pending;
    try {
      const session = await this.deps.session.ensure(undefined, { signal: controller.signal });
      if (pending.sessionId && pending.sessionId !== session.sessionId) {
        // Sent in another session: never replay it, nor sync its cart, into this one.
        this.dropStale(pending);
        return;
      }
      // A new turn takes the session it is sent in (it was never sent before).
      turn = { ...pending, sessionId: session.sessionId };
      if (!get().messages.some((message) => message.id === turn.messageId)) {
        // Starting the session cleared an older visit's conversation: show the guest's words again.
        turn = { ...turn, messageId: customerSays(turn.content.kind === "message" ? turn.content.text : turn.content.label) };
      }
      turn = await this.syncDraft(turn, controller.signal);
      get().setPendingTurn(turn);
      const options = { requestKey: turn.requestKey, cart: turn.cart, signal: controller.signal };
      const answer =
        turn.content.kind === "message"
          ? await this.deps.assistant.sendMessage(turn.content.text, options)
          : await this.deps.assistant.sendAction(turn.content.action, options);
      if (controller.signal.aborted) return;
      this.onAnswer(turn, answer);
    } catch (error) {
      if (controller.signal.aborted || isAbortError(error)) return;
      this.onFailure(turn, error);
    } finally {
      if (this.controller === controller) {
        this.controller = null;
        ui.setState({ busy: false, selecting: null });
      }
    }
  }

  /**
   * Makes the server draft this tab's dishes and note, unless it already is. Dishes the
   * server's clock says are not served now are left out (the server refuses to add them)
   * and stay in the order: the guest can still chat, and remove them. A refusal from a
   * newer reading than ours names them; they are left out and the sync is sent once more.
   */
  private async syncDraft(turn: PendingTurn, signal: AbortSignal): Promise<PendingTurn> {
    const s = get();
    const note = normalizeNote(s.specialInstructions);
    let held = offHoursItems(turn.cart);
    for (let attempt = 0; ; attempt++) {
      const sent = without(turn.cart, held);
      const known = get().draftSync;
      if (known && known.sessionId === turn.sessionId && known.dishes === quoteKey(sent) && known.note === note) {
        return { ...turn, heldBack: held.length ? held : undefined };
      }
      try {
        const draft = await this.deps.assistant.syncDraft(sent, s.specialInstructions, { signal });
        get().setDraftSync(syncOf(turn.sessionId, draft));
        return { ...turn, heldBack: held.length ? held : undefined };
      } catch (error) {
        const refused = refusedDishes(error, sent);
        if (refused.length === 0 || attempt > 0) throw error;
        this.deps.clock?.serviceChanged();
        held = [...held, ...turn.cart.filter((item) => refused.includes(item.foodId))];
      }
    }
  }

  private hoursNotice(held: readonly CartItem[] | undefined): string | undefined {
    if (!held || held.length === 0) return undefined;
    const state = useHoursStore.getState();
    const parts = held.map((item) => {
      const name = this.deps.dishName?.(item.foodId) ?? item.foodId;
      const hours = state.snapshot?.dishes[item.foodId];
      const next = hours?.nextText ? `, next from ${hours.nextText}` : "";
      return hours ? `${name} (on ${hours.hoursText}${next})` : name;
    });
    const list = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts[0];
    const them = held.length > 1 ? "them" : "it";
    return `${list} ${held.length > 1 ? "aren't" : "isn't"} served right now, so I left ${them} out of this answer. ${held.length > 1 ? "They stay" : "It stays"} in your order until you remove ${them}.`;
  }

  private onAnswer(turn: PendingTurn, answer: AssistantTurn): void {
    const s = get();
    if (s.pendingTurn?.requestKey === turn.requestKey) s.setPendingTurn(null);
    // A new session (reset, recovery) cleared this conversation; its answer no longer applies.
    if (this.sessionId() !== turn.sessionId) return;

    if (answer.service) this.deps.clock?.noteClock(answer.service);
    let draftNotice: string | undefined;
    let draftApplied = false;
    if (answer.draft) {
      const sync = syncOf(turn.sessionId, answer.draft);
      if (quoteKey(get().cart) === turn.basis) {
        // Dishes left out because they are not served now stay in the order.
        const inDraft = new Set(answer.draft.lines.map((line) => line.foodId));
        const kept = (turn.heldBack ?? []).filter((item) => !inDraft.has(item.foodId));
        const items = [...cartItems(answer.draft), ...kept];
        if (quoteKey(items) !== turn.basis) get().applyChatDraft(items, sync);
        else get().setDraftSync(sync);
        draftApplied = true;
      } else {
        // The guest changed the dishes meanwhile: theirs win; the next turn syncs them again.
        get().setDraftSync(null);
        draftNotice = "Your order changed while I was answering, so I kept it as you have it now. Ask again if you'd still like that change.";
      }
    }
    for (const record of answer.serviceRequests) this.recordService(record);
    const selection = selectionOf(turn.content);
    if (selection) this.settleChoice(selection, answer, draftApplied);

    const aiNotice = aiNoticeFor(answer);
    const showAiNotice = aiNotice !== null && aiNotice !== this.lastAiNotice;
    if (aiNotice !== null) this.lastAiNotice = aiNotice;
    push({
      kind: "reply",
      role: "assistant",
      turnId: answer.turnId,
      status: answer.status,
      text: answer.reply.text,
      citations: answer.reply.citations,
      recommendation: answer.recommendation,
      suggestedActions: answer.suggestedActions,
      aiNotice: showAiNotice ? aiNotice : undefined,
      draftNotice,
      hoursNotice: this.hoursNotice(turn.heldBack),
    } satisfies Omit<ChatReplyMessage, "id" | "createdAt">);
    ui.setState({ canRetry: false, retryAfterSeconds: null });
  }

  private onFailure(turn: PendingTurn, error: unknown): void {
    // A late failure from a session that is no longer current says nothing about this one.
    const current = this.sessionId();
    if (turn.sessionId && current !== null && current !== turn.sessionId) return;
    const again = retryable(error) && !(error instanceof ApiError && error.sessionLost);
    if (!again && get().pendingTurn?.requestKey === turn.requestKey) get().setPendingTurn(null);
    if (again && !get().pendingTurn) get().setPendingTurn(turn);
    // A choice that cannot be retried was not added; a retryable one waits for Retry.
    const selection = selectionOf(turn.content);
    if (selection && !again) this.markNotAdded(selection);
    say(chatFailureText(error));
    ui.setState({ canRetry: again, retryAfterSeconds: error instanceof ApiError ? error.retryAfterSeconds : null });
  }

  /** Forgets a turn of another session without sending anything. */
  private dropStale(pending: PendingTurn): void {
    if (get().pendingTurn?.requestKey === pending.requestKey) get().setPendingTurn(null);
    ui.setState({ canRetry: false, retryAfterSeconds: null });
    say("Your earlier message was from a visit that has ended, so I didn't send it again. Please ask again if you still need it.");
  }

  // Suggestions and recommendations

  /** Sends one of a reply's suggested actions (the server ran nothing yet). */
  runSuggestion(messageId: string, index: number): Promise<void> {
    const message = get().messages.find((m) => m.id === messageId);
    if (message?.kind !== "reply" || message.usedSuggestions?.includes(index)) return Promise.resolve();
    const suggestion = message.suggestedActions[index];
    if (!suggestion || ui.getState().busy) return Promise.resolve();
    get().updateMessage(messageId, (m) => (m.kind === "reply" ? { ...m, usedSuggestions: [...(m.usedSuggestions ?? []), index] } : m));
    return this.sendAction(suggestion.action, suggestion.label);
  }

  /** The newest recommendation in the conversation: the only one the server still accepts. */
  latestRecommendationId(): string | null {
    const messages = get().messages;
    for (let index = messages.length - 1; index >= 0; index--) {
      const message = messages[index];
      if (message.kind === "reply" && message.recommendation) return message.recommendation.recommendationId;
    }
    return null;
  }

  /**
   * Adds one serving of each dish of a recommended choice, through the server. The
   * choice is shown as added only once the server's answer says so (`settleChoice`).
   * While a selection of this recommendation waits for its answer, also after a lost
   * answer or a reload, no other is sent: Retry resends it with its own key.
   */
  selectChoice(messageId: string, choiceId: string): Promise<void> {
    const message = get().messages.find((m) => m.id === messageId);
    if (message?.kind !== "reply" || !message.recommendation || message.chosenChoiceId) return Promise.resolve();
    const { recommendationId } = message.recommendation;
    if (recommendationId !== this.latestRecommendationId() || ui.getState().busy) return Promise.resolve();
    if (selectionOf(get().pendingTurn?.content)?.recommendationId === recommendationId) return Promise.resolve();
    const choice = message.recommendation.choices.find((candidate) => candidate.choiceId === choiceId);
    if (!choice) return Promise.resolve();
    const names = choice.lines.map((line) => line.name);
    const label = `Add ${names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0]} to my order.`;
    return this.sendAction({ type: "select_choice", recommendationId, choiceId }, label);
  }

  /**
   * Marks the choice as added only when the server changed the draft, the draft holds
   * every dish of the choice and it became this tab's order (the dishes did not change
   * meanwhile). Otherwise it is marked as not added. The caller has checked the session.
   */
  private settleChoice(selection: ChoiceSelection, answer: AssistantTurn, draftApplied: boolean): void {
    const message = get().messages.find((m) => m.kind === "reply" && m.recommendation?.recommendationId === selection.recommendationId);
    if (message?.kind !== "reply" || !message.recommendation || message.chosenChoiceId) return;
    const choice = message.recommendation.choices.find((candidate) => candidate.choiceId === selection.choiceId);
    if (!choice) return;
    const inDraft = new Set(answer.draft?.lines.map((line) => line.foodId) ?? []);
    const added = answer.operations.draft === "completed" && draftApplied && choice.lines.every((line) => inDraft.has(line.foodId));
    get().updateMessage(message.id, (m) =>
      m.kind === "reply" ? { ...m, chosenChoiceId: added ? choice.choiceId : undefined, notAddedChoiceId: added ? undefined : choice.choiceId } : m,
    );
  }

  private markNotAdded(selection: ChoiceSelection): void {
    const message = get().messages.find((m) => m.kind === "reply" && m.recommendation?.recommendationId === selection.recommendationId);
    if (message?.kind !== "reply" || message.chosenChoiceId) return;
    get().updateMessage(message.id, (m) => (m.kind === "reply" ? { ...m, notAddedChoiceId: selection.choiceId } : m));
  }

  // Table service

  /**
   * Asks for water, tissues, cleaning, cutlery or the bill (simulated; no AI message).
   * `quiet`: a failure is not said in the conversation (the experience page shows it).
   * An answer that arrives after the visit changed is ignored.
   */
  async requestService(kind: ServiceKind, options: { quiet?: boolean } = {}): Promise<ServiceOutcome> {
    const current = ui.getState().services[kind];
    if (current?.state === "sending") return { type: "busy" };
    // A request whose answer was lost is retried with its key, so it is recorded once.
    const requestKey = current?.state === "failed" ? current.requestKey : this.deps.newKey("service");
    const owner = this.sessionId() ?? get().serverSessionId;
    this.setService(kind, { state: "sending", requestKey });
    try {
      const record = await this.deps.assistant.requestService(kind, { requestKey });
      const now = this.sessionId();
      if (owner !== null && now !== null && now !== owner) {
        this.setService(kind, undefined);
        return { type: "stale" };
      }
      this.recordService(record, requestKey);
      return { type: "recorded", record };
    } catch (error) {
      if (isAbortError(error)) {
        this.setService(kind, undefined);
        return { type: "stale" };
      }
      const again = retryable(error);
      this.setService(kind, again ? { state: "failed", requestKey } : undefined);
      if (!options.quiet) say(`I couldn't ask for ${SERVICE_LABELS[kind].toLowerCase()}. ${serviceFailureText(error)}`);
      return { type: "failed", message: serviceFailureText(error), retryable: again, sessionLost: error instanceof ApiError && error.sessionLost };
    }
  }

  private recordService(record: ServiceRequestRecord, requestKey?: string): void {
    get().logService({ requestId: record.requestId, kind: record.kind, tableId: record.tableId, at: record.createdAt, alreadyRequested: record.alreadyRequested });
    const previous = ui.getState().services[record.kind];
    this.setService(record.kind, {
      state: "requested",
      requestKey: requestKey ?? previous?.requestKey ?? record.requestId,
      at: record.createdAt,
      alreadyRequested: record.alreadyRequested,
    });
    if (record.replayed && previous?.state === "requested") return;
    push({
      kind: "service",
      role: "assistant",
      service: record.kind,
      tableId: record.tableId,
      requestedAt: record.createdAt,
      alreadyRequested: record.alreadyRequested,
    } satisfies Omit<ServiceMessage, "id" | "createdAt">);
  }

  private setService(kind: ServiceKind, status: ServiceStatus | undefined): void {
    ui.setState((state) => {
      const services = { ...state.services };
      if (status) services[kind] = status;
      else delete services[kind];
      return { services };
    });
  }

  /** A new visit: nothing from the old session is kept. */
  reset(): void {
    this.abort();
    this.lastAiNotice = null;
    ui.setState({ services: {} });
  }
}

function serviceFailureText(error: unknown): string {
  if (!(error instanceof ApiError)) return SAFE_MESSAGES.protocol;
  if (error.sessionLost) return "Your visit timed out; tap “Continue my visit” first.";
  if (error.kind === "network" || error.kind === "timeout") return "Please check your connection and try again.";
  return error.message;
}
