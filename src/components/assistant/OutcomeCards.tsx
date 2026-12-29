"use client";

import { AnimatePresence, motion } from "motion/react";
import { ChefHat, Check, Clock, FlaskConical, PencilLine, Plus, ReceiptText, RotateCcw, UtensilsCrossed } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { CancelMark, SuccessBurst } from "@/components/animations/StatusMarks";
import { Button } from "@/components/ui/Button";
import type { AssistantFlow } from "@/features/assistant/useAssistantFlow";
import { orderService } from "@/services/orderService";
import { resetMockKitchen } from "@/services/mockRestaurantService";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { ConfirmationMessage, OutcomeMessage } from "@/types/assistant";
import type { FoodItem } from "@/types/menu";
import type { KitchenOrderStage, OrderStatusUpdate, PlacedOrder } from "@/types/order";
import { guestLabel, tableLabel } from "@/types/restaurant";
import { buildSnapshot } from "@/utils/cartCalculations";
import { cn } from "@/utils/cn";
import { formatRupees } from "@/utils/currency";
import { CardShell, Instructions, OrderLines, TableLine, TotalRow } from "./OrderCards";

interface ConfirmationCardProps {
  message: ConfirmationMessage;
  flow: AssistantFlow;
  menu: ReadonlyMap<string, FoodItem>;
  onRequestCancel: () => void;
}

/** "Ready to place your order?" with Cancel / Confirm. */
export function ConfirmationCard({ message, flow, menu, onRequestCancel }: ConfirmationCardProps) {
  const status = useRestaurantStore((s) => s.orderStatus);
  const tableId = useRestaurantStore((s) => s.tableId);
  const guestCount = useRestaurantStore((s) => s.guestCount);
  const cart = useRestaurantStore((s) => s.cart);
  const notes = useRestaurantStore((s) => s.specialInstructions);
  const live = flow.isCurrent(message.reviewId) && (status === "ready_to_confirm" || status === "confirming");
  const cancelled = status === "cancelled" && !live;
  const confirming = status === "confirming";

  const snapshot = tableId ? buildSnapshot(tableId, guestCount, cart, notes, menu) : null;
  const servingNote = message.servingNote && message.servingFoodId ? { foodId: message.servingFoodId, text: message.servingNote } : undefined;

  return (
    <AnimatePresence mode="wait" initial={false}>
      {live && snapshot ? (
        <motion.div
          key="live"
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, scale: 0.97, height: 0, marginBottom: 0, transition: { duration: 0.45, ease: [0.4, 0, 0.2, 1] } }}
          transition={{ duration: 0.3 }}
          className="overflow-hidden"
        >
          <CardShell className="border-2 border-leaf/25">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-display text-xl font-semibold">Ready to place your order?</h3>
              <TableLine snapshot={snapshot} />
            </div>
            <OrderLines lines={snapshot.lines} stagger={false} note={servingNote} />
            <div className="mt-2 flex items-center justify-between gap-2 rounded-2xl bg-leaf-50 px-3 py-2.5 text-sm sm:text-[15px]">
              <span className="inline-flex items-center gap-2 font-semibold text-leaf-dark">
                <Clock className="size-4 shrink-0" aria-hidden="true" /> Estimated preparation
              </span>
              <span className="font-bold whitespace-nowrap tabular">{message.estimatedMinutes} minutes</span>
            </div>
            <Instructions text={snapshot.specialInstructions} />
            <TotalRow total={snapshot.total} />
            <div className="mt-4 grid grid-cols-2 gap-2.5">
              <Button variant="secondary" size="lg" className="px-3 whitespace-nowrap" onClick={onRequestCancel} disabled={confirming}>
                Cancel Order
              </Button>
              <Button variant="leaf" size="lg" className="px-3 whitespace-nowrap" loading={confirming} onClick={() => void flow.confirm()}>
                {confirming ? "Placing order…" : "Confirm Order"}
              </Button>
            </div>
            <div className="mt-2 flex justify-center">
              {confirming ? (
                <span className="h-10" />
              ) : (
                <Link href="/menu" transitionTypes={["nav-back"]} className="inline-flex h-10 items-center gap-1.5 rounded-full px-3 text-sm font-semibold text-muted transition hover:bg-sand hover:text-ink">
                  <PencilLine className="size-4" aria-hidden="true" /> Edit order
                </Link>
              )}
            </div>
          </CardShell>
        </motion.div>
      ) : (
        <motion.div
          key="closed"
          initial={{ opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          className="rounded-2xl border border-dashed border-line bg-surface/60 px-4 py-3 text-sm text-muted"
        >
          {cancelled ? "This order was cancelled." : status === "confirmed" ? "Order placed." : "This confirmation is out of date because the order changed."}
        </motion.div>
      )}
    </AnimatePresence>
  );
}

const STAGES: { id: KitchenOrderStage; label: string }[] = [
  { id: "received", label: "Order received" },
  { id: "preparing", label: "Preparing" },
  { id: "almost_ready", label: "Almost ready" },
  { id: "ready", label: "Ready to serve" },
];

function OrderStatusTracker({ order }: { order: PlacedOrder }) {
  const [status, setStatus] = useState<OrderStatusUpdate | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () =>
      orderService
        .getOrderStatus(order.orderId)
        .then((update) => alive && setStatus(update))
        .catch(() => undefined);
    void load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, 15000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [order.orderId]);

  const currentIndex = status ? STAGES.findIndex((stage) => stage.id === status.stage) : 0;
  return (
    <motion.div initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: "auto" }} exit={{ opacity: 0, height: 0 }} className="overflow-hidden">
      <div className="mt-4 rounded-2xl border border-line bg-cream p-4 text-left">
        <div className="flex items-center justify-between">
          <p className="font-semibold">Order status</p>
          {status && status.stage !== "ready" && <p className="text-sm text-muted tabular">~{status.minutesRemaining} min left</p>}
        </div>
        <ol className="mt-3 grid gap-2.5">
          {STAGES.map((stage, index) => {
            const done = index < currentIndex || status?.stage === "ready";
            const active = index === currentIndex && status?.stage !== "ready";
            return (
              <li key={stage.id} className="flex items-center gap-3">
                <span className={cn("grid size-7 place-items-center rounded-full border-2", done ? "border-leaf bg-leaf text-white" : active ? "border-gold bg-gold-50 text-[#A06A12]" : "border-line text-muted")}>
                  {done ? <Check className="size-4" strokeWidth={3} aria-hidden="true" /> : active ? <ChefHat className="size-3.5" aria-hidden="true" /> : <span className="size-1.5 rounded-full bg-sand-dark" />}
                </span>
                <span className={cn("text-[15px]", done || active ? "font-semibold" : "text-muted")}>{stage.label}</span>
                <span className="sr-only">{done ? "done" : active ? "current" : "upcoming"}</span>
              </li>
            );
          })}
        </ol>
        <OrderLines lines={order.snapshot.lines} stagger={false} />
        {order.servingNote && <p className="text-xs font-semibold text-leaf-dark">{order.servingNote}</p>}
        <Instructions text={order.snapshot.specialInstructions} />
        {order.simulated && (
          <p className="mt-3 inline-flex items-center gap-1.5 text-xs text-muted">
            <FlaskConical className="size-3.5" aria-hidden="true" /> Status updates are simulated in this preview.
          </p>
        )}
      </div>
    </motion.div>
  );
}

export function OutcomeCard({ message }: { message: OutcomeMessage }) {
  const router = useRouter();
  const startNewSession = useRestaurantStore((s) => s.startNewSession);
  const [showDetails, setShowDetails] = useState(false);

  if (message.outcome === "cancelled") {
    return (
      <CardShell className="text-center">
        <CancelMark />
        <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.9 }}>
          <h3 className="mt-2 font-display text-2xl font-semibold">Order Cancelled</h3>
          <p className="mx-auto mt-1 max-w-xs text-[15px] text-muted">No worries! You can explore the menu and order again.</p>
          <Button className="mt-5 w-full sm:w-auto" size="lg" onClick={() => router.push("/menu", { transitionTypes: ["nav-back"] })} icon={<UtensilsCrossed className="size-5" aria-hidden="true" />}>
            Return to Menu
          </Button>
        </motion.div>
      </CardShell>
    );
  }

  const order = message.placedOrder;
  if (!order) return null;
  const { snapshot } = order;
  return (
    <CardShell className="overflow-hidden border-2 border-leaf/25 text-center">
      <SuccessBurst />
      <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 1.05, duration: 0.4 }}>
        <h3 className="mt-2 font-display text-[28px] leading-tight font-semibold">Order Confirmed!</h3>
        <p className="mt-1 text-[15px] text-muted">Your order has been sent to the kitchen.</p>
        {order.simulated && (
          <p className="mt-2 inline-flex items-center gap-1.5 rounded-full bg-sand px-3 py-1 text-xs font-semibold text-ink-soft">
            <FlaskConical className="size-3.5" aria-hidden="true" /> Simulated order · no kitchen is connected yet
          </p>
        )}
      </motion.div>
      <motion.dl
        initial="hidden"
        animate="show"
        variants={{ hidden: {}, show: { transition: { staggerChildren: 0.08, delayChildren: 1.25 } } }}
        className="mt-5 grid grid-cols-2 gap-2.5 text-left"
      >
        {[
          { label: "Order", value: `#${order.orderId}`, icon: ReceiptText },
          { label: "Table", value: `${tableLabel(snapshot.tableId)} · ${guestLabel(snapshot.guestCount)}`, icon: UtensilsCrossed },
          { label: "Estimated preparation", value: `${order.estimatedMinutes} minutes`, icon: Clock },
          { label: "Total", value: formatRupees(snapshot.total), icon: Check },
        ].map((item) => (
          <motion.div key={item.label} variants={{ hidden: { opacity: 0, y: 8 }, show: { opacity: 1, y: 0 } }} className="rounded-2xl bg-cream px-3 py-2.5">
            <dt className="flex items-center gap-1.5 text-xs font-semibold text-muted">
              <item.icon className="size-3.5" aria-hidden="true" /> {item.label}
            </dt>
            <dd className="mt-0.5 text-[15px] font-bold tabular">{item.value}</dd>
          </motion.div>
        ))}
      </motion.dl>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.6 }}>
        <Button className="mt-4 w-full" size="lg" variant="leaf" aria-expanded={showDetails} onClick={() => setShowDetails((v) => !v)} icon={<ReceiptText className="size-5" aria-hidden="true" />}>
          {showDetails ? "Hide Order" : "View Order"}
        </Button>
        <AnimatePresence initial={false}>{showDetails && <OrderStatusTracker order={order} />}</AnimatePresence>
        <div className="mt-3 flex flex-wrap justify-center gap-2">
          <Link href="/menu" transitionTypes={["nav-back"]} className="inline-flex h-11 items-center gap-1.5 rounded-full px-4 text-sm font-semibold text-ink-soft transition hover:bg-sand">
            <Plus className="size-4" aria-hidden="true" /> Order something else
          </Link>
          <button
            type="button"
            onClick={() => {
              resetMockKitchen();
              startNewSession();
              router.push("/", { transitionTypes: ["nav-back"] });
            }}
            className="inline-flex h-11 items-center gap-1.5 rounded-full px-4 text-sm font-semibold text-muted transition hover:bg-sand hover:text-ink"
          >
            <RotateCcw className="size-4" aria-hidden="true" /> Start a new visit
          </button>
        </div>
      </motion.div>
    </CardShell>
  );
}
