"use client";

import { AnimatePresence, motion } from "motion/react";
import { Check, ChevronDown } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { cn } from "@/utils/cn";
import { Sheet } from "./Sheet";

export interface SelectOption<T extends string | number> {
  value: T;
  label: string;
  hint?: string;
  /** Optional visual shown in the mobile sheet tile and desktop row. */
  visual?: ReactNode;
}

interface SelectFieldProps<T extends string | number> {
  label: string;
  icon: ReactNode;
  value: T | null;
  options: SelectOption<T>[];
  placeholder: string;
  onChange: (value: T) => void;
  /** Layout of options inside the mobile bottom sheet. */
  sheetLayout?: "grid" | "list";
  sheetDescription?: string;
  /** Draws attention (e.g. when the customer tries to continue without choosing). */
  attention?: boolean;
  describedBy?: string;
}

/**
 * Accessible custom select: a listbox popover on larger screens and a bottom
 * sheet on phones. Supports arrow keys, Home/End, typeahead, Enter/Space and Escape.
 */
export function SelectField<T extends string | number>({
  label,
  icon,
  value,
  options,
  placeholder,
  onChange,
  sheetLayout = "list",
  sheetDescription,
  attention = false,
  describedBy,
}: SelectFieldProps<T>) {
  const isPhone = useMediaQuery("(max-width: 639px)");
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const labelId = useId();
  const listId = useId();
  const selectedIndex = options.findIndex((option) => option.value === value);
  const selected = selectedIndex >= 0 ? options[selectedIndex] : null;

  const openList = useCallback(
    (index?: number) => {
      setActiveIndex(index ?? Math.max(0, selectedIndex));
      setOpen(true);
    },
    [selectedIndex],
  );

  const close = useCallback((refocus = true) => {
    setOpen(false);
    if (refocus) requestAnimationFrame(() => triggerRef.current?.focus({ preventScroll: true }));
  }, []);

  const choose = (index: number) => {
    const option = options[index];
    if (!option) return;
    onChange(option.value);
    close();
  };

  // Close the desktop popover when clicking elsewhere.
  useEffect(() => {
    if (!open || isPhone) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open, isPhone]);

  // Keep focus on the listbox while it is open on desktop.
  useEffect(() => {
    if (open && !isPhone) listRef.current?.focus({ preventScroll: true });
  }, [open, isPhone]);

  const onTriggerKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (["ArrowDown", "ArrowUp", "Enter", " "].includes(event.key)) {
      event.preventDefault();
      if (event.key === "ArrowUp") openList(Math.max(0, selectedIndex - 1));
      else openList();
    }
  };

  const onListKeyDown = (event: KeyboardEvent<HTMLUListElement>) => {
    const last = options.length - 1;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        setActiveIndex((i) => Math.min(last, i + 1));
        break;
      case "ArrowUp":
        event.preventDefault();
        setActiveIndex((i) => Math.max(0, i - 1));
        break;
      case "Home":
        event.preventDefault();
        setActiveIndex(0);
        break;
      case "End":
        event.preventDefault();
        setActiveIndex(last);
        break;
      case "Enter":
      case " ":
        event.preventDefault();
        choose(activeIndex);
        break;
      case "Escape":
        event.preventDefault();
        close();
        break;
      case "Tab":
        setOpen(false);
        break;
      default: {
        // Typeahead: jump to the first option whose label contains the key.
        if (event.key.length === 1) {
          const key = event.key.toLowerCase();
          const index = options.findIndex((option) => option.label.toLowerCase().includes(key));
          if (index >= 0) setActiveIndex(index);
        }
      }
    }
  };

  const optionId = (index: number) => `${listId}-opt-${index}`;

  const listbox = (variant: "popover" | "sheet") => (
    <ul
      ref={variant === "popover" ? listRef : undefined}
      id={listId}
      role="listbox"
      aria-labelledby={labelId}
      aria-activedescendant={variant === "popover" ? optionId(activeIndex) : undefined}
      tabIndex={variant === "popover" ? 0 : -1}
      onKeyDown={onListKeyDown}
      className={cn(
        "outline-none",
        variant === "popover" && "max-h-80 overflow-y-auto p-1.5",
        variant === "sheet" && (sheetLayout === "grid" ? "grid grid-cols-4 gap-2.5" : "grid gap-2"),
      )}
    >
      {options.map((option, index) => {
        const isSelected = option.value === value;
        const isActive = index === activeIndex;
        if (variant === "sheet") {
          return (
            <li key={String(option.value)} id={optionId(index)} role="option" aria-selected={isSelected}>
              <motion.button
                type="button"
                whileTap={{ scale: 0.95 }}
                onClick={() => choose(index)}
                className={cn(
                  "relative flex w-full items-center rounded-2xl border-2 text-left transition-colors",
                  sheetLayout === "grid" ? "min-h-20 flex-col justify-center gap-1 p-2 text-center" : "min-h-14 gap-3 px-4",
                  isSelected ? "border-brand bg-brand-50" : "border-line bg-surface hover:border-sand-dark",
                )}
              >
                {option.visual}
                <span className={cn("font-semibold", sheetLayout === "grid" ? "text-[15px]" : "flex-1")}>{option.label}</span>
                {option.hint && <span className="text-xs text-muted">{option.hint}</span>}
                {isSelected && sheetLayout === "list" && <Check className="size-5 text-brand" aria-hidden="true" />}
              </motion.button>
            </li>
          );
        }
        return (
          <li
            key={String(option.value)}
            id={optionId(index)}
            role="option"
            aria-selected={isSelected}
            onPointerMove={() => setActiveIndex(index)}
            onClick={() => choose(index)}
            className={cn(
              "flex min-h-11 items-center gap-3 rounded-xl px-3 text-[15px] transition-colors",
              isActive && "bg-sand",
              isSelected && "font-semibold text-brand-dark",
            )}
          >
            {option.visual}
            <span className="flex-1">{option.label}</span>
            {option.hint && <span className="text-xs text-muted">{option.hint}</span>}
            {isSelected && <Check className="size-4 text-brand" aria-hidden="true" />}
          </li>
        );
      })}
    </ul>
  );

  return (
    <div ref={rootRef} className="relative min-w-0">
      <span id={labelId} className="mb-1.5 block text-[13px] font-semibold text-ink-soft">
        {label}
      </span>
      <motion.button
        ref={triggerRef}
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-labelledby={`${labelId} ${labelId}-value`}
        aria-describedby={describedBy}
        onClick={() => (open ? close(false) : openList())}
        onKeyDown={onTriggerKeyDown}
        animate={attention ? { x: [0, -5, 5, -3, 3, 0] } : { x: 0 }}
        transition={{ duration: 0.45 }}
        whileTap={{ scale: 0.98 }}
        className={cn(
          "group flex h-14 w-full items-center gap-2 rounded-2xl border-2 bg-surface pl-2.5 pr-2 text-left shadow-soft transition-colors sm:gap-2.5 sm:pl-3 sm:pr-3",
          open ? "border-brand" : attention ? "border-gold" : "border-line hover:border-sand-dark",
        )}
      >
        <span className={cn("grid size-8 shrink-0 place-items-center rounded-xl transition-colors max-[379px]:hidden sm:size-9", selected ? "bg-brand-50 text-brand" : "bg-sand text-ink-soft")}>
          {icon}
        </span>
        <span id={`${labelId}-value`} className="min-w-0 flex-1 truncate">
          <AnimatePresence mode="popLayout" initial={false}>
            <motion.span
              key={selected ? String(selected.value) : "placeholder"}
              initial={{ y: 10, opacity: 0 }}
              animate={{ y: 0, opacity: 1 }}
              exit={{ y: -10, opacity: 0 }}
              transition={{ duration: 0.2 }}
              className={cn("block truncate text-[15px]", selected ? "font-semibold text-ink" : "text-muted")}
            >
              {selected ? selected.label : placeholder}
            </motion.span>
          </AnimatePresence>
        </span>
        <motion.span animate={{ rotate: open ? 180 : 0 }} transition={{ duration: 0.25 }} className="text-muted">
          <ChevronDown className="size-4.5 sm:size-5" aria-hidden="true" />
        </motion.span>
      </motion.button>

      {!isPhone && (
        <AnimatePresence>
          {open && (
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: -6 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.97, y: -4 }}
              transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
              style={{ transformOrigin: "top center" }}
              className="absolute inset-x-0 top-full z-50 mt-2 rounded-2xl border border-line bg-surface shadow-lift"
            >
              {listbox("popover")}
            </motion.div>
          )}
        </AnimatePresence>
      )}

      {isPhone && (
        <Sheet open={open} onClose={() => close()} title={label} description={sheetDescription}>
          {listbox("sheet")}
        </Sheet>
      )}
    </div>
  );
}
