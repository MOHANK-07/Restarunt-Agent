"use client";

import { motion, useReducedMotion } from "motion/react";
import { Check, ChefHat, Clock, Loader2, NotebookPen, Users } from "lucide-react";
import { FoodImage } from "@/components/menu/FoodImage";
import { VegMark } from "@/components/ui/VegMark";
import { useDelayedFlag } from "@/hooks/useDelayedFlag";
import type { ProgressMessage } from "@/types/assistant";
import type { OrderLine, OrderSnapshot, ServingNoteLine } from "@/types/order";
import { guestLabel, tableLabel } from "@/types/restaurant";
import { cn } from "@/utils/cn";
import { formatRupees } from "@/utils/currency";

export function CardShell({ children, className }: { children: React.ReactNode; className?: string }) {
  return <div className={cn("rounded-[22px] border border-line bg-surface p-4 shadow-soft sm:p-5", className)}>{children}</div>;
}

export function OrderLines({ lines, stagger = true, note, notes }: { lines: OrderLine[]; stagger?: boolean; note?: ServingNoteLine; notes?: ServingNoteLine[] }) {
  const reduce = useReducedMotion();
  const servingNotes = notes ?? (note ? [note] : []);
  return (
    <ul className="divide-y divide-line/80">
      {lines.map((line, index) => (
        <motion.li
          key={line.foodId}
          initial={stagger && !reduce ? { opacity: 0, x: -8 } : false}
          animate={{ opacity: 1, x: 0 }}
          transition={{ delay: stagger ? 0.15 + index * 0.07 : 0, duration: 0.25 }}
          className="flex items-center gap-3 py-2.5"
        >
          <FoodImage src={line.thumbnail} alt="" sizes="44px" className="size-11 shrink-0 rounded-xl" />
          <div className="min-w-0 flex-1">
            <p className="flex items-center gap-1.5 text-[15px] font-semibold">
              <VegMark type={line.foodType} className="size-3.5" />
              <span className="tabular text-muted">{line.quantity} ×</span>
              <span className="truncate">{line.name}</span>
            </p>
            <p className="text-xs text-muted tabular">
              {formatRupees(line.unitPrice)} each
              {line.piecesPerServing > 1 && ` · ${line.quantity * line.piecesPerServing} pcs`}
            </p>
            {servingNotes
              .filter((entry) => entry.foodId === line.foodId)
              .map((entry) => (
                <p key={entry.text} className="mt-0.5 text-xs font-semibold text-leaf-dark">
                  {entry.text}
                </p>
              ))}
          </div>
          <span className="text-[15px] font-bold tabular">{formatRupees(line.subtotal)}</span>
        </motion.li>
      ))}
    </ul>
  );
}

export function TotalRow({ total, label = "Total" }: { total: number; label?: string }) {
  return (
    <div className="mt-2 flex items-baseline justify-between border-t border-dashed border-sand-dark pt-3">
      <span className="font-display text-lg font-semibold">{label}</span>
      <span className="text-xl font-extrabold tabular">{formatRupees(total)}</span>
    </div>
  );
}

export function TableLine({ snapshot }: { snapshot: Pick<OrderSnapshot, "tableId" | "guestCount"> }) {
  return (
    <p className="inline-flex items-center gap-1.5 rounded-full bg-sand px-3 py-1 text-[13px] font-semibold">
      <Users className="size-3.5 text-brand" aria-hidden="true" />
      {tableLabel(snapshot.tableId)} · {guestLabel(snapshot.guestCount)}
    </p>
  );
}

export function Instructions({ text }: { text: string }) {
  if (!text) return null;
  return (
    <p className="mt-3 flex gap-2 rounded-2xl bg-gold-50 px-3 py-2 text-[13px] text-ink-soft">
      <NotebookPen className="mt-0.5 size-4 shrink-0 text-[#A06A12]" aria-hidden="true" />
      <span>
        <span className="font-semibold">Note: </span>
        {text}
      </span>
    </p>
  );
}

/** The order as received for review. */
export function OrderReceivedCard({ snapshot, title }: { snapshot: OrderSnapshot; title: string }) {
  return (
    <CardShell>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-display text-lg font-semibold">{title}</h3>
        <motion.span
          initial={{ scale: 0.6, opacity: 0 }}
          animate={{ scale: 1, opacity: 1 }}
          transition={{ delay: 0.5, type: "spring", stiffness: 400, damping: 20 }}
          className="inline-flex items-center gap-1 rounded-full bg-leaf-50 px-2.5 py-1 text-xs font-bold text-leaf-dark"
        >
          <Check className="size-3.5" aria-hidden="true" /> Received
        </motion.span>
      </div>
      <OrderLines lines={snapshot.lines} />
      <TotalRow total={snapshot.total} />
      <div className="mt-3">
        <TableLine snapshot={snapshot} />
      </div>
      <Instructions text={snapshot.specialInstructions} />
    </CardShell>
  );
}

function KitchenPot({ active }: { active: boolean }) {
  return (
    <svg viewBox="0 0 64 56" className="h-12 w-14" aria-hidden="true">
      {active &&
        [0, 1, 2].map((i) => (
          <path
            key={i}
            className="steam-rise"
            style={{ animationDelay: `${i * 0.7}s`, transformBox: "fill-box", transformOrigin: "50% 100%" }}
            d={`M${22 + i * 10} 20c-4-5 4-8 0-14`}
            stroke="#C9B8A6"
            strokeWidth="2.6"
            fill="none"
            strokeLinecap="round"
          />
        ))}
      <ellipse cx="32" cy="50" rx="24" ry="4" fill="#EEDCC7" />
      <path d="M12 26h40l-4 22H16z" fill="#B87333" />
      <rect x="9" y="22" width="46" height="6" rx="3" fill="#8E5A2E" />
      <path d="M8 30H4M60 30h-4" stroke="#8E5A2E" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

/** Live checklist while the kitchen check runs. */
export function ProgressCard({ message }: { message: ProgressMessage }) {
  const running = message.state === "running";
  const slow = useDelayedFlag(running, 8000);
  return (
    <CardShell className={cn(message.state === "stopped" && "opacity-80")}>
      <div className="flex items-center gap-3">
        <KitchenPot active={running} />
        <div>
          <p className="font-display text-lg font-semibold">{running ? "Checking with the kitchen" : message.state === "done" ? "Kitchen check complete" : "Kitchen check paused"}</p>
          <p className="text-[13px] text-muted" aria-live="polite">
            {running
              ? slow
                ? "The kitchen is taking a little longer than usual. Hang tight…"
                : "This only takes a few seconds."
              : message.state === "done"
                ? "Here's what the kitchen said."
                : "Something interrupted the check."}
          </p>
        </div>
      </div>
      <ol className="mt-3 grid gap-1.5">
        {message.steps.map((step) => (
          <li key={step.id} className="flex items-center gap-3 rounded-xl px-1 py-1.5">
            <span
              className={cn(
                "grid size-7 shrink-0 place-items-center rounded-full border-2 transition-colors",
                step.state === "done" && "border-leaf bg-leaf text-white",
                step.state === "active" && "border-gold bg-gold-50 text-[#A06A12]",
                step.state === "pending" && "border-line text-muted",
              )}
            >
              {step.state === "done" ? (
                <motion.span initial={{ scale: 0 }} animate={{ scale: 1 }} transition={{ type: "spring", stiffness: 500, damping: 20 }}>
                  <Check className="size-4" strokeWidth={3} aria-hidden="true" />
                </motion.span>
              ) : step.state === "active" ? (
                step.id === "kitchen" ? <ChefHat className="size-4 animate-pulse" aria-hidden="true" /> : <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              ) : step.id === "timing" ? (
                <Clock className="size-3.5" aria-hidden="true" />
              ) : (
                <span className="size-1.5 rounded-full bg-sand-dark" />
              )}
            </span>
            <span className={cn("text-[15px]", step.state === "pending" ? "text-muted" : "font-semibold text-ink")}>
              {step.label}
              {step.state === "active" && <span className="loading-dots" aria-hidden="true" />}
            </span>
            <span className="sr-only">{step.state === "done" ? "done" : step.state === "active" ? "in progress" : "waiting"}</span>
          </li>
        ))}
      </ol>
    </CardShell>
  );
}
