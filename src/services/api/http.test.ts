import { describe, expect, it } from "vitest";
import { integer, object, string } from "./decode";
import { ApiError, isAbortError, parseRetryAfter } from "./errors";
import { HttpClient } from "./http";
import { apiError, createFakeFetch, json } from "./testing/fakeBackend";

const decodeStatus = object({ status: string });

function client(fake = createFakeFetch()) {
  return { fake, http: new HttpClient({ fetch: fake.fetch }) };
}

async function failure(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error("expected a failure");
}

describe("HttpClient", () => {
  it("calls the same origin under /api with the cookie and no caching", async () => {
    const { fake, http } = client();
    fake.on("POST /api/cart/quote", () => json(200, { status: "ok" }));
    const result = await http.json({ method: "POST", path: "/cart/quote", body: { items: [] }, okStatuses: [200], decode: decodeStatus, timeoutMs: 1000 });
    expect(result).toEqual({ data: { status: "ok" }, status: 200, requestId: "req-test-0001" });
    const [call] = fake.calls;
    expect(call.url).toBe("/api/cart/quote");
    expect(call.credentials).toBe("same-origin");
    expect(call.mode).toBe("same-origin");
    expect(call.headers.accept).toBe("application/json");
    expect(call.headers["content-type"]).toBe("application/json");
  });

  it("refuses a base path that could reach another origin", () => {
    const fake = createFakeFetch();
    for (const basePath of ["//evil.example/api", "https://evil.example/api", "api", "/api/"]) {
      expect(() => new HttpClient({ fetch: fake.fetch, basePath })).toThrow();
    }
  });

  it("reads the backend error envelope with status metadata", async () => {
    const { fake, http } = client();
    fake.on("GET /api/sessions/current", () =>
      json(
        503,
        {
          error: {
            code: "session_limit_reached",
            message: "The demo is at capacity. Please try again in a few minutes.",
            requestId: "4f1c2a00",
            details: [{ location: ["body", "items", 0, "quantity"], message: "Input should be a valid integer", type: "int_type" }],
          },
        },
        { "retry-after": "120" },
      ),
    );
    const error = await failure(http.json({ method: "GET", path: "/sessions/current", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000 }));
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      kind: "http",
      code: "session_limit_reached",
      status: 503,
      requestId: "4f1c2a00",
      retryAfterSeconds: 120,
      retryable: true,
      message: "The demo is at capacity. Please try again in a few minutes.",
    });
    expect((error as ApiError).details[0]).toEqual({ location: ["body", "items", 0, "quantity"], message: "Input should be a valid integer", type: "int_type" });
  });

  it("marks conflicts as not retryable and session errors as session lost", async () => {
    const { fake, http } = client();
    fake.on("POST /api/orders/decision", () => apiError(409, "review_stale", "Old version."));
    fake.on("GET /api/assistant/draft", () => apiError(401, "session_expired", "Ended."));
    const stale = (await failure(http.json({ method: "POST", path: "/orders/decision", body: {}, okStatuses: [200], decode: decodeStatus, timeoutMs: 1000 }))) as ApiError;
    expect(stale).toMatchObject({ code: "review_stale", retryable: false, sessionLost: false });
    const lost = (await failure(http.json({ method: "GET", path: "/assistant/draft", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000 }))) as ApiError;
    expect(lost.sessionLost).toBe(true);
  });

  it("never exposes an HTML or text error body", async () => {
    const { fake, http } = client();
    fake.on("GET /api/menu", () => new Response("<html>secret upstream page token=abc</html>", { status: 502, headers: { "content-type": "text/html" } }));
    const error = (await failure(http.json({ method: "GET", path: "/menu", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000 }))) as ApiError;
    expect(error).toMatchObject({ kind: "http", code: "upstream_unavailable", status: 502, retryable: true });
    expect(JSON.stringify({ ...error, message: error.message })).not.toContain("secret");
  });

  it("treats a non-JSON 404 as no backend behind /api, with a helpful message", async () => {
    const { fake, http } = client();
    fake.on("GET /api/menu", () => new Response("<!DOCTYPE html><title>404</title>", { status: 404, headers: { "content-type": "text/html" } }));
    const error = (await failure(http.json({ method: "GET", path: "/menu", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000 }))) as ApiError;
    expect(error).toMatchObject({ code: "upstream_unavailable", status: 404, retryable: true, message: "Baratie is not available right now. Please try again in a moment." });
  });

  it("reports malformed or unexpected answers as protocol errors without their content", async () => {
    const { fake, http } = client();
    fake.on(
      "GET /api/menu",
      () => new Response("{not json", { status: 200, headers: { "content-type": "application/json" } }),
      () => json(200, { status: 42, leaked: "do-not-show" }),
      () => new Response("plain", { status: 200, headers: { "content-type": "text/plain" } }),
    );
    const spec = { method: "GET" as const, path: "/menu", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000 };
    const notJson = (await failure(http.json(spec))) as ApiError;
    expect(notJson).toMatchObject({ kind: "protocol", code: "invalid_response", status: 200 });
    const wrongShape = (await failure(http.json(spec))) as ApiError;
    expect(wrongShape.details[0].location).toEqual(["response", "status"]);
    expect(JSON.stringify(wrongShape.details) + wrongShape.message).not.toContain("do-not-show");
    expect(await failure(http.json(spec))).toMatchObject({ kind: "protocol" });
  });

  it("maps a failed connection to a retryable network error without the URL", async () => {
    const { fake, http } = client();
    fake.on("GET /api/menu", () => {
      throw new TypeError("Failed to fetch https://internal.example/api/menu");
    });
    const error = (await failure(http.json({ method: "GET", path: "/menu", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000, requestKey: "turn-0000000000000009" }))) as ApiError;
    expect(error).toMatchObject({ kind: "network", code: "network_error", retryable: true, requestKey: "turn-0000000000000009" });
    expect(error.message).not.toContain("internal.example");
  });

  it("times out a slow backend (cold start) as a retryable timeout and aborts the request", async () => {
    const { fake, http } = client();
    fake.on("GET /api/menu", () => new Promise<Response>(() => undefined));
    const error = (await failure(http.json({ method: "GET", path: "/menu", okStatuses: [200], decode: decodeStatus, timeoutMs: 20 }))) as ApiError;
    expect(error).toMatchObject({ kind: "timeout", code: "timeout", retryable: true });
    expect(fake.calls[0].signal?.aborted).toBe(true);
  });

  it("reports the caller's abort as AbortError, not as a timeout", async () => {
    const { fake, http } = client();
    fake.on("GET /api/menu", () => new Promise<Response>(() => undefined));
    const controller = new AbortController();
    const pending = http.json({ method: "GET", path: "/menu", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000, signal: controller.signal });
    controller.abort();
    expect(isAbortError(await failure(pending))).toBe(true);
    const already = http.json({ method: "GET", path: "/menu", okStatuses: [200], decode: decodeStatus, timeoutMs: 1000, signal: controller.signal });
    expect(isAbortError(await failure(already))).toBe(true);
  });

  it("only accepts the expected success statuses", async () => {
    const { fake, http } = client();
    fake.on("POST /api/sessions", () => json(200, { status: "ok" }));
    const error = await failure(http.json({ method: "POST", path: "/sessions", okStatuses: [201], decode: object({ n: integer() }), timeoutMs: 1000 }));
    expect(error).toMatchObject({ kind: "http", status: 200 });
  });
});

describe("Retry-After", () => {
  it("reads seconds and HTTP dates, capped at an hour", () => {
    const now = Date.UTC(2026, 11, 30, 9, 0, 0);
    expect(parseRetryAfter("2", now)).toBe(2);
    expect(parseRetryAfter("99999", now)).toBe(3600);
    expect(parseRetryAfter(new Date(now + 30_000).toUTCString(), now)).toBe(30);
    expect(parseRetryAfter("soon", now)).toBeNull();
    expect(parseRetryAfter(null, now)).toBeNull();
  });
});
