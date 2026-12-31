"use client";

import { AnimatePresence, motion } from "motion/react";
import { AlertCircle, ArrowRight, Clock3, Loader2, RefreshCw, Sparkles, X } from "lucide-react";
import { FoodImage } from "@/components/menu/FoodImage";
import { useId } from "react";
import { Button } from "@/components/ui/Button";
import { QuantityControl } from "@/components/ui/QuantityControl";
import { VegMark } from "@/components/ui/VegMark";
import { notServedNow, useHoursStore } from "@/features/hours/serviceHours";
import { useCartPricing } from "@/hooks/useCartPricing";
import { playSound } from "@/hooks/useSound";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { FoodItem } from "@/types/menu";
import { cn } from "@/utils/cn";
import { formatRupees, pluralize } from "@/utils/currency";

interface CartLinesProps {
  menu: ReadonlyMap<string, FoodItem>;
}

/** `onAskAaru` (live): a way to get suggestions before the first dish. */
export function EmptyCart({ onAskAaru }: { onAskAaru?: () => void } = {}) {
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
      {onAskAaru && (
        <button
          type="button"
          onClick={onAskAaru}
          className="mt-4 inline-flex min-h-10 items-center gap-1.5 rounded-full border border-line bg-surface px-4 text-sm font-semibold text-ink-soft shadow-soft hover:border-sand-dark"
        >
          <Sparkles className="size-4 text-brand" aria-hidden="true" /> Not sure? Ask Aaru for ideas
        </button>
      )}
    </div>
  );
}

/** Editable list of dishes in the order with live subtotals. */
export function CartLines({ menu }: CartLinesProps) {
  const cart = useRestaurantStore((s) => s.cart);
  const { unitPrice } = useCartPricing(menu);
  const changeQuantity = useRestaurantStore((s) => s.changeQuantity);
  const removeItem = useRestaurantStore((s) => s.removeItem);
  const hours = useHoursStore((s) => s.snapshot);

  return (
    <ul className="divide-y divide-line">
      <AnimatePresence initial={false}>
        {cart.map((line) => {
          const food = menu.get(line.foodId);
          if (!food) return null;
          const price = unitPrice(food.id);
          const dishHours = hours?.dishes[food.id] ?? null;
          const notServed = dishHours !== null && !dishHours.servedNow;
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
                    {formatRupees(price)} × {line.quantity}
                    {food.piecesPerServing > 1 && <span> · {line.quantity * food.piecesPerServing} pcs</span>}
                  </p>
                  {!food.isAvailable && (
                    <p className="mt-1 inline-flex items-center gap-1 text-xs font-semibold text-brand-dark">
                      <AlertCircle className="size-3.5" aria-hidden="true" /> Sold out today, please remove
                    </p>
                  )}
                  {food.isAvailable && notServed && dishHours && (
                    <p className="mt-1 flex items-start gap-1 text-xs font-semibold text-[#8A5A10]" data-testid="cart-not-served">
                      <Clock3 className="mt-px size-3.5 shrink-0" aria-hidden="true" />
                      <span>
                        Not served now: it&apos;s on {dishHours.hoursText}
                        {dishHours.nextText ? `, next from ${dishHours.nextText}` : ""}. Remove it to order the rest.
                      </span>
                    </p>
                  )}
                </div>
                <div className="flex flex-col items-end gap-1.5">
                  <span className="text-[15px] font-bold tabular">{formatRupees(price * line.quantity)}</span>
                  <QuantityControl
                    name={food.name}
                    quantity={line.quantity}
                    size="sm"
                    trashAtOne
                    onAdd={() => changeQuantity(food.id, 1)}
                    onIncrement={() => {
                      if (notServed) return;
                      changeQuantity(food.id, 1);
                      playSound("add");
                    }}
                    max={notServed ? line.quantity : undefined}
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
  const pricing = useCartPricing(menu);
  const count = cart.reduce((sum, item) => sum + item.quantity, 0);
  const total = pricing.total;
  const hasUnavailable = cart.some((item) => menu.get(item.foodId)?.isAvailable === false);
  const hours = useHoursStore((s) => s.snapshot);
  const hoursState = useHoursStore();
  const notServed = cart.filter((item) => notServedNow(hoursState, item.foodId));
  // The server's last clock reading: no new review while the kitchen takes no orders.
  const closed = hours !== null && !hours.simulated && !hours.clock.orderingOpen;
  const empty = count === 0;
  // The order is reviewed only with the server's prices for exactly this cart.
  const blocked = empty || hasUnavailable || !pricing.confirmed || closed || notServed.length > 0;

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
            className={cn("text-xl font-extrabold tabular", !pricing.confirmed && !empty && "text-muted")}
            aria-live="polite"
            aria-busy={pricing.checking || undefined}
          >
            {formatRupees(total)}
          </motion.span>
        </AnimatePresence>
      </div>
      {hasUnavailable && <p className="mt-2 text-xs font-semibold text-brand-dark">Remove sold-out dishes to continue.</p>}
      {!empty && closed && hours && (
        <p className="mt-2 text-xs font-semibold text-brand-dark" role="status">
          The kitchen isn&apos;t taking orders right now (last orders {hours.clock.lastOrders}).
          {hours.clock.nextOpeningText ? ` Orders start again at ${hours.clock.nextOpeningText}.` : ""}
        </p>
      )}
      {!empty && !closed && notServed.length > 0 && (
        <p className="mt-2 text-xs font-semibold text-brand-dark" role="status">
          Remove {notServed.length === 1 ? "the dish that isn't" : "the dishes that aren't"} served now to continue.
        </p>
      )}
      {!empty && pricing.checking && (
        <p className="mt-2 inline-flex items-center gap-1.5 text-xs font-semibold text-muted" role="status">
          <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> Checking prices with the kitchen…
        </p>
      )}
      {!empty && pricing.error && (
        <div className="mt-2 flex items-center justify-between gap-2 rounded-xl bg-brand-50 px-3 py-2 text-xs font-semibold text-brand-dark" role="alert">
          <span>{pricing.error}</span>
          <button type="button" onClick={pricing.retry} className="inline-flex h-8 shrink-0 items-center gap-1 rounded-full px-2.5 hover:bg-white/70">
            <RefreshCw className="size-3.5" aria-hidden="true" /> Retry
          </button>
        </div>
      )}
      <Button
        size="lg"
        className="mt-3 w-full"
        softDisabled={blocked}
        loading={continuing}
        onClick={() => {
          if (!blocked) onContinue();
        }}
        icon={<Sparkles className="size-5" aria-hidden="true" />}
        trailingIcon={<ArrowRight className="size-5" aria-hidden="true" />}
      >
        Review with AI Assistant
      </Button>
    </div>
  );
}
