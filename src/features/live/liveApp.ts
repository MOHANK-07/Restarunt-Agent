/**
 * The live-mode controllers for this page, created on first use in the
 * browser. Nothing here runs during the static build.
 */
import { getHoursController } from "@/features/hours/runtime";
import { playSound } from "@/hooks/useSound";
import { loadedDishName } from "@/services/menuService";
import { getApiServices, type ApiServices } from "@/services/api/client";
import { randomKey, type KeyFactory } from "@/services/api/keys";
import { LiveChat, type LiveChatDeps } from "./chat";
import { LiveOrderFlow, type LiveFlowDeps } from "./orderFlow";
import { QuoteController } from "./quotes";
import { VisitController } from "./visit";

export interface LiveApp {
  services: ApiServices;
  visit: VisitController;
  quotes: QuoteController;
  flow: LiveOrderFlow;
  chat: LiveChat;
  /** Clears the visit (local first), then gives the visitor a fresh backend session. */
  startNewVisit: () => Promise<void>;
}

export function createLiveApp(
  services: ApiServices,
  options: { newKey?: KeyFactory; sound?: LiveFlowDeps["sound"]; clock?: LiveChatDeps["clock"] } = {},
): LiveApp {
  const visit = new VisitController(services.session);
  const quotes = new QuoteController(services.menu);
  const newKey = options.newKey ?? randomKey;
  const flow = new LiveOrderFlow({
    orders: services.orders,
    session: services.session,
    quotes,
    newKey,
    recover: () => visit.recover(),
    sound: options.sound,
    serviceChanged: () => (options.clock ?? getHoursController()).serviceChanged(),
  });
  const chat = new LiveChat({
    assistant: services.assistant,
    session: services.session,
    newKey,
    dishName: loadedDishName,
    clock: options.clock ?? {
      noteClock: (clock) => getHoursController().noteClock(clock),
      serviceChanged: () => getHoursController().serviceChanged(),
    },
  });
  // A different session (recovery, reset, another tab) ends everything bound to the old one.
  let sessionId: string | null = null;
  services.session.subscribe((snapshot) => {
    const next = snapshot.status === "active" ? (snapshot.session?.sessionId ?? null) : sessionId;
    if (sessionId !== null && next !== sessionId) chat.reset();
    sessionId = next;
  });
  return {
    services,
    visit,
    quotes,
    flow,
    chat,
    startNewVisit: async () => {
      flow.abort();
      chat.reset();
      quotes.clear();
      await visit.startNewVisit();
    },
  };
}

let app: LiveApp | null = null;

/** The page's live controllers. Browser only. */
export function getLiveApp(): LiveApp {
  app ??= createLiveApp(getApiServices(), { sound: playSound });
  return app;
}
