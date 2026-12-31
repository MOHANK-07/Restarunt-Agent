/**
 * Who may watch an order on /experience. Only an order this visit actually
 * confirmed is shown. In live mode it must also belong to the current backend
 * session: an order from an ended or replaced visit is never presented as
 * current. After a reload the session is first confirmed with the server
 * ("checking"); if the server starts another session instead, the visit
 * controller clears the stored order and this turns to "none".
 */
import type { AppMode } from "@/config/appMode";
import type { PlacedOrder } from "@/types/order";
import type { SessionSnapshot } from "@/types/session";

export type StaleReason = "expired" | "replaced" | "unknown";

export type ExperienceAccess =
  | { kind: "ok"; order: PlacedOrder }
  | { kind: "checking" }
  | { kind: "none" }
  | { kind: "stale"; reason: StaleReason };

export interface AccessInput {
  mode: AppMode;
  placedOrder: PlacedOrder | null;
  /** The backend session the store's server-bound state belongs to. */
  serverSessionId: string | null;
  /** Live: the session manager's state (null in mock mode). */
  session: Pick<SessionSnapshot, "status" | "session"> | null;
}

export function experienceAccess({ mode, placedOrder, serverSessionId, session }: AccessInput): ExperienceAccess {
  if (!placedOrder || placedOrder.snapshot.lines.length === 0) return { kind: "none" };
  if (mode === "mock") return { kind: "ok", order: placedOrder };
  const orderSession = placedOrder.sessionId || null;
  if (!orderSession) return { kind: "stale", reason: "unknown" };
  if (session?.status === "expired") return { kind: "stale", reason: "expired" };
  if (serverSessionId !== null && serverSessionId !== orderSession) return { kind: "stale", reason: "replaced" };
  if (session?.status !== "active" || !session.session) return { kind: "checking" };
  if (session.session.sessionId !== orderSession) return { kind: "stale", reason: "replaced" };
  return { kind: "ok", order: placedOrder };
}
