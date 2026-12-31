/**
 * Table service from the experience page. A tap sends one request through a
 * port (the backend in live mode, the in-tab mock in mock mode). Only a request
 * the port reports as recorded is confirmed and handed to the waiter, which
 * plays it after whatever he is doing. The same service is not sent again while
 * it is being sent, waits its turn or is being brought; a lost request is
 * retried with its key by the live port, so it is recorded once.
 */
import type { ServiceKind, ServiceOutcome } from "@/types/assistantTurn";
import { tableLabel, type TableId } from "@/types/restaurant";
import type { EnqueueResult } from "./WaiterDirector";
import { SERVICE_NOUNS } from "./waiterPlan";

export interface ServicePort {
  request(kind: ServiceKind): Promise<ServiceOutcome>;
}

/** The parts of the waiter the desk drives. */
export interface ServiceWaiter {
  enqueueService(kind: ServiceKind, requestId: string, tableId: TableId): EnqueueResult;
  isActive(kind: ServiceKind): boolean;
}

export type NoticeTone = "success" | "info" | "error";

export interface DeskNotice {
  id: number;
  kind: ServiceKind;
  tone: NoticeTone;
  title: string;
  detail: string;
}

export interface DeskState {
  sending: Partial<Record<ServiceKind, true>>;
  /** The last attempt was not recorded and may be tried again. */
  retry: Partial<Record<ServiceKind, true>>;
  notice: DeskNotice | null;
}

export const SERVICE_ACTIONS: Record<ServiceKind, string> = {
  water: "Bring water",
  tissues: "Bring tissues",
  cutlery: "Provide cutlery",
  cleaning: "Clean table",
  bill: "Bring bill",
};

export const SERVICE_ORDER: readonly ServiceKind[] = ["water", "tissues", "cutlery", "cleaning", "bill"];

/** "Water was", "The bill was", "Tissues were". */
function was(kind: ServiceKind) {
  return `${SERVICE_NOUNS[kind]} ${kind === "tissues" ? "were" : "was"}`;
}

export class ServiceDesk {
  private state: DeskState = { sending: {}, retry: {}, notice: null };
  private readonly listeners = new Set<() => void>();
  private noticeId = 0;

  constructor(
    private readonly port: ServicePort,
    private readonly waiter: ServiceWaiter,
    /** The table the scene shows: the confirmed order's. */
    private readonly sceneTable: TableId,
  ) {}

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getState = () => this.state;

  private set(patch: Partial<DeskState>) {
    this.state = { ...this.state, ...patch };
    for (const listener of this.listeners) listener();
  }

  private notify(kind: ServiceKind, tone: NoticeTone, title: string, detail: string) {
    this.set({ notice: { id: ++this.noticeId, kind, tone, title, detail } });
  }

  /** Being sent, waiting its turn or being brought: another tap does nothing. */
  isBusy(kind: ServiceKind): boolean {
    return !!this.state.sending[kind] || this.waiter.isActive(kind);
  }

  async request(kind: ServiceKind): Promise<void> {
    if (this.isBusy(kind)) return;
    this.set({ sending: { ...this.state.sending, [kind]: true } });
    let outcome: ServiceOutcome;
    try {
      outcome = await this.port.request(kind);
    } catch {
      outcome = { type: "failed", message: "Something went wrong. Please try again.", retryable: true, sessionLost: false };
    }
    const sending = { ...this.state.sending };
    delete sending[kind];
    const retry = { ...this.state.retry };
    delete retry[kind];
    this.set({ sending, retry });

    switch (outcome.type) {
      case "busy":
        return;
      case "stale":
        this.notify(kind, "error", `${SERVICE_NOUNS[kind]} wasn't requested here`, "Your visit changed while it was sent, so this page doesn't show it.");
        return;
      case "failed":
        if (outcome.retryable) this.set({ retry: { ...this.state.retry, [kind]: true } });
        this.notify(kind, "error", `${SERVICE_NOUNS[kind]} ${kind === "tissues" ? "weren't" : "wasn't"} requested`, outcome.retryable ? `${outcome.message} Tap it again to retry.` : outcome.message);
        return;
      case "recorded": {
        const { record } = outcome;
        const table = tableLabel(record.tableId);
        const result = this.waiter.enqueueService(kind, record.requestId, record.tableId);
        const title = record.alreadyRequested ? `${was(kind)} already requested for ${table}` : `${SERVICE_NOUNS[kind]} requested for ${table}`;
        const detail = (() => {
          switch (result) {
            case "started":
              return record.alreadyRequested ? "It wasn't requested again. Your waiter brings it now." : "Your waiter is on the way.";
            case "queued":
              return record.alreadyRequested ? "It wasn't requested again. Your waiter brings it next." : "Your waiter brings it after his current task.";
            case "busy":
            case "duplicate":
              return "It wasn't requested again. Your waiter has it in hand.";
            case "elsewhere":
              return `That is where your visit is seated now. This scene shows ${tableLabel(this.sceneTable)}, where your order was served.`;
          }
        })();
        this.notify(kind, record.alreadyRequested || result === "elsewhere" ? "info" : "success", title, detail);
        return;
      }
    }
  }
}
