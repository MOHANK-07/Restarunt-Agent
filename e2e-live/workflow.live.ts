import { mkdirSync } from "node:fs";
import { join } from "node:path";
import type { Locator, Page } from "@playwright/test";
import { expect, markReturningGuest, test } from "../e2e/support/fixtures";
import { expectPath, orderCard } from "../e2e/support/journey";
import { api, confirmButton, endSessionOnServer, liveOrder, placedOrders, replaceSessionElsewhere, reviewWithAaru, testKey, trackApi, type ApiTracker } from "./support/live";

/**
 * The AI Workflow tab against the real backend: the runs it recorded for the
 * confirmed order and for the conversation, live while requests run, replayed
 * from the record, and its live stream's lifetime (tabs, navigation, hidden
 * browser tabs, drops, limits, an ended visit). Nothing here is mocked; faults
 * are injected on real requests.
 *
 * Set WORKFLOW_SHOTS_DIR to save representative screenshots there.
 */

const SHOTS = process.env.WORKFLOW_SHOTS_DIR;

async function shot(page: Page, name: string, target?: Locator) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  const path = join(SHOTS, `${name}.png`);
  if (target) await target.screenshot({ path });
  else await page.screenshot({ path, fullPage: true });
}

interface WireRun {
  runId: string;
  kind: string;
  status: string;
  trigger: string;
  replayed: boolean;
  eventCount: number;
  correlation: { orderId: string | null; reviewId: string | null };
  metrics: { durationMs: number | null; llmCalls: number; tools: string[] };
}
interface WireEvent {
  seq: number;
  type: string;
  step?: { node: string; kind: string; status?: string; durationMs?: number | null; summary?: string };
}

function writesSince(calls: ApiTracker, index: number) {
  return calls.calls.slice(index).filter((call) => call.method !== "GET");
}

/** Places an order of three idlis (5 ready now, 1 cooked fresh) with one serving decision and an explicit confirmation. */
async function confirmIdliOrder(page: Page) {
  await liveOrder(page, { dishes: [{ name: "Idli", quantity: 3 }] });
  const log = await reviewWithAaru(page);
  await log.getByRole("group", { name: "Serving options" }).last().getByRole("button", { name: /^Serve 5 now, 1 later/ }).click();
  await expect(confirmButton(page)).toBeVisible();
  await confirmButton(page).click();
  const confirmed = orderCard(log, "Order Confirmed!");
  await expect(confirmed).toBeVisible();
  return (await confirmed.getByText(/^#BR[0-9A-F]{10}$/).textContent())!.slice(1);
}

async function confirmCoffee(page: Page) {
  await liveOrder(page, { dishes: [{ name: "Filter Coffee", quantity: 1 }] });
  const log = await reviewWithAaru(page);
  await expect(confirmButton(page)).toBeVisible();
  await confirmButton(page).click();
  const confirmed = orderCard(log, "Order Confirmed!");
  await expect(confirmed).toBeVisible();
  return (await confirmed.getByText(/^#BR[0-9A-F]{10}$/).textContent())!.slice(1);
}

async function openWorkflow(page: Page) {
  await page.getByRole("link", { name: "Watch Your Order" }).click();
  await expectPath(page, "/experience");
  await page.getByRole("tab", { name: "AI Workflow" }).click();
  const panel = page.getByRole("tabpanel", { name: "AI Workflow" });
  await expect(panel.getByRole("heading", { name: "AI workflow", level: 2 })).toBeVisible();
  return panel;
}

const liveBadge = (panel: Locator) => panel.getByTestId("workflow-live");
const runList = (panel: Locator, name: string) => panel.getByRole("list", { name });
const graph = (panel: Locator) => panel.getByRole("list", { name: /^Workflow of / });
const graphNode = (panel: Locator, name: string) => graph(panel).getByRole("button", { name: new RegExp(`^${name}`) });
const inspector = (panel: Locator) => panel.getByTestId("workflow-inspector");
const metrics = (panel: Locator) => panel.getByTestId("workflow-metrics");

/** [label, state] of every node, stage by stage. */
async function graphShape(panel: Locator): Promise<[string, string][]> {
  return graph(panel)
    .locator("button[data-state]")
    .evaluateAll((buttons) => buttons.map((el) => [(el as HTMLElement).dataset.label ?? "", (el as HTMLElement).dataset.state ?? ""] as [string, string]));
}

function metric(panel: Locator, term: string) {
  return metrics(panel).locator("div").filter({ has: panel.page().getByText(term, { exact: true }) }).locator("dd");
}

/** Counts /api/workflow/events requests opened and still open. */
function trackStreams(page: Page) {
  const open = new Set<unknown>();
  const urls: string[] = [];
  const isStream = (url: string) => new URL(url).pathname === "/api/workflow/events";
  page.on("request", (request) => {
    if (!isStream(request.url())) return;
    open.add(request);
    urls.push(request.url());
  });
  page.on("requestfinished", (request) => open.delete(request));
  page.on("requestfailed", (request) => open.delete(request));
  return { open: () => open.size, urls };
}

async function setTabHidden(page: Page, hidden: boolean) {
  await page.evaluate((value) => {
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => (value ? "hidden" : "visible") });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
}

test("after confirmation the order's recorded workflow is shown with its measured metrics and replayed from the record, sending nothing", async ({ page }) => {
  test.setTimeout(150_000);
  const calls = trackApi(page);
  const orderId = await confirmIdliOrder(page);
  const panel = await openWorkflow(page);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");

  // The same runs the backend lists for this order, oldest first; the placing confirmation is selected.
  const { body } = await api<{ sessionId: string; runs: WireRun[] }>(page, "GET", `/api/workflow/runs?orderId=${orderId}`);
  expect(body.runs.map((run) => run.kind)).toEqual(["order_review", "order_decision", "order_confirm"]);
  const runs = runList(panel, "Runs of this order").getByRole("button");
  await expect(runs).toHaveCount(3);
  await expect(runs.nth(0)).toContainText("Order review");
  await expect(runs.nth(1)).toContainText("Decision: Serving choice");
  await expect(runs.nth(2)).toContainText("Confirmation");
  await expect(runs.nth(2)).toHaveAttribute("aria-pressed", "true");
  await expect(panel.getByTestId("workflow-totals")).toContainText("3 runs");
  await expect(panel.getByTestId("workflow-totals")).toContainText("0 LLM calls");
  await expect(panel.getByTestId("workflow-mode")).toHaveAttribute("data-mode", "recorded");

  const confirmRun = body.runs[2];
  await expect.poll(() => graphShape(panel)).toEqual([
    ["Confirmation request", "completed"],
    ["Human approval", "completed"],
    ["Order execution", "completed"],
  ]);
  await expect(metric(panel, "Workflow ID")).toHaveText(confirmRun.runId.slice(0, 8));
  await expect(metric(panel, "Category")).toHaveText("Confirmation");
  await expect(metric(panel, "Total duration")).toHaveText(`${confirmRun.metrics.durationMs} ms`);
  await expect(metric(panel, "LLM calls")).toHaveText("0");
  await expect(metric(panel, "Model provider")).toHaveText("None used");
  await expect(metric(panel, "Tokens")).toHaveText("Not reported");
  await expect(metric(panel, "Retrieval")).toHaveText("Not used");
  await expect(metric(panel, "Human approval")).toHaveText("Decision received");

  // A node's details are the recorded ones: its measured duration and code-written note.
  const detail = await api<{ events: WireEvent[] }>(page, "GET", `/api/workflow/runs/${confirmRun.runId}`);
  const execute = detail.body.events.find((event) => event.type === "step_completed" && event.step?.node === "execute")!;
  await graphNode(panel, "Order execution").click();
  await expect(inspector(panel).getByRole("heading", { level: 3 })).toHaveText("Order execution");
  await expect(inspector(panel)).toContainText(`${execute.step!.durationMs} ms measured`);
  await expect(inspector(panel).locator("code")).toHaveText(execute.step!.summary!);
  await shot(page, "desktop-order-confirmation");

  // The review: request check, the kitchen engine's checks side by side, the decision engine, then the pause.
  await runs.nth(0).click();
  await expect(runs.nth(0)).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => graphShape(panel)).toEqual([
    ["Order review request", "completed"],
    ["Order request check", "completed"],
    ["Inventory check", "completed"],
    ["Kitchen load check", "completed"],
    ["Timing check", "completed"],
    ["Decision engine", "completed"],
    ["Human approval", "waiting"],
  ]);
  await graphNode(panel, "Inventory check").click();
  await expect(inspector(panel)).toContainText("Partly ready");
  await graphNode(panel, "Human approval").click();
  await expect(inspector(panel)).toContainText("Paused for the guest at review version 1, 1 open question.");
  await shot(page, "desktop-order-review-inspector");

  // Replay the whole order from the record: nothing is sent but reads, nothing runs again.
  const mark = calls.calls.length;
  const total = body.runs.reduce((sum, run) => sum + run.eventCount, 0);
  await panel.getByRole("button", { name: "Replay the whole order" }).click();
  await expect(panel.getByTestId("workflow-mode")).toHaveAttribute("data-mode", "replay");
  const progress = panel.getByTestId("workflow-replay-progress");
  await expect(progress).toContainText(new RegExp(`^Event \\d+ of ${total}`));
  await expect(progress).toContainText(/Event ([3-9]|\d\d) of/);
  await expect(graph(panel).locator('button[data-state="not_run"]').first()).toBeVisible();
  await shot(page, "desktop-order-replay");
  await panel.getByRole("button", { name: "Pause" }).click();
  const next = panel.getByRole("button", { name: "Next event" });
  while (await next.isEnabled()) await next.click();
  await expect(progress).toContainText(`Event ${total} of ${total}`);
  await expect(progress).toContainText("run 3 of 3");
  await expect.poll(() => graphShape(panel)).toEqual([
    ["Confirmation request", "completed"],
    ["Human approval", "completed"],
    ["Order execution", "completed"],
  ]);
  await panel.getByRole("button", { name: "Exit replay" }).click();
  await expect(panel.getByTestId("workflow-mode")).toHaveAttribute("data-mode", "recorded");
  expect(writesSince(calls, mark)).toEqual([]);
  expect(calls.calls.slice(mark).every((call) => call.path.startsWith("/api/workflow/"))).toBe(true);

  // The order was placed once; replaying placed nothing.
  expect(calls.count("POST", "/api/orders/confirm")).toBe(1);
  expect(await placedOrders(page)).toHaveLength(1);
  const after = await api<{ runs: WireRun[] }>(page, "GET", `/api/workflow/runs?orderId=${orderId}`);
  expect(after.body.runs.map((run) => run.runId)).toEqual(body.runs.map((run) => run.runId));
});

test("a request made while the view is open streams into the Conversation view live, over the one open stream", async ({ page }) => {
  test.setTimeout(120_000);
  const streams = trackStreams(page);
  const calls = trackApi(page);
  await confirmCoffee(page);
  const panel = await openWorkflow(page);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  await panel.getByRole("button", { name: /^Conversation/ }).click();
  await expect(panel.getByText("No assistant turns recorded yet")).toBeVisible();
  const mark = calls.calls.length;
  expect(streams.urls).toHaveLength(1);

  // Another request of this visit (same cookie) runs on the server while the page only listens.
  const asked = api<{ turnId: string }>(page, "POST", "/api/assistant/message", { requestKey: testKey("live"), message: "Is the idli available?" });
  const turns = runList(panel, "Assistant turns of this visit").getByRole("button");
  await expect(turns).toHaveCount(1);
  await expect(turns.first()).toContainText("Availability question");
  await expect(turns.first()).toHaveAttribute("aria-pressed", "true");
  const { body: answer } = await asked;
  await expect.poll(() => graphShape(panel)).toEqual([
    ["Guest message", "completed"],
    ["Supervisor", "completed"],
    // An availability question reads the server's clock first (service hours).
    ["Restaurant clock", "completed"],
    ["Inventory tool", "completed"],
    ["Response", "completed"],
  ]);
  await expect(panel.getByTestId("workflow-not-run")).toContainText("Knowledge retrieval");

  // What streamed in is what the backend recorded: same run, same measured durations.
  const { body: list } = await api<{ runs: (WireRun & { correlation: { turnId: string } })[] }>(page, "GET", "/api/workflow/runs");
  const run = list.runs.find((candidate) => candidate.correlation.turnId === answer.turnId)!;
  const { body: recorded } = await api<{ events: WireEvent[] }>(page, "GET", `/api/workflow/runs/${run.runId}`);
  const inventory = recorded.events.find((event) => event.type === "step_completed" && event.step?.node === "availability" && event.step.kind === "node")!;
  await expect(graphNode(panel, "Inventory tool")).toContainText(`${inventory.step!.durationMs} ms`);
  await expect(metric(panel, "Workflow ID")).toHaveText(run.runId.slice(0, 8));
  await expect(metric(panel, "Tools")).toHaveText("Restaurant clock, Inventory tool");
  await shot(page, "desktop-conversation-live");

  // A second request: followed live too. Everything arrived over the stream; nothing was polled or re-read.
  await api(page, "POST", "/api/assistant/message", { requestKey: testKey("live"), action: { type: "order_status" } });
  await expect(turns).toHaveCount(2);
  await expect(turns.nth(1)).toHaveAttribute("aria-pressed", "true");
  await expect(turns.nth(1)).toContainText("Order status");
  await expect.poll(() => graphShape(panel)).toContainEqual(["Order status", "completed"]);
  const reads = calls.calls.slice(mark).filter((call) => call.path.startsWith("/api/workflow/") && call.path !== "/api/workflow/events");
  expect(reads).toEqual([]);
  expect(streams.urls).toHaveLength(1);
  expect(streams.open()).toBe(1);
});

test("hidden tabs, Back and Forward and a hidden browser tab close the live stream; returning continues from the last event", async ({ page }) => {
  test.setTimeout(120_000);
  const streams = trackStreams(page);
  const calls = trackApi(page);
  await confirmCoffee(page);
  const panel = await openWorkflow(page);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  expect(streams.open()).toBe(1);
  const lists = () => calls.count("GET", "/api/workflow/runs");
  const listed = lists();

  await page.getByRole("tab", { name: "Kitchen" }).click();
  await expect.poll(() => streams.open()).toBe(0);
  await page.getByRole("tab", { name: "AI Workflow" }).click();
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  await expect.poll(() => streams.open()).toBe(1);
  expect(streams.urls.at(-1)).toMatch(/after=[0-9a-f]{8}-\d+$/);

  await page.goBack();
  await expectPath(page, "/assistant");
  await expect.poll(() => streams.open()).toBe(0);
  // Work done meanwhile is not missed: the stream continues from its cursor.
  await api(page, "POST", "/api/assistant/message", { requestKey: testKey("away"), action: { type: "order_status" } });
  await page.goForward();
  await expectPath(page, "/experience");
  let listedBefore = listed;
  if (process.env.E2E_LIVE_STATIC === "1") {
    // The static export has no Cache Components, so no <Activity>: the page was unmounted
    // and comes back on its first tab, and the workflow view reads its lists again.
    await expect(page.getByRole("tab", { name: "Kitchen" })).toHaveAttribute("aria-selected", "true");
    await page.getByRole("tab", { name: "AI Workflow" }).click();
  }
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  await expect.poll(() => streams.open()).toBe(1);
  await panel.getByRole("button", { name: /^Conversation/ }).click();
  await expect(runList(panel, "Assistant turns of this visit").getByRole("button")).toHaveCount(1);
  if (process.env.E2E_LIVE_STATIC === "1") listedBefore = lists();

  await setTabHidden(page, true);
  await expect.poll(() => streams.open()).toBe(0);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "paused");
  await setTabHidden(page, false);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  await expect.poll(() => streams.open()).toBe(1);

  // The lists were read once; returning re-reads nothing.
  expect(lists()).toBe(listedBefore);
  expect(writesSince(calls, 0).filter((call) => call.path.startsWith("/api/workflow"))).toEqual([]);
  // Leaving the page for good closes it too.
  await page.getByRole("link", { name: "Order more" }).click();
  await expect.poll(() => streams.open()).toBe(0);
});

test("a dropped stream reconnects, and the visit's stream limit is waited out, against the real backend", async ({ page }) => {
  test.setTimeout(120_000);
  const streams = trackStreams(page);
  await confirmCoffee(page);
  // Drop the first stream connection.
  let dropped = false;
  await page.route("**/api/workflow/events**", async (route) => {
    if (dropped) return route.fallback();
    dropped = true;
    await route.abort("connectionreset");
  });
  const panel = await openWorkflow(page);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live", { timeout: 20_000 });
  expect(dropped).toBe(true);
  expect(streams.urls.length).toBeGreaterThanOrEqual(2);

  // Two other live views of this visit hold its two stream slots: the backend answers 429.
  await page.getByRole("tab", { name: "Kitchen" }).click();
  await expect.poll(() => streams.open()).toBe(0);
  await page.evaluate(() => {
    const holders = [new AbortController(), new AbortController()];
    (window as unknown as { __holders: AbortController[] }).__holders = holders;
    for (const holder of holders) void fetch("/api/workflow/events", { signal: holder.signal }).catch(() => undefined);
  });
  await expect.poll(() => streams.open()).toBe(2);
  await page.getByRole("tab", { name: "AI Workflow" }).click();
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "limited");
  await expect(liveBadge(panel)).toContainText("this visit already has its maximum of live views open");
  await page.evaluate(() => window.scrollTo(0, 0));
  await shot(page, "desktop-stream-limited");
  // Recorded runs are still shown meanwhile.
  await expect(runList(panel, "Runs of this order").getByRole("button")).toHaveCount(2);
  await page.evaluate(() => (window as unknown as { __holders: AbortController[] }).__holders.forEach((holder) => holder.abort()));
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live", { timeout: 20_000 });
});

test("a visit that ends on the server stops live updates at once and its workflow is no longer shown", async ({ page, context }) => {
  test.setTimeout(120_000);
  const streams = trackStreams(page);
  await confirmCoffee(page);
  const panel = await openWorkflow(page);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  await endSessionOnServer(page, context);
  await expect(page.getByRole("heading", { level: 1, name: "That order is from an earlier visit" })).toBeVisible();
  await expect(page.getByRole("tabpanel", { name: "AI Workflow" })).toHaveCount(0);
  await expect.poll(() => streams.open()).toBe(0);
  const opened = streams.urls.length;
  await page.waitForTimeout(3000);
  expect(streams.urls).toHaveLength(opened);
});

test("a visit replaced in another tab: the new visit is adopted with a notice, and the old order's workflow and stream are gone", async ({ page }) => {
  test.setTimeout(120_000);
  const streams = trackStreams(page);
  const calls = trackApi(page);
  const orderId = await confirmCoffee(page);
  const panel = await openWorkflow(page);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  const oldRuns = await api<{ runs: { runId: string }[] }>(page, "GET", `/api/workflow/runs?orderId=${orderId}`);
  expect(oldRuns.body.runs.length).toBeGreaterThan(0);
  // The Kitchen tab closes the stream, and the page sends nothing while the visit is replaced.
  await page.getByRole("tab", { name: "Kitchen" }).click();
  await expect.poll(() => streams.open()).toBe(0);
  const mark = calls.calls.length;
  await replaceSessionElsewhere(page);
  expect(calls.calls.slice(mark)).toEqual([]);

  // Back on the workflow: its read answers for the new visit, so the old order is not shown.
  await page.getByRole("tab", { name: "AI Workflow" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Your visit was restarted, perhaps in another tab." })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "No confirmed order yet" })).toBeVisible();
  await expect(page.getByRole("tabpanel", { name: "AI Workflow" })).toHaveCount(0);
  await expect.poll(() => streams.open()).toBe(0);
  // The new visit cannot read the old visit's runs.
  const listed = await api<{ runs: unknown[] }>(page, "GET", `/api/workflow/runs?orderId=${orderId}`);
  expect(listed.status).toBe(200);
  expect(listed.body.runs).toEqual([]);
  expect((await page.request.get(`/api/workflow/runs/${oldRuns.body.runs[0].runId}`)).status()).toBe(404);
});

test("another visitor's runs never appear, and their run cannot be read", async ({ page, browser }) => {
  test.setTimeout(120_000);
  await confirmCoffee(page);
  const panel = await openWorkflow(page);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  await panel.getByRole("button", { name: /^Conversation/ }).click();
  await expect(panel.getByText("No assistant turns recorded yet")).toBeVisible();

  const other = await browser.newContext({ baseURL: test.info().project.use.baseURL });
  await markReturningGuest(other);
  try {
    const created = await other.request.post("/api/sessions", { data: { tableId: "T7", guestCount: 1 } });
    expect(created.status()).toBe(201);
    const asked = await other.request.post("/api/assistant/message", { data: { requestKey: testKey("other"), message: "Is the idli available?" } });
    expect(asked.status()).toBe(200);
    const theirs = (await (await other.request.get("/api/workflow/runs")).json()) as { sessionId: string; runs: WireRun[] };
    expect(theirs.runs).toHaveLength(1);

    // This visitor's view and history stay its own.
    await page.waitForTimeout(1500);
    await expect(panel.getByText("No assistant turns recorded yet")).toBeVisible();
    const mine = await api<{ sessionId: string; runs: WireRun[] }>(page, "GET", "/api/workflow/runs");
    expect(mine.body.sessionId).not.toBe(theirs.sessionId);
    expect(mine.body.runs.map((run) => run.runId)).not.toContain(theirs.runs[0].runId);
    const foreign = await page.request.get(`/api/workflow/runs/${theirs.runs[0].runId}`);
    expect(foreign.status()).toBe(404);
  } finally {
    await other.close();
  }
});

test("when the history limit drops the order's runs the view says so honestly, and newer turns still stream in", async ({ page }) => {
  test.setTimeout(150_000);
  const orderId = await confirmCoffee(page);
  const { body: before } = await api<{ limits: { runsPerSession: number } }>(page, "GET", `/api/workflow/runs?orderId=${orderId}`);
  const limit = before.limits.runsPerSession;
  for (let index = 0; index < limit + 1; index++) {
    await api(page, "POST", "/api/assistant/message", { requestKey: testKey("bulk"), action: { type: "order_status" } });
  }
  const { body: evicted } = await api<{ runs: WireRun[]; evicted: boolean }>(page, "GET", `/api/workflow/runs?orderId=${orderId}`);
  expect(evicted.runs).toEqual([]);
  expect(evicted.evicted).toBe(true);

  const panel = await openWorkflow(page);
  await expect(panel.getByText("This order's recorded workflow isn't held any more")).toBeVisible();
  await expect(panel).toContainText(`The backend keeps the latest ${limit} runs of a visit`);
  await expect(panel).toContainText("Older runs of this visit were dropped to stay within that limit.");
  await expect(panel.getByRole("button", { name: /^Replay/ })).toHaveCount(0);
  await shot(page, "desktop-order-evicted");
  await panel.getByRole("button", { name: /^Conversation/ }).click();
  const turns = runList(panel, "Assistant turns of this visit").getByRole("button");
  await expect(turns).toHaveCount(limit);
  await expect(liveBadge(panel)).toHaveAttribute("data-status", "live");
  await api(page, "POST", "/api/assistant/message", { requestKey: testKey("bulk"), message: "Is the idli available?" });
  await expect(turns.last()).toContainText("Availability question");
  await expect(turns.last()).toHaveAttribute("aria-pressed", "true");
});
