import { describe, expect, it } from "vitest";
import type { PlacedOrder } from "@/types/order";
import type { SessionInfo } from "@/types/session";
import { experienceAccess } from "./access";

const order = (sessionId?: string): PlacedOrder => ({
  orderId: "BR0123456789",
  snapshot: {
    tableId: "T3",
    guestCount: 2,
    lines: [{ foodId: "idli", name: "Idli", thumbnail: "", foodType: "veg", unitPrice: 30, quantity: 3, subtotal: 90, servingUnit: "Plate of 2", piecesPerServing: 2 }],
    totalItems: 3,
    total: 90,
    specialInstructions: "",
    fingerprint: "f",
  },
  estimatedMinutes: 20,
  placedAt: 0,
  simulated: true,
  sessionId,
});

const session = (sessionId: string): SessionInfo => ({
  sessionId,
  tableId: "T3",
  guestCount: 2,
  createdAt: 0,
  lastActiveAt: 0,
  expiresAt: 0,
  idleTimeoutMinutes: 30,
  origin: "resumed",
});

describe("experienceAccess", () => {
  it("shows nothing until an order is confirmed", () => {
    expect(experienceAccess({ mode: "mock", placedOrder: null, serverSessionId: null, session: null })).toEqual({ kind: "none" });
    expect(experienceAccess({ mode: "live", placedOrder: null, serverSessionId: "s1", session: { status: "active", session: session("s1") } })).toEqual({ kind: "none" });
    const empty = { ...order("s1"), snapshot: { ...order("s1").snapshot, lines: [] } };
    expect(experienceAccess({ mode: "live", placedOrder: empty, serverSessionId: "s1", session: null }).kind).toBe("none");
  });

  it("shows the explicit mock build's confirmed order", () => {
    expect(experienceAccess({ mode: "mock", placedOrder: order(), serverSessionId: null, session: null }).kind).toBe("ok");
  });

  it("live: shows the order of the current session once the server has confirmed the session", () => {
    const placed = order("s1");
    expect(experienceAccess({ mode: "live", placedOrder: placed, serverSessionId: "s1", session: { status: "active", session: session("s1") } })).toEqual({ kind: "ok", order: placed });
    // After a reload the stored order waits for the session check.
    expect(experienceAccess({ mode: "live", placedOrder: placed, serverSessionId: "s1", session: { status: "starting", session: null } })).toEqual({ kind: "checking" });
    expect(experienceAccess({ mode: "live", placedOrder: placed, serverSessionId: "s1", session: { status: "idle", session: null } })).toEqual({ kind: "checking" });
    expect(experienceAccess({ mode: "live", placedOrder: placed, serverSessionId: "s1", session: null })).toEqual({ kind: "checking" });
  });

  it("live: never presents an order from an ended or another visit as current", () => {
    const placed = order("s1");
    expect(experienceAccess({ mode: "live", placedOrder: placed, serverSessionId: "s1", session: { status: "expired", session: null } })).toEqual({ kind: "stale", reason: "expired" });
    expect(experienceAccess({ mode: "live", placedOrder: placed, serverSessionId: "s1", session: { status: "active", session: session("s2") } })).toEqual({ kind: "stale", reason: "replaced" });
    expect(experienceAccess({ mode: "live", placedOrder: placed, serverSessionId: "s2", session: { status: "starting", session: null } })).toEqual({ kind: "stale", reason: "replaced" });
    expect(experienceAccess({ mode: "live", placedOrder: order(""), serverSessionId: "s1", session: null })).toEqual({ kind: "stale", reason: "unknown" });
  });
});
