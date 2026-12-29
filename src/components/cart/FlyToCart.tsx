"use client";

import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

interface Flight {
  id: number;
  src: string;
  from: DOMRect;
  to: { x: number; y: number };
}

type FlyFn = (source: Element | null, src: string) => void;

const FlyContext = createContext<FlyFn>(() => undefined);

export function useFlyToCart() {
  return useContext(FlyContext);
}

function visibleTarget(): DOMRect | null {
  const targets = Array.from(document.querySelectorAll<HTMLElement>("[data-cart-target]"));
  for (const el of targets) {
    const rect = el.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight) return rect;
  }
  return null;
}

/** A small thumbnail briefly flies from the dish to the basket when added. */
export function FlyToCartProvider({ children }: { children: ReactNode }) {
  const [flights, setFlights] = useState<Flight[]>([]);
  const nextId = useRef(1);
  const reduceMotion = useReducedMotion();

  const fly = useCallback<FlyFn>(
    (source, src) => {
      if (reduceMotion || !source) return;
      const target = visibleTarget();
      if (!target) return;
      const from = source.getBoundingClientRect();
      const id = nextId.current++;
      setFlights((current) => [
        ...current.slice(-2),
        { id, src, from, to: { x: target.left + target.width / 2, y: target.top + target.height / 2 } },
      ]);
    },
    [reduceMotion],
  );

  return (
    <FlyContext.Provider value={fly}>
      {children}
      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {flights.map((flight) => {
              const size = 56;
              const startX = flight.from.left + flight.from.width / 2 - size / 2;
              const startY = flight.from.top + flight.from.height / 2 - size / 2;
              const endX = flight.to.x - size / 2;
              const endY = flight.to.y - size / 2;
              return (
                <motion.img
                  key={flight.id}
                  src={flight.src}
                  alt=""
                  aria-hidden="true"
                  className="pointer-events-none fixed top-0 left-0 z-[100] rounded-full border-2 border-white object-cover shadow-lift"
                  style={{ width: size, height: size }}
                  initial={{ x: startX, y: startY, scale: 1, opacity: 1 }}
                  animate={{
                    x: [startX, (startX + endX) / 2, endX],
                    y: [startY, Math.min(startY, endY) - 80, endY],
                    scale: [1, 0.8, 0.35],
                    opacity: [1, 1, 0.2],
                  }}
                  transition={{ duration: 0.62, ease: [0.45, 0, 0.2, 1] }}
                  onAnimationComplete={() => setFlights((current) => current.filter((f) => f.id !== flight.id))}
                />
              );
            })}
          </AnimatePresence>,
          document.body,
        )}
    </FlyContext.Provider>
  );
}
