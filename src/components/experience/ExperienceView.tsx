"use client";

import { ArrowLeft, ChefHat, CircleCheck, FlaskConical, HandPlatter, Loader2, Plus, UtensilsCrossed, Workflow, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { Activity, useId, useRef, useState, useSyncExternalStore, type KeyboardEvent } from "react";
import { VisitBanner } from "@/components/layout/LiveVisit";
import { BrandLockup, BrandMark } from "@/components/ui/BrandMark";
import { TableChipContent } from "@/components/ui/TableChip";
import { APP_MODE, IS_LIVE, IS_MOCK } from "@/config/appMode";
import { experienceAccess, type StaleReason } from "@/features/experience/access";
import { getLiveApp } from "@/features/live/liveApp";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { PlacedOrder } from "@/types/order";
import type { SessionSnapshot } from "@/types/session";
import { cn } from "@/utils/cn";
import { formatRupees } from "@/utils/currency";
import { KitchenPanel } from "./KitchenPanel";
import { WorkflowPanel } from "./workflow/WorkflowPanel";
import { WaiterPanel } from "./WaiterPanel";

function useLiveSessionSnapshot(): SessionSnapshot | null {
  const { session } = getLiveApp().services;
  return useSyncExternalStore(
    (onChange) => session.subscribe(onChange),
    () => session.snapshot(),
    () => session.snapshot(),
  );
}

/** Fixed per build: live mode checks the order against the backend session. */
const useSessionSnapshot: () => SessionSnapshot | null = IS_LIVE ? useLiveSessionSnapshot : () => null;

type TabId = "kitchen" | "waiter" | "workflow";

const TABS: { id: TabId; label: string; icon: LucideIcon; selected: string; idle: string }[] = [
  { id: "kitchen", label: "Kitchen", icon: ChefHat, selected: "bg-brand text-white shadow-brand", idle: "text-brand-dark" },
  { id: "waiter", label: "Waiter", icon: HandPlatter, selected: "bg-leaf text-white shadow-[0_10px_22px_-10px_rgb(31_109_60/0.7)]", idle: "text-leaf-dark" },
  { id: "workflow", label: "AI Workflow", icon: Workflow, selected: "bg-ink text-white shadow-[0_10px_22px_-10px_rgb(39_34_31/0.7)]", idle: "text-[#8A5A10]" },
];

function ExperienceTabs({ order }: { order: PlacedOrder }) {
  const [selected, setSelected] = useState<TabId>("kitchen");
  const baseId = useId();
  const tabRefs = useRef<Partial<Record<TabId, HTMLButtonElement | null>>>({});
  const tabId = (id: TabId) => `${baseId}-tab-${id}`;
  const panelId = (id: TabId) => `${baseId}-panel-${id}`;
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const index = TABS.findIndex((tab) => tab.id === selected);
    const next =
      event.key === "ArrowRight" ? (index + 1) % TABS.length : event.key === "ArrowLeft" ? (index - 1 + TABS.length) % TABS.length : event.key === "Home" ? 0 : event.key === "End" ? TABS.length - 1 : -1;
    if (next < 0) return;
    event.preventDefault();
    setSelected(TABS[next].id);
    tabRefs.current[TABS[next].id]?.focus();
  };

  return (
    <div className="mt-5 sm:mt-6">
      <div role="tablist" aria-label="Your order behind the scenes" className="grid grid-cols-3 gap-1 rounded-2xl border border-line bg-surface p-1 shadow-soft sm:inline-grid sm:w-auto sm:min-w-[480px]" onKeyDown={onKeyDown}>
        {TABS.map((tab) => {
          const active = tab.id === selected;
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[tab.id] = el;
              }}
              type="button"
              role="tab"
              id={tabId(tab.id)}
              aria-selected={active}
              aria-controls={panelId(tab.id)}
              tabIndex={active ? 0 : -1}
              onClick={() => setSelected(tab.id)}
              className={cn(
                "inline-flex h-11 min-w-0 items-center justify-center gap-1.5 rounded-xl px-2 text-sm font-bold whitespace-nowrap transition-[background-color,color,box-shadow] duration-200 sm:px-4 sm:text-[15px]",
                active ? tab.selected : cn("hover:bg-sand", tab.idle),
              )}
            >
              <tab.icon className="size-4 shrink-0 max-[379px]:hidden sm:size-[18px]" aria-hidden="true" />
              <span className={cn(!active && "text-ink-soft")}>{tab.label}</span>
            </button>
          );
        })}
      </div>

      <div className="mt-4">
        <Activity mode={selected === "kitchen" ? "visible" : "hidden"}>
          <div role="tabpanel" id={panelId("kitchen")} aria-labelledby={tabId("kitchen")}>
            <KitchenPanel order={order} />
          </div>
        </Activity>
        <Activity mode={selected === "waiter" ? "visible" : "hidden"}>
          <div role="tabpanel" id={panelId("waiter")} aria-labelledby={tabId("waiter")}>
            <WaiterPanel order={order} />
          </div>
        </Activity>
        <Activity mode={selected === "workflow" ? "visible" : "hidden"}>
          <div role="tabpanel" id={panelId("workflow")} aria-labelledby={tabId("workflow")} tabIndex={0}>
            <WorkflowPanel order={order} />
          </div>
        </Activity>
      </div>
    </div>
  );
}

function OrderSummary({ order }: { order: PlacedOrder }) {
  return (
    <div className="flex flex-col gap-3 pt-5 sm:pt-7 lg:flex-row lg:items-end lg:justify-between">
      <div className="min-w-0">
        <p className="inline-flex items-center gap-1.5 rounded-full bg-leaf-50 px-3 py-1 text-xs font-bold text-leaf-dark">
          <CircleCheck className="size-3.5" aria-hidden="true" /> Order #{order.orderId} confirmed
        </p>
        <h1 className="mt-2 font-display text-[30px] leading-tight font-semibold sm:text-4xl">Watch your order</h1>
        <p className="mt-1 text-[15px] text-muted sm:text-base">
          Your order has been confirmed. <span className="font-semibold text-ink">Estimated preparation time: {order.estimatedMinutes} minutes.</span>
        </p>
      </div>
      <dl className="flex flex-wrap gap-2 text-[13px]">
        <div className="inline-flex items-center gap-1.5 rounded-full border border-line bg-surface px-3 py-1.5 font-semibold shadow-soft">
          <dt className="sr-only">Table</dt>
          <dd>
            <TableChipContent tableId={order.snapshot.tableId} guestCount={order.snapshot.guestCount} className="text-[13px]" />
          </dd>
        </div>
        <div className="inline-flex items-center gap-1.5 rounded-full border border-line bg-surface px-3 py-1.5 font-semibold shadow-soft">
          <dt className="text-muted">Total</dt>
          <dd className="tabular">{formatRupees(order.snapshot.total)}</dd>
        </div>
        {order.simulated ? (
          <div className="inline-flex items-center gap-1.5 rounded-full bg-sand px-3 py-1.5 font-semibold text-ink-soft">
            <dt className="sr-only">Kitchen</dt>
            <dd className="inline-flex items-center gap-1.5">
              <FlaskConical className="size-3.5" aria-hidden="true" />
              {IS_MOCK ? "Simulated order" : "Demo kitchen · stock and timings are simulated"}
            </dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}

const STALE_COPY: Record<StaleReason, string> = {
  expired: "Your visit timed out, so its order isn't shown here. Continue your visit, then confirm an order to watch it being prepared.",
  replaced: "Your visit was restarted, perhaps in another tab, so the earlier order isn't shown here.",
  unknown: "We couldn't confirm that this order belongs to your current visit, so it isn't shown here.",
};

function NoOrder({ stale }: { stale: StaleReason | null }) {
  const tableId = useRestaurantStore((s) => s.tableId);
  const hasDishes = useRestaurantStore((s) => s.cart.length > 0);
  const action = hasDishes
    ? { href: "/assistant" as const, label: "Review my order with Aaru", icon: ChefHat }
    : tableId
      ? { href: "/menu" as const, label: "Browse the menu", icon: UtensilsCrossed }
      : { href: "/" as const, label: "Choose a table", icon: ArrowLeft };
  return (
    <div className="grid min-h-[60dvh] place-items-center py-10 text-center">
      <div className="max-w-sm">
        <BrandMark className="mx-auto size-14" />
        <h1 className="mt-5 font-display text-2xl font-semibold">{stale ? "That order is from an earlier visit" : "No confirmed order yet"}</h1>
        <p className="mt-2 text-muted">{stale ? STALE_COPY[stale] : "Once you confirm an order with Aaru, you can watch the kitchen prepare it here."}</p>
        <Link
          href={action.href}
          transitionTypes={["nav-back"]}
          className="mt-6 inline-flex h-12 items-center gap-2 rounded-2xl bg-brand px-6 font-semibold text-white shadow-brand transition hover:bg-brand-dark"
        >
          <action.icon className="size-5" aria-hidden="true" /> {action.label}
        </Link>
      </div>
    </div>
  );
}

/** /experience: the confirmed order with its kitchen, waiter and AI workflow views. Reads the order and its recorded workflow only. */
export function ExperienceView() {
  const placedOrder = useRestaurantStore((s) => s.placedOrder);
  const serverSessionId = useRestaurantStore((s) => s.serverSessionId);
  const tableId = useRestaurantStore((s) => s.tableId);
  const guestCount = useRestaurantStore((s) => s.guestCount);
  const session = useSessionSnapshot();
  const access = experienceAccess({ mode: APP_MODE, placedOrder, serverSessionId, session });
  const shownTable = access.kind === "ok" ? access.order.snapshot : tableId ? { tableId, guestCount } : null;

  return (
    <main className="paper min-h-dvh pb-14">
      <header className="sticky top-0 z-30 border-b border-line/70 bg-cream/90 pt-[env(safe-area-inset-top)] backdrop-blur-md">
        <div className="mx-auto flex h-16 max-w-6xl items-center gap-2.5 px-3 sm:px-6 xl:max-w-7xl">
          <Link
            href="/assistant"
            transitionTypes={["nav-back"]}
            aria-label="Back to Aaru"
            className="grid size-11 shrink-0 place-items-center rounded-full border border-line bg-surface text-ink-soft transition hover:bg-sand"
          >
            <ArrowLeft className="size-5" aria-hidden="true" />
          </Link>
          <BrandLockup compact />
          <div className="ml-auto flex items-center gap-2">
            {shownTable ? (
              <span className="hidden rounded-full border border-line bg-surface px-3 py-1.5 shadow-soft sm:inline-flex">
                <TableChipContent tableId={shownTable.tableId} guestCount={shownTable.guestCount} className="text-[13px]" />
              </span>
            ) : null}
            {access.kind === "ok" ? (
              <Link
                href="/menu"
                transitionTypes={["nav-back"]}
                className="inline-flex h-10 items-center gap-1.5 rounded-full px-3 text-sm font-semibold text-ink-soft transition hover:bg-sand"
              >
                <Plus className="size-4" aria-hidden="true" /> <span>Order more</span>
              </Link>
            ) : null}
          </div>
        </div>
      </header>
      {IS_LIVE ? <VisitBanner className="mx-auto w-full max-w-6xl px-3 pt-3 sm:px-6 xl:max-w-7xl" /> : null}
      <div className="mx-auto max-w-6xl px-3 sm:px-6 xl:max-w-7xl">
        {access.kind === "ok" ? (
          <>
            <OrderSummary order={access.order} />
            <ExperienceTabs key={access.order.orderId} order={access.order} />
          </>
        ) : access.kind === "checking" ? (
          <div className="grid min-h-[50dvh] place-items-center py-10 text-center" role="status">
            <p className="inline-flex items-center gap-2 text-[15px] font-semibold text-muted">
              <Loader2 className="size-5 animate-spin" aria-hidden="true" /> Checking your visit…
            </p>
          </div>
        ) : (
          <NoOrder stale={access.kind === "stale" ? access.reason : null} />
        )}
      </div>
    </main>
  );
}
