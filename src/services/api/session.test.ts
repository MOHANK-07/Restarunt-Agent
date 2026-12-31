import { describe, expect, it } from "vitest";
import type { SessionSnapshot } from "@/types/session";
import { ApiError, isAbortError } from "./errors";
import { HttpClient } from "./http";
import { SessionManager } from "./session";
import { apiError, createFakeFetch, json, wireSession } from "./testing/fakeBackend";

const TIMEOUTS = { startMs: 1000, requestMs: 1000 };

function setup() {
  const fake = createFakeFetch();
  const session = new SessionManager(new HttpClient({ fetch: fake.fetch }), TIMEOUTS);
  const snapshots: SessionSnapshot[] = [];
  session.subscribe((snapshot) => snapshots.push(snapshot));
  return { fake, session, snapshots };
}

/** A promise with its resolver, to hold a response until the test releases it. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

async function failure(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    return error as ApiError;
  }
  throw new Error("expected a failure");
}

const patchEcho = (call: { body: unknown }) => {
  const body = call.body as Record<string, unknown>;
  return json(200, wireSession({ ...(body.tableId !== undefined ? { tableId: body.tableId } : {}), ...(body.guestCount ? { guestCount: body.guestCount } : {}) }));
};

describe("SessionManager.ensure", () => {
  it("reuses the session behind the cookie instead of creating one", async () => {
    const { fake, session } = setup();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    const info = await session.ensure({ tableId: "T3", guestCount: 2 });
    expect(info).toMatchObject({ sessionId: "s-public-0001", tableId: "T3", guestCount: 2, origin: "resumed" });
    expect(info.expiresAt).toBe(Date.UTC(2026, 11, 30, 9, 30));
    expect(fake.count("POST /api/sessions")).toBe(0);
    expect(session.snapshot()).toMatchObject({ status: "active", generation: 1 });
  });

  it("creates a session with the chosen seating when there is none", async () => {
    const { fake, session } = setup();
    fake.on("GET /api/sessions/current", () => apiError(401, "session_required", "No demo session."));
    fake.on("POST /api/sessions", () => json(201, wireSession({ tableId: "T5", guestCount: 4 })));
    const info = await session.ensure({ tableId: "T5", guestCount: 4 });
    expect(info).toMatchObject({ tableId: "T5", guestCount: 4, origin: "created" });
    expect(fake.bodies("POST /api/sessions")).toEqual([{ tableId: "T5", guestCount: 4 }]);
  });

  it("shares one start between concurrent callers", async () => {
    const { fake, session } = setup();
    const gate = deferred<Response>();
    fake.on("GET /api/sessions/current", () => apiError(401, "session_expired", "Ended."));
    fake.on("POST /api/sessions", () => gate.promise);
    const starts = [session.ensure({ tableId: "T3", guestCount: 2 }), session.ensure(), session.ensure()];
    await new Promise((resolve) => setTimeout(resolve, 5));
    gate.resolve(json(201, wireSession()));
    const results = await Promise.all(starts);
    expect(new Set(results.map((info) => info.sessionId)).size).toBe(1);
    expect(fake.count("GET /api/sessions/current")).toBe(1);
    expect(fake.count("POST /api/sessions")).toBe(1);
  });

  it("lets one waiter stop waiting without cancelling the shared start", async () => {
    const { fake, session } = setup();
    const gate = deferred<Response>();
    fake.on("GET /api/sessions/current", () => gate.promise);
    const controller = new AbortController();
    const leaving = session.ensure(undefined, { signal: controller.signal });
    const staying = session.ensure();
    controller.abort();
    expect(isAbortError(await leaving.catch((error: unknown) => error))).toBe(true);
    gate.resolve(json(200, wireSession()));
    expect((await staying).sessionId).toBe("s-public-0001");
  });

  it("syncs the latest table and guests; intermediate choices are skipped", async () => {
    const { fake, session } = setup();
    fake.on("GET /api/sessions/current", () => json(200, wireSession({ tableId: null, guestCount: 1 })));
    const gate = deferred<void>();
    fake.on(
      "PATCH /api/sessions/current",
      async (call) => {
        await gate.promise;
        return patchEcho(call);
      },
      patchEcho,
    );
    const first = session.ensure({ tableId: "T1", guestCount: 1 });
    await new Promise((resolve) => setTimeout(resolve, 5));
    const second = session.ensure({ tableId: "T2", guestCount: 1 });
    const third = session.ensure({ tableId: "T6", guestCount: 3 });
    gate.resolve();
    const results = await Promise.all([first, second, third]);
    expect(fake.bodies("PATCH /api/sessions/current")).toEqual([{ tableId: "T1" }, { tableId: "T6", guestCount: 3 }]);
    for (const info of results) expect(info).toMatchObject({ tableId: "T6", guestCount: 3 });
  });

  it("sends nothing when the seating already matches", async () => {
    const { fake, session } = setup();
    fake.on("GET /api/sessions/current", () => json(200, wireSession()));
    await session.ensure({ tableId: "T3", guestCount: 2 });
    await session.ensure({ tableId: "T3", guestCount: 2 });
    expect(fake.calls).toHaveLength(1);
  });

  it("reports the demo capacity limit with Retry-After and can start later", async () => {
    const { fake, session } = setup();
    fake.on("GET /api/sessions/current", () => apiError(401, "session_required", "No demo session."));
    fake.on(
      "POST /api/sessions",
      () => apiError(503, "session_limit_reached", "The demo is at capacity.", {}, { "retry-after": "120" }),
      () => json(201, wireSession()),
    );
    const error = await failure(session.ensure({ tableId: "T3", guestCount: 2 }));
    expect(error).toMatchObject({ code: "session_limit_reached", retryAfterSeconds: 120, retryable: true });
    expect(session.snapshot().status).toBe("idle");
    expect((await session.ensure()).origin).toBe("created");
  });
});

describe("SessionManager expiry and recovery", () => {
  async function activeSession() {
    const context = setup();
    context.fake.on("GET /api/sessions/current", () => json(200, wireSession({ tableId: "T4", guestCount: 3 })));
    await context.session.ensure({ tableId: "T4", guestCount: 3 });
    return context;
  }

  it("turns expired on a 401 and refuses work until recover(); nothing is replayed", async () => {
    const { fake, session } = await activeSession();
    fake.on("GET /api/assistant/draft", () => apiError(401, "session_expired", "This demo session has ended."));
    const http = new HttpClient({ fetch: fake.fetch });
    const call = () => http.json({ method: "GET", path: "/assistant/draft", okStatuses: [200], decode: (v) => v, timeoutMs: 1000 });
    const error = await failure(session.run(call));
    expect(error).toMatchObject({ code: "session_expired", sessionLost: true });
    expect(session.snapshot()).toMatchObject({ status: "expired", session: null, expired: { sessionId: "s-public-0001", tableId: "T4" } });

    const before = fake.calls.length;
    expect(await failure(session.ensure())).toMatchObject({ kind: "local", code: "session_expired" });
    expect(await failure(session.run(call))).toMatchObject({ kind: "local", code: "session_expired" });
    expect(fake.calls.length).toBe(before);

    fake.on("GET /api/sessions/current", () => apiError(401, "session_required", "No demo session."));
    fake.on("POST /api/sessions", () => json(201, wireSession({ sessionId: "s-public-0002", tableId: "T4", guestCount: 3 })));
    const recovered = await session.recover();
    expect(recovered).toMatchObject({ sessionId: "s-public-0002", tableId: "T4", guestCount: 3, origin: "recovered" });
    expect(fake.bodies("POST /api/sessions")).toEqual([{ tableId: "T4", guestCount: 3 }]);
    expect(fake.count("GET /api/assistant/draft")).toBe(1);
    expect(session.snapshot()).toMatchObject({ status: "active", generation: 2, expired: null });
  });

  it("recovery adopts a session another tab already started", async () => {
    const { fake, session } = await activeSession();
    fake.on("PATCH /api/sessions/current", () => apiError(401, "session_expired", "Ended."));
    await failure(session.ensure({ tableId: "T5", guestCount: 3 }));
    expect(session.snapshot().status).toBe("expired");
    fake.on("GET /api/sessions/current", () => json(200, wireSession({ sessionId: "s-other-tab", tableId: "T5", guestCount: 3 })));
    const recovered = await session.recover();
    expect(recovered).toMatchObject({ sessionId: "s-other-tab", origin: "recovered" });
    expect(fake.count("POST /api/sessions")).toBe(0);
  });

  it("ignores a stale 401 from a request started before a reset", async () => {
    const { fake, session } = await activeSession();
    const gate = deferred<Response>();
    fake.on("GET /api/assistant/draft", () => gate.promise);
    fake.on("POST /api/sessions/reset", () => json(200, wireSession({ sessionId: "s-public-0003", tableId: "T4", guestCount: 3 })));
    const http = new HttpClient({ fetch: fake.fetch });
    const old = session.run(() => http.json({ method: "GET", path: "/assistant/draft", okStatuses: [200], decode: (v) => v, timeoutMs: 1000 }));
    const reset = await session.reset();
    expect(reset).toMatchObject({ sessionId: "s-public-0003", origin: "reset" });
    gate.resolve(apiError(401, "session_expired", "Ended."));
    await failure(old);
    expect(session.snapshot()).toMatchObject({ status: "active", session: { sessionId: "s-public-0003" } });
  });

  it("refuses work for another session's review or order", async () => {
    const { session } = await activeSession();
    expect(() => session.assertCurrent("s-public-0001")).not.toThrow();
    expect(() => session.assertCurrent("s-old")).toThrowError(expect.objectContaining({ code: "session_changed" }));
  });

  it("refresh notices a session replaced in another tab", async () => {
    const { fake, session } = await activeSession();
    fake.on("GET /api/sessions/current", () => json(200, wireSession({ sessionId: "s-replaced", tableId: "T4", guestCount: 3 })));
    const info = await session.refresh();
    expect(info.sessionId).toBe("s-replaced");
    expect(session.snapshot().generation).toBe(2);
  });
});
