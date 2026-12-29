"use client";

import { AnimatePresence, motion } from "motion/react";
import { Check, Clock, PencilLine, RefreshCw, Repeat, ShieldCheck, Trash2, UtensilsCrossed, WifiOff } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { FoodImage } from "@/components/menu/FoodImage";
import { Button } from "@/components/ui/Button";
import { VegMark } from "@/components/ui/VegMark";
import type { AssistantFlow } from "@/features/assistant/useAssistantFlow";
import type { DecisionMessage } from "@/types/assistant";
import type { FoodItem } from "@/types/menu";
import { cn } from "@/utils/cn";
import { formatRupees, pluralize } from "@/utils/currency";
import { CardShell } from "./OrderCards";

function EditLink({ children, disabled }: { children: ReactNode; disabled?: boolean }) {
  if (disabled) return <span className="inline-flex h-12 items-center justify-center rounded-2xl border border-line bg-sand/50 px-5 font-semibold text-muted">{children}</span>;
  return (
    <Link
      href="/menu"
      transitionTypes={["nav-back"]}
      className="inline-flex h-12 items-center justify-center gap-2 rounded-2xl border border-line bg-surface px-5 font-semibold text-ink shadow-soft transition hover:bg-sand/60"
    >
      {children}
    </Link>
  );
}

interface OptionProps {
  selected: boolean;
  disabled: boolean;
  onClick?: () => void;
  href?: string;
  icon: ReactNode;
  title: string;
  detail: string;
}

function OptionCard({ selected, disabled, onClick, href, icon, title, detail }: OptionProps) {
  const body = (
    <>
      <span className={cn("grid size-10 shrink-0 place-items-center rounded-xl", selected ? "bg-brand text-white" : "bg-sand text-ink-soft")}>{icon}</span>
      <span className="min-w-0 flex-1">
        <span className="block text-[15px] font-semibold text-ink">{title}</span>
        <span className="block text-[13px] text-muted">{detail}</span>
      </span>
      <span
        className={cn("grid size-6 shrink-0 place-items-center rounded-full border-2", selected ? "border-brand bg-brand text-white" : "border-line")}
        aria-hidden="true"
      >
        {selected && <Check className="size-3.5" strokeWidth={3} />}
      </span>
    </>
  );
  const className = cn(
    "flex w-full items-center gap-3 rounded-2xl border-2 p-3 text-left transition-colors",
    selected ? "border-brand bg-brand-50" : "border-line bg-surface",
    !disabled && !selected && "hover:border-sand-dark",
    disabled && !selected && "opacity-55",
  );
  if (href && !disabled) {
    return (
      <Link href={href} transitionTypes={["nav-back"]} className={className}>
        {body}
      </Link>
    );
  }
  return (
    <motion.button type="button" whileTap={disabled ? undefined : { scale: 0.98 }} disabled={disabled} aria-pressed={selected} onClick={onClick} className={className}>
      {body}
    </motion.button>
  );
}

interface DecisionCardProps {
  message: DecisionMessage;
  flow: AssistantFlow;
  menu: ReadonlyMap<string, FoodItem>;
}

export function DecisionCard({ message, flow, menu }: DecisionCardProps) {
  const live = flow.decisionIsLive(message);
  const { result, resolution } = message;

  if (result.outcome === "partial") {
    const p = result.partial;
    const later = p.orderedPieces - p.readyPieces;
    const unit = (n: number) => pluralize(n, p.pieceName.one, p.pieceName.many);
    return (
      <CardShell>
        <p className="text-[13px] font-semibold tracking-wide text-muted uppercase">How should we serve your {p.itemName}?</p>
        <div className="mt-3 grid gap-2.5" role="group" aria-label="Serving options">
          <OptionCard
            selected={resolution?.type === "split"}
            disabled={!live}
            onClick={() => flow.chooseServing(message, "split")}
            icon={<UtensilsCrossed className="size-5" aria-hidden="true" />}
            title={p.readyPieces > 0 ? `Serve ${p.readyPieces} now, ${later} later` : `Serve the rest now, ${p.itemName} later`}
            detail={p.readyPieces > 0 ? `${unit(p.readyPieces)} arrive with your order, ${later} more in ~${p.freshBatchMinutes} min` : `Arrives from the fresh batch in ~${p.freshBatchMinutes} min`}
          />
          <OptionCard
            selected={resolution?.type === "together"}
            disabled={!live}
            onClick={() => flow.chooseServing(message, "together")}
            icon={<Clock className="size-5" aria-hidden="true" />}
            title={`Wait and serve all ${p.orderedPieces} together`}
            detail={`Everything comes out together, in about ${Math.max(result.estimatedMinutes, Math.ceil((p.freshBatchMinutes + 2) / 5) * 5)} min`}
          />
          <OptionCard
            selected={false}
            disabled={!live}
            href="/menu"
            icon={<PencilLine className="size-5" aria-hidden="true" />}
            title="Edit the order"
            detail="Change quantities on the menu. Prices stay the same."
          />
        </div>
        <p className="mt-3 text-xs text-muted">Quantities and prices don&apos;t change. You&apos;re only choosing when they&apos;re served.</p>
      </CardShell>
    );
  }

  if (result.outcome === "sold_out") {
    const { soldOut } = result;
    const food = menu.get(soldOut.foodId);
    return (
      <CardShell>
        <div className="flex items-center gap-3 rounded-2xl bg-sand/70 p-3">
          {food && <FoodImage src={food.thumbnail} alt="" sizes="48px" grayscale className="size-12 shrink-0 rounded-xl" />}
          <div className="min-w-0 flex-1">
            <p className="text-[15px] font-semibold text-muted line-through decoration-brand/60">
              {soldOut.quantity} × {soldOut.itemName}
            </p>
            <p className="text-xs font-bold tracking-wide text-brand-dark uppercase">Sold out for today</p>
          </div>
        </div>

        <AnimatePresence initial={false}>
          {resolution ? (
            <motion.p initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="mt-3 inline-flex items-center gap-1.5 text-sm font-semibold text-leaf-dark">
              <Check className="size-4" aria-hidden="true" />
              {resolution.type === "replace" ? `Replaced with ${resolution.replacementName}` : "Removed from your order"}
            </motion.p>
          ) : (
            <motion.div exit={{ opacity: 0, height: 0 }}>
              <p className="mt-4 text-[13px] font-semibold tracking-wide text-muted uppercase">Suggested replacements</p>
              <ul className="mt-2 grid gap-2">
                {soldOut.replacements.map((option) => (
                  <li key={option.foodId} className="flex items-center gap-3 rounded-2xl border border-line p-2.5">
                    <FoodImage src={option.thumbnail} alt="" sizes="48px" className="size-12 shrink-0 rounded-xl" />
                    <div className="min-w-0 flex-1">
                      <p className="flex items-center gap-1.5 text-[15px] font-semibold">
                        <VegMark type={option.foodType} className="size-3.5" />
                        <span className="truncate">{option.name}</span>
                      </p>
                      <p className="text-xs text-muted tabular">
                        {formatRupees(option.price)} × {soldOut.quantity} = <span className="font-semibold text-ink">{formatRupees(option.price * soldOut.quantity)}</span>
                      </p>
                    </div>
                    <Button size="sm" variant="leaf" disabled={!live} onClick={() => flow.replaceSoldOut(message, option.foodId)} icon={<Repeat className="size-4" aria-hidden="true" />}>
                      Replace
                    </Button>
                  </li>
                ))}
              </ul>
              <div className="mt-3 grid grid-cols-2 gap-2.5">
                <Button variant="secondary" disabled={!live} onClick={() => flow.removeSoldOut(message)} icon={<Trash2 className="size-4" aria-hidden="true" />}>
                  Remove item
                </Button>
                <EditLink disabled={!live}>Back to menu</EditLink>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </CardShell>
    );
  }

  if (result.outcome === "busy") {
    return (
      <CardShell>
        <div className="flex items-center gap-3">
          <span className="grid size-12 place-items-center rounded-2xl bg-gold-50 text-[#A06A12]">
            <Clock className="size-6" aria-hidden="true" />
          </span>
          <div>
            <p className="text-2xl font-extrabold tabular">~{result.estimatedMinutes} min</p>
            <p className="text-[13px] text-muted">Usually about {result.normalMinutes} min</p>
          </div>
        </div>
        {resolution?.type === "continue" ? (
          <p className="mt-3 inline-flex items-center gap-1.5 text-sm font-semibold text-leaf-dark">
            <Check className="size-4" aria-hidden="true" /> You chose to continue
          </p>
        ) : (
          <div className="mt-4 grid grid-cols-2 gap-2.5">
            <EditLink disabled={!live}>
              <PencilLine className="size-4" aria-hidden="true" /> Edit Order
            </EditLink>
            <Button variant="primary" disabled={!live} onClick={() => flow.continueBusy(message)}>
              Continue Anyway
            </Button>
          </div>
        )}
      </CardShell>
    );
  }

  // Temporary error
  return (
    <CardShell>
      <div className="flex items-center gap-3">
        <span className="grid size-12 place-items-center rounded-2xl bg-sand text-ink-soft">
          <WifiOff className="size-6" aria-hidden="true" />
        </span>
        <p className="flex items-center gap-1.5 text-[15px] text-ink-soft">
          <ShieldCheck className="size-4 text-leaf" aria-hidden="true" />
          Your order is safe and unchanged.
        </p>
      </div>
      {resolution?.type === "retry" ? (
        <p className="mt-3 text-sm font-semibold text-muted">Retrying…</p>
      ) : (
        <div className="mt-4 grid grid-cols-2 gap-2.5">
          <EditLink disabled={!live}>Back to Menu</EditLink>
          <Button variant="primary" disabled={!live} onClick={() => flow.retry(message)} icon={<RefreshCw className="size-4" aria-hidden="true" />}>
            Retry
          </Button>
        </div>
      )}
    </CardShell>
  );
}
