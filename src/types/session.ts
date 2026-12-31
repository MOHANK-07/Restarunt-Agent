import type { GuestCount, TableId } from "./restaurant";

/** The table and party size the visitor chose. The backend session mirrors it. */
export interface Seating {
  tableId: TableId | null;
  guestCount: GuestCount;
}

/** How the current backend session came to be. */
export type SessionOrigin = "resumed" | "created" | "recovered" | "reset";

/**
 * The visitor's backend demo session. The session token itself lives only in an
 * HttpOnly cookie; `sessionId` is a public identifier and grants nothing.
 * Times are epoch milliseconds (UTC).
 */
export interface SessionInfo extends Seating {
  sessionId: string;
  createdAt: number;
  lastActiveAt: number;
  expiresAt: number;
  idleTimeoutMinutes: number;
  origin: SessionOrigin;
}

/**
 * - `idle`: no session known yet in this page (the first `ensure` reuses or creates one).
 * - `starting`: the first `ensure` is running.
 * - `active`: a session is in use.
 * - `expired`: the active session ended (idle timeout, reset elsewhere, server restart).
 *   Nothing is retried or recreated until the UI calls `recover()`.
 */
export type SessionStatus = "idle" | "starting" | "active" | "expired";

export interface SessionSnapshot {
  status: SessionStatus;
  session: SessionInfo | null;
  /** The session that ended, kept so recovery can reuse its seating. */
  expired: SessionInfo | null;
  /** Increments whenever a different session becomes current. */
  generation: number;
}
