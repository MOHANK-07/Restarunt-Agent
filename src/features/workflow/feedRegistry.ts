/**
 * Live builds: one workflow feed for the confirmed order being watched. It is
 * kept across tab switches and Back/Forward (so what was read is not read
 * again), replaced when another order is watched, and disposed as soon as the
 * visit expires or another session becomes current: nothing of an ended or
 * replaced visit is read or shown.
 */
import { getLiveApp } from "@/features/live/liveApp";
import type { PlacedOrder } from "@/types/order";
import { WorkflowFeed } from "./feed";

let current: { key: string; feed: WorkflowFeed; unsubscribe: () => void } | null = null;

function drop(): void {
  if (!current) return;
  current.unsubscribe();
  current.feed.dispose();
  current = null;
}

export function workflowFeedFor(order: PlacedOrder): WorkflowFeed {
  const sessionId = order.sessionId ?? "";
  const key = `${sessionId}:${order.orderId}`;
  if (current && current.key === key && !current.feed.isDisposed) return current.feed;
  drop();
  const { services } = getLiveApp();
  const session = services.session;
  // Re-reading the session lets the page settle: expired, or replaced by the visit behind the cookie.
  const recheck = () => void session.refresh().catch(() => undefined);
  const feed = new WorkflowFeed({ source: services.workflow, sessionId, orderId: order.orderId, onSessionEnded: recheck, onSessionChanged: recheck });
  const unsubscribe = session.subscribe((snapshot) => {
    const gone = snapshot.status === "expired" || (snapshot.status === "active" && snapshot.session?.sessionId !== sessionId);
    if (gone && current?.feed === feed) drop();
  });
  current = { key, feed, unsubscribe };
  return feed;
}
