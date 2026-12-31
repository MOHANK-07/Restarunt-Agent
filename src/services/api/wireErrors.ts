/** The backend's shared error envelope: `{"error": {code, message, requestId, details}}`. */
import type { OrderReview, PlacedOrderDetails } from "@/types/orderReview";
import { array, integer, object, optionalNullable, string, type Decoder } from "./decode";
import type { ApiErrorDetail } from "./errors";

/** Order errors may carry the current review and the placed order next to `error`. */
export interface ErrorExtras {
  review?: OrderReview | null;
  order?: PlacedOrderDetails | null;
}

const MAX_MESSAGE_CHARS = 500;

const locationPart: Decoder<string | number> = (input, path) =>
  typeof input === "number" ? integer(0)(input, path) : string(input, path);

const detail = object({
  location: array(locationPart, 32),
  message: string,
  type: string,
});

const envelope = object({
  error: object({
    code: string,
    message: string,
    requestId: optionalNullable(string),
    details: optionalNullable(array(detail, 100)),
  }),
});

export interface ErrorEnvelope {
  code: string;
  message: string;
  requestId: string | null;
  details: ApiErrorDetail[];
}

/** The error envelope, or null when the body is not one. */
export function decodeErrorEnvelope(body: unknown): ErrorEnvelope | null {
  try {
    const { error } = envelope(body, "error");
    if (!/^[a-z0-9_]{1,64}$/.test(error.code) || error.message.length === 0) return null;
    return {
      code: error.code,
      message: error.message.length > MAX_MESSAGE_CHARS ? `${error.message.slice(0, MAX_MESSAGE_CHARS)}…` : error.message,
      requestId: error.requestId,
      details: error.details ?? [],
    };
  } catch {
    return null;
  }
}
