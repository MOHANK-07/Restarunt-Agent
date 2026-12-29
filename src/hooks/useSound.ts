"use client";

import { useCallback, useEffect } from "react";
import { usePreferencesStore } from "@/store/preferencesStore";

/*
 * Original interaction sounds synthesised with the Web Audio API: short,
 * soft sine/triangle tones at low volume. No audio files, no background music.
 * The AudioContext is created or resumed only from a real user gesture, and
 * if the browser blocks audio every call is a silent no-op.
 */

export type SoundName = "confirm" | "cancel" | "add" | "remove" | "select";

let context: AudioContext | null = null;
let master: GainNode | null = null;

function getContext(): AudioContext | null {
  if (typeof window === "undefined") return null;
  if (!context) {
    const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return null;
    try {
      context = new Ctor();
      master = context.createGain();
      master.gain.value = 0.14;
      const soften = context.createBiquadFilter();
      soften.type = "lowpass";
      soften.frequency.value = 5200;
      master.connect(soften);
      soften.connect(context.destination);
    } catch {
      context = null;
      return null;
    }
  }
  return context;
}

/** Call from a user gesture so later sounds are allowed to play. */
export function unlockAudio() {
  const ctx = getContext();
  if (ctx && ctx.state === "suspended") void ctx.resume().catch(() => undefined);
}

interface ToneOptions {
  freq: number;
  at: number;
  duration: number;
  type?: OscillatorType;
  gain?: number;
  endFreq?: number;
  attack?: number;
}

function tone(ctx: AudioContext, { freq, at, duration, type = "sine", gain = 1, endFreq, attack = 0.008 }: ToneOptions) {
  if (!master) return;
  const start = ctx.currentTime + at;
  const osc = ctx.createOscillator();
  const env = ctx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, start);
  if (endFreq) osc.frequency.exponentialRampToValueAtTime(endFreq, start + duration);
  env.gain.setValueAtTime(0.0001, start);
  env.gain.exponentialRampToValueAtTime(gain, start + attack);
  env.gain.exponentialRampToValueAtTime(0.0001, start + duration);
  osc.connect(env);
  env.connect(master);
  osc.start(start);
  osc.stop(start + duration + 0.05);
  osc.onended = () => {
    osc.disconnect();
    env.disconnect();
  };
}

const SOUNDS: Record<SoundName, (ctx: AudioContext) => void> = {
  // A warm rising three-note chime with a soft shimmer.
  confirm: (ctx) => {
    tone(ctx, { freq: 587.33, at: 0, duration: 0.32, gain: 0.7 });
    tone(ctx, { freq: 880, at: 0.1, duration: 0.36, gain: 0.65 });
    tone(ctx, { freq: 1174.66, at: 0.2, duration: 0.75, gain: 0.6 });
    tone(ctx, { freq: 1174.66 * 2, at: 0.24, duration: 0.5, gain: 0.08, type: "triangle" });
    tone(ctx, { freq: 293.66, at: 0.2, duration: 0.6, gain: 0.18, type: "triangle" });
  },
  // Two gentle descending notes; calm, never alarming.
  cancel: (ctx) => {
    tone(ctx, { freq: 659.25, at: 0, duration: 0.28, gain: 0.45 });
    tone(ctx, { freq: 493.88, at: 0.16, duration: 0.5, gain: 0.4 });
  },
  add: (ctx) => {
    tone(ctx, { freq: 640, endFreq: 980, at: 0, duration: 0.09, gain: 0.45 });
  },
  remove: (ctx) => {
    tone(ctx, { freq: 560, endFreq: 380, at: 0, duration: 0.08, gain: 0.3 });
  },
  // A soft wooden "tock".
  select: (ctx) => {
    tone(ctx, { freq: 330, endFreq: 190, at: 0, duration: 0.09, gain: 0.55, type: "triangle", attack: 0.004 });
  },
};

export function playSound(name: SoundName) {
  if (!usePreferencesStore.getState().soundEnabled) return;
  const ctx = getContext();
  if (!ctx) return;
  try {
    if (ctx.state === "suspended") void ctx.resume().catch(() => undefined);
    if (ctx.state === "closed") return;
    SOUNDS[name](ctx);
  } catch {
    // Audio is a nice-to-have; visuals carry the feedback.
  }
}

/** Installs one-time listeners that unlock audio on the first interaction. */
export function useAudioUnlock() {
  useEffect(() => {
    const unlock = () => unlockAudio();
    window.addEventListener("pointerdown", unlock, { passive: true });
    window.addEventListener("keydown", unlock);
    const onHide = () => {
      if (document.visibilityState === "hidden" && context?.state === "running") void context.suspend().catch(() => undefined);
    };
    document.addEventListener("visibilitychange", onHide);
    return () => {
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
      document.removeEventListener("visibilitychange", onHide);
    };
  }, []);
}

export function useSound() {
  return useCallback((name: SoundName) => playSound(name), []);
}
