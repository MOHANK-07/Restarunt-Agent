/**
 * Request and idempotency keys: 16 to 128 of `A-Z a-z 0-9 . _ : -`, as the
 * backend requires. A key names one logical request; resending it after a
 * dropped connection returns the stored result instead of doing the work again.
 */

export type KeyFactory = (purpose: string) => string;

export const REQUEST_KEY_PATTERN = /^[A-Za-z0-9._:-]{16,128}$/;

function randomHex(bytes: number): string {
  const values = new Uint8Array(bytes);
  globalThis.crypto.getRandomValues(values);
  return Array.from(values, (value) => value.toString(16).padStart(2, "0")).join("");
}

/** `<purpose>-<32 random hex digits>`, e.g. `review-3f2a…`. */
export const randomKey: KeyFactory = (purpose) => {
  const prefix = purpose.replace(/[^A-Za-z0-9]/g, "").slice(0, 24) || "req";
  return `${prefix}-${randomHex(16)}`;
};

export function isRequestKey(value: unknown): value is string {
  return typeof value === "string" && REQUEST_KEY_PATTERN.test(value);
}
