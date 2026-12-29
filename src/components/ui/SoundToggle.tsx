"use client";

import { Volume2, VolumeX } from "lucide-react";
import { motion } from "motion/react";
import { playSound, unlockAudio } from "@/hooks/useSound";
import { usePreferencesStore } from "@/store/preferencesStore";
import { cn } from "@/utils/cn";

export function SoundToggle({ className }: { className?: string }) {
  const soundEnabled = usePreferencesStore((s) => s.soundEnabled);
  const setSoundEnabled = usePreferencesStore((s) => s.setSoundEnabled);
  return (
    <motion.button
      type="button"
      whileTap={{ scale: 0.9 }}
      onClick={() => {
        unlockAudio();
        setSoundEnabled(!soundEnabled);
        if (!soundEnabled) requestAnimationFrame(() => playSound("select"));
      }}
      aria-pressed={soundEnabled}
      aria-label={soundEnabled ? "Sound effects on" : "Sound effects off"}
      title={soundEnabled ? "Sound on" : "Sound off"}
      className={cn(
        "grid size-11 place-items-center rounded-full border border-line bg-surface/90 text-ink-soft shadow-soft backdrop-blur transition-colors hover:bg-sand",
        className,
      )}
    >
      {soundEnabled ? <Volume2 className="size-5" aria-hidden="true" /> : <VolumeX className="size-5" aria-hidden="true" />}
    </motion.button>
  );
}
