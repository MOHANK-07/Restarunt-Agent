"use client";

import { useReducedMotion } from "motion/react";
import { CircleCheck, Info, Loader2, Play, RefreshCw, RotateCcw, TriangleAlert } from "lucide-react";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { SERVICE_ICONS } from "@/components/assistant/ChatReply";
import { Button } from "@/components/ui/Button";
import { TableChipContent } from "@/components/ui/TableChip";
import { IS_MOCK } from "@/config/appMode";
import { dishSpecFor } from "@/features/kitchen-scene/kitchenDishes";
import { ServiceDesk, SERVICE_ACTIONS, SERVICE_ORDER, type DeskNotice } from "@/features/waiter-scene/serviceDesk";
import { servicePortFor } from "@/features/waiter-scene/servicePorts";
import { WaiterDirector, type WaiterStatus } from "@/features/waiter-scene/WaiterDirector";
import { SERVICE_NOUNS, type WaiterContext } from "@/features/waiter-scene/waiterPlan";
import { WaiterScene } from "@/features/waiter-scene/WaiterScene";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { PlacedOrder } from "@/types/order";
import { tableLabel } from "@/types/restaurant";
import { cn } from "@/utils/cn";

const ACTIVITY_LABEL: Record<NonNullable<WaiterStatus["activity"]>, string> = {
  delivery: "Serving your order",
  water: "Bringing water",
  tissues: "Bringing tissues",
  cutlery: "Bringing cutlery",
  cleaning: "Cleaning the table",
  bill: "Bringing the bill",
};

const timeFormat = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });

function contextOf(order: PlacedOrder): WaiterContext {
  return {
    tableId: order.snapshot.tableId,
    guests: order.snapshot.guestCount,
    dishes: order.snapshot.lines
      .filter((line) => line.quantity > 0)
      .map((line) => ({
        foodId: line.foodId,
        name: line.name,
        pieces: line.quantity * Math.max(1, line.piecesPerServing || 1),
        spec: dishSpecFor(line.foodId, line.name),
      })),
  };
}

function Notice({ notice }: { notice: DeskNotice | null }) {
  return (
    <div role="status" aria-live="polite" data-testid="service-notice" className="min-h-[3.25rem]">
      {notice ? (
        <div
          key={notice.id}
          className={cn(
            "rise-in flex gap-2.5 rounded-2xl border px-3 py-2.5 text-sm",
            notice.tone === "success" && "border-leaf/30 bg-leaf-50",
            notice.tone === "info" && "border-line bg-sand/60",
            notice.tone === "error" && "border-brand/40 bg-brand-50",
          )}
          data-tone={notice.tone}
        >
          <span className={cn("mt-0.5 shrink-0", notice.tone === "success" ? "text-leaf-dark" : notice.tone === "error" ? "text-brand-dark" : "text-ink-soft")}>
            {notice.tone === "error" ? <TriangleAlert className="size-4" aria-hidden="true" /> : notice.tone === "success" ? <CircleCheck className="size-4" aria-hidden="true" /> : <Info className="size-4" aria-hidden="true" />}
          </span>
          <span className="min-w-0">
            <span className="block font-semibold">{notice.title}</span>
            <span className="block text-ink-soft">{notice.detail}</span>
          </span>
        </div>
      ) : null}
    </div>
  );
}

function ServiceActions({ desk, status }: { desk: ServiceDesk; status: WaiterStatus }) {
  const state = useSyncExternalStore(desk.subscribe, desk.getState, desk.getState);
  const log = useRestaurantStore((s) => s.serviceLog);
  return (
    <section aria-labelledby="service-heading" className="rounded-[22px] border border-line bg-surface p-4 shadow-soft sm:p-5">
      <h2 id="service-heading" className="font-display text-lg font-semibold">
        Table service
      </h2>
      <p className="mt-0.5 text-[13px] text-muted">One request at a time per service. Your waiter brings each in turn.</p>
      <div role="group" aria-label="Table service requests" className="mt-3 grid grid-cols-2 gap-2">
        {SERVICE_ORDER.map((kind) => {
          const Icon = SERVICE_ICONS[kind];
          const sending = !!state.sending[kind];
          const now = status.activity === kind;
          const queued = status.queue.includes(kind);
          const retry = !!state.retry[kind] && !sending;
          const busy = sending || now || queued;
          const badge = sending ? "Sending…" : now ? "On the way" : queued ? "Queued" : retry ? "Retry" : null;
          return (
            <button
              key={kind}
              type="button"
              disabled={busy}
              onClick={() => void desk.request(kind)}
              aria-label={`${SERVICE_ACTIONS[kind]}${badge ? ` (${badge === "Retry" ? "not sent, tap to retry" : badge.replace("…", "").toLowerCase()})` : ""}`}
              className={cn(
                "flex min-h-12 items-center gap-2 rounded-2xl border px-3 py-2 text-left text-sm font-semibold transition disabled:cursor-not-allowed",
                kind === "bill" && "col-span-2",
                busy ? "border-leaf/30 bg-leaf-50 text-leaf-dark" : retry ? "border-brand/40 bg-brand-50 text-brand-dark hover:bg-brand-100" : "border-line bg-surface text-ink hover:border-sand-dark hover:bg-sand/50",
              )}
            >
              <span className={cn("grid size-8 shrink-0 place-items-center rounded-xl", busy ? "bg-white/70" : retry ? "bg-white/70" : "bg-sand")}>
                {sending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : retry ? <RefreshCw className="size-4" aria-hidden="true" /> : <Icon className="size-4" aria-hidden="true" />}
              </span>
              <span className="min-w-0 leading-tight">
                <span className="block">{SERVICE_ACTIONS[kind]}</span>
                {badge ? <span className="block text-xs font-semibold opacity-80">{badge}</span> : null}
              </span>
            </button>
          );
        })}
      </div>
      <div className="mt-3">
        <Notice notice={state.notice} />
      </div>
      <p className="mt-2 flex gap-2 text-xs leading-relaxed text-muted">
        <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        {IS_MOCK
          ? "Simulated in this preview: requests stay in this browser tab, and no staff member is notified."
          : "Requests are recorded by Baratie's demo backend for your table. No staff member is notified; the waiter is an illustration."}
      </p>
      {log.length > 0 ? (
        <div className="mt-4 border-t border-dashed border-sand-dark pt-3">
          <h3 className="text-xs font-extrabold tracking-[0.14em] text-muted uppercase">Requested this visit</h3>
          <ul className="mt-2 grid gap-1.5" aria-label="Service requests this visit">
            {log.map((entry) => (
              <li key={entry.requestId} className="flex items-baseline justify-between gap-3 text-sm">
                <span className="min-w-0">
                  <span className="font-semibold">{SERVICE_NOUNS[entry.kind]}</span> <span className="text-muted">· {tableLabel(entry.tableId)}</span>
                  {entry.alreadyRequested ? <span className="ml-1 text-xs text-muted">(already open)</span> : null}
                </span>
                <span className="shrink-0 text-xs text-muted tabular">{timeFormat.format(entry.at)}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

function WaiterShow({ order, ctx }: { order: PlacedOrder; ctx: WaiterContext }) {
  const reducedMotion = useReducedMotion() ?? false;
  const [director] = useState(() => new WaiterDirector(ctx, { reducedMotion }));
  const [desk] = useState(() => new ServiceDesk(servicePortFor(order), director, ctx.tableId));
  useEffect(() => director.setReducedMotion(reducedMotion), [director, reducedMotion]);
  const status = useSyncExternalStore(director.subscribe, director.getStatus, director.getStatus);
  const table = tableLabel(ctx.tableId);
  const label = `Illustration of the restaurant floor. Your party of ${ctx.guests} is seated at ${table}. Your waiter brings your order from the kitchen counter and handles table service.`;
  const stillPicture = reducedMotion && !status.played;
  const serviceBusy = (status.activity !== null && status.activity !== "delivery") || status.queue.length > 0;

  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_320px] xl:grid-cols-[minmax(0,1fr)_340px]">
      <div className="min-w-0">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <p className="inline-flex items-center gap-2 rounded-full border border-line bg-surface px-3 py-1.5 shadow-soft">
            <span className="text-xs font-bold text-muted uppercase">Serving</span>
            <TableChipContent tableId={ctx.tableId} guestCount={ctx.guests} className="text-[13px]" />
          </p>
          <p className="text-[13px] font-semibold text-ink-soft" data-testid="waiter-activity">
            {status.activity ? `Now: ${ACTIVITY_LABEL[status.activity]}` : "Your waiter is free"}
            {status.queue.length > 0 ? ` · Next: ${status.queue.map((kind) => SERVICE_NOUNS[kind]).join(", ")}` : ""}
          </p>
        </div>
        <div className="relative overflow-hidden rounded-[22px] border-[5px] border-white bg-[#E7CFB4] shadow-lift sm:rounded-[30px] sm:border-[7px]">
          <WaiterScene director={director} label={label} />
        </div>
        <div className="mt-3 flex items-start justify-between gap-3">
          <p className="min-h-12 text-[15px] leading-snug font-semibold text-ink" aria-live="polite" data-testid="waiter-caption">
            {status.caption}
          </p>
          <Button
            variant="secondary"
            size="sm"
            className="shrink-0"
            disabled={serviceBusy}
            onClick={() => director.replay()}
            icon={stillPicture ? <Play className="size-4" aria-hidden="true" /> : <RotateCcw className="size-4" aria-hidden="true" />}
          >
            {stillPicture ? "Play animation" : "Replay delivery"}
          </Button>
        </div>
        <p className="mt-1 flex gap-2 text-[13px] leading-relaxed text-muted">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <span>
            An illustration of your waiter serving {table}, played in a few seconds.
            {serviceBusy ? " Replay is available once the waiter has finished your requests." : ""}
            {stillPicture ? " Your device asks for reduced motion, so each result is shown without movement." : ""}
          </span>
        </p>
      </div>
      <div className="grid content-start gap-4">
        <ServiceActions desk={desk} status={status} />
      </div>
    </div>
  );
}

/** The Waiter tab: the confirmed order served at its table, and table service. */
export function WaiterPanel({ order }: { order: PlacedOrder }) {
  const ctx = useMemo(() => contextOf(order), [order]);
  return <WaiterShow key={order.orderId} order={order} ctx={ctx} />;
}
