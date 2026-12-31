"use client";

import { Check, Info, NotebookPen, Play, RotateCcw } from "lucide-react";
import { useMemo } from "react";
import { Button } from "@/components/ui/Button";
import { STATIONS } from "@/features/kitchen-scene/kitchenLayout";
import { buildKitchenPlan, joinList, kitchenOrderFrom, type KitchenPlan, type StepId } from "@/features/kitchen-scene/kitchenPlan";
import { KitchenScene, useKitchenDirector } from "@/features/kitchen-scene/KitchenScene";
import { useKitchenRunToken } from "@/features/kitchen-scene/watchRequests";
import type { PlacedOrder } from "@/types/order";
import { guestLabel, tableLabel } from "@/types/restaurant";
import { cn } from "@/utils/cn";

const STEP_LABELS: { id: Exclude<StepId, "done">; label: string }[] = [
  { id: "ticket", label: "Ticket received" },
  { id: "acknowledge", label: "Chef acknowledges" },
  { id: "walk", label: "To the station" },
  { id: "cook", label: "Cooking" },
  { id: "plate", label: "Plating" },
  { id: "serve", label: "On the serving counter" },
];
const STEP_ORDER: StepId[] = ["ticket", "acknowledge", "walk", "cook", "plate", "serve", "done"];

function sceneLabel(plan: KitchenPlan): string {
  const dishes = joinList(plan.dishes.map((dish) => dish.phrase));
  const stations = joinList(plan.stations.map((station) => `the ${STATIONS[station.id].name}`));
  return `Illustration of Baratie's kitchen preparing your order: ${dishes}. A ticket arrives, the head chef calls it out, cooks work ${stations}, plate each dish and set it on the serving counter.`;
}

function OrderTicket({ order, plan }: { order: PlacedOrder; plan: KitchenPlan }) {
  const notes = order.servingNotes ?? [];
  return (
    <section aria-labelledby="ticket-heading" className="relative rounded-[22px] border border-line bg-[#FFFDF6] p-4 shadow-soft sm:p-5">
      <div className="flex items-baseline justify-between gap-2 border-b border-dashed border-sand-dark pb-2.5">
        <h2 id="ticket-heading" className="text-xs font-extrabold tracking-[0.18em] text-brand-dark uppercase">
          Order ticket
        </h2>
        <span className="text-xs font-bold text-muted tabular">#{order.orderId}</span>
      </div>
      <p className="mt-2.5 text-sm font-semibold">
        {tableLabel(order.snapshot.tableId)} · {guestLabel(order.snapshot.guestCount)}
      </p>
      <ul className="mt-2 grid gap-1.5" aria-label="Dishes on this order">
        {plan.dishes.map((dish) => {
          const pieces = dish.pieces !== dish.quantity;
          return (
            <li key={dish.foodId} className="flex items-baseline justify-between gap-3 text-[15px]">
              <span className="min-w-0">
                <span className="font-bold tabular">{dish.quantity} ×</span> {dish.name}
                {notes
                  .filter((note) => note.foodId === dish.foodId)
                  .map((note) => (
                    <span key={note.text} className="block text-xs font-semibold text-leaf-dark">
                      {note.text}
                    </span>
                  ))}
              </span>
              {pieces ? <span className="shrink-0 text-xs font-semibold text-muted tabular">{dish.phrase}</span> : null}
            </li>
          );
        })}
      </ul>
      {order.snapshot.specialInstructions ? (
        <p className="mt-3 flex gap-2 rounded-2xl bg-gold-50 px-3 py-2 text-[13px] text-ink-soft">
          <NotebookPen className="mt-0.5 size-4 shrink-0 text-[#A06A12]" aria-hidden="true" />
          <span>
            <span className="font-semibold">Note: </span>
            {order.snapshot.specialInstructions}
          </span>
        </p>
      ) : null}
    </section>
  );
}

function StepList({ step }: { step: StepId }) {
  const current = STEP_ORDER.indexOf(step);
  return (
    <section aria-labelledby="steps-heading" className="rounded-[22px] border border-line bg-surface p-4 shadow-soft sm:p-5">
      <h2 id="steps-heading" className="font-display text-lg font-semibold">
        In the kitchen
      </h2>
      <ol className="mt-3 grid gap-2">
        {STEP_LABELS.map((item, index) => {
          const done = index < current;
          const active = index === current;
          return (
            <li key={item.id} className="flex items-center gap-3" aria-current={active ? "step" : undefined}>
              <span
                className={cn(
                  "grid size-7 shrink-0 place-items-center rounded-full border-2 text-xs font-bold transition-colors",
                  done ? "border-leaf bg-leaf text-white" : active ? "border-brand bg-brand-50 text-brand-dark" : "border-line text-muted",
                )}
              >
                {done ? <Check className="size-4" strokeWidth={3} aria-hidden="true" /> : index + 1}
              </span>
              <span className={cn("text-[15px]", done || active ? "font-semibold text-ink" : "text-muted")}>{item.label}</span>
              <span className="sr-only">{done ? "(done)" : active ? "(now)" : ""}</span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function KitchenShow({ plan, order }: { plan: KitchenPlan; order: PlacedOrder }) {
  const { director, status, reducedMotion } = useKitchenDirector(plan);
  const caption = plan.steps.find((step) => step.id === status.step)?.text ?? "";
  const stillPicture = reducedMotion && !status.played;
  const label = useMemo(() => sceneLabel(plan), [plan]);
  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_320px] xl:grid-cols-[minmax(0,1fr)_340px]">
      <div className="min-w-0">
        <div className="relative overflow-hidden rounded-[22px] border-[5px] border-white bg-[#E7CFB4] shadow-lift sm:rounded-[30px] sm:border-[7px]">
          <KitchenScene director={director} label={label} />
        </div>
        <div className="mt-3 flex items-start justify-between gap-3">
          <p className="min-h-12 text-[15px] leading-snug font-semibold text-ink" aria-live="polite" data-testid="kitchen-caption">
            {caption}
          </p>
          <Button
            variant="secondary"
            size="sm"
            className="shrink-0"
            onClick={() => director.replay()}
            icon={stillPicture ? <Play className="size-4" aria-hidden="true" /> : <RotateCcw className="size-4" aria-hidden="true" />}
          >
            {stillPicture ? "Play animation" : "Replay"}
          </Button>
        </div>
        <p className="mt-1 flex gap-2 text-[13px] leading-relaxed text-muted">
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <span>
            An illustration of how the kitchen prepares your dishes, played in a few seconds. Your order&apos;s estimated preparation time is{" "}
            {order.estimatedMinutes} minutes.
            {stillPicture ? " Your device asks for reduced motion, so the finished counter is shown." : ""}
            {plan.hiddenDishes > 0 ? ` The scene shows ${plan.plates.length} of your ${plan.dishes.length} dishes; the ticket lists them all.` : ""}
          </span>
        </p>
      </div>
      <div className="grid content-start gap-4">
        <OrderTicket order={order} plan={plan} />
        <StepList step={status.step} />
      </div>
    </div>
  );
}

/** The Kitchen tab: the animation of this confirmed order, plus its ticket and steps. */
export function KitchenPanel({ order }: { order: PlacedOrder }) {
  const table = tableLabel(order.snapshot.tableId);
  const plan = useMemo(() => buildKitchenPlan(kitchenOrderFrom(order, table)), [order, table]);
  // "Watch Your Order" restarts it; Back and Forward keep it where it was.
  const runToken = useKitchenRunToken();
  return <KitchenShow key={`${order.orderId}:${runToken}`} plan={plan} order={order} />;
}
