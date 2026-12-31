"use client";

import { motion } from "motion/react";
import { Clock, Clock3, Flame, Star } from "lucide-react";
import { memo, useRef, type MouseEvent } from "react";
import { useFlyToCart } from "@/components/cart/FlyToCart";
import { QuantityControl } from "@/components/ui/QuantityControl";
import { VegMark } from "@/components/ui/VegMark";
import { notServedLabel, useHoursStore } from "@/features/hours/serviceHours";
import { useDishAvailability } from "@/features/hours/useServiceHours";
import { playSound } from "@/hooks/useSound";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { FoodItem } from "@/types/menu";
import { cn } from "@/utils/cn";
import { formatRupees } from "@/utils/currency";
import { FoodImage } from "./FoodImage";

interface FoodCardProps {
  item: FoodItem;
  quantity: number;
  priority?: boolean;
}

export const FoodCard = memo(function FoodCard({ item, quantity, priority = false }: FoodCardProps) {
  const addItem = useRestaurantStore((s) => s.addItem);
  const changeQuantity = useRestaurantStore((s) => s.changeQuantity);
  const fly = useFlyToCart();
  const imageRef = useRef<HTMLDivElement>(null);
  // The server's clock decides: a dish outside its service cannot be added now.
  const { hours, stock, notServed } = useDishAvailability(item.id);
  const clock = useHoursStore((s) => s.snapshot?.clock ?? null);
  const soldOut = !item.isAvailable;
  const available = !soldOut && !notServed;
  // Stock is a hint only: the kitchen review offers a swap for what has run out.
  const stockHint =
    !notServed && !soldOut && stock && !stock.orderableNow
      ? stock.availability === "temporarily_unavailable"
        ? "Paused by the kitchen right now"
        : "Sold out right now · Aaru can suggest a swap"
      : null;

  const add = (event?: MouseEvent) => {
    event?.stopPropagation();
    if (!available) return;
    addItem(item.id);
    playSound("add");
    fly(imageRef.current, item.thumbnail);
  };

  const increment = (event: MouseEvent) => {
    event.stopPropagation();
    if (notServed) return;
    changeQuantity(item.id, 1);
    playSound("add");
    fly(imageRef.current, item.thumbnail);
  };

  const decrement = () => {
    changeQuantity(item.id, -1);
    playSound("remove");
  };

  // Clicking the card itself adds the first unit. Buttons stop propagation, so
  // nested controls never add twice.
  const onCardClick = (event: MouseEvent<HTMLElement>) => {
    if ((event.target as HTMLElement).closest("button, a")) return;
    if (quantity === 0) add();
  };

  const control = (size: "sm" | "md") => (
    <QuantityControl
      name={item.name}
      quantity={quantity}
      onAdd={add}
      onIncrement={increment}
      onDecrement={decrement}
      disabled={!available}
      disabledLabel={soldOut ? "Sold out" : "Later"}
      max={notServed ? quantity : undefined}
      size={size}
    />
  );

  return (
    <motion.article
      layout="position"
      initial={{ opacity: 0, y: 12, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={{ opacity: 0, scale: 0.96, transition: { duration: 0.15 } }}
      transition={{ type: "spring", stiffness: 420, damping: 36 }}
      onClick={onCardClick}
      aria-label={item.name}
      data-served-now={hours ? String(hours.servedNow) : undefined}
      className={cn(
        "group relative flex flex-row-reverse gap-3 rounded-[22px] border border-line/70 bg-surface p-3 shadow-soft transition-shadow hover:shadow-lift sm:flex-col sm:gap-0 sm:p-0",
        available && quantity === 0 && "cursor-pointer",
        quantity > 0 && "ring-2 ring-leaf/25",
      )}
    >
      <div className="relative w-[118px] shrink-0 self-start sm:w-full">
        <div ref={imageRef} className="overflow-hidden rounded-2xl sm:rounded-b-none sm:rounded-t-[22px]">
          <FoodImage
            src={item.image}
            alt={item.name}
            sizes="(min-width: 1280px) 300px, (min-width: 640px) 45vw, 118px"
            priority={priority}
            grayscale={soldOut}
            className="aspect-square group-hover:[&_img]:scale-[1.04] sm:aspect-[4/3]"
          />
        </div>
        {item.isBestSeller && (
          <span className="absolute top-2 left-2 hidden items-center gap-1 rounded-full bg-white/95 px-2 py-1 text-[11px] font-bold text-[#8A5A10] shadow-soft sm:inline-flex">
            <Star className="size-3 fill-gold text-gold" aria-hidden="true" />
            Bestseller
          </span>
        )}
        <div className="absolute -bottom-3 left-1/2 -translate-x-1/2 sm:hidden">{control("sm")}</div>
      </div>

      <div className="flex min-w-0 flex-1 flex-col pb-2 sm:p-4 sm:pt-3.5">
        <div className="flex items-center gap-2">
          <VegMark type={item.foodType} />
          {item.isBestSeller && (
            <span className="inline-flex items-center gap-1 text-[11px] font-bold tracking-wide text-[#A06A12] uppercase sm:hidden">
              <Star className="size-3 fill-gold text-gold" aria-hidden="true" />
              Bestseller
            </span>
          )}
          {soldOut && <span className="text-[11px] font-bold tracking-wide text-brand-dark uppercase">Sold out today</span>}
        </div>
        {notServed && hours && (
          <p className="mt-1.5 inline-flex items-center gap-1 self-start rounded-full bg-gold-50 px-2 py-0.5 text-[11px] font-bold text-[#8A5A10]" title={`On ${hours.hoursText}`}>
            <Clock3 className="size-3" aria-hidden="true" />
            {notServedLabel(hours, clock)}
          </p>
        )}
        {stockHint && <p className="mt-1.5 text-[11px] font-semibold text-brand-dark">{stockHint}</p>}
        <h3 className="mt-1.5 text-[16px] leading-snug font-bold text-ink sm:text-[17px]">{item.name}</h3>
        <p className="mt-0.5 text-[15px] font-bold text-ink tabular">
          {formatRupees(item.price)}
          <span className="ml-1.5 text-xs font-medium text-muted">· {item.servingUnit}</span>
        </p>
        <p className="mt-1.5 line-clamp-2 text-[13px] leading-relaxed text-muted">{item.description}</p>
        <div className="mt-auto flex items-center justify-between gap-2 pt-2.5">
          <p className="flex items-center gap-3 text-xs font-medium text-muted">
            <span className="inline-flex items-center gap-1">
              <Clock className="size-3.5" aria-hidden="true" />
              {item.preparationTime} min
            </span>
            {item.spiceLevel > 0 && (
              <span className="inline-flex items-center" aria-label={`Spice level ${item.spiceLevel} of 3`}>
                {Array.from({ length: item.spiceLevel }, (_, i) => (
                  <Flame key={i} className="size-3.5 text-brand" aria-hidden="true" />
                ))}
              </span>
            )}
          </p>
          <div className="hidden sm:block">{control("md")}</div>
        </div>
      </div>
    </motion.article>
  );
});
