/**
 * Where a service tap goes, fixed per build. Live: the backend, through the
 * live chat controller (one request per tap, a lost one retried with its key,
 * the record also shown in Aaru's conversation). Mock: the in-tab mock only;
 * nothing is sent anywhere.
 */
import { IS_MOCK } from "@/config/appMode";
import { push } from "@/features/assistant/messages";
import { getLiveApp } from "@/features/live/liveApp";
import { isAbortError } from "@/services/api/errors";
import { mockTableService } from "@/services/mockRestaurantService";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { ServiceKind, ServiceOutcome } from "@/types/assistantTurn";
import type { PlacedOrder } from "@/types/order";
import type { ServicePort } from "./serviceDesk";

/** Live: only for the visit that placed `order`; another session's answer is never shown. */
function livePort(order: PlacedOrder): ServicePort {
  return {
    async request(kind: ServiceKind): Promise<ServiceOutcome> {
      const app = getLiveApp();
      const snapshot = app.services.session.snapshot();
      if (snapshot.status === "active" && snapshot.session && snapshot.session.sessionId !== order.sessionId) return { type: "stale" };
      return app.chat.requestService(kind, { quiet: true });
    },
  };
}

function mockPort(): ServicePort {
  return {
    async request(kind: ServiceKind): Promise<ServiceOutcome> {
      const tableId = useRestaurantStore.getState().tableId;
      if (!tableId) return { type: "failed", message: "Choose your table first, so a staff member knows where to come.", retryable: false, sessionLost: false };
      try {
        const record = await mockTableService.requestService(kind, tableId);
        const s = useRestaurantStore.getState();
        s.logService({ requestId: record.requestId, kind, tableId: record.tableId, at: record.createdAt, alreadyRequested: record.alreadyRequested });
        push({ kind: "service", role: "assistant", service: kind, tableId: record.tableId, requestedAt: record.createdAt, alreadyRequested: record.alreadyRequested });
        return { type: "recorded", record };
      } catch (error) {
        if (isAbortError(error)) return { type: "stale" };
        return { type: "failed", message: "Something went wrong. Please try again.", retryable: true, sessionLost: false };
      }
    },
  };
}

export function servicePortFor(order: PlacedOrder): ServicePort {
  return IS_MOCK ? mockPort() : livePort(order);
}
