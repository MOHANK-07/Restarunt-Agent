/**
 * The visitor's backend session (cookie `baratie_session`, HttpOnly, Path=/api).
 *
 * - `ensure` reuses the session behind the cookie (`GET /sessions/current`)
 *   before creating one, shares one start between concurrent callers, and then
 *   brings the server's table and guest count to the latest values asked for.
 * - When the active session ends (401 `session_expired` / `session_required`),
 *   the manager turns `expired` and refuses further work. Nothing is replayed
 *   and no new session is created until the UI calls `recover()`, which keeps
 *   the seating. Orders bound to the old session can never be confirmed in the
 *   new one (`assertCurrent`).
 */
import type { RequestOptions, SessionService } from "@/services/contracts";
import type { Seating, SessionInfo, SessionOrigin, SessionSnapshot, SessionStatus } from "@/types/session";
import { integer, nullable, object, string, type Decoder } from "./decode";
import { timestamp } from "./convert";
import { abortError, ApiError, localError, SAFE_MESSAGES } from "./errors";
import type { HttpClient } from "./http";
import { guestCount, tableId } from "./wireOrders";

type SessionData = Omit<SessionInfo, "origin">;

const sessionData: Decoder<SessionData> = object({
  sessionId: string,
  tableId: nullable(tableId),
  guestCount,
  createdAt: timestamp,
  lastActiveAt: timestamp,
  expiresAt: timestamp,
  idleTimeoutMinutes: integer(1, 1440),
});

export interface SessionTimeouts {
  /** First contact; allows for a cold start of the backend. */
  startMs: number;
  requestMs: number;
}

/** Bounds the seating loop if the seating keeps changing while it runs. */
const MAX_SEATING_ROUNDS = 8;

function sameSeating(a: Seating, b: Seating): boolean {
  return a.tableId === b.tableId && a.guestCount === b.guestCount;
}

/** Waits for a shared promise, but lets this caller stop waiting on abort. */
export function raceAbort<T>(promise: Promise<T>, signal: AbortSignal | undefined): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) return Promise.reject(abortError());
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(abortError());
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error: unknown) => {
        signal.removeEventListener("abort", onAbort);
        reject(error);
      },
    );
  });
}

export class SessionManager implements SessionService {
  private status: SessionStatus = "idle";
  private session: SessionInfo | null = null;
  private expiredSession: SessionInfo | null = null;
  private generation = 0;
  private desired: Seating | null = null;
  private starting: Promise<SessionInfo> | null = null;
  private syncing: Promise<SessionInfo> | null = null;
  private recovering: Promise<SessionInfo> | null = null;
  private resetting: Promise<SessionInfo> | null = null;
  private readonly listeners = new Set<(snapshot: SessionSnapshot) => void>();
  private current: SessionSnapshot = { status: "idle", session: null, expired: null, generation: 0 };

  constructor(
    private readonly http: HttpClient,
    private readonly timeouts: SessionTimeouts,
  ) {}

  /** The same object until the next change, so React's useSyncExternalStore can use it. */
  snapshot(): SessionSnapshot {
    return this.current;
  }

  subscribe(listener: (snapshot: SessionSnapshot) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /**
   * The active session, started if needed, with the server's seating synced to
   * `seating` (or the latest seating asked for). Throws `session_expired`
   * after the session ended; call `recover()` then.
   */
  async ensure(seating?: Seating, options: RequestOptions = {}): Promise<SessionInfo> {
    if (seating) this.desired = { tableId: seating.tableId, guestCount: seating.guestCount };
    if (this.status === "expired") throw this.expiredError();
    if (this.status !== "active") await raceAbort(this.start(), options.signal);
    return this.settleSeating(options);
  }

  /** Changes the table and/or guest count; the last call wins. */
  updateSeating(seating: Seating, options: RequestOptions = {}): Promise<SessionInfo> {
    return this.ensure(seating, options);
  }

  /**
   * After expiry: reuses a session another tab may have started, or creates a
   * new one with the retained seating. Never replays earlier requests.
   */
  async recover(seating?: Seating, options: RequestOptions = {}): Promise<SessionInfo> {
    if (seating) this.desired = { tableId: seating.tableId, guestCount: seating.guestCount };
    if (this.status !== "expired") return this.ensure(undefined, options);
    if (!this.desired && this.expiredSession) {
      this.desired = { tableId: this.expiredSession.tableId, guestCount: this.expiredSession.guestCount };
    }
    if (!this.recovering) {
      const run = this.resumeOrCreate("recovered").then((info) => {
        this.activate(info);
        return info;
      });
      this.recovering = run.finally(() => {
        this.recovering = null;
      });
    }
    await raceAbort(this.recovering, options.signal);
    return this.ensure(undefined, options);
  }

  /** A new session with fresh kitchen stock and the same seating (`POST /sessions/reset`). */
  async reset(options: RequestOptions = {}): Promise<SessionInfo> {
    if (!this.resetting) {
      this.requireActive();
      const generation = this.generation;
      const run = this.track(generation, () =>
        this.http.json({ method: "POST", path: "/sessions/reset", okStatuses: [200], decode: sessionData, timeoutMs: this.timeouts.requestMs }),
      ).then(({ data }) => {
        const info: SessionInfo = { ...data, origin: "reset" };
        this.activate(info);
        return info;
      });
      this.resetting = run.finally(() => {
        this.resetting = null;
      });
    }
    await raceAbort(this.resetting, options.signal);
    return this.ensure(undefined, options);
  }

  /**
   * Re-reads the session behind the cookie, for example after `review_not_found`:
   * another tab may have replaced it. A different session becomes current.
   */
  async refresh(options: RequestOptions = {}): Promise<SessionInfo> {
    const current = this.requireActive();
    const generation = this.generation;
    const { data } = await this.track(generation, () =>
      this.http.json({
        method: "GET",
        path: "/sessions/current",
        okStatuses: [200],
        decode: sessionData,
        timeoutMs: this.timeouts.requestMs,
        signal: options.signal,
      }),
    );
    if (generation !== this.generation) return this.requireActive();
    if (data.sessionId !== current.sessionId) {
      this.activate({ ...data, origin: "resumed" });
    } else {
      this.session = { ...data, origin: current.origin };
      this.notify();
    }
    return this.requireActive();
  }

  /** The active session, or `session_expired` / `session_required` without any request. */
  requireActive(): SessionInfo {
    if (this.status === "active" && this.session) return this.session;
    if (this.status === "expired") throw this.expiredError();
    throw new ApiError({ kind: "local", code: "session_required", message: "Choose your table to start your visit." });
  }

  /** Refuses work for a review or order of another session (after expiry, reset or recovery). */
  assertCurrent(sessionId: string): SessionInfo {
    const session = this.requireActive();
    if (session.sessionId !== sessionId) {
      throw localError("session_changed", SAFE_MESSAGES.sessionChanged);
    }
    return session;
  }

  /**
   * Runs a request for the session once any start or seating change in flight
   * has finished (so a service request goes to the table just chosen). A lost
   * session marks it expired; after expiry nothing is sent.
   */
  async run<T>(work: (session: SessionInfo) => Promise<T>, options: RequestOptions = {}): Promise<T> {
    const session = await this.ensure(undefined, options);
    return this.track(this.generation, () => work(session));
  }

  /** Records a failure of a request started in `generation` (for streams). */
  noteFailure(error: unknown, generation: number): void {
    if (!(error instanceof ApiError) || error.kind !== "http" || !error.sessionLost) return;
    // Requests started before a reset or recovery may still fail with the old cookie.
    if (this.status !== "active" || generation !== this.generation) return;
    this.expiredSession = this.session;
    this.session = null;
    this.status = "expired";
    this.notify();
  }

  get currentGeneration(): number {
    return this.generation;
  }

  private async track<T>(generation: number, work: () => Promise<T>): Promise<T> {
    try {
      return await work();
    } catch (error) {
      this.noteFailure(error, generation);
      throw error;
    }
  }

  private expiredError(): ApiError {
    return new ApiError({ kind: "local", code: "session_expired", message: SAFE_MESSAGES.sessionExpired });
  }

  private start(): Promise<SessionInfo> {
    if (!this.starting) {
      this.setStatus("starting");
      const run = this.resumeOrCreate(null).then(
        (info) => {
          this.activate(info);
          return info;
        },
        (error: unknown) => {
          if (this.status === "starting") this.setStatus("idle");
          throw error;
        },
      );
      this.starting = run.finally(() => {
        this.starting = null;
      });
    }
    return this.starting;
  }

  /** Reuses the cookie's session, or creates one with the wanted seating. */
  private async resumeOrCreate(origin: Extract<SessionOrigin, "recovered"> | null): Promise<SessionInfo> {
    try {
      const { data } = await this.http.json({
        method: "GET",
        path: "/sessions/current",
        okStatuses: [200],
        decode: sessionData,
        timeoutMs: this.timeouts.startMs,
      });
      return { ...data, origin: origin ?? "resumed" };
    } catch (error) {
      if (!(error instanceof ApiError) || error.kind !== "http" || !error.sessionLost) throw error;
    }
    const seating = this.desired ?? { tableId: null, guestCount: 1 };
    const { data } = await this.http.json({
      method: "POST",
      path: "/sessions",
      body: { tableId: seating.tableId, guestCount: seating.guestCount },
      okStatuses: [201],
      decode: sessionData,
      timeoutMs: this.timeouts.startMs,
    });
    return { ...data, origin: origin ?? "created" };
  }

  private activate(info: SessionInfo): void {
    this.session = info;
    this.expiredSession = null;
    this.status = "active";
    this.generation++;
    this.notify();
  }

  /** Resolves once the server's seating matches the latest wanted seating. */
  private async settleSeating(options: RequestOptions): Promise<SessionInfo> {
    for (let round = 0; round < MAX_SEATING_ROUNDS; round++) {
      const session = this.requireActive();
      if (!this.desired || sameSeating(this.desired, session)) return session;
      if (!this.syncing) {
        this.syncing = this.patchSeating().finally(() => {
          this.syncing = null;
        });
      }
      await raceAbort(this.syncing, options.signal);
    }
    return this.requireActive();
  }

  /** One PATCH towards the wanted seating; a newer wish is handled by the next round. */
  private async patchSeating(): Promise<SessionInfo> {
    const session = this.requireActive();
    const want = this.desired;
    if (!want || sameSeating(want, session)) return session;
    const body: Record<string, unknown> = {};
    if (want.tableId !== session.tableId) body.tableId = want.tableId;
    if (want.guestCount !== session.guestCount) body.guestCount = want.guestCount;
    const generation = this.generation;
    const { data } = await this.track(generation, () =>
      this.http.json({
        method: "PATCH",
        path: "/sessions/current",
        body,
        okStatuses: [200],
        decode: sessionData,
        timeoutMs: this.timeouts.requestMs,
      }),
    );
    // A reset or recovery in between owns the session now; drop this answer.
    if (generation === this.generation && this.session && data.sessionId === this.session.sessionId) {
      this.session = { ...data, origin: this.session.origin };
      this.notify();
    }
    return this.requireActive();
  }

  private setStatus(status: SessionStatus): void {
    this.status = status;
    this.notify();
  }

  private notify(): void {
    const snapshot: SessionSnapshot = { status: this.status, session: this.session, expired: this.expiredSession, generation: this.generation };
    this.current = snapshot;
    for (const listener of this.listeners) listener(snapshot);
  }
}
