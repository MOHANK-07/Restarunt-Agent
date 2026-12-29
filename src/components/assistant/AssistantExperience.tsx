"use client";

import { AnimatePresence, motion } from "motion/react";
import { ArrowLeft, Check, FlaskConical, PencilLine, UtensilsCrossed, XCircle } from "lucide-react";
import Link from "next/link";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { NoTableNotice } from "@/components/menu/MenuExperience";
import { ConfirmDialog } from "@/components/ui/Dialog";
import { SoundToggle } from "@/components/ui/SoundToggle";
import { TableChipContent } from "@/components/ui/TableChip";
import { ASSISTANT_NAME, ASSISTANT_ROLE } from "@/data/mockResponses";
import { useAssistantFlow, type AssistantFlow } from "@/features/assistant/useAssistantFlow";
import { useMenu } from "@/hooks/useMenu";
import { useAudioUnlock } from "@/hooks/useSound";
import { useRestaurantStore } from "@/store/restaurantStore";
import type { AssistantMessage, AssistantMood, TextMessage } from "@/types/assistant";
import type { FoodItem } from "@/types/menu";
import type { KitchenReviewResult, OrderStatus } from "@/types/order";
import { cn } from "@/utils/cn";
import { AaruAvatar } from "./AaruAvatar";
import { Composer } from "./Composer";
import { DecisionCard } from "./DecisionCards";
import { DevScenarioPanel } from "./DevScenarioPanel";
import { OrderReceivedCard, ProgressCard } from "./OrderCards";
import { ConfirmationCard, OutcomeCard } from "./OutcomeCards";

const STAGES = ["Review", "Kitchen check", "Confirm"] as const;

function stageIndex(status: OrderStatus): number {
  switch (status) {
    case "draft":
    case "reviewing":
      return 0;
    case "checking_kitchen":
    case "awaiting_customer":
    case "error":
      return 1;
    case "ready_to_confirm":
    case "confirming":
      return 2;
    case "confirmed":
    case "cancelled":
      return 3;
  }
}

function moodFor(status: OrderStatus, result: KitchenReviewResult | null | undefined, typing: boolean, greeting: boolean): AssistantMood {
  if (typing) return "thinking";
  if (greeting && status === "reviewing") return "greeting";
  switch (status) {
    case "reviewing":
    case "confirming":
      return "thinking";
    case "checking_kitchen":
      return "checking";
    case "awaiting_customer":
      return result?.outcome === "sold_out" ? "unable" : "waiting";
    case "error":
      return "unable";
    case "ready_to_confirm":
      return "waiting";
    case "confirmed":
      return "success";
    default:
      return "idle";
  }
}

const MOOD_CAPTION: Record<AssistantMood, string> = {
  idle: "Here if you need anything",
  greeting: "Welcome to Baratie!",
  thinking: "Reviewing your order…",
  checking: "Talking to the kitchen…",
  waiting: "Waiting for your choice",
  success: "Your order is in!",
  unable: "Let's sort this out together",
};

function StageStepper({ status, vertical = false }: { status: OrderStatus; vertical?: boolean }) {
  const current = stageIndex(status);
  if (status === "cancelled") {
    return (
      <p className="inline-flex items-center gap-1.5 text-sm font-semibold text-muted">
        <XCircle className="size-4" aria-hidden="true" /> Order cancelled
      </p>
    );
  }
  return (
    <ol className={cn("flex gap-1.5", vertical ? "flex-col gap-3" : "items-center")} aria-label="Order progress">
      {STAGES.map((label, index) => {
        const done = index < current;
        const active = index === current;
        return (
          <li key={label} className={cn("flex items-center gap-1.5", !vertical && index > 0 && "before:h-px before:w-3 before:bg-sand-dark sm:before:w-5")}>
            <span
              className={cn(
                "grid size-5 shrink-0 place-items-center rounded-full text-[10px] font-bold transition-colors",
                vertical && "size-7 text-xs",
                done ? "bg-leaf text-white" : active ? "bg-brand text-white" : "bg-sand text-muted",
              )}
            >
              {done ? <Check className={vertical ? "size-4" : "size-3"} strokeWidth={3} aria-hidden="true" /> : index + 1}
            </span>
            <span className={cn("text-xs font-semibold whitespace-nowrap", vertical && "text-[15px]", active ? "text-ink" : "text-muted")}>
              {label}
              <span className="sr-only">{done ? " (done)" : active ? " (current)" : ""}</span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function TextBubble({ message, flow, showAvatar, mood }: { message: TextMessage; flow: AssistantFlow; showAvatar: boolean; mood: AssistantMood }) {
  if (message.role === "customer") {
    return (
      <div className="flex justify-end">
        <p className="max-w-[85%] rounded-[20px] rounded-br-md bg-brand px-4 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap text-white shadow-soft">{message.text}</p>
      </div>
    );
  }
  return (
    <div className="flex items-end gap-2">
      <span className="w-9 shrink-0">{showAvatar && <AaruAvatar mood={mood === "success" ? "success" : "idle"} size={36} />}</span>
      <div className="max-w-[88%]">
        <p className="rounded-[20px] rounded-bl-md border border-line bg-surface px-4 py-2.5 text-[15px] leading-relaxed text-ink shadow-soft">{message.text}</p>
        {message.actions && message.actions.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-2">
            {message.actions.map((action, index) => {
              const used = message.usedActions?.includes(index);
              if (action.type === "edit_order") {
                return (
                  <Link
                    key={index}
                    href="/menu"
                    transitionTypes={["nav-back"]}
                    className="inline-flex h-10 items-center gap-1.5 rounded-full border border-line bg-surface px-4 text-sm font-semibold hover:border-sand-dark"
                  >
                    <PencilLine className="size-4" aria-hidden="true" /> {action.label}
                  </Link>
                );
              }
              return (
                <button
                  key={index}
                  type="button"
                  disabled={used}
                  onClick={() => flow.runQuickAction(message, index)}
                  className="inline-flex h-10 items-center gap-1.5 rounded-full border border-leaf/30 bg-leaf-50 px-4 text-sm font-semibold text-leaf-dark transition hover:bg-leaf/15 disabled:opacity-60"
                >
                  {used ? <Check className="size-4" aria-hidden="true" /> : null}
                  {used ? "Added" : action.label}
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

function TypingBubble() {
  return (
    <div className="flex items-end gap-2" aria-live="polite">
      <span className="w-9 shrink-0">
        <AaruAvatar mood="thinking" size={36} />
      </span>
      <span className="inline-flex items-center gap-1 rounded-[20px] rounded-bl-md border border-line bg-surface px-4 py-3.5 shadow-soft">
        <span className="sr-only">Aaru is typing</span>
        {[0, 1, 2].map((i) => (
          <motion.span
            key={i}
            className="size-2 rounded-full bg-muted/60"
            animate={{ y: [0, -4, 0], opacity: [0.5, 1, 0.5] }}
            transition={{ duration: 0.9, repeat: Infinity, delay: i * 0.15 }}
          />
        ))}
      </span>
    </div>
  );
}

function MessageView({
  message,
  previous,
  flow,
  menu,
  mood,
  onRequestCancel,
}: {
  message: AssistantMessage;
  previous?: AssistantMessage;
  flow: AssistantFlow;
  menu: ReadonlyMap<string, FoodItem>;
  mood: AssistantMood;
  onRequestCancel: () => void;
}) {
  if (message.kind === "text") {
    const showAvatar = message.role === "assistant" && !(previous?.kind === "text" && previous.role === "assistant");
    return <TextBubble message={message} flow={flow} showAvatar={showAvatar} mood={mood} />;
  }
  const card = (() => {
    switch (message.kind) {
      case "order":
        return <OrderReceivedCard snapshot={message.snapshot} title={message.title} />;
      case "progress":
        return <ProgressCard message={message} />;
      case "decision":
        return <DecisionCard message={message} flow={flow} menu={menu} />;
      case "confirmation":
        return <ConfirmationCard message={message} flow={flow} menu={menu} onRequestCancel={onRequestCancel} />;
      case "outcome":
        return <OutcomeCard message={message} />;
    }
  })();
  return <div className="sm:pl-11">{card}</div>;
}

export function AssistantExperience() {
  useAudioUnlock();
  const { byId } = useMenu();
  const tableId = useRestaurantStore((s) => s.tableId);
  const guestCount = useRestaurantStore((s) => s.guestCount);
  const cart = useRestaurantStore((s) => s.cart);
  const orderStatus = useRestaurantStore((s) => s.orderStatus);
  const messages = useRestaurantStore((s) => s.messages);
  const review = useRestaurantStore((s) => s.review);
  const flow = useAssistantFlow(byId);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [greeting, setGreeting] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);

  useEffect(() => {
    const timer = window.setTimeout(() => setGreeting(false), 1600);
    return () => window.clearTimeout(timer);
  }, []);

  // Keep the newest message in view unless the customer scrolled up to read.
  const lastMessage = messages[messages.length - 1];
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (nearBottom.current || (lastMessage?.kind === "text" && lastMessage.role === "customer")) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    }
  }, [messages.length, lastMessage, flow.typing]);

  if (!tableId) return <NoTableNotice />;

  const mood = moodFor(orderStatus, review?.result, flow.typing, greeting);
  const canCancel = ["reviewing", "checking_kitchen", "awaiting_customer", "ready_to_confirm", "error"].includes(orderStatus) && cart.length > 0;
  const isEmpty = cart.length === 0 && messages.length === 0;

  return (
    <div className="paper flex h-dvh overflow-hidden">
      {/* Desktop side panel */}
      <aside className="hidden w-[340px] shrink-0 flex-col border-r border-line bg-surface/60 p-6 lg:flex">
        <Link href="/menu" transitionTypes={["nav-back"]} className="inline-flex h-10 w-fit items-center gap-2 rounded-full px-3 text-sm font-semibold text-ink-soft hover:bg-sand">
          <ArrowLeft className="size-4" aria-hidden="true" /> Back to menu
        </Link>
        <div className="mt-6 flex flex-col items-center text-center">
          <AaruAvatar mood={mood} size={148} />
          <h1 className="mt-4 font-display text-3xl font-semibold">{ASSISTANT_NAME}</h1>
          <p className="text-[15px] text-muted">{ASSISTANT_ROLE}</p>
          <AnimatePresence mode="wait">
            <motion.p
              key={mood}
              initial={{ opacity: 0, y: 4 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4 }}
              className="mt-3 rounded-full bg-gold-50 px-3 py-1 text-sm font-semibold text-[#8A5A10]"
            >
              {MOOD_CAPTION[mood]}
            </motion.p>
          </AnimatePresence>
        </div>
        <div className="mt-8 rounded-2xl border border-line bg-surface p-4">
          <TableChipContent tableId={tableId} guestCount={guestCount} />
          <div className="mt-4">
            <StageStepper status={orderStatus} vertical />
          </div>
        </div>
        {canCancel && (
          <button type="button" onClick={() => setCancelOpen(true)} className="mt-4 h-11 rounded-2xl text-sm font-semibold text-muted transition hover:bg-sand hover:text-brand-dark">
            Cancel order
          </button>
        )}
        <div className="mt-auto grid gap-3">
          <DevScenarioPanel placement="above" canRerun={cart.length > 0 && orderStatus !== "confirming"} onRerun={() => void flow.runReview("greeting")} />
          <p className="inline-flex items-center gap-1.5 text-xs text-muted">
            <FlaskConical className="size-3.5" aria-hidden="true" /> Preview build · kitchen responses are simulated
          </p>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="shrink-0 border-b border-line/70 bg-cream/90 pt-[env(safe-area-inset-top)] backdrop-blur-md">
          <div className="mx-auto flex h-16 max-w-3xl items-center gap-2.5 px-3 sm:px-5">
            <Link
              href="/menu"
              transitionTypes={["nav-back"]}
              aria-label="Back to menu to edit order"
              className="grid size-11 shrink-0 place-items-center rounded-full border border-line bg-surface text-ink-soft transition hover:bg-sand lg:hidden"
            >
              <ArrowLeft className="size-5" aria-hidden="true" />
            </Link>
            <div className="flex min-w-0 items-center gap-2.5 lg:hidden">
              <AaruAvatar mood={mood} size={44} />
              <div className="min-w-0 leading-tight">
                <p className="font-display text-lg font-semibold">{ASSISTANT_NAME}</p>
                <p className="truncate text-xs text-muted">{ASSISTANT_ROLE}</p>
              </div>
            </div>
            <h1 className="hidden font-display text-xl font-semibold lg:block">Order review</h1>
            <div className="ml-auto flex items-center gap-2">
              <span className="hidden rounded-full border border-line bg-surface px-3 py-1.5 shadow-soft sm:inline-flex lg:hidden">
                <TableChipContent tableId={tableId} guestCount={guestCount} className="text-[13px]" />
              </span>
              <SoundToggle />
            </div>
          </div>
          <div className="mx-auto flex h-10 max-w-3xl items-center justify-between gap-2 px-3 sm:px-5 lg:hidden">
            <StageStepper status={orderStatus} />
            <span className="text-xs font-semibold text-muted max-[379px]:hidden sm:hidden">
              T{tableId.slice(1)} · {guestCount}
              <span className="sr-only"> guests</span>
            </span>
            {canCancel && (
              <button type="button" onClick={() => setCancelOpen(true)} className="hidden h-9 rounded-full px-3 text-xs font-semibold text-muted hover:bg-sand hover:text-brand-dark sm:block">
                Cancel order
              </button>
            )}
          </div>
        </header>

        <div
          ref={scrollRef}
          onScroll={(event) => {
            const el = event.currentTarget;
            nearBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
          }}
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
        >
          {isEmpty ? (
            <div className="grid h-full place-items-center px-6 text-center">
              <div>
                <AaruAvatar mood="idle" size={96} className="mx-auto" />
                <h2 className="mt-4 font-display text-2xl font-semibold">Your order is empty</h2>
                <p className="mt-1 text-muted">Pick a few dishes and I&apos;ll check them with the kitchen.</p>
                <Link
                  href="/menu"
                  transitionTypes={["nav-back"]}
                  className="mt-5 inline-flex h-12 items-center gap-2 rounded-2xl bg-brand px-6 font-semibold text-white shadow-brand hover:bg-brand-dark"
                >
                  <UtensilsCrossed className="size-5" aria-hidden="true" /> Browse the menu
                </Link>
              </div>
            </div>
          ) : (
            <div className="mx-auto grid max-w-3xl gap-3 px-3 py-5 sm:px-5">
              <DevScenarioPanel className="justify-self-center lg:hidden" canRerun={cart.length > 0 && orderStatus !== "confirming"} onRerun={() => void flow.runReview("greeting")} />
              <div className="grid gap-3" role="log" aria-label="Conversation with Aaru" aria-live="polite">
              {messages.map((message, index) => (
                <motion.div
                  key={message.id}
                  initial={{ opacity: 0, y: 12 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }}
                >
                  <MessageView message={message} previous={messages[index - 1]} flow={flow} menu={byId} mood={mood} onRequestCancel={() => setCancelOpen(true)} />
                </motion.div>
              ))}
              </div>
              {flow.typing && <TypingBubble />}
              {canCancel && (
                <div className="flex justify-center pt-1 sm:hidden">
                  <button type="button" onClick={() => setCancelOpen(true)} className="h-10 rounded-full px-4 text-sm font-semibold text-muted hover:bg-sand">
                    Cancel order
                  </button>
                </div>
              )}
            </div>
          )}
        </div>

        {!isEmpty && <Composer onSend={(text) => void flow.sendMessage(text)} disabled={flow.typing} />}
      </div>

      <ConfirmDialog
        open={cancelOpen}
        title="Are you sure you want to cancel this order?"
        description="Your table stays reserved. You can order again any time."
        confirmLabel="Yes, Cancel"
        cancelLabel="Keep Order"
        onCancel={() => setCancelOpen(false)}
        onConfirm={() => {
          setCancelOpen(false);
          void flow.cancel();
        }}
      />
    </div>
  );
}
