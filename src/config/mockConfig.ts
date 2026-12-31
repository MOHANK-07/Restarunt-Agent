/**
 * Development configuration for the simulated kitchen.
 *
 * Everything here is mock behaviour. No real kitchen, AI model or backend is
 * contacted. Outcomes are deterministic: the same order and scenario always
 * produce the same response.
 *
 * Choose a scenario with (highest priority first):
 *   1. URL query `?kitchen=partial` (remembered for the browser tab session)
 *   2. The "Simulated kitchen" panel shown in development builds
 *   3. NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO in .env.local
 *   4. "auto" (rules based on mock inventory below)
 */

export const KITCHEN_SCENARIOS = ["auto", "available", "partial", "sold_out", "busy", "error"] as const;

export type KitchenScenario = (typeof KITCHEN_SCENARIOS)[number];

export const KITCHEN_SCENARIO_LABELS: Record<KitchenScenario, string> = {
  auto: "Auto (inventory rules)",
  available: "A · All available",
  partial: "B · Partially available",
  sold_out: "C · Item sold out",
  busy: "D · Kitchen busy",
  error: "E · Temporary error",
};

export function isKitchenScenario(value: unknown): value is KitchenScenario {
  return typeof value === "string" && (KITCHEN_SCENARIOS as readonly string[]).includes(value);
}

const envScenario = process.env.NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO;

export const MOCK_CONFIG = {
  defaultScenario: (isKitchenScenario(envScenario) ? envScenario : "auto") as KitchenScenario,
  /** Durations of the four review steps; total ≈ 2.9 s. */
  reviewStepDelays: [650, 800, 850, 600] as const,
  /** Shorter re-check after the customer swaps or removes a dish. */
  recheckStepDelays: [350, 450, 450, 350] as const,
  confirmDelayMs: 1000,
  /** A table service request (water, bill, ...). */
  serviceDelayMs: 450,
  cancelDelayMs: 450,
  menuLatencyMs: 280,
  assistantReplyDelayMs: 850,
  /** In the "error" scenario, this many attempts fail before a retry succeeds. */
  failingAttempts: 1,
  /** Shown in development so simulated behaviour is never mistaken for a real kitchen. */
  showDevPanel: process.env.NODE_ENV === "development",
} as const;

/**
 * Inventory used by the "auto" scenario. Edit these to try other situations.
 */
export const MOCK_KITCHEN_INVENTORY = {
  /** Pieces ready right now. Ordering more triggers a partial-availability decision. */
  readyPieces: { idli: 5, "medu-vada": 12, parotta: 10 } as Record<string, number>,
  /** Minutes for a fresh batch when more pieces are needed. */
  freshBatchMinutes: { idli: 15, "medu-vada": 12, parotta: 10 } as Record<string, number>,
  /** Dishes that sell out at the kitchen check (still visible on the menu until checked). */
  soldOutAtKitchen: ["mutton-biryani"] as string[],
  /** Orders with at least this many servings get the busy-kitchen estimate. */
  busyThresholdServings: 12,
  busyExtraMinutes: 10,
} as const;

export const SCENARIO_STORAGE_KEY = "baratie:kitchen-scenario";

export function readActiveScenario(): KitchenScenario {
  if (typeof window === "undefined") return MOCK_CONFIG.defaultScenario;
  try {
    const fromQuery = new URLSearchParams(window.location.search).get("kitchen");
    if (isKitchenScenario(fromQuery)) {
      window.sessionStorage.setItem(SCENARIO_STORAGE_KEY, fromQuery);
      return fromQuery;
    }
    const stored = window.sessionStorage.getItem(SCENARIO_STORAGE_KEY);
    if (isKitchenScenario(stored)) return stored;
  } catch {
    // Storage can be unavailable (private mode); fall back to the default.
  }
  return MOCK_CONFIG.defaultScenario;
}

export function writeActiveScenario(scenario: KitchenScenario): void {
  try {
    window.sessionStorage.setItem(SCENARIO_STORAGE_KEY, scenario);
  } catch {
    // ignore
  }
}
