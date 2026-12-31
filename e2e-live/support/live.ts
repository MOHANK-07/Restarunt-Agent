import { expect, request, type BrowserContext, type Page, type Request, type Route } from "@playwright/test";
import { addDishes, conversation, exploreMenu, openWelcome, reviewButton, seatParty, type Dish } from "../../e2e/support/journey";

/**
 * Shared steps for the live journeys. Every request goes to the real backend
 * through the app's same-origin /api proxy; `page.request` shares the browser's
 * cookie, so it acts as the same visitor. Faults are injected with page.route
 * on real requests (the server still does the work unless a test says otherwise).
 */

export interface ApiCall {
  method: string;
  path: string;
  body: unknown;
}

/** Records every /api request of the page (method, path, JSON body). */
export function trackApi(page: Page) {
  const calls: ApiCall[] = [];
  page.on("request", (sent: Request) => {
    const url = new URL(sent.url());
    if (!url.pathname.startsWith("/api/")) return;
    let body: unknown;
    try {
      body = sent.postDataJSON();
    } catch {
      body = sent.postData();
    }
    calls.push({ method: sent.method(), path: url.pathname, body });
  });
  const matching = (method: string, path: string | RegExp) =>
    calls.filter((call) => call.method === method && (typeof path === "string" ? call.path === path : path.test(call.path)));
  return {
    calls,
    count: (method: string, path: string | RegExp) => matching(method, path).length,
    bodies: <T = Record<string, unknown>>(method: string, path: string | RegExp) => matching(method, path).map((call) => call.body as T),
  };
}

export type ApiTracker = ReturnType<typeof trackApi>;

/** A request to the real backend as this visitor (same cookie). */
export async function api<T = Record<string, unknown>>(page: Page, method: "GET" | "POST", path: string, data?: unknown): Promise<{ status: number; body: T }> {
  const response = method === "GET" ? await page.request.get(path) : await page.request.post(path, { data });
  return { status: response.status(), body: (await response.json()) as T };
}

let keys = 0;
export const testKey = (prefix: string) => `${prefix}-e2e-${Date.now().toString(36)}-${(keys++).toString().padStart(6, "0")}`;

/** The visitor's backend session as the server sees it. */
export async function currentSession(page: Page) {
  return api<{ sessionId: string; tableId: string | null; guestCount: number }>(page, "GET", "/api/sessions/current");
}

/** The visitor's placed orders, read by the assistant's order-status action (reads only). */
export async function placedOrders(page: Page): Promise<{ orderId: string; totalPaise: number }[]> {
  const { body } = await api<{ orderStatus: { orders: { orderId: string; totalPaise: number }[] } }>(page, "POST", "/api/assistant/message", {
    requestKey: testKey("status"),
    action: { type: "order_status" },
  });
  return body.orderStatus.orders;
}

/**
 * Ends the visitor's backend session for real, as an idle timeout would: the session
 * is reset from a separate API client that holds a copy of the visitor's cookie, so
 * the server deletes it. The browser never receives the replacement cookie (it lands
 * in that client only, which is then discarded), so the app's next request carries
 * the old cookie and is answered 401 session_expired. Nothing races the app.
 * (A visit replaced in another tab, where the browser does get the new cookie, is
 * `replaceSessionElsewhere`.)
 */
export async function endSessionOnServer(page: Page, context: BrowserContext): Promise<void> {
  const before = (await context.cookies()).find((cookie) => cookie.name === "baratie_session");
  expect(before, "the visitor has a session cookie").toBeTruthy();
  const baseURL = new URL(page.url()).origin;
  const asVisitor = () => request.newContext({ baseURL, storageState: { cookies: [before!], origins: [] } });
  const resetter = await asVisitor();
  try {
    expect((await resetter.post("/api/sessions/reset")).status()).toBe(200);
  } finally {
    await resetter.dispose();
  }
  const checker = await asVisitor();
  try {
    expect((await checker.get("/api/sessions/current")).status()).toBe(401);
  } finally {
    await checker.dispose();
  }
  // The browser never got the replacement: it holds the old cookie, or none once the app's
  // own request was answered 401 (which clears it).
  const after = (await context.cookies()).find((cookie) => cookie.name === "baratie_session");
  expect([before!.value, undefined]).toContain(after?.value);
}

/**
 * The visit is restarted "in another tab": a reset through the browser's own cookie
 * jar, so the browser now holds the new session's cookie. Returns the old and new
 * public session IDs. Call it while the page sends nothing (no open stream): a request
 * the app sends while the reset is answered could still carry the old cookie.
 */
export async function replaceSessionElsewhere(page: Page): Promise<{ before: string; after: string }> {
  const before = (await currentSession(page)).body.sessionId;
  const reset = await page.request.post("/api/sessions/reset");
  expect(reset.status()).toBe(200);
  const after = (await currentSession(page)).body.sessionId;
  expect(after).not.toBe(before);
  return { before, after };
}

/** Lets the server answer, then drops the answer: the browser sees a broken connection. */
export async function dropAnswerOnce(page: Page, pattern: string | RegExp, method = "POST"): Promise<{ served: Promise<unknown> }> {
  let resolveServed: (value: unknown) => void = () => undefined;
  const served = new Promise((resolve) => {
    resolveServed = resolve;
  });
  let done = false;
  await page.route(pattern, async (route: Route) => {
    if (done || route.request().method() !== method) return route.fallback();
    done = true;
    const response = await route.fetch();
    resolveServed(await response.json().catch(() => null));
    await route.abort("connectionreset");
  });
  return { served };
}

/** Seats the party, opens the menu and adds the dishes, against the real backend. */
export async function liveOrder(page: Page, { table = 3, guests = 2, dishes }: { table?: number; guests?: number; dishes: readonly Dish[] }) {
  await openWelcome(page);
  await seatParty(page, table, guests);
  await exploreMenu(page);
  await addDishes(page, dishes);
}

/** The kitchen note box of the visible order panel. */
export function kitchenNote(page: Page) {
  return page.getByRole("complementary", { name: "Your order" }).getByRole("textbox", { name: /Note for the kitchen/ });
}

/** Opens the assistant to review the order (waits for the server's prices first). */
export async function reviewWithAaru(page: Page) {
  await expect(reviewButton(page)).not.toHaveAttribute("aria-disabled", "true");
  await reviewButton(page).click();
  await expect(conversation(page)).toContainText("Hello, and welcome to Baratie! I'm Aaru.");
  return conversation(page);
}

export function confirmButton(page: Page) {
  return page.getByRole("button", { name: "Confirm Order", exact: true });
}

/** The live build: no simulated kitchen, no mock controls, no predefined chat replies. */
export async function expectLiveBuild(page: Page) {
  await expect(page.getByText(/Mock:|Simulated kitchen|Preview build/)).toHaveCount(0);
}
