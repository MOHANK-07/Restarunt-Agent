import { describe, expect, it } from "vitest";
import { paiseToRupees, parseIsoTimestamp, rupeesFromPaise, rupeesToPaise, timestamp } from "./convert";
import { DecodeError } from "./decode";

describe("paise conversions", () => {
  it("turns integer paise into rupees", () => {
    expect(paiseToRupees(3000)).toBe(30);
    expect(paiseToRupees(0)).toBe(0);
    expect(paiseToRupees(1999)).toBe(19.99);
    expect(paiseToRupees(Number.MAX_SAFE_INTEGER)).toBe(Number.MAX_SAFE_INTEGER / 100);
  });

  it.each([1.5, -100, Number.NaN, Number.POSITIVE_INFINITY, 2 ** 53])("refuses %s paise", (value) => {
    expect(() => paiseToRupees(value)).toThrow(RangeError);
  });

  it("decodes only non-negative integer paise from responses", () => {
    expect(rupeesFromPaise(4500, "price")).toBe(45);
    for (const bad of ["4500", 45.5, -1, null, true, 2 ** 53]) {
      expect(() => rupeesFromPaise(bad, "items[0].pricePaise")).toThrow(DecodeError);
    }
  });

  it("turns rupee filters into exact paise", () => {
    expect(rupeesToPaise(300)).toBe(30000);
    expect(rupeesToPaise(19.99)).toBe(1999);
    expect(rupeesToPaise(0.1 + 0.2)).toBe(30);
    for (const bad of [0.001, -1, Number.NaN, Number.POSITIVE_INFINITY]) expect(() => rupeesToPaise(bad)).toThrow(RangeError);
  });
});

describe("ISO timestamps", () => {
  it("reads UTC times with and without fractions", () => {
    expect(parseIsoTimestamp("2026-12-30T09:00:00Z")).toBe(Date.UTC(2026, 11, 30, 9, 0, 0));
    expect(parseIsoTimestamp("2026-12-30T09:00:00.250000Z")).toBe(Date.UTC(2026, 11, 30, 9, 0, 0, 250));
    expect(parseIsoTimestamp("2026-12-30T09:00:00.1Z")).toBe(Date.UTC(2026, 11, 30, 9, 0, 0, 100));
  });

  it("applies explicit offsets", () => {
    expect(parseIsoTimestamp("2026-12-30T14:30:00+05:30")).toBe(Date.UTC(2026, 11, 30, 9, 0, 0));
    expect(parseIsoTimestamp("2026-12-30T04:00:00-05:00")).toBe(Date.UTC(2026, 11, 30, 9, 0, 0));
    expect(parseIsoTimestamp("2026-12-30T09:00:00+00:00")).toBe(Date.UTC(2026, 11, 30, 9, 0, 0));
  });

  it.each(["2026-12-30T09:00:00", "2026-12-30 09:00:00Z", "2026-02-30T00:00:00Z", "2026-12-30T24:00:00Z", "yesterday", ""])(
    "refuses %j (no offset, impossible or not ISO)",
    (text) => {
      expect(parseIsoTimestamp(text)).toBeNull();
      expect(() => timestamp(text, "placedAt")).toThrow(DecodeError);
    },
  );
});
