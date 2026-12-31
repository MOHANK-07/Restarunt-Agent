"use client";

import { Check, ConciergeBell, Loader2, RefreshCw } from "lucide-react";
import type { ChatControls } from "@/features/assistant/flow";
import { SERVICE_LABELS } from "@/features/live/chat";
import type { ServiceKind } from "@/types/assistantTurn";
import { cn } from "@/utils/cn";
import { SERVICE_ICONS } from "./ChatReply";

const KINDS: ServiceKind[] = ["water", "tissues", "cleaning", "cutlery", "bill"];
const SHORT: Record<ServiceKind, string> = { water: "Water", tissues: "Tissues", cleaning: "Clean table", cutlery: "Cutlery", bill: "Bill" };

/** Live: quick table service (simulated). Each tap is one request; a lost one is retried with its key. */
export function ServiceBar({ chat }: { chat: ChatControls }) {
  return (
    <div className="no-scrollbar flex items-center gap-2 overflow-x-auto px-3 pb-2 sm:px-4" role="group" aria-label="Table service">
      <span className="inline-flex shrink-0 items-center gap-1 text-xs font-semibold text-muted">
        <ConciergeBell className="size-3.5" aria-hidden="true" /> Service
      </span>
      {KINDS.map((kind) => {
        const status = chat.services[kind];
        const Icon = SERVICE_ICONS[kind];
        const sending = status?.state === "sending";
        const done = status?.state === "requested";
        const failed = status?.state === "failed";
        return (
          <button
            key={kind}
            type="button"
            disabled={sending}
            onClick={() => chat.requestService(kind)}
            aria-label={`${SERVICE_LABELS[kind]}${done ? " (requested)" : failed ? " (not sent, tap to retry)" : ""}`}
            className={cn(
              "inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full border px-3 text-[13px] font-semibold transition disabled:opacity-60",
              done ? "border-leaf/40 bg-leaf-50 text-leaf-dark" : failed ? "border-brand/40 bg-brand-50 text-brand-dark" : "border-line bg-surface text-ink-soft hover:border-sand-dark",
            )}
          >
            {sending ? (
              <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
            ) : done ? (
              <Check className="size-3.5" aria-hidden="true" />
            ) : failed ? (
              <RefreshCw className="size-3.5" aria-hidden="true" />
            ) : (
              <Icon className="size-3.5" aria-hidden="true" />
            )}
            {SHORT[kind]}
          </button>
        );
      })}
    </div>
  );
}
