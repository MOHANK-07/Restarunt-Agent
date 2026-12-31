/**
 * Builds the real backend adapters. Nothing here runs at import time, so the
 * static build never contacts a backend; the browser singleton is created on
 * first use. Not wired into the UI yet: the mock services stay active until
 * the UI switches explicitly.
 *
 * The browser always calls the same origin under `/api` (no API URL is built
 * into the bundle). Locally, `next dev` / `next start` proxy `/api/*` to the
 * backend when `BARATIE_API_ORIGIN` is set (see next.config.ts). A static
 * export has no Next server, so there the host must serve `/api/*` from the
 * backend on the same origin.
 */
import { ApiAssistantService, type AssistantTimeouts } from "./assistant";
import { localError } from "./errors";
import { HttpClient, type HttpClientOptions } from "./http";
import { randomKey, type KeyFactory } from "./keys";
import { ApiMenuService, type MenuTimeouts } from "./menu";
import { ApiOrderService, type OrderTimeouts } from "./orders";
import { ApiServiceHoursService } from "./serviceHours";
import { SessionManager, type SessionTimeouts } from "./session";
import { ApiWorkflowService } from "./workflow";

export type ApiTimeouts = SessionTimeouts & OrderTimeouts & AssistantTimeouts & MenuTimeouts;

/**
 * A free-tier backend can take close to a minute to wake up, so first contact
 * (session start, menu) waits longest. Later calls are expected to be quick.
 */
export const DEFAULT_TIMEOUTS: ApiTimeouts = {
  startMs: 90_000,
  menuMs: 90_000,
  requestMs: 20_000,
  turnMs: 45_000,
  streamConnectMs: 45_000,
  streamIdleMs: 30_000,
};

export interface ApiServicesConfig extends HttpClientOptions {
  timeouts?: Partial<ApiTimeouts>;
  newKey?: KeyFactory;
}

export interface ApiServices {
  session: SessionManager;
  menu: ApiMenuService;
  orders: ApiOrderService;
  assistant: ApiAssistantService;
  /** Read-only: the visitor's recorded workflow runs and their live events. */
  workflow: ApiWorkflowService;
  /** Read-only: the server's clock, the services and each dish's hours (and the session's stock). */
  hours: ApiServiceHoursService;
}

export function createApiServices(config: ApiServicesConfig = {}): ApiServices {
  const timeouts: ApiTimeouts = { ...DEFAULT_TIMEOUTS, ...config.timeouts };
  const newKey = config.newKey ?? randomKey;
  const http = new HttpClient(config);
  const session = new SessionManager(http, timeouts);
  return {
    session,
    menu: new ApiMenuService(http, timeouts),
    orders: new ApiOrderService(http, session, timeouts, newKey),
    assistant: new ApiAssistantService(http, session, timeouts, newKey),
    workflow: new ApiWorkflowService(http, session, timeouts),
    hours: new ApiServiceHoursService(http, session, timeouts),
  };
}

let browserServices: ApiServices | null = null;

/** The page's shared adapters. Browser only: there is no visitor state on the server. */
export function getApiServices(): ApiServices {
  if (typeof window === "undefined") {
    throw localError("browser_only", "The Baratie API client runs in the browser only.");
  }
  browserServices ??= createApiServices();
  return browserServices;
}
