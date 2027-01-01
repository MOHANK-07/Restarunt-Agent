import { test as base, type BrowserContext } from "@playwright/test";

export { expect } from "@playwright/test";

/**
 * The order review page opens its "Try asking" guide by itself once per dining visit,
 * remembered as `guideSeen` in the visit's stored state (sessionStorage, one per tab).
 * Every journey runs as a guest who has already seen it in this visit, so the automatic
 * guide never covers the page; the guide's own journeys opt out with
 * `test.use({ returningGuest: false })`.
 *
 * The visit's storage keys (src/store/restaurantStore.ts): one per build mode.
 */
export const VISIT_STORAGE_KEYS = ["baratie:session", "baratie:live-session"] as const;

/** The key an older build used to remember the guide for the whole browser (now ignored). */
export const LEGACY_GUIDE_KEY = "baratie:assistant-guide";

/**
 * Marks every tab of a browser context as a visit that has seen the guide. Only a tab
 * without a stored visit is marked, so the app's own state is never overwritten (a new
 * visit started during a test shows the guide again, as it would for a guest).
 */
export async function markReturningGuest(context: BrowserContext) {
  await context.addInitScript((keys) => {
    try {
      for (const key of keys) {
        if (window.sessionStorage.getItem(key) === null) {
          window.sessionStorage.setItem(key, JSON.stringify({ state: { guideSeen: true }, version: 1 }));
        }
      }
    } catch {
      // storage unavailable: the guide is kept in memory for the page load
    }
  }, VISIT_STORAGE_KEYS);
}

export const test = base.extend<{ returningGuest: boolean }>({
  returningGuest: [true, { option: true }],
  context: async ({ context, returningGuest }, provide) => {
    if (returningGuest) await markReturningGuest(context);
    await provide(context);
  },
});
