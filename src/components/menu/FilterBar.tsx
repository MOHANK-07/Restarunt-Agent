"use client";

import { motion } from "motion/react";
import {
  CakeSlice,
  Coffee,
  CookingPot,
  Flame,
  Salad,
  Star,
  Sunrise,
  UtensilsCrossed,
  X,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";
import { VegMark } from "@/components/ui/VegMark";
import { CATEGORY_LABELS, FOOD_CATEGORIES, type FoodCategory, type MenuFilters } from "@/types/menu";
import { cn } from "@/utils/cn";
import { hasActiveFilters } from "@/utils/menuFilters";

const CATEGORY_ICONS: Record<FoodCategory, LucideIcon> = {
  breakfast: Sunrise,
  starters: Flame,
  "main-course": UtensilsCrossed,
  biryani: CookingPot,
  "side-dishes": Salad,
  beverages: Coffee,
  desserts: CakeSlice,
};

interface ChipProps {
  active: boolean;
  onClick: () => void;
  children: ReactNode;
  layoutGroup?: string;
  label?: string;
}

function Chip({ active, onClick, children, layoutGroup, label }: ChipProps) {
  return (
    <motion.button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      aria-label={label}
      whileTap={{ scale: 0.94 }}
      className={cn(
        "relative inline-flex h-10 shrink-0 items-center gap-1.5 rounded-full border px-3.5 text-sm font-semibold transition-colors duration-200",
        active ? "border-transparent text-white" : "border-line bg-surface text-ink-soft hover:border-sand-dark",
      )}
    >
      {active &&
        (layoutGroup ? (
          <motion.span
            layoutId={layoutGroup}
            className="absolute inset-0 rounded-full bg-ink"
            transition={{ type: "spring", stiffness: 500, damping: 38 }}
          />
        ) : (
          <motion.span
            initial={{ scale: 0.7, opacity: 0 }}
            animate={{ scale: 1, opacity: 1 }}
            transition={{ type: "spring", stiffness: 520, damping: 32 }}
            className="absolute inset-0 rounded-full bg-brand"
          />
        ))}
      <span className="relative inline-flex items-center gap-1.5">{children}</span>
    </motion.button>
  );
}

interface FilterBarProps {
  filters: MenuFilters;
  onChange: (filters: MenuFilters) => void;
}

/** Horizontally scrolling filter chips. Diet is exclusive; categories combine. */
export function FilterBar({ filters, onChange }: FilterBarProps) {
  const active = hasActiveFilters(filters);
  const toggleCategory = (category: FoodCategory) => {
    const categories = filters.categories.includes(category)
      ? filters.categories.filter((c) => c !== category)
      : [...filters.categories, category];
    onChange({ ...filters, categories });
  };

  return (
    <div role="toolbar" aria-label="Filter dishes" className="no-scrollbar -mx-4 flex snap-x gap-2 overflow-x-auto px-4 py-1 sm:mx-0 sm:px-0">
      {active && (
        <motion.button
          type="button"
          initial={{ opacity: 0, scale: 0.8 }}
          animate={{ opacity: 1, scale: 1 }}
          onClick={() => onChange({ diet: "all", categories: [], bestSellersOnly: false })}
          className="inline-flex h-10 shrink-0 items-center gap-1 rounded-full bg-brand-50 px-3 text-sm font-semibold text-brand-dark"
          aria-label="Clear all filters"
        >
          <X className="size-4" aria-hidden="true" />
          Clear
        </motion.button>
      )}
      <Chip active={filters.diet === "all"} layoutGroup="diet-pill" onClick={() => onChange({ ...filters, diet: "all" })}>
        All
      </Chip>
      <Chip
        active={filters.diet === "veg"}
        layoutGroup="diet-pill"
        onClick={() => onChange({ ...filters, diet: filters.diet === "veg" ? "all" : "veg" })}
      >
        <VegMark type="veg" className="size-3.5" />
        Veg
      </Chip>
      <Chip
        active={filters.diet === "non-veg"}
        layoutGroup="diet-pill"
        onClick={() => onChange({ ...filters, diet: filters.diet === "non-veg" ? "all" : "non-veg" })}
      >
        <VegMark type="non-veg" className="size-3.5" />
        Non-Veg
      </Chip>
      <span className="my-2 w-px shrink-0 bg-line" aria-hidden="true" />
      <Chip active={filters.bestSellersOnly} onClick={() => onChange({ ...filters, bestSellersOnly: !filters.bestSellersOnly })}>
        <Star className={cn("size-4", filters.bestSellersOnly ? "fill-gold text-gold" : "text-gold")} aria-hidden="true" />
        Best Sellers
      </Chip>
      <span className="my-2 w-px shrink-0 bg-line" aria-hidden="true" />
      {FOOD_CATEGORIES.map((category) => {
        const Icon = CATEGORY_ICONS[category];
        return (
          <Chip key={category} active={filters.categories.includes(category)} onClick={() => toggleCategory(category)}>
            <Icon className="size-4" aria-hidden="true" />
            {CATEGORY_LABELS[category]}
          </Chip>
        );
      })}
    </div>
  );
}
