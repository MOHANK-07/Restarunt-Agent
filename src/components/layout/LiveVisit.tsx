"use client";

import { AnimatePresence, motion } from "motion/react";
import { CloudOff, Loader2, RefreshCw, TimerReset, X } from "lucide-react";
import { useEffect, useSyncExternalStore, type ReactNode } from "react";
import { Button } from "@/components/ui/Button";
import { IS_LIVE } from "@/config/appMode";
import { getLiveApp } from "@/features/live/liveApp";
import { useVisitStore } from "@/features/live/visit";
import { useDelayedFlag, useOnline } from "@/hooks/useDelayedFlag";
import { useRestaurantStore } from "@/store/restaurantStore";
import { cn } from "@/utils/cn";

/** Seating changes are sent once the visitor stops tapping. */
const SEATING_DEBOUNCE_MS = 250;
const SLOW_START_MS = 4000;

/**
 * Live mode only, mounted once in the root layout (browser only): keeps the
 * backend session's table and guests in step with the store. The visit's state
 * is shown by `VisitBanner`, which each page places in its own layout.
 */
export function LiveVisit() {
  useEffect(() => {
    const app = getLiveApp();
    let timer: number | undefined;
    const sync = () => void app.visit.syncSeating();
    // After a reload the store is restored from sessionStorage first.
    const unhydrated = useRestaurantStore.persist.hasHydrated() ? null : useRestaurantStore.persist.onFinishHydration(sync);
    if (!unhydrated) sync();
    const unsubscribe = useRestaurantStore.subscribe((state, previous) => {
      if (state.tableId === previous.tableId && state.guestCount === previous.guestCount) return;
      window.clearTimeout(timer);
      timer = window.setTimeout(sync, SEATING_DEBOUNCE_MS);
    });
    return () => {
      unhydrated?.();
      unsubscribe();
      window.clearTimeout(timer);
    };
  }, []);

  return null;
}

function useSessionSnapshot() {
  const { session } = getLiveApp().services;
  return useSyncExternalStore(
    (onChange) => session.subscribe(onChange),
    () => session.snapshot(),
    () => session.snapshot(),
  );
}

/**
 * The visit's state: waking a cold backend, offline, a failed start, an ended
 * session (with explicit recovery) and one-off notices. Rendered in the page's
 * flow (never over its content) and nothing at all when all is well. Live only.
 */
export function VisitBanner({ className }: { className?: string }) {
  if (!IS_LIVE) return null;
  return <LiveVisitBanner className={className} />;
}

function LiveVisitBanner({ className }: { className?: string }) {
  const app = getLiveApp();
  const snapshot = useSessionSnapshot();
  const { startError, recovering, notice } = useVisitStore();
  const online = useOnline();
  const slow = useDelayedFlag(snapshot.status === "starting", SLOW_START_MS);

  let content: ReactNode = null;
  let key = "none";
  if (snapshot.status === "expired") {
    key = "expired";
    content = (
      <Banner tone="alert" icon={<TimerReset className="size-5" aria-hidden="true" />}>
        <p className="font-semibold">Your visit timed out.</p>
        <p className="text-muted">Your table, guests and dishes are kept. Anything not yet placed needs a fresh check.</p>
        {startError && <p className="mt-1 font-semibold text-brand-dark">{startError.message}</p>}
        <Button size="sm" className="mt-2" loading={recovering} onClick={() => void app.visit.recover()}>
          Continue my visit
        </Button>
      </Banner>
    );
  } else if (startError) {
    key = "error";
    const wait = startError.retryAfterSeconds;
    content = (
      <Banner tone="alert" icon={<CloudOff className="size-5" aria-hidden="true" />}>
        <p className="font-semibold">{startError.message}</p>
        <p className="text-muted">
          {wait ? `Please try again in about ${Math.max(1, Math.ceil(wait / 60))} min. ` : ""}Your choices are saved on this device.
          {startError.requestId ? <span className="block text-xs">Reference {startError.requestId}</span> : null}
        </p>
        <Button size="sm" variant="secondary" className="mt-2" icon={<RefreshCw className="size-4" aria-hidden="true" />} onClick={() => void app.visit.syncSeating()}>
          Try again
        </Button>
      </Banner>
    );
  } else if (!online) {
    key = "offline";
    content = (
      <Banner tone="status" icon={<CloudOff className="size-5" aria-hidden="true" />}>
        <p className="font-semibold">You&apos;re offline.</p>
        <p className="text-muted">Your choices are saved on this device. We&apos;ll carry on when you&apos;re back online.</p>
      </Banner>
    );
  } else if (slow) {
    key = "slow";
    content = (
      <Banner tone="status" icon={<Loader2 className="size-5 animate-spin" aria-hidden="true" />}>
        <p className="font-semibold">Waking up the kitchen…</p>
        <p className="text-muted">The first visit can take up to a minute. Feel free to browse meanwhile.</p>
      </Banner>
    );
  } else if (notice) {
    key = `notice-${notice.id}`;
    content = (
      <Banner tone="status" icon={<TimerReset className="size-5" aria-hidden="true" />} onDismiss={() => useVisitStore.setState({ notice: null })}>
        <p>{notice.text}</p>
      </Banner>
    );
  }

  return (
    <AnimatePresence mode="wait" initial={false}>
      {content && (
        <motion.div
          key={key}
          initial={{ opacity: 0, height: 0 }}
          animate={{ opacity: 1, height: "auto" }}
          exit={{ opacity: 0, height: 0 }}
          transition={{ duration: 0.2 }}
          className={cn("overflow-hidden", className)}
        >
          <div className="mx-auto w-full max-w-2xl pb-2">{content}</div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

function Banner({ tone, icon, children, onDismiss }: { tone: "alert" | "status"; icon: ReactNode; children: ReactNode; onDismiss?: () => void }) {
  return (
    <div
      role={tone}
      className={cn(
        "flex gap-3 rounded-2xl border bg-surface px-4 py-3 text-sm shadow-soft",
        tone === "alert" ? "border-brand/40" : "border-line",
      )}
    >
      <span className={cn("mt-0.5 shrink-0", tone === "alert" ? "text-brand-dark" : "text-ink-soft")}>{icon}</span>
      <div className="min-w-0 flex-1">{children}</div>
      {onDismiss && (
        <button type="button" onClick={onDismiss} className="-mr-1 grid size-8 shrink-0 place-items-center rounded-full text-muted hover:bg-sand" aria-label="Dismiss">
          <X className="size-4" aria-hidden="true" />
        </button>
      )}
    </div>
  );
}
