/**
 * The visitor's backend session in live mode, tied to the dining store:
 *
 * - The server's table and guests follow the latest choice (after a reload,
 *   on every change). A session is only started once a table is chosen.
 * - Everything bound to one backend session (review, confirmation key, placed
 *   order, sold-out marks, conversation) is cleared as soon as another session
 *   becomes current. Table, guests, dishes and notes are always kept.
 * - An ended session is recovered only when the visitor asks (`recover`).
 */
import { create } from "zustand";
import { ApiError, isAbortError } from "@/services/api/errors";
import type { SessionManager } from "@/services/api/session";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { SessionInfo, SessionSnapshot } from "@/types/session";

export interface VisitNotice {
  id: number;
  text: string;
}

export interface VisitUiState {
  /** The last failure to start or sync the session, shown with a retry. */
  startError: ApiError | null;
  recovering: boolean;
  notice: VisitNotice | null;
}

export const useVisitStore = create<VisitUiState>(() => ({ startError: null, recovering: false, notice: null }));

let noticeCounter = 0;

export function showVisitNotice(text: string): void {
  useVisitStore.setState({ notice: { id: ++noticeCounter, text } });
}

function noticeFor(session: SessionInfo): string {
  switch (session.origin) {
    case "recovered":
      return "Welcome back! We started a fresh visit and kept your table, guests and dishes. Please review your order again before placing it.";
    case "created":
      return "Your earlier visit had ended, so we started a new one. Your table, guests and dishes are kept; please review your order again.";
    default:
      return "Your visit was restarted, perhaps in another tab. Your table, guests and dishes are kept; please review your order again.";
  }
}

export class VisitController {
  private lastSessionId: string | null = null;

  constructor(private readonly session: SessionManager) {
    session.subscribe((snapshot) => this.onSession(snapshot));
  }

  /** Server-bound state of another session is cleared, with one notice. */
  private onSession(snapshot: SessionSnapshot): void {
    if (snapshot.status !== "active" || !snapshot.session) return;
    if (useVisitStore.getState().startError) useVisitStore.setState({ startError: null });
    const id = snapshot.session.sessionId;
    if (id === this.lastSessionId) return;
    this.lastSessionId = id;
    const state = useRestaurantStore.getState();
    if (state.serverSessionId !== null && state.serverSessionId !== id) {
      state.clearServerState();
      showVisitNotice(noticeFor(snapshot.session));
    }
  }

  /** Brings the server's seating to the store's. Starts a session only once a table is chosen. */
  async syncSeating(): Promise<void> {
    const { tableId, guestCount } = useRestaurantStore.getState();
    const status = this.session.snapshot().status;
    if (status === "expired") return;
    if (tableId === null && status !== "active") return;
    try {
      await this.session.ensure({ tableId, guestCount });
      useVisitStore.setState({ startError: null });
    } catch (error) {
      if (isAbortError(error)) return;
      if (error instanceof ApiError && error.sessionLost) return; // the expiry banner takes over
      useVisitStore.setState({ startError: error instanceof ApiError ? error : null });
    }
  }

  /** After expiry: a session with the kept seating. Nothing from the old one is replayed. */
  async recover(): Promise<void> {
    if (useVisitStore.getState().recovering) return;
    const { tableId, guestCount } = useRestaurantStore.getState();
    useVisitStore.setState({ recovering: true });
    try {
      await this.session.recover({ tableId, guestCount });
      useVisitStore.setState({ startError: null });
    } catch (error) {
      if (!isAbortError(error)) useVisitStore.setState({ startError: error instanceof ApiError ? error : null });
    } finally {
      useVisitStore.setState({ recovering: false });
    }
  }

  /**
   * A new visit: fresh kitchen stock and nothing from before. Local state is
   * cleared first, so nothing old can be sent while the server catches up.
   */
  async startNewVisit(): Promise<void> {
    useRestaurantStore.getState().startNewSession();
    useVisitStore.setState({ startError: null, notice: null });
    const status = this.session.snapshot().status;
    try {
      if (status === "active") await this.session.reset();
      else if (status === "expired") await this.session.recover({ tableId: null, guestCount: 1 });
    } catch {
      // The next request reports any problem; nothing old is bound to the store any more.
    }
  }
}
