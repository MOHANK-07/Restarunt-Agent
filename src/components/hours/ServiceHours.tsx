"use client";

import { Clock3, Moon, MoonStar, RefreshCw, Sun, Sunrise, Sunset, UtensilsCrossed, type LucideIcon } from "lucide-react";
import { getHoursController } from "@/features/hours/runtime";
import { formatRestaurantTime } from "@/features/hours/serviceHours";
import { useServerTime, useServiceHours } from "@/features/hours/useServiceHours";
import type { ServiceClock, ServiceHoursSnapshot, ServicePeriod } from "@/types/serviceHours";
import { cn } from "@/utils/cn";

const PERIOD_ICONS: Record<string, LucideIcon> = { morning: Sunrise, afternoon: Sun, evening: Sunset, night: MoonStar, overnight: Moon };

/** "19:00" -> "7:00 PM" (a service's own restaurant-time label, not a conversion). */
export function hhmmText(value: string): string {
  const [hour, minute] = value.split(":").map(Number);
  return `${hour % 12 || 12}:${String(minute).padStart(2, "0")} ${hour < 12 ? "AM" : "PM"}`;
}

/** "7:00 AM – 11:00 AM", ending at the last order minute when that is not on the half hour. */
export function periodTimes(period: ServicePeriod): string {
  const [, endMinute] = period.ends.split(":").map(Number);
  const end = endMinute % 30 === 0 ? period.ends : period.lastOrder;
  return `${hhmmText(period.starts)} – ${hhmmText(end)}`;
}

function minuteOfDay(value: string): number {
  const [hour, minute] = value.split(":").map(Number);
  return hour * 60 + minute;
}

/** The restaurant's minute of the day at a server instant (India has one fixed offset, +05:30). */
export function restaurantMinute(instant: number): number {
  return (((Math.floor(instant / 60_000) + 330) % 1440) + 1440) % 1440;
}

/** When a service runs relative to the reading: now, later today, or tomorrow. */
export function periodWhen(period: ServicePeriod, clock: ServiceClock, now: number): string {
  if (clock.period === period.id) return clock.periodUntil ? `Being served now, until ${clock.periodUntil}` : "Being served now";
  const minute = restaurantMinute(now);
  const day = minuteOfDay(period.starts) > minute ? "today" : "tomorrow";
  return `Starts ${hhmmText(period.starts)} ${day}`;
}

function statusLines(snapshot: ServiceHoursSnapshot, now: number): { title: string; detail: string; tone: "open" | "closed" } {
  const { clock } = snapshot;
  const time = `${formatRestaurantTime(now)} IST`;
  // The in-browser demo kitchen has no service hours, so no time is shown for it.
  if (snapshot.simulated) return { title: "Demo kitchen · open all day", detail: "Every dish is served all day in this preview.", tone: "open" };
  if (clock.orderingOpen) {
    const until = clock.periodUntil ? ` until ${clock.periodUntil}` : "";
    const label = `${clock.periodLabel ?? "Kitchen"} menu${clock.periodDemo ? " (demo hours)" : ""}`;
    if (clock.alwaysOpen) {
      const what = clock.periodDemo ? "Night dishes, served" : "Served";
      return { title: `${label} · ${time}`, detail: `${what}${until} · open 24 hours`, tone: "open" };
    }
    return { title: `${label} · ${time}`, detail: `Served${until} · last orders ${clock.lastOrders}`, tone: "open" };
  }
  const next = clock.nextOpeningText ? `Orders start again at ${clock.nextOpeningText}.` : "";
  if (clock.phase === "last_orders_passed") {
    return { title: `Last orders were at ${clock.lastOrders} · ${time}`, detail: `Dining room open until ${clock.diningCloses}. ${next}`.trim(), tone: "closed" };
  }
  return { title: `Kitchen closed · ${time}`, detail: `Open ${clock.firstOrder} – ${clock.diningCloses}. ${next}`.trim(), tone: "closed" };
}

/** The current service, the restaurant's time and when orders are taken. */
export function ServiceHoursStatus({ className, compact = false }: { className?: string; compact?: boolean }) {
  const { snapshot, status } = useServiceHours();
  const now = useServerTime();
  if (!snapshot || now === null) {
    if (status !== "error") return <div className={cn("h-11 animate-pulse rounded-2xl bg-sand-dark/40", compact && "h-8", className)} aria-hidden="true" />;
    return (
      <div className={cn("flex items-center justify-between gap-2 rounded-2xl border border-line bg-surface px-3 py-2 text-[13px] text-muted", className)} role="status">
        <span>Couldn&apos;t check the kitchen&apos;s hours just now. Dishes are still checked when you order.</span>
        <button
          type="button"
          onClick={() => void getHoursController().refresh()}
          className="inline-flex h-8 shrink-0 items-center gap-1 rounded-full px-2.5 font-semibold text-ink-soft hover:bg-sand"
        >
          <RefreshCw className="size-3.5" aria-hidden="true" /> Retry
        </button>
      </div>
    );
  }
  const lines = statusLines(snapshot, now);
  const Icon = (snapshot.clock.period && PERIOD_ICONS[snapshot.clock.period]) || (lines.tone === "open" ? UtensilsCrossed : Clock3);
  return (
    <section
      aria-label="Kitchen hours"
      data-testid="service-hours"
      data-phase={snapshot.clock.phase}
      data-period={snapshot.clock.period ?? ""}
      className={cn(
        "flex items-center gap-3 rounded-2xl border px-3 py-2",
        lines.tone === "open" ? "border-leaf/20 bg-leaf-50/70" : "border-brand/20 bg-brand-50/80",
        className,
      )}
    >
      <span
        className={cn("grid size-9 shrink-0 place-items-center rounded-full", lines.tone === "open" ? "bg-leaf text-white" : "bg-brand text-white", compact && "size-7")}
        aria-hidden="true"
      >
        <Icon className={compact ? "size-4" : "size-[18px]"} />
      </span>
      <div className="min-w-0 leading-tight" role="status" aria-live="polite">
        <p className={cn("truncate font-semibold text-ink", compact ? "text-[13px]" : "text-[14px]")}>{lines.title}</p>
        <p className={cn("text-muted", compact ? "truncate text-[11px]" : "text-[12px]")}>{lines.detail}</p>
      </div>
    </section>
  );
}

/** "all" or one service's ID. */
export type MealView = "all" | string;

/** Chips to browse any service's menu, the running one marked; also after closing. */
export function MealWindowPicker({ value, onChange, className }: { value: MealView; onChange: (value: MealView) => void; className?: string }) {
  const { snapshot } = useServiceHours();
  const now = useServerTime(60_000);
  if (!snapshot || snapshot.simulated || snapshot.periods.length < 2 || now === null) return null;
  const selected = snapshot.periods.find((period) => period.id === value) ?? null;
  return (
    <div className={className}>
      <div className="no-scrollbar -mx-4 flex gap-2 overflow-x-auto px-4 pb-1 sm:mx-0 sm:px-0" role="group" aria-label="Menus of the day">
        <MealChip active={value === "all"} onClick={() => onChange("all")} label="All dishes" />
        {snapshot.periods.map((period) => {
          const Icon = PERIOD_ICONS[period.id] ?? Clock3;
          const current = snapshot.clock.period === period.id;
          return (
            <MealChip
              key={period.id}
              active={value === period.id}
              onClick={() => onChange(period.id)}
              label={`${period.label} menu, ${periodTimes(period)}${period.demo ? ", demo hours" : ""}${current ? ", being served now" : ""}`}
            >
              <Icon className="size-4" aria-hidden="true" />
              <span>{period.label}</span>
              <span className="text-[11px] font-medium opacity-75">{periodTimes(period)}</span>
              {period.demo && (
                <span className="rounded-full bg-gold-50 px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-[#8A5A10] uppercase ring-1 ring-gold/40">Demo</span>
              )}
              {current && <span className="rounded-full bg-leaf px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-white uppercase">Now</span>}
            </MealChip>
          );
        })}
      </div>
      {selected && (
        <p className="mt-1.5 text-[13px] text-muted" data-testid="meal-window-note">
          <span className="font-semibold text-ink-soft">{selected.label} menu</span>
          {selected.demo && " (demo hours: the night menu, so the site can be tried at any time)"} · {periodWhen(selected, snapshot.clock, now)}
          {snapshot.clock.period !== selected.id && " · you can browse it now and order once it starts"}
        </p>
      )}
    </div>
  );
}

function MealChip({ active, onClick, label, children }: { active: boolean; onClick: () => void; label: string; children?: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      aria-label={label}
      className={cn(
        "inline-flex h-10 shrink-0 items-center gap-1.5 rounded-full border px-3.5 text-sm font-semibold transition-colors",
        active ? "border-ink bg-ink text-white" : "border-line bg-surface text-ink-soft hover:border-sand-dark",
      )}
    >
      {children ?? label}
    </button>
  );
}
