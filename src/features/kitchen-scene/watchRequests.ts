/**
 * "Watch Your Order" starts the kitchen animation from the ticket. Next keeps
 * a visited page mounted but hidden, so returning with Back or Forward shows
 * the scene where it was; following the link again asks for a fresh run.
 * In memory only: a reload starts fresh anyway.
 */
import { useSyncExternalStore } from "react";

let runToken = 0;
const listeners = new Set<() => void>();

export function requestFreshKitchenRun(): void {
  runToken++;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useKitchenRunToken(): number {
  return useSyncExternalStore(
    subscribe,
    () => runToken,
    () => runToken,
  );
}
