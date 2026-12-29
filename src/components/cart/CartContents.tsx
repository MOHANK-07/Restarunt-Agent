"use client";

import { AnimatePresence, motion } from "motion/react";
import { AlertCircle, ArrowRight, Sparkles, X } from "lucide-react";
import { FoodImage } from "@/components/menu/FoodImage";
import { useId } from "react";
import { Button } from "@/components/ui/Button";
import { QuantityControl } from "@/components/ui/QuantityControl";
import { VegMark } from "@/components/ui/VegMark";
import { playSound } from "@/hooks/useSound";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { FoodItem } from "@/types/menu";
import { formatRupees, pluralize } from "@/utils/currency";

interface CartLinesProps {
  menu: ReadonlyMap<string, FoodItem>;
}

export function EmptyCart() {
  return (
    <div className="flex flex-col items-center px-4 py-8 text-center">
      <svg viewBox="0 0 120 80" className="w-32" aria-hidden="true">
        <ellipse cx="60" cy="66" rx="50" ry="8" fill="#EEDCC7" />
        <ellipse cx="60" cy="56" rx="46" ry="14" fill="#fff" stroke="#EADFD2" strokeWidth="2" />
        <ellipse cx="60" cy="54" rx="30" ry="8" fill="#F7ECDF" />
        <path d="M44 30c-4-6 4-9 0-15M60 26c-4-6 4-9 0-15M76 30c-4-6 4-9 0-15" stroke="#E6D3BF" strokeWidth="3" fill="none" strokeLinecap="round" />
      </svg>
      <p className="mt-3 font-display text-lg font-semibold">Your order is empty</p>
      <p className="mt-1 text-sm text-muted">Tap ADD on any dish and it will appear here.</p>
    </div>
  );
}

/** Editable list of dishes in the order with live subtotals. */
export function CartLines({ menu }: CartLinesProps) {
  const cart = useRestaurantStore((s) => s.cart);
  const changeQuantity = useRestaurantStore((s) => s.changeQuantity);
  const removeItem = useRestaurantStore((s) => s.removeItem);

  return (
    <ul className="divide-y divide-line">
      <AnimatePresence initial={false}>
        {cart.map((line) => {
          const food = menu.get(line.foodId);
          if (!food) return null;
          return (
            <motion.li
              key={line.foodId}
              layout
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              transition={{ duration: 0.22 }}
              className="overflow-hidden"
            >
              <div className="flex items-center gap-3 py-3">
                <FoodImage src={food.thumbnail} alt="" sizes="56px" className="size-14 shrink-0 rounded-xl" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <VegMark type={food.foodType} className="size-3.5" />
                    <p className="truncate text-[15px] font-semibold">{food.name}</p>
                  </div>
                  <p className="mt-0.5 text-[13px] text-muted tabular">
                    {formatRupees(food.price)} × {line.quantity}
                    {food.piecesPerServing > 1 && <span> · {line.quantity * food.piecesPerServing} pcs</span>}
                  </p>
                  {!food.isAvailable && (
                    <p className="mt-1 inline-flex items-center gap-1 text-xs font-semibold text-brand-dark">
                      <AlertCircle className="size-3.5" aria-hidden="true" /> Sold out today, please remove
                    </p>
                  )}
                </div>
                <div className="flex flex-col items-end gap-1.5">
                  <span className="text-[15px] font-bold tabular">{formatRupees(food.price * line.quantity)}</span>
                  <QuantityControl
                    name={food.name}
                    quantity={line.quantity}
                    size="sm"
                    trashAtOne
                    onAdd={() => changeQuantity(food.id, 1)}
                    onIncrement={() => {
                      changeQuantity(food.id, 1);
                      playSound("add");
                    }}
                    onDecrement={() => {
                      changeQuantity(food.id, -1);
                      playSound("remove");
                    }}
                    disabled={!food.isAvailable && line.quantity === 0}
                  />
                </div>
                <button
                  type="button"
                  onClick={() => {
                    removeItem(food.id);
                    playSound("remove");
                  }}
                  className="-mr-2 grid size-10 shrink-0 place-items-center self-start rounded-full text-muted transition hover:bg-sand hover:text-ink"
                  aria-label={`Remove ${food.name} from order`}
                >
                  <X className="size-4" aria-hidden="true" />
                </button>
              </div>
            </motion.li>
          );
        })}
      </AnimatePresence>
    </ul>
  );
}

export function SpecialInstructions() {
  const value = useRestaurantStore((s) => s.specialInstructions);
  const setValue = useRestaurantStore((s) => s.setSpecialInstructions);
  const id = useId();
  return (
    <div className="mt-2">
      <label htmlFor={id} className="text-[13px] font-semibold text-ink-soft">
        Note for the kitchen <span className="font-normal text-muted">(optional)</span>
      </label>
      <textarea
        id={id}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        maxLength={300}
        rows={2}
        placeholder="Allergies, spice level, serve drinks first…"
        className="mt-1.5 w-full resize-none rounded-2xl border border-line bg-surface px-3.5 py-2.5 text-[15px] placeholder:text-muted/80 focus:border-brand focus:outline-none"
      />
    </div>
  );
}

interface CartSummaryProps {
  menu: ReadonlyMap<string, FoodItem>;
  onContinue: () => void;
  continuing?: boolean;
}

export function CartSummary({ menu, onContinue, continuing = false }: CartSummaryProps) {
  const cart = useRestaurantStore((s) => s.cart);
  const count = cart.reduce((sum, item) => sum + item.quantity, 0);
  const total = cart.reduce((sum, item) => sum + (menu.get(item.foodId)?.price ?? 0) * item.quantity, 0);
  const hasUnavailable = cart.some((item) => menu.get(item.foodId)?.isAvailable === false);
  const empty = count === 0;

  return (
    <div>
      <div className="flex items-baseline justify-between text-sm text-muted">
        <span>{pluralize(count, "item", "items")}</span>
        <span>No extra charges</span>
      </div>
      <div className="mt-1 flex items-baseline justify-between">
        <span className="font-display text-lg font-semibold">Total</span>
        <AnimatePresence mode="popLayout" initial={false}>
          <motion.span
            key={total}
            initial={{ y: 8, opacity: 0 }}
            animate={{ y: 0, opacity: 1 }}
            exit={{ y: -8, opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="text-xl font-extrabold tabular"
            aria-live="polite"
          >
            {formatRupees(total)}
          </motion.span>
        </AnimatePresence>
      </div>
      {hasUnavailable && <p className="mt-2 text-xs font-semibold text-brand-dark">Remove sold-out dishes to continue.</p>}
      <Button
        size="lg"
        className="mt-3 w-full"
        softDisabled={empty || hasUnavailable}
        loading={continuing}
        onClick={() => {
          if (!empty && !hasUnavailable) onContinue();
        }}
        icon={<Sparkles className="size-5" aria-hidden="true" />}
        trailingIcon={<ArrowRight className="size-5" aria-hidden="true" />}
      >
        Review with AI Assistant
      </Button>
    </div>
  );
}
