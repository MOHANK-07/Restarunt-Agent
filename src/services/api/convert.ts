/**
 * Unit conversions at the API boundary. The backend sends money as integer
 * paise (₹30 = 3000) and times as UTC ISO 8601 strings; the UI works in rupees
 * and epoch milliseconds.
 */
import { DecodeError, type Decoder } from "./decode";

/** Rupees for a non-negative safe integer number of paise. Throws otherwise. */
export function paiseToRupees(paise: number): number {
  if (!Number.isSafeInteger(paise) || paise < 0) throw new RangeError("Paise must be a non-negative safe integer.");
  return paise / 100;
}

/**
 * Integer paise for a rupee amount with at most two decimals (for filters such
 * as `maxPricePaise`). Throws for negative, non-finite or sub-paisa amounts.
 */
export function rupeesToPaise(rupees: number): number {
  if (!Number.isFinite(rupees) || rupees < 0) throw new RangeError("Rupees must be a non-negative finite number.");
  const paise = Math.round(rupees * 100);
  if (!Number.isSafeInteger(paise) || Math.abs(paise - rupees * 100) > 1e-6) {
    throw new RangeError("Rupees must have at most two decimals.");
  }
  return paise;
}

/** Decodes integer paise and returns rupees. */
export const rupeesFromPaise: Decoder<number> = (input, path) => {
  if (typeof input !== "number" || !Number.isSafeInteger(input) || input < 0) {
    throw new DecodeError(path, "non-negative integer paise");
  }
  return paiseToRupees(input);
};

const ISO_TIMESTAMP = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$/;

/**
 * Epoch milliseconds for an ISO 8601 date-time with an explicit offset
 * ("2026-12-30T09:00:00.123456Z"). Parsed by hand so microseconds and offsets
 * behave the same in every browser. Returns null for anything else.
 */
export function parseIsoTimestamp(text: string): number | null {
  const match = ISO_TIMESTAMP.exec(text);
  if (!match) return null;
  const [, y, mo, d, h, mi, s, fraction = "", zone] = match;
  const year = Number(y);
  const month = Number(mo);
  const day = Number(d);
  const hour = Number(h);
  const minute = Number(mi);
  const second = Number(s);
  if (month < 1 || month > 12 || day < 1 || hour > 23 || minute > 59 || second > 59) return null;
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  if (day > daysInMonth) return null;
  const millis = Number((fraction + "000").slice(0, 3));
  let offsetMinutes = 0;
  if (zone !== "Z") {
    const sign = zone[0] === "-" ? -1 : 1;
    const zoneHours = Number(zone.slice(1, 3));
    const zoneMinutes = Number(zone.slice(4, 6));
    if (zoneHours > 23 || zoneMinutes > 59) return null;
    offsetMinutes = sign * (zoneHours * 60 + zoneMinutes);
  }
  const utc = Date.UTC(year, month - 1, day, hour, minute, second, millis);
  // Date.UTC maps years 0-99 to 1900-1999; the backend never sends those.
  if (year < 1000) return null;
  return utc - offsetMinutes * 60_000;
}

export const timestamp: Decoder<number> = (input, path) => {
  const value = typeof input === "string" ? parseIsoTimestamp(input) : null;
  if (value === null) throw new DecodeError(path, "ISO 8601 date-time with offset");
  return value;
};
