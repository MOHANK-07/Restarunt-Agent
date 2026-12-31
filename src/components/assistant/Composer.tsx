"use client";

import { motion } from "motion/react";
import { SendHorizontal } from "lucide-react";
import { useId, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { QUICK_REPLIES } from "@/data/mockResponses";
import { cn } from "@/utils/cn";

export function Composer({
  onSend,
  disabled,
  replies = QUICK_REPLIES,
  placeholder = "Ask Aaru about your order…",
  maxLength = 500,
  extra,
}: {
  onSend: (text: string) => void;
  disabled?: boolean;
  replies?: readonly string[];
  placeholder?: string;
  maxLength?: number;
  /** Shown above the suggested questions (live: table service). */
  extra?: ReactNode;
}) {
  const [text, setText] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const id = useId();

  const send = (value: string) => {
    if (!value.trim() || disabled) return;
    onSend(value);
    setText("");
    requestAnimationFrame(() => {
      if (inputRef.current) inputRef.current.style.height = "";
    });
  };

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    send(text);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send(text);
    }
  };

  return (
    <div className="border-t border-line bg-cream/95 pt-2 pb-safe backdrop-blur-md">
      {extra}
      <div className="no-scrollbar flex gap-2 overflow-x-auto px-3 pb-2 sm:px-4" role="group" aria-label="Suggested questions">
        {replies.map((reply) => (
          <motion.button
            key={reply}
            type="button"
            whileTap={{ scale: 0.95 }}
            disabled={disabled}
            onClick={() => send(reply)}
            className="h-9 shrink-0 rounded-full border border-line bg-surface px-3.5 text-[13px] font-semibold text-ink-soft transition hover:border-sand-dark disabled:opacity-50"
          >
            {reply}
          </motion.button>
        ))}
      </div>
      <form onSubmit={onSubmit} className="flex items-end gap-2 px-3 sm:px-4">
        <label htmlFor={id} className="sr-only">
          Message Aaru
        </label>
        <textarea
          ref={inputRef}
          id={id}
          value={text}
          rows={1}
          onChange={(event) => {
            setText(event.target.value);
            const el = event.target;
            el.style.height = "auto";
            el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
          }}
          onKeyDown={onKeyDown}
          maxLength={maxLength}
          placeholder={placeholder}
          enterKeyHint="send"
          className="max-h-[120px] min-h-12 flex-1 resize-none rounded-2xl border border-line bg-surface px-4 py-3 text-[15px] leading-snug placeholder:text-muted/80 focus:border-brand focus:outline-none"
        />
        <motion.button
          type="submit"
          whileTap={{ scale: 0.9 }}
          disabled={disabled || !text.trim()}
          aria-label="Send message"
          className={cn(
            "grid size-12 shrink-0 place-items-center rounded-2xl transition-colors",
            text.trim() ? "bg-brand text-white shadow-brand" : "bg-sand text-muted",
          )}
        >
          <SendHorizontal className="size-5" aria-hidden="true" />
        </motion.button>
      </form>
    </div>
  );
}
