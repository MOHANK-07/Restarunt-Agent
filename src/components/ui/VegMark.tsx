import type { FoodType } from "@/types/menu";
import { cn } from "@/utils/cn";

/** Indian vegetarian (green dot) / non-vegetarian (brown triangle) mark. */
export function VegMark({ type, className }: { type: FoodType; className?: string }) {
  const veg = type === "veg";
  return (
    <span
      role="img"
      aria-label={veg ? "Vegetarian" : "Non-vegetarian"}
      className={cn(
        "inline-grid size-4 shrink-0 place-items-center rounded-[4px] border-[1.5px] bg-white",
        veg ? "border-leaf" : "border-nonveg",
        className,
      )}
    >
      {veg ? (
        <span className="size-2 rounded-full bg-leaf" />
      ) : (
        <svg viewBox="0 0 10 10" className="size-2.5" aria-hidden="true">
          <path d="M5 1 L9.2 8.6 L0.8 8.6 Z" fill="#9A3B1E" />
        </svg>
      )}
    </span>
  );
}
