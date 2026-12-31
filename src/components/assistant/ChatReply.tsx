"use client";

import { motion } from "motion/react";
import { BookOpen, Bot, Check, Clock, GlassWater, Info, Plus, ReceiptText, ShieldAlert, Sparkles, SprayCan, Utensils, Wind } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/Button";
import type { ChatControls } from "@/features/assistant/flow";
import { SERVICE_LABELS } from "@/features/live/chat";
import type { ChatReplyMessage, ServiceMessage } from "@/types/assistant";
import type { RecommendationChoice, ServiceKind } from "@/types/assistantTurn";
import { tableLabel } from "@/types/restaurant";
import { cn } from "@/utils/cn";
import { formatRupees } from "@/utils/currency";
import { AaruAvatar } from "./AaruAvatar";

/** The backend's allergen notice; shown as a compact notice instead of body text. */
const SAFETY_PREFIX = "Baratie has not verified allergen information";

type Paragraph = { kind: "text" | "sources" | "safety"; text: string };

/**
 * The reply split into body text, its "Sources:" lines and the allergen notice
 * (both shown compactly; the sources come from the reply's citations).
 */
export function replyParagraphs(text: string): Paragraph[] {
  const out: Paragraph[] = [];
  for (const raw of text.split(/\n{2,}/)) {
    const lines = raw.split("\n");
    const sources = lines.filter((line) => line.trim().startsWith("Sources:"));
    const body = lines.filter((line) => !line.trim().startsWith("Sources:")).join("\n").trim();
    for (const line of sources) out.push({ kind: "sources", text: line.trim() });
    if (!body) continue;
    out.push(body.startsWith(SAFETY_PREFIX) ? { kind: "safety", text: body } : { kind: "text", text: body });
  }
  return out;
}

function Notice({ icon, children, tone = "muted" }: { icon: ReactNode; children: ReactNode; tone?: "muted" | "warn" }) {
  return (
    <p className={cn("mt-2 flex gap-1.5 text-xs", tone === "warn" ? "rounded-xl bg-gold-50 px-2.5 py-1.5 text-ink-soft" : "text-muted")}>
      <span className="mt-px shrink-0">{icon}</span>
      <span>{children}</span>
    </p>
  );
}

const OUTCOME_LABEL: Record<RecommendationChoice["outcome"], string | null> = {
  available: null,
  partial: "Part of it needs a fresh batch",
  busy: "The kitchen is busy",
};

/** What a choice card shows below its details. Only `added` claims it is in the order. */
type ChoiceState = "added" | "adding" | "unanswered" | "not_added" | "open";

function ChoiceCard({
  choice,
  selectable,
  state,
  onAdd,
}: {
  choice: RecommendationChoice;
  selectable: boolean;
  state: ChoiceState;
  onAdd: () => void;
}) {
  const chosen = state === "added";
  const names = choice.lines.map((line) => line.name).join(" + ");
  return (
    <li className={cn("rounded-2xl border bg-surface p-3", chosen ? "border-leaf/50 bg-leaf-50/60" : "border-line")}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[15px] font-semibold">{names}</p>
          <ul className="mt-0.5 text-xs text-muted tabular">
            {choice.lines.map((line) => (
              <li key={line.foodId}>
                {line.quantity} × {line.name} · {formatRupees(line.subtotal)}
              </li>
            ))}
          </ul>
        </div>
        <div className="shrink-0 text-right">
          <p className="text-[15px] font-extrabold tabular">{formatRupees(choice.total)}</p>
          <p className="inline-flex items-center gap-1 text-xs text-muted tabular">
            <Clock className="size-3" aria-hidden="true" /> ~{choice.estimatedMinutes} min
          </p>
        </div>
      </div>
      {OUTCOME_LABEL[choice.outcome] && <p className="mt-1 text-xs font-semibold text-[#8A5A10]">{OUTCOME_LABEL[choice.outcome]}</p>}
      {choice.reasons.length > 0 && <p className="mt-1 text-xs text-muted">{choice.reasons.join(" · ")}</p>}
      <div className="mt-2">
        {chosen ? (
          <p className="inline-flex items-center gap-1.5 text-sm font-semibold text-leaf-dark">
            <Check className="size-4" aria-hidden="true" /> Added to your order
          </p>
        ) : state === "adding" ? (
          <Button size="sm" variant="leaf" disabled aria-busy="true" icon={<Plus className="size-4" aria-hidden="true" />} aria-label={`Adding ${names} to my order`}>
            Adding…
          </Button>
        ) : state === "unanswered" ? (
          <p className="text-xs font-semibold text-[#8A5A10]" role="status">
            Not added yet: we didn&apos;t hear back. Tap Retry under your message.
          </p>
        ) : (
          <>
            {state === "not_added" && (
              <p className="mb-1.5 inline-flex items-center gap-1.5 text-xs font-semibold text-[#8A5A10]" role="status">
                <Info className="size-3.5" aria-hidden="true" /> Not added to your order
              </p>
            )}
            <div>
              <Button
                size="sm"
                variant="leaf"
                disabled={!selectable}
                onClick={onAdd}
                icon={<Plus className="size-4" aria-hidden="true" />}
                aria-label={`Add ${names} to my order`}
              >
                Add to my order
              </Button>
            </div>
          </>
        )}
      </div>
    </li>
  );
}

/** One answer of the real assistant: text, sources, notices, suggestions and choices. */
export function ChatReplyBubble({ message, chat, disabled, showAvatar }: { message: ChatReplyMessage; chat: ChatControls; disabled: boolean; showAvatar: boolean }) {
  const paragraphs = replyParagraphs(message.text);
  const recommendation = message.recommendation;
  const latest = recommendation !== null && recommendation.recommendationId === chat.latestRecommendationId;
  // A choice of this recommendation is sent and not answered: nothing else of it is sent meanwhile.
  const pending = recommendation !== null && chat.pendingChoice?.recommendationId === recommendation.recommendationId ? chat.pendingChoice : null;
  const stateOf = (choiceId: string): ChoiceState => {
    if (message.chosenChoiceId === choiceId) return "added";
    if (pending?.choiceId === choiceId) return pending.sending ? "adding" : "unanswered";
    return message.notAddedChoiceId === choiceId ? "not_added" : "open";
  };
  return (
    <div className="flex items-end gap-2">
      <span className="w-9 shrink-0">{showAvatar && <AaruAvatar mood="idle" size={36} />}</span>
      <div className="min-w-0 max-w-[88%] flex-1">
        <div className="rounded-[20px] rounded-bl-md border border-line bg-surface px-4 py-2.5 text-[15px] leading-relaxed text-ink shadow-soft">
          {paragraphs
            .filter((part) => part.kind === "text")
            .map((part, index) => (
              <p key={index} className={cn("whitespace-pre-line", index > 0 && "mt-2")}>
                {part.text}
              </p>
            ))}
          {paragraphs.some((part) => part.kind === "safety") && (
            <Notice icon={<ShieldAlert className="size-3.5 text-brand-dark" aria-hidden="true" />} tone="warn">
              {paragraphs.find((part) => part.kind === "safety")!.text}
            </Notice>
          )}
          {message.citations.length > 0 && (
            <p className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-muted">
              <BookOpen className="size-3.5" aria-hidden="true" />
              <span className="sr-only">Sources:</span>
              {message.citations.map((citation) => (
                <span key={citation.id} className="rounded-full bg-sand px-2 py-0.5 font-semibold text-ink-soft">
                  {citation.label}
                </span>
              ))}
            </p>
          )}
          {message.draftNotice && (
            <Notice icon={<Info className="size-3.5" aria-hidden="true" />} tone="warn">
              {message.draftNotice}
            </Notice>
          )}
          {message.hoursNotice && (
            <Notice icon={<Info className="size-3.5" aria-hidden="true" />} tone="warn">
              {message.hoursNotice}
            </Notice>
          )}
          {message.aiNotice && <Notice icon={<Bot className="size-3.5" aria-hidden="true" />}>{message.aiNotice}</Notice>}
        </div>

        {recommendation && recommendation.choices.length > 0 && (
          <div className="mt-2">
            <p className="flex items-center gap-1.5 text-[13px] font-semibold tracking-wide text-muted uppercase">
              <Sparkles className="size-3.5" aria-hidden="true" /> Suggestions · one serving each
            </p>
            <ul className="mt-1.5 grid gap-2">
              {recommendation.choices.map((choice) => (
                <ChoiceCard
                  key={choice.choiceId}
                  choice={choice}
                  state={stateOf(choice.choiceId)}
                  selectable={latest && !message.chosenChoiceId && !pending && !disabled}
                  onAdd={() => chat.selectChoice(message.id, choice.choiceId)}
                />
              ))}
            </ul>
            {!latest && !message.chosenChoiceId && <p className="mt-1.5 text-xs text-muted">These suggestions were replaced by newer ones.</p>}
          </div>
        )}

        {message.suggestedActions.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-2" role="group" aria-label="Suggested next steps">
            {message.suggestedActions.map((suggestion, index) => {
              const used = message.usedSuggestions?.includes(index) ?? false;
              return (
                <button
                  key={index}
                  type="button"
                  disabled={used || disabled}
                  onClick={() => chat.runSuggestion(message.id, index)}
                  className="inline-flex min-h-10 items-center gap-1.5 rounded-full border border-leaf/30 bg-leaf-50 px-4 text-sm font-semibold text-leaf-dark transition hover:bg-leaf/15 disabled:opacity-60"
                >
                  {used && <Check className="size-4" aria-hidden="true" />}
                  {suggestion.label}
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

export const SERVICE_ICONS: Record<ServiceKind, typeof GlassWater> = {
  water: GlassWater,
  tissues: Wind,
  cleaning: SprayCan,
  cutlery: Utensils,
  bill: ReceiptText,
};

function minutesAgo(at: number): string {
  const minutes = Math.floor((Date.now() - at) / 60_000);
  return minutes < 1 ? "just now" : minutes === 1 ? "1 min ago" : `${minutes} min ago`;
}

/** The acknowledgement of a simulated table service request. */
export function ServiceCard({ message }: { message: ServiceMessage }) {
  const Icon = SERVICE_ICONS[message.service];
  const label = SERVICE_LABELS[message.service];
  return (
    <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} className="flex items-center gap-3 rounded-2xl border border-line bg-surface px-3.5 py-2.5 shadow-soft" role="status">
      <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-leaf-50 text-leaf-dark">
        <Icon className="size-5" aria-hidden="true" />
      </span>
      <div className="min-w-0 text-sm">
        <p className="font-semibold">
          {message.alreadyRequested ? `${label} was already requested for ${tableLabel(message.tableId)}` : `${label} requested for ${tableLabel(message.tableId)}`}
        </p>
        <p className="text-xs text-muted">
          Requested {minutesAgo(message.requestedAt)} · Simulated in this demo: no staff member is notified.
        </p>
      </div>
    </motion.div>
  );
}
