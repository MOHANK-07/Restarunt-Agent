"use client";

import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { ArrowUpLeft, Info, Lightbulb, Wrench, X } from "lucide-react";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { GUIDE_ROUTING_NOTE, GUIDE_SECTIONS, type GuideSection } from "@/data/assistantGuide";
import { ASSISTANT_NAME } from "@/data/mockResponses";
import { useFocusTrap, useScrollLock } from "@/hooks/useFocusTrap";
import { useRestaurantStore } from "@/store/restaurantStore";
import { cn } from "@/utils/cn";

// ---------------------------------------------------------------------------
// Shown automatically once per visit

/**
 * Open state of the "Try asking" guide. It opens by itself on the guest's first order
 * review of each dining visit, and otherwise only from the header button.
 *
 * "Seen" lives in the visit (`guideSeen` in the dining store, kept in sessionStorage):
 * a reload, navigation or table change within the visit never repeats it, while a new
 * visit or a new tab shows it once again. It is marked only once the dialog is really
 * on screen (`onShown`), so a render that never became visible (a hidden page kept by
 * Activity, an interrupted mount) does not count. Where storage is refused, the store
 * keeps the flag in memory for the page load.
 *
 * The automatic opening happens from a passive effect, never during render: the page
 * arrives with a view transition (PageTransition), and React runs passive effects only
 * once that transition has finished (any other running view transition is awaited). A guide mounted during the transition would play
 * its entrance underneath the sliding page's snapshot and then pop up again when the
 * snapshot is removed (it looked like it opened twice). Effects also never run in a
 * hidden Activity. `open` is plain local state, so marking the visit as seen can never
 * close it for a render.
 *
 * `available`: whether the page has a message box to fill (false on an empty mock order).
 */
export function useAssistantGuide(available: boolean) {
  const seen = useRestaurantStore((s) => s.guideSeen);
  const markSeen = useRestaurantStore((s) => s.markGuideSeen);
  const [open, setOpen] = useState(false);

  // Activity hides the page on navigation (effects clean up, state stays): close the guide.
  useLayoutEffect(() => () => setOpen(false), []);

  const autoOpen = available && !seen;
  useEffect(() => {
    if (!autoOpen) return;
    let live = true;
    // React runs this after its own page transition; any view transition still on
    // screen (the browser's, or one started meanwhile) is waited for as well.
    const running = (document as Document & { activeViewTransition?: ViewTransition | null }).activeViewTransition;
    void Promise.resolve(running?.finished)
      .catch(() => undefined)
      .then(() => {
        if (live) setOpen(true);
      });
    return () => {
      live = false;
    };
  }, [autoOpen]);

  const show = useCallback(() => setOpen(true), []);
  const close = useCallback(() => {
    markSeen();
    setOpen(false);
  }, [markSeen]);
  return { open, show, close, onShown: markSeen };
}

// ---------------------------------------------------------------------------
// Dialog

interface AssistantGuideProps {
  open: boolean;
  onClose: () => void;
  /** The guest chose an example: fill the message box (never send it). */
  onPick: (text: string) => void;
  /** The dialog is on screen (called once per opening). */
  onShown?: () => void;
}

/** Compact "Try asking" guide: example questions in three tabs, with what each one uses. */
export function AssistantGuide({ open, onClose, onPick, onShown }: AssistantGuideProps) {
  const panelRef = useRef<HTMLDivElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const [active, setActive] = useState<GuideSection["id"]>("llm");
  const reduceMotion = useReducedMotion();
  const baseId = useId();
  const titleId = `${baseId}-title`;
  const descriptionId = `${baseId}-description`;

  // Stable, so new chat messages arriving behind the guide never restart the focus trap.
  const onCloseRef = useRef(onClose);
  const onShownRef = useRef(onShown);
  useLayoutEffect(() => {
    onCloseRef.current = onClose;
    onShownRef.current = onShown;
  });
  const handleEscape = useCallback(() => onCloseRef.current(), []);
  useFocusTrap(panelRef, open, handleEscape);
  useScrollLock(open);

  // Effects only run for a committed, shown page (never in a hidden Activity). The panel
  // must also be in the document and rendered; until it is, check again each frame.
  useEffect(() => {
    if (!open) return;
    let frame = 0;
    const check = () => {
      const el = panelRef.current;
      if (el?.isConnected && (el.checkVisibility?.() ?? el.getClientRects().length > 0)) onShownRef.current?.();
      else frame = requestAnimationFrame(check);
    };
    check();
    return () => cancelAnimationFrame(frame);
  }, [open]);

  const section = GUIDE_SECTIONS.find((s) => s.id === active) ?? GUIDE_SECTIONS[0];
  const activeIndex = GUIDE_SECTIONS.indexOf(section);

  const selectTab = (index: number) => {
    const next = GUIDE_SECTIONS[(index + GUIDE_SECTIONS.length) % GUIDE_SECTIONS.length];
    setActive(next.id);
    bodyRef.current?.scrollTo({ top: 0 });
    tabRefs.current[GUIDE_SECTIONS.indexOf(next)]?.focus();
  };

  const onTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const moves: Record<string, number> = { ArrowRight: activeIndex + 1, ArrowLeft: activeIndex - 1, Home: 0, End: GUIDE_SECTIONS.length - 1 };
    if (!(event.key in moves)) return;
    event.preventDefault();
    selectTab(moves[event.key]);
  };

  if (typeof document === "undefined") return null;
  return createPortal(
    <AnimatePresence>
      {open && (
        <div className="fixed inset-0 z-[85] grid place-items-end p-3 sm:place-items-center sm:p-6">
          <motion.div
            className="absolute inset-0 bg-[rgb(39_34_31/0.45)] backdrop-blur-[2px]"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            onClick={onClose}
          />
          <motion.div
            ref={panelRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            aria-describedby={descriptionId}
            tabIndex={-1}
            className="relative mb-[env(safe-area-inset-bottom)] flex max-h-[min(42rem,calc(100dvh-1.5rem))] w-full max-w-lg min-w-0 flex-col overflow-hidden rounded-[26px] bg-cream shadow-lift outline-none"
            initial={reduceMotion ? { opacity: 0 } : { opacity: 0, y: 24, scale: 0.97 }}
            animate={reduceMotion ? { opacity: 1 } : { opacity: 1, y: 0, scale: 1 }}
            exit={reduceMotion ? { opacity: 0 } : { opacity: 0, y: 16, scale: 0.98 }}
            transition={{ type: "spring", stiffness: 420, damping: 36 }}
          >
            <div className="flex items-start gap-3 px-5 pt-5 pb-3">
              <span className="grid size-10 shrink-0 place-items-center rounded-full bg-gold-50 text-[#8A5A10]" aria-hidden="true">
                <Lightbulb className="size-5" />
              </span>
              <div className="min-w-0 flex-1">
                <h2 id={titleId} className="font-display text-xl font-semibold">
                  Try asking {ASSISTANT_NAME}
                </h2>
                <p id={descriptionId} className="mt-0.5 text-sm leading-snug text-muted">
                  Tap an example to put it in the message box. Edit it if you like, then send it yourself.
                </p>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="grid size-10 shrink-0 place-items-center rounded-full bg-sand text-ink-soft transition hover:bg-sand-dark"
                aria-label="Close guide"
              >
                <X className="size-5" aria-hidden="true" />
              </button>
            </div>

            <div role="tablist" aria-label="Kinds of question" className="mx-5 grid grid-cols-3 gap-1 rounded-2xl bg-sand p-1">
              {GUIDE_SECTIONS.map((s, index) => {
                const selected = s.id === section.id;
                return (
                  <button
                    key={s.id}
                    ref={(el) => {
                      tabRefs.current[index] = el;
                    }}
                    type="button"
                    role="tab"
                    id={`${baseId}-tab-${s.id}`}
                    aria-selected={selected}
                    aria-controls={`${baseId}-panel`}
                    tabIndex={selected ? 0 : -1}
                    onClick={() => selectTab(index)}
                    onKeyDown={onTabKeyDown}
                    className={cn(
                      "h-10 min-w-0 rounded-xl px-2 text-sm font-semibold transition",
                      selected ? "bg-surface text-ink shadow-soft" : "text-muted hover:text-ink-soft",
                    )}
                  >
                    {s.label}
                  </button>
                );
              })}
            </div>

            <div ref={bodyRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 pt-3 pb-4">
              <div role="tabpanel" id={`${baseId}-panel`} aria-labelledby={`${baseId}-tab-${section.id}`}>
                <h3 className="text-[15px] font-semibold">{section.title}</h3>
                <p className="mt-1 text-[13px] leading-relaxed text-muted">{section.note}</p>
                <ul className="mt-3 grid gap-2">
                  {section.prompts.map((prompt, index) => {
                    const textId = `${baseId}-${section.id}-${index}`;
                    const toolId = `${textId}-tool`;
                    const detailId = `${textId}-detail`;
                    const describedBy = [prompt.tool && toolId, prompt.detail && detailId].filter(Boolean).join(" ");
                    return (
                      <li key={prompt.text}>
                        <button
                          type="button"
                          onClick={() => onPick(prompt.text)}
                          aria-labelledby={textId}
                          aria-describedby={describedBy || undefined}
                          className="group flex w-full min-w-0 items-center gap-3 rounded-2xl border border-line bg-surface px-3.5 py-2.5 text-left transition hover:border-brand/50 hover:bg-brand-50/40"
                        >
                          <span className="min-w-0 flex-1">
                            <span id={textId} className="block text-[15px] leading-snug font-medium break-words text-ink">
                              {prompt.text}
                            </span>
                            {prompt.tool && (
                              <span id={toolId} className="mt-1 inline-flex items-center gap-1 rounded-full bg-leaf-50 px-2 py-0.5 text-xs font-semibold text-leaf-dark">
                                <Wrench className="size-3" aria-hidden="true" />
                                <span className="sr-only">Tool: </span>
                                {prompt.tool}
                              </span>
                            )}
                            {prompt.detail && (
                              <span id={detailId} className="mt-1 block text-xs leading-snug text-muted">
                                {prompt.detail}
                              </span>
                            )}
                          </span>
                          <ArrowUpLeft className="size-4 shrink-0 text-muted transition group-hover:text-brand-dark" aria-hidden="true" />
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            </div>

            <p className="flex gap-2 border-t border-line bg-sand/50 px-5 pt-3 pb-4 text-xs leading-relaxed text-ink-soft">
              <Info className="mt-px size-4 shrink-0 text-muted" aria-hidden="true" />
              <span>{GUIDE_ROUTING_NOTE}</span>
            </p>
          </motion.div>
        </div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
