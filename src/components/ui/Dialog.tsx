"use client";

import { AnimatePresence, motion } from "motion/react";
import { useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useFocusTrap, useScrollLock } from "@/hooks/useFocusTrap";

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description?: string;
  icon?: ReactNode;
  confirmLabel: string;
  cancelLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
}

/** Small, friendly alert dialog. The safe choice receives focus first. */
export function ConfirmDialog({ open, title, description, icon, confirmLabel, cancelLabel, onConfirm, onCancel }: ConfirmDialogProps) {
  const panelRef = useRef<HTMLDivElement>(null);
  const safeRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  useFocusTrap(panelRef, open, onCancel, safeRef);
  useScrollLock(open);

  if (typeof document === "undefined") return null;
  return createPortal(
    <AnimatePresence>
      {open && (
        <div className="fixed inset-0 z-[90] grid place-items-end p-3 sm:place-items-center">
          <motion.div
            className="absolute inset-0 bg-[rgb(39_34_31/0.45)] backdrop-blur-[2px]"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onCancel}
          />
          <motion.div
            ref={panelRef}
            role="alertdialog"
            aria-modal="true"
            aria-labelledby={titleId}
            aria-describedby={description ? descriptionId : undefined}
            className="relative w-full max-w-sm rounded-[26px] bg-cream p-6 text-center shadow-lift mb-[env(safe-area-inset-bottom)]"
            initial={{ opacity: 0, y: 24, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 16, scale: 0.97 }}
            transition={{ type: "spring", stiffness: 420, damping: 34 }}
          >
            {icon && <div className="mx-auto mb-3 grid size-14 place-items-center rounded-full bg-sand">{icon}</div>}
            <h2 id={titleId} className="font-display text-xl font-semibold">
              {title}
            </h2>
            {description && (
              <p id={descriptionId} className="mt-2 text-[15px] leading-relaxed text-muted">
                {description}
              </p>
            )}
            <div className="mt-6 grid grid-cols-2 gap-3">
              <button
                ref={safeRef}
                type="button"
                onClick={onCancel}
                className="h-12 rounded-2xl bg-leaf font-semibold text-white shadow-[0_10px_22px_-10px_rgb(31_109_60/0.7)] transition hover:bg-leaf-dark"
              >
                {cancelLabel}
              </button>
              <button
                type="button"
                onClick={onConfirm}
                className="h-12 rounded-2xl border border-line bg-surface font-semibold text-brand-dark transition hover:bg-brand-50"
              >
                {confirmLabel}
              </button>
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
