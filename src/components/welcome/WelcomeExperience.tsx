"use client";

import { AnimatePresence, motion } from "motion/react";
import { ArrowRight, ChefHat, MousePointerClick, RotateCcw, Users } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useId, useState, useTransition } from "react";
import { Button } from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/Dialog";
import { SelectField, type SelectOption } from "@/components/ui/SelectField";
import { RestaurantScene } from "@/features/restaurant-scene/RestaurantScene";
import { IS_MOCK } from "@/config/appMode";
import { getLiveApp } from "@/features/live/liveApp";
import { playSound, useAudioUnlock } from "@/hooks/useSound";
import { resetMockKitchen } from "@/services/mockRestaurantService";
import { selectCartCount, useRestaurantStore } from "@/store/restaurantStore";
import {
  GUEST_COUNTS,
  TABLE_IDS,
  guestLabel,
  guestOptionLabel,
  tableLabel,
  tableNumber,
  type GuestCount,
  type TableId,
} from "@/types/restaurant";
import { cn } from "@/utils/cn";

function TableIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" aria-hidden="true">
      <ellipse cx="12" cy="10" rx="8" ry="3.5" />
      <path d="M12 13.5V20M8 20h8M4.5 10v2.5M19.5 10v2.5" />
    </svg>
  );
}

function GuestDots({ count }: { count: number }) {
  return (
    <span className="flex -space-x-1" aria-hidden="true">
      {Array.from({ length: count }, (_, i) => (
        <span
          key={i}
          className="size-3.5 rounded-full border-2 border-white"
          style={{ background: ["#2F6E9E", "#E0674F", "#2F8F5B", "#7C5FA8"][i] }}
        />
      ))}
    </span>
  );
}

const TABLE_OPTIONS: SelectOption<TableId>[] = TABLE_IDS.map((id) => ({
  value: id,
  label: tableLabel(id),
  hint: "Seats 4",
  visual: (
    <span className="grid size-8 place-items-center rounded-lg bg-sand text-sm font-extrabold text-ink" aria-hidden="true">
      {tableNumber(id)}
    </span>
  ),
}));

const GUEST_OPTIONS: SelectOption<GuestCount>[] = GUEST_COUNTS.map((count) => ({
  value: count,
  label: guestOptionLabel(count),
  visual: <GuestDots count={count} />,
}));

function useSeating() {
  const tableId = useRestaurantStore((s) => s.tableId);
  const guestCount = useRestaurantStore((s) => s.guestCount);
  const selectTable = useRestaurantStore((s) => s.selectTable);
  const setGuestCount = useRestaurantStore((s) => s.setGuestCount);
  const chooseTable = (id: TableId) => {
    if (id !== tableId) playSound("select");
    selectTable(id);
  };
  const chooseGuests = (count: GuestCount) => {
    if (count !== guestCount) playSound("select");
    setGuestCount(count);
  };
  return { tableId, guestCount, chooseTable, chooseGuests };
}

/** The interactive restaurant floor. */
export function WelcomeScene() {
  useAudioUnlock();
  const { tableId, guestCount, chooseTable } = useSeating();
  const ready = tableId !== null;
  return (
    <motion.section
      aria-label="Restaurant floor"
      initial={{ opacity: 0, y: 18 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.5, delay: 0.15, ease: [0.22, 1, 0.36, 1] }}
      className="relative"
    >
      <div className="relative overflow-hidden rounded-[22px] border-[5px] border-white bg-[#E7CFB4] shadow-lift sm:rounded-[30px] sm:border-[7px]">
        <RestaurantScene tableId={tableId} guestCount={guestCount} onSelectTable={chooseTable} />
        <AnimatePresence>
          {!ready && (
            <motion.p
              initial={{ opacity: 0, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={{ delay: 1.2 }}
              className="pointer-events-none absolute bottom-2 left-1/2 flex -translate-x-1/2 items-center gap-1.5 whitespace-nowrap rounded-full bg-ink/80 px-3 py-1.5 text-xs font-semibold text-white backdrop-blur sm:bottom-4 sm:text-sm"
            >
              <MousePointerClick className="size-4 text-gold" aria-hidden="true" />
              Tap a table to seat your party
            </motion.p>
          )}
        </AnimatePresence>
      </div>
    </motion.section>
  );
}

/** Table and guest selection, summary and the Explore Menu action. */
export function WelcomeControls() {
  const router = useRouter();
  const { tableId, guestCount, chooseTable, chooseGuests } = useSeating();
  const cartCount = useRestaurantStore(selectCartCount);
  const orderStatus = useRestaurantStore((s) => s.orderStatus);
  const placedOrder = useRestaurantStore((s) => s.placedOrder);
  const startNewSession = useRestaurantStore((s) => s.startNewSession);

  const [attention, setAttention] = useState(0);
  // Pending only while the navigation runs. A plain boolean would stay true,
  // because Next keeps this page mounted (hidden) after navigating away.
  const [navigating, startNavigation] = useTransition();
  const [confirmReset, setConfirmReset] = useState(false);
  const hintId = useId();
  const ready = tableId !== null;

  const explore = () => {
    if (!ready) {
      setAttention((n) => n + 1);
      return;
    }
    startNavigation(() => router.push("/menu", { transitionTypes: ["nav-forward"] }));
  };

  // A new visit mid-confirmation would hide its answer.
  const hasSession = (cartCount > 0 || placedOrder !== null || tableId !== null) && orderStatus !== "confirming";

  return (
    <>
      <motion.section
        aria-label="Your table"
        initial="hidden"
        animate="show"
        variants={{ hidden: {}, show: { transition: { staggerChildren: 0.08, delayChildren: 0.35 } } }}
        className="relative z-10 mx-auto -mt-3 max-w-3xl rounded-[26px] border border-line bg-surface/95 p-4 shadow-lift backdrop-blur sm:-mt-10 sm:p-5 lg:mx-0 lg:mt-7 lg:max-w-none"
      >
        <div className="grid gap-4 sm:grid-cols-[1fr_auto] sm:items-end lg:grid-cols-1">
          <div className="grid grid-cols-2 gap-3">
            <motion.div variants={{ hidden: { opacity: 0, y: 12 }, show: { opacity: 1, y: 0 } }}>
              <SelectField
                key={`table-${attention}`}
                label="Select Your Table"
                icon={<TableIcon className="size-5" />}
                value={tableId}
                options={TABLE_OPTIONS}
                placeholder="Choose"
                onChange={chooseTable}
                sheetLayout="grid"
                sheetDescription="Every table seats up to four guests."
                attention={attention > 0 && !ready}
                describedBy={!ready ? hintId : undefined}
              />
            </motion.div>
            <motion.div variants={{ hidden: { opacity: 0, y: 12 }, show: { opacity: 1, y: 0 } }}>
              <SelectField
                label="Number of Guests"
                icon={<Users className="size-5" aria-hidden="true" />}
                value={guestCount}
                options={GUEST_OPTIONS}
                placeholder="Guests"
                onChange={chooseGuests}
                sheetDescription="Up to four guests per table."
              />
            </motion.div>
          </div>

          <motion.div variants={{ hidden: { opacity: 0, y: 12 }, show: { opacity: 1, y: 0 } }} className="flex flex-col gap-2 sm:w-56 lg:w-auto">
            <div className="flex min-h-6 items-center justify-center text-sm sm:justify-start" aria-live="polite">
              <AnimatePresence mode="wait" initial={false}>
                {ready ? (
                  <motion.span
                    key={`${tableId}-${guestCount}`}
                    initial={{ opacity: 0, y: 6 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: -6 }}
                    transition={{ duration: 0.18 }}
                    className="inline-flex items-center gap-1.5 font-semibold text-ink"
                  >
                    <span className="size-2 rounded-full bg-leaf" aria-hidden="true" />
                    {tableLabel(tableId)} · {guestLabel(guestCount)}
                  </motion.span>
                ) : (
                  <motion.span
                    key="hint"
                    id={hintId}
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    className={cn("font-medium", attention > 0 ? "text-brand-dark" : "text-muted")}
                  >
                    {attention > 0 ? "Please choose a table first" : "Choose a table to continue"}
                  </motion.span>
                )}
              </AnimatePresence>
            </div>
            <Button
              size="lg"
              softDisabled={!ready}
              loading={navigating}
              onClick={explore}
              aria-describedby={!ready ? hintId : undefined}
              trailingIcon={
                <motion.span animate={ready ? { x: [0, 4, 0] } : { x: 0 }} transition={{ repeat: ready ? Infinity : 0, duration: 1.6, repeatDelay: 0.8 }}>
                  <ArrowRight className="size-5" aria-hidden="true" />
                </motion.span>
              }
              className={cn("w-full", ready && !navigating && "sheen")}
            >
              {cartCount > 0 ? "Back to Menu" : "Explore Menu"}
            </Button>
          </motion.div>
        </div>

        {(cartCount > 0 || (orderStatus === "confirmed" && placedOrder)) && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-sand/70 px-4 py-3 text-sm">
            {orderStatus === "confirmed" && placedOrder && cartCount === 0 ? (
              <Link href="/assistant" transitionTypes={["nav-forward"]} className="inline-flex items-center gap-2 font-semibold text-leaf-dark hover:underline">
                <ChefHat className="size-4" aria-hidden="true" />
                Order #{placedOrder.orderId} is with the kitchen · View status
              </Link>
            ) : (
              <span className="font-medium text-ink-soft">
                Your order is saved: {cartCount} {cartCount === 1 ? "item" : "items"}. Changing your table keeps it.
              </span>
            )}
          </div>
        )}
      </motion.section>

      {hasSession && (
        <div className="mt-6 flex justify-center">
          <button
            type="button"
            onClick={() => setConfirmReset(true)}
            className="inline-flex min-h-11 items-center gap-2 rounded-full px-4 text-sm font-semibold text-muted transition hover:bg-sand hover:text-ink"
          >
            <RotateCcw className="size-4" aria-hidden="true" />
            Start a new visit
          </button>
        </div>
      )}

      <ConfirmDialog
        open={confirmReset}
        title="Start a new visit?"
        description="This clears the table, guests and any dishes you haven't ordered yet."
        confirmLabel="Start over"
        cancelLabel="Keep visit"
        onCancel={() => setConfirmReset(false)}
        onConfirm={() => {
          if (IS_MOCK) {
            resetMockKitchen();
            startNewSession();
          } else {
            // Fresh kitchen stock in a new backend session; nothing from this visit is kept.
            void getLiveApp().startNewVisit();
          }
          setConfirmReset(false);
        }}
      />
    </>
  );
}
