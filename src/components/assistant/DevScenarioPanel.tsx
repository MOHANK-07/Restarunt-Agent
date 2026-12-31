"use client";

import { AnimatePresence, motion } from "motion/react";
import { FlaskConical, X } from "lucide-react";
import { useState } from "react";
import { IS_MOCK } from "@/config/appMode";
import {
  KITCHEN_SCENARIOS,
  KITCHEN_SCENARIO_LABELS,
  MOCK_CONFIG,
  readActiveScenario,
  writeActiveScenario,
  type KitchenScenario,
} from "@/config/mockConfig";
import { resetMockKitchen } from "@/services/mockRestaurantService";
import { cn } from "@/utils/cn";

/**
 * Development-only switch for the simulated kitchen outcome. Clearly labelled
 * so it can never be mistaken for a real kitchen connection.
 */
interface DevScenarioPanelProps {
  onRerun: () => void;
  canRerun: boolean;
  className?: string;
  /** Opens upward (desktop sidebar) instead of downward. */
  placement?: "below" | "above";
}

export function DevScenarioPanel({ onRerun, canRerun, className, placement = "below" }: DevScenarioPanelProps) {
  const [open, setOpen] = useState(false);
  const [scenario, setScenario] = useState<KitchenScenario>(() => readActiveScenario());
  if (!IS_MOCK || !MOCK_CONFIG.showDevPanel) return null;

  const choose = (next: KitchenScenario) => {
    writeActiveScenario(next);
    resetMockKitchen();
    setScenario(next);
  };

  return (
    <div className={cn("relative z-30", className)}>
      <AnimatePresence mode="wait" initial={false}>
        {open ? (
          <motion.div
            key="panel"
            initial={{ opacity: 0, scale: 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.95 }}
            className={cn(
              "absolute z-50 w-72 max-w-[calc(100vw-1.5rem)] rounded-2xl border-2 border-dashed border-[#7C5FA8] bg-white p-3 shadow-lift",
              placement === "below" ? "top-0 left-1/2 -translate-x-1/2" : "bottom-0 left-0",
            )}
            role="dialog"
            aria-label="Simulated kitchen settings"
          >
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="text-xs font-extrabold tracking-wider text-[#7C5FA8] uppercase">Dev only · Simulated kitchen</p>
                <p className="mt-0.5 text-xs text-muted">No real kitchen or AI is connected. Pick the outcome of the next check.</p>
              </div>
              <button type="button" onClick={() => setOpen(false)} className="grid size-8 place-items-center rounded-full hover:bg-sand" aria-label="Close">
                <X className="size-4" />
              </button>
            </div>
            <div className="mt-2 grid gap-1" role="radiogroup" aria-label="Kitchen scenario">
              {KITCHEN_SCENARIOS.map((option) => (
                <button
                  key={option}
                  type="button"
                  role="radio"
                  aria-checked={scenario === option}
                  onClick={() => choose(option)}
                  className={cn("rounded-xl px-3 py-2 text-left text-sm", scenario === option ? "bg-[#EFE9F7] font-semibold text-[#4E3A75]" : "hover:bg-sand")}
                >
                  {KITCHEN_SCENARIO_LABELS[option]}
                </button>
              ))}
            </div>
            <button
              type="button"
              disabled={!canRerun}
              onClick={() => {
                onRerun();
                setOpen(false);
              }}
              className="mt-2 h-10 w-full rounded-xl bg-[#7C5FA8] text-sm font-semibold text-white disabled:opacity-40"
            >
              Run the kitchen check again
            </button>
          </motion.div>
        ) : (
          <motion.button
            key="pill"
            type="button"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => setOpen(true)}
            className="inline-flex h-9 items-center gap-1.5 rounded-full border-2 border-dashed border-[#7C5FA8] bg-white/95 px-3 text-xs font-bold text-[#4E3A75] shadow-soft"
          >
            <FlaskConical className="size-3.5" aria-hidden="true" />
            Mock: {KITCHEN_SCENARIO_LABELS[scenario].split("·").pop()?.trim()}
          </motion.button>
        )}
      </AnimatePresence>
    </div>
  );
}
