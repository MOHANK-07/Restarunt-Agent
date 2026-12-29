"use client";

import { motion, useReducedMotion } from "motion/react";

const PARTICLE_COLORS = ["#E64A35", "#F5B942", "#27864A", "#F08C7A", "#3E8FB4"];
const PARTICLES = Array.from({ length: 16 }, (_, i) => {
  const angle = (i / 16) * Math.PI * 2 + (i % 2 ? 0.2 : 0);
  const distance = 70 + (i % 3) * 14;
  return {
    x: Math.cos(angle) * distance,
    y: Math.sin(angle) * distance,
    size: 5 + (i % 3) * 2,
    color: PARTICLE_COLORS[i % PARTICLE_COLORS.length],
    round: i % 4 !== 0,
  };
});

/** Circle outline draws, check draws inside, a soft ripple and a confetti burst. */
export function SuccessBurst() {
  const reduce = useReducedMotion();
  const d = reduce ? 0 : 1;
  return (
    <div className="relative mx-auto grid size-28 place-items-center" aria-hidden="true">
      {!reduce &&
        [0, 1].map((i) => (
          <motion.span
            key={i}
            className="absolute inset-2 rounded-full border-2 border-leaf"
            initial={{ scale: 1, opacity: 0 }}
            animate={{ scale: 1.9, opacity: [0, 0.5, 0] }}
            transition={{ duration: 1, delay: 0.55 + i * 0.22, ease: "easeOut" }}
          />
        ))}
      <svg viewBox="0 0 112 112" className="relative size-28">
        <motion.circle
          cx="56"
          cy="56"
          r="44"
          fill="#E7F4EC"
          initial={{ scale: reduce ? 1 : 0.4, opacity: 0 }}
          animate={{ scale: 1, opacity: 1 }}
          transition={{ delay: 0.35 * d, type: "spring", stiffness: 260, damping: 18 }}
          style={{ transformBox: "fill-box", transformOrigin: "center" }}
        />
        <motion.circle
          cx="56"
          cy="56"
          r="48"
          fill="none"
          stroke="#27864A"
          strokeWidth="6"
          strokeLinecap="round"
          transform="rotate(-90 56 56)"
          initial={{ pathLength: reduce ? 1 : 0 }}
          animate={{ pathLength: 1 }}
          transition={{ duration: 0.6 * d, ease: [0.65, 0, 0.35, 1] }}
        />
        <motion.path
          d="M36 57 L50 71 L77 42"
          fill="none"
          stroke="#27864A"
          strokeWidth="8"
          strokeLinecap="round"
          strokeLinejoin="round"
          initial={{ pathLength: reduce ? 1 : 0 }}
          animate={{ pathLength: 1 }}
          transition={{ duration: 0.38 * d, delay: 0.55 * d, ease: "easeOut" }}
        />
      </svg>
      {!reduce &&
        PARTICLES.map((p, i) => (
          <motion.span
            key={i}
            className="absolute top-1/2 left-1/2"
            style={{
              width: p.size,
              height: p.size,
              marginLeft: -p.size / 2,
              marginTop: -p.size / 2,
              background: p.color,
              borderRadius: p.round ? 999 : 2,
            }}
            initial={{ x: 0, y: 0, scale: 0, opacity: 0 }}
            animate={{ x: p.x, y: p.y, scale: [0, 1.2, 0.6], opacity: [0, 1, 0], rotate: p.round ? 0 : 160 }}
            transition={{ duration: 0.9, delay: 0.7, ease: [0.22, 1, 0.36, 1] }}
          />
        ))}
    </div>
  );
}

/** A calm cancellation mark: a soft circle and a gently drawn cross. */
export function CancelMark() {
  const reduce = useReducedMotion();
  const d = reduce ? 0 : 1;
  return (
    <div className="relative mx-auto grid size-24 place-items-center" aria-hidden="true">
      <svg viewBox="0 0 96 96" className="size-24">
        <motion.circle
          cx="48"
          cy="48"
          r="38"
          fill="#F7ECDF"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ duration: 0.4 * d, delay: 0.2 * d }}
        />
        <motion.circle
          cx="48"
          cy="48"
          r="41"
          fill="none"
          stroke="#B88A6A"
          strokeWidth="4"
          strokeLinecap="round"
          transform="rotate(-90 48 48)"
          initial={{ pathLength: reduce ? 1 : 0 }}
          animate={{ pathLength: 1 }}
          transition={{ duration: 0.7 * d, ease: [0.65, 0, 0.35, 1] }}
        />
        <motion.path
          d="M36 36 L60 60"
          stroke="#A0674A"
          strokeWidth="6"
          strokeLinecap="round"
          initial={{ pathLength: reduce ? 1 : 0 }}
          animate={{ pathLength: 1 }}
          transition={{ duration: 0.28 * d, delay: 0.6 * d }}
        />
        <motion.path
          d="M60 36 L36 60"
          stroke="#A0674A"
          strokeWidth="6"
          strokeLinecap="round"
          initial={{ pathLength: reduce ? 1 : 0 }}
          animate={{ pathLength: 1 }}
          transition={{ duration: 0.28 * d, delay: 0.82 * d }}
        />
      </svg>
    </div>
  );
}
