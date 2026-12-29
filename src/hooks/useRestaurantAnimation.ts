"use client";

import { useReducedMotion } from "motion/react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { SeatingController } from "@/features/restaurant-scene/SeatingController";
import type { GuestCount, TableId } from "@/types/restaurant";

/**
 * Connects the seating controller to React. The controller lives for the
 * lifetime of the component; React only re-renders when guests are added or
 * removed, never on animation frames.
 */
export function useRestaurantAnimation(tableId: TableId | null, guestCount: GuestCount) {
  const reducedMotion = useReducedMotion() ?? false;
  const [controller] = useState(() => new SeatingController({ reducedMotion }));
  const guests = useSyncExternalStore(controller.subscribe, controller.getGuests, controller.getGuests);
  const status = useSyncExternalStore(controller.subscribe, controller.getStatus, controller.getStatus);
  const isFirstTarget = useRef(true);

  useEffect(() => {
    controller.setReducedMotion(reducedMotion);
  }, [controller, reducedMotion]);

  useEffect(() => {
    // Returning to this page with a table already chosen: seat everyone
    // immediately instead of replaying the whole entrance.
    const instant = isFirstTarget.current && tableId !== null;
    isFirstTarget.current = false;
    controller.setTarget(tableId, guestCount, { instant });
  }, [controller, tableId, guestCount]);

  useEffect(() => {
    controller.resume();
    return () => controller.pause();
  }, [controller]);

  return { controller, guests, status };
}
