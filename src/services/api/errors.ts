/**
 * One error type for every backend call. Messages are safe to show: they are
 * either the backend's customer-facing message from its error envelope or a
 * generic sentence. Response bodies, URLs, headers and cookies never end up in
 * an error.
 */
import type { OrderReview, PlacedOrderDetails } from "@/types/orderReview";

/**
 * - `http`: the backend answered with an error status.
 * - `network`: the request or stream broke before an answer arrived.
 * - `timeout`: no answer within the time allowed (a cold start can cause this).
 * - `protocol`: the answer was not what this client understands.
 * - `local`: refused in the browser before anything was sent.
 */
export type ApiErrorKind = "http" | "network" | "timeout" | "protocol" | "local";

export type ServerErrorCode =
  | "bad_request"
  | "not_found"
  | "method_not_allowed"
  | "payload_too_large"
  | "unsupported_media_type"
  | "validation_error"
  | "internal_error"
  | "http_error"
  | "session_required"
  | "session_expired"
  | "session_limit_reached"
  | "service_unavailable"
  | "ai_error"
  | "ai_message_invalid"
  | "ai_busy"
  | "ai_rate_limited"
  | "ai_session_limit"
  | "ai_daily_limit"
  | "ai_timeout"
  | "ai_workflow_limit"
  | "ai_request_key_conflict"
  | "ai_request_in_progress"
  | "ai_request_failed"
  | "ai_unavailable"
  | "turn_in_progress"
  | "table_required"
  | "service_request_conflict"
  | "service_request_limit"
  | "review_not_found"
  | "review_expired"
  | "review_busy"
  | "review_closed"
  | "review_stale"
  | "review_changed"
  | "review_key_conflict"
  | "decision_rejected"
  | "seating_mismatch"
  | "cart_changed"
  | "order_empty"
  | "order_needs_edit"
  | "order_key_conflict"
  | "order_not_found"
  | "order_unavailable"
  | "ordering_closed";

export type ClientErrorCode =
  | "network_error"
  | "timeout"
  | "stream_interrupted"
  | "invalid_response"
  | "upstream_unavailable"
  | "invalid_request"
  | "decision_not_offered"
  | "review_not_ready"
  | "session_changed"
  | "browser_only"
  | "mock_only";

/** Known codes, plus any newer server code (kept as sent). */
export type ApiErrorCode = ServerErrorCode | ClientErrorCode | (string & {});

export interface ApiErrorDetail {
  /** Field path such as ["body", "items", 0, "quantity"]; never the submitted value. */
  location: (string | number)[];
  message: string;
  type: string;
}

export interface ApiErrorInit {
  kind: ApiErrorKind;
  code: ApiErrorCode;
  message: string;
  status?: number | null;
  requestId?: string | null;
  retryAfterSeconds?: number | null;
  retryable?: boolean;
  details?: readonly ApiErrorDetail[];
  review?: OrderReview | null;
  order?: PlacedOrderDetails | null;
  requestKey?: string | null;
}

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly code: ApiErrorCode;
  /** HTTP status, or the status carried by an SSE error result. */
  readonly status: number | null;
  /** Matches the backend's `X-Request-ID`, for support. */
  readonly requestId: string | null;
  readonly retryAfterSeconds: number | null;
  /** The same request (same key or version) may be sent again safely. */
  readonly retryable: boolean;
  readonly details: readonly ApiErrorDetail[];
  /** The current authoritative review, when the server answered against one. */
  readonly review: OrderReview | null;
  /** The placed order, when the server reported one (for example `review_closed`). */
  readonly order: PlacedOrderDetails | null;
  /** The request or idempotency key to reuse when retrying. */
  readonly requestKey: string | null;

  constructor(init: ApiErrorInit) {
    super(init.message);
    this.name = "ApiError";
    this.kind = init.kind;
    this.code = init.code;
    this.status = init.status ?? null;
    this.requestId = init.requestId ?? null;
    this.retryAfterSeconds = init.retryAfterSeconds ?? null;
    this.retryable = init.retryable ?? false;
    this.details = init.details ?? [];
    this.review = init.review ?? null;
    this.order = init.order ?? null;
    this.requestKey = init.requestKey ?? null;
  }

  /** The backend session behind the cookie is gone (or there never was one). */
  get sessionLost(): boolean {
    return this.code === "session_expired" || this.code === "session_required";
  }

  with(patch: Partial<Omit<ApiErrorInit, "kind" | "code" | "message">>): ApiError {
    return new ApiError({
      kind: this.kind,
      code: this.code,
      message: this.message,
      status: this.status,
      requestId: this.requestId,
      retryAfterSeconds: this.retryAfterSeconds,
      retryable: this.retryable,
      details: this.details,
      review: this.review,
      order: this.order,
      requestKey: this.requestKey,
      ...patch,
    });
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

export function abortError(): DOMException {
  return new DOMException("The operation was aborted.", "AbortError");
}

export function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== "undefined" && error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

export const SAFE_MESSAGES = {
  network: "We couldn't reach Baratie. Check your connection and try again.",
  timeout: "Baratie is taking longer than usual to respond. Please try again.",
  stream: "The connection dropped before the kitchen finished. Please try again.",
  protocol: "Something went wrong talking to Baratie. Please try again.",
  unavailable: "Baratie is not available right now. Please try again in a moment.",
  http: "Something went wrong. Please try again.",
  sessionExpired: "Your visit timed out. Your choices are kept; start again to continue.",
  sessionChanged: "Your visit was restarted. Please review your order again before placing it.",
} as const;

/** Errors that may be sent again unchanged (with the same key or version). */
const RETRYABLE_CODES = new Set<string>([
  "session_limit_reached",
  "service_unavailable",
  "ai_busy",
  "ai_rate_limited",
  "ai_request_in_progress",
  "turn_in_progress",
  "review_busy",
  "order_unavailable",
  "internal_error",
]);

export function isRetryableStatus(status: number, code: string): boolean {
  return RETRYABLE_CODES.has(code) || status === 502 || status === 503 || status === 504;
}

/** Seconds from a `Retry-After` header (delta seconds or an HTTP date), capped at an hour. */
export function parseRetryAfter(value: string | null, now: number = Date.now()): number | null {
  if (value === null) return null;
  const text = value.trim();
  if (/^\d{1,10}$/.test(text)) return Math.min(Number(text), 3600);
  const date = Date.parse(text);
  if (Number.isNaN(date)) return null;
  return Math.min(Math.max(0, Math.ceil((date - now) / 1000)), 3600);
}

export function localError(code: ClientErrorCode, message: string, extra: Partial<ApiErrorInit> = {}): ApiError {
  return new ApiError({ kind: "local", code, message, ...extra });
}
