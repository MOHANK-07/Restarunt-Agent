"use client";

import { motion } from "motion/react";
import { SendHorizontal } from "lucide-react";
import { useId, useImperativeHandle, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode, type Ref } from "react";
import { flushSync } from "react-dom";
import { QUICK_REPLIES } from "@/data/mockResponses";
import { cn } from "@/utils/cn";

export interface ComposerHandle {
  /**
   * Puts `text` in the message box and focuses it, ready to edit. Never sends. A draft
   * the guest already typed is kept: the text goes on a new line below it.
   */
  prefill: (text: string) => void;
}

/** Grows the message box with its text, up to five lines or so. */
function fitHeight(el: HTMLTextAreaElement) {
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
}

export function Composer({
  ref,
  onSend,
  disabled,
  replies = QUICK_REPLIES,
  placeholder = "Ask Aaru about your order…",
  maxLength = 500,
  extra,
}: {
  ref?: Ref<ComposerHandle>;
  onSend: (text: string) => void;
  disabled?: boolean;
  replies?: readonly string[];
  placeholder?: string;
  maxLength?: number;
  /** Shown above the suggested questions (live: table service). */
  extra?: ReactNode;
}) {
  const [text, setText] = useState("");
  /** Said once after a prefill that had to keep the guest's draft. */
  const [notice, setNotice] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const id = useId();

  useImperativeHandle(
    ref,
    () => ({
      prefill(prompt: string) {
        const el = inputRef.current;
        if (!el) return;
        const draft = el.value;
        let next = prompt;
        let message = "";
        if (draft.trim()) {
          next = draft.includes(prompt) ? draft : `${draft.trimEnd()}\n${prompt}`;
          message = next === draft ? "" : "Added below your draft.";
        }
        if (next.length > maxLength) {
          next = draft;
          message = "Your draft is too long to add this example.";
        }
        flushSync(() => {
          setText(next);
          setNotice(message);
        });
        el.focus();
        el.setSelectionRange(next.length, next.length);
        fitHeight(el);
        el.scrollTop = el.scrollHeight;
      },
    }),
    [maxLength],
  );

  const send = (value: string) => {
    if (!value.trim() || disabled) return;
    onSend(value);
    setText("");
    setNotice("");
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
            setNotice("");
            fitHeight(event.target);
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
      <p role="status" className={cn("px-4 text-xs text-muted sm:px-5", notice ? "pt-1.5" : "sr-only")}>
        {notice}
      </p>
    </div>
  );
}
