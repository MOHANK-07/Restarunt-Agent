/**
 * Same-origin HTTP for the backend under `/api`. The HttpOnly session cookie
 * goes with every request (`credentials: "same-origin"`); requests to any other
 * origin are refused by the browser (`mode: "same-origin"`). Every call has a
 * deadline, and a caller's abort is reported as an `AbortError`, separate from
 * timeouts. Nothing falls back to mock data.
 */
import { DecodeError, decode, isRecord, type Decoder } from "./decode";
import { decodeErrorEnvelope, type ErrorExtras } from "./wireErrors";
import { abortError, ApiError, isRetryableStatus, parseRetryAfter, SAFE_MESSAGES } from "./errors";

export type HttpMethod = "GET" | "POST" | "PATCH" | "PUT";

/** Turns `review` / `order` next to an error into domain objects. */
export type ErrorExtrasDecoder = (body: Record<string, unknown>) => ErrorExtras;

export interface SendSpec {
  method: HttpMethod;
  /** Path below the API base, starting with "/". */
  path: string;
  body?: unknown;
  accept?: string;
  signal?: AbortSignal;
  timeoutMs: number;
  /** Echoed on errors so the caller can retry with the same key. */
  requestKey?: string | null;
  errorExtras?: ErrorExtrasDecoder;
}

export interface JsonSpec<T> extends SendSpec {
  okStatuses: readonly number[];
  decode: Decoder<T>;
}

export interface ApiResponse<T> {
  data: T;
  status: number;
  requestId: string | null;
}

export interface OpenedResponse {
  response: Response;
  status: number;
  requestId: string | null;
  deadline: Deadline;
}

export interface HttpClientOptions {
  fetch?: typeof fetch;
  /** Same-origin path prefix. Default "/api". */
  basePath?: string;
  now?: () => number;
}

/** A caller signal joined with a restartable timeout. */
export interface Deadline {
  readonly signal: AbortSignal;
  restart(ms: number): void;
  timedOut(): boolean;
  callerAborted(): boolean;
  clear(): void;
}

export function createDeadline(caller: AbortSignal | undefined, ms: number): Deadline {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let timedOut = false;
  const onCallerAbort = () => controller.abort();
  if (caller?.aborted) controller.abort();
  else caller?.addEventListener("abort", onCallerAbort, { once: true });
  const restart = (next: number) => {
    if (timer !== undefined) clearTimeout(timer);
    timer = undefined;
    if (next > 0 && !controller.signal.aborted) {
      timer = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, next);
    }
  };
  restart(ms);
  return {
    signal: controller.signal,
    restart,
    timedOut: () => timedOut && !caller?.aborted,
    callerAborted: () => caller?.aborted === true,
    clear: () => {
      if (timer !== undefined) clearTimeout(timer);
      timer = undefined;
      caller?.removeEventListener("abort", onCallerAbort);
    },
  };
}

/** Maps a thrown fetch/body error to AbortError, a timeout or a network error. */
export function translateFailure(error: unknown, deadline: Deadline, requestKey: string | null = null): unknown {
  if (deadline.callerAborted()) return abortError();
  if (deadline.timedOut()) {
    return new ApiError({ kind: "timeout", code: "timeout", message: SAFE_MESSAGES.timeout, retryable: true, requestKey });
  }
  if (error instanceof ApiError) return error;
  // fetch and body reads fail with TypeError (or a DOMException) when the connection breaks.
  if (error instanceof TypeError || (typeof DOMException !== "undefined" && error instanceof DOMException)) {
    return new ApiError({ kind: "network", code: "network_error", message: SAFE_MESSAGES.network, retryable: true, requestKey });
  }
  return new ApiError({ kind: "protocol", code: "invalid_response", message: SAFE_MESSAGES.protocol, requestKey });
}

function isJsonResponse(response: Response): boolean {
  const type = response.headers.get("content-type") ?? "";
  return /\bjson\b/i.test(type);
}

/** An error from a backend error envelope (also used for SSE error results). */
export function errorFromBody(
  body: unknown,
  status: number,
  headers: { requestId: string | null; retryAfterSeconds: number | null },
  requestKey: string | null,
  extras?: ErrorExtrasDecoder,
): ApiError {
  const envelope = decodeErrorEnvelope(body);
  if (envelope) {
    let extra: ErrorExtras = {};
    if (extras && isRecord(body)) {
      try {
        extra = extras(body);
      } catch {
        // The error stands on its own when its extras cannot be read.
      }
    }
    return new ApiError({
      kind: "http",
      code: envelope.code,
      message: envelope.message,
      status,
      requestId: envelope.requestId ?? headers.requestId,
      retryAfterSeconds: headers.retryAfterSeconds,
      retryable: isRetryableStatus(status, envelope.code),
      details: envelope.details,
      requestKey,
      ...extra,
    });
  }
  // The backend always answers with its JSON envelope. Anything else comes from a proxy or
  // host in front of it: a 404 there means no backend is serving /api (yet).
  const upstream = status === 404 || status === 502 || status === 503 || status === 504;
  return new ApiError({
    kind: "http",
    code: upstream ? "upstream_unavailable" : "http_error",
    message: upstream || status >= 500 ? SAFE_MESSAGES.unavailable : SAFE_MESSAGES.http,
    status,
    requestId: headers.requestId,
    retryAfterSeconds: headers.retryAfterSeconds,
    retryable: upstream || isRetryableStatus(status, ""),
    requestKey,
  });
}

function protocolError(requestKey: string | null, status: number | null, path?: string): ApiError {
  return new ApiError({
    kind: "protocol",
    code: "invalid_response",
    message: SAFE_MESSAGES.protocol,
    status,
    requestKey,
    details: path ? [{ location: path.split("."), message: "Unexpected value", type: "invalid_response" }] : [],
  });
}

export class HttpClient {
  private readonly fetchImpl: typeof fetch;
  private readonly basePath: string;
  private readonly now: () => number;

  constructor(options: HttpClientOptions = {}) {
    const basePath = options.basePath ?? "/api";
    // Relative and same-origin only: "//host" would be another origin.
    if (!/^\/(?!\/)[A-Za-z0-9/_-]*$/.test(basePath) || basePath.endsWith("/")) {
      throw new Error('basePath must be a same-origin path such as "/api".');
    }
    this.basePath = basePath;
    if (options.fetch) this.fetchImpl = options.fetch;
    // Called through a wrapper: browsers reject fetch invoked on another receiver.
    else if (typeof fetch === "function") this.fetchImpl = (input, init) => fetch(input, init);
    else throw new Error("fetch is not available.");
    this.now = options.now ?? Date.now;
  }

  /** Sends a request and resolves once headers arrive. Non-OK statuses throw. */
  async open(spec: SendSpec & { okStatuses: readonly number[] }): Promise<OpenedResponse> {
    if (!spec.path.startsWith("/") || spec.path.startsWith("//")) throw new Error("path must start with a single /");
    const deadline = createDeadline(spec.signal, spec.timeoutMs);
    const requestKey = spec.requestKey ?? null;
    const headers: Record<string, string> = { Accept: spec.accept ?? "application/json" };
    const init: RequestInit = {
      method: spec.method,
      headers,
      credentials: "same-origin",
      mode: "same-origin",
      cache: "no-store",
      signal: deadline.signal,
    };
    if (spec.body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(spec.body);
    }
    let response: Response;
    try {
      if (deadline.callerAborted()) throw abortError();
      response = await this.fetchImpl(`${this.basePath}${spec.path}`, init);
    } catch (error) {
      deadline.clear();
      throw translateFailure(error, deadline, requestKey);
    }
    const requestId = response.headers.get("x-request-id");
    if (!spec.okStatuses.includes(response.status)) {
      try {
        let body: unknown = null;
        if (isJsonResponse(response)) {
          try {
            body = JSON.parse(await response.text());
          } catch (error) {
            if (deadline.callerAborted() || deadline.timedOut()) throw error;
            body = null;
          }
        } else {
          response.body?.cancel().catch(() => undefined);
        }
        throw errorFromBody(
          body,
          response.status,
          { requestId, retryAfterSeconds: parseRetryAfter(response.headers.get("retry-after"), this.now()) },
          requestKey,
          spec.errorExtras,
        );
      } catch (error) {
        throw translateFailure(error, deadline, requestKey);
      } finally {
        deadline.clear();
      }
    }
    return { response, status: response.status, requestId, deadline };
  }

  /** A JSON request whose answer is checked with `decode`. */
  async json<T>(spec: JsonSpec<T>): Promise<ApiResponse<T>> {
    const opened = await this.open(spec);
    const { response, deadline } = opened;
    const requestKey = spec.requestKey ?? null;
    try {
      if (!isJsonResponse(response)) {
        response.body?.cancel().catch(() => undefined);
        throw protocolError(requestKey, response.status);
      }
      let raw: unknown;
      try {
        raw = JSON.parse(await response.text());
      } catch (error) {
        if (deadline.callerAborted() || deadline.timedOut() || !(error instanceof SyntaxError)) throw error;
        throw protocolError(requestKey, response.status);
      }
      try {
        return { data: decode(spec.decode, raw), status: response.status, requestId: opened.requestId };
      } catch (error) {
        if (error instanceof DecodeError) throw protocolError(requestKey, response.status, error.path);
        throw error;
      }
    } catch (error) {
      throw translateFailure(error, deadline, requestKey);
    } finally {
      deadline.clear();
    }
  }
}
