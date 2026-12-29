"use client";

import { AnimatePresence, motion } from "motion/react";
import { Minus, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { cn } from "@/utils/cn";

interface QuantityControlProps {
  name: string;
  quantity: number;
  onAdd: (event: React.MouseEvent<HTMLButtonElement>) => void;
  onIncrement: (event: React.MouseEvent<HTMLButtonElement>) => void;
  onDecrement: () => void;
  disabled?: boolean;
  disabledLabel?: string;
  size?: "sm" | "md";
  max?: number;
  /** Show a bin icon instead of minus when one is left. */
  trashAtOne?: boolean;
  className?: string;
}

/** "ADD +" button that morphs into a − n + stepper once the dish is in the order. */
export function QuantityControl({
  name,
  quantity,
  onAdd,
  onIncrement,
  onDecrement,
  disabled = false,
  disabledLabel = "Sold out",
  size = "md",
  max = 20,
  trashAtOne = false,
  className,
}: QuantityControlProps) {
  // Direction of the number animation, derived from the previous quantity.
  const [last, setLast] = useState(quantity);
  const [direction, setDirection] = useState(1);
  if (last !== quantity) {
    setDirection(quantity > last ? 1 : -1);
    setLast(quantity);
  }

  const h = size === "sm" ? "h-9" : "h-10";
  const w = size === "sm" ? "w-[92px]" : "w-[104px]";

  if (disabled && quantity === 0) {
    return (
      <span className={cn("grid place-items-center rounded-xl border border-line bg-sand text-xs font-bold uppercase tracking-wide text-muted", h, w, className)}>
        {disabledLabel}
      </span>
    );
  }

  return (
    <div className={cn("relative", h, w, className)}>
      <AnimatePresence initial={false} mode="popLayout">
        {quantity === 0 ? (
          <motion.button
            key="add"
            type="button"
            onClick={onAdd}
            aria-label={`Add ${name} to order`}
            initial={{ opacity: 0, scale: 0.85 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.85 }}
            whileTap={{ scale: 0.94 }}
            transition={{ type: "spring", stiffness: 520, damping: 32 }}
            className={cn(
              "absolute inset-0 inline-flex items-center justify-center gap-1 rounded-xl border-2 border-leaf/25 bg-surface font-extrabold tracking-wide text-leaf shadow-soft transition-colors hover:bg-leaf-50",
              size === "sm" ? "text-[13px]" : "text-sm",
            )}
          >
            ADD <Plus className="size-4" strokeWidth={3} aria-hidden="true" />
          </motion.button>
        ) : (
          <motion.div
            key="stepper"
            role="group"
            aria-label={`${name} quantity`}
            initial={{ opacity: 0, scale: 0.85 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.85 }}
            transition={{ type: "spring", stiffness: 520, damping: 32 }}
            className="absolute inset-0 flex items-center justify-between rounded-xl bg-leaf text-white shadow-[0_8px_18px_-10px_rgb(31_109_60/0.9)]"
          >
            <button
              type="button"
              onClick={onDecrement}
              aria-label={quantity === 1 ? `Remove ${name}` : `Decrease ${name}`}
              className="grid h-full w-9 place-items-center rounded-l-xl transition-colors hover:bg-leaf-dark active:bg-leaf-dark"
            >
              {trashAtOne && quantity === 1 ? <Trash2 className="size-4" aria-hidden="true" /> : <Minus className="size-4" strokeWidth={3} aria-hidden="true" />}
            </button>
            <span className="relative grid h-full flex-1 place-items-center overflow-hidden font-bold tabular" aria-live="polite">
              <AnimatePresence initial={false} mode="popLayout" custom={direction}>
                <motion.span
                  key={quantity}
                  custom={direction}
                  initial={{ y: direction * 14, opacity: 0 }}
                  animate={{ y: 0, opacity: 1 }}
                  exit={{ y: direction * -14, opacity: 0 }}
                  transition={{ duration: 0.18 }}
                >
                  {quantity}
                </motion.span>
              </AnimatePresence>
            </span>
            <button
              type="button"
              onClick={onIncrement}
              disabled={quantity >= max}
              aria-label={`Increase ${name}`}
              className="grid h-full w-9 place-items-center rounded-r-xl transition-colors hover:bg-leaf-dark active:bg-leaf-dark disabled:opacity-50"
            >
              <Plus className="size-4" strokeWidth={3} aria-hidden="true" />
            </button>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
