import type { CSSProperties } from "react";
import { cn } from "@/utils/cn";

/* Small original food illustrations used as quiet page decoration. */

export function Chilli({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} aria-hidden="true">
      <path d="M44 14c4-6 10-6 12-4-4 0-7 2-8 6" stroke="#27864A" strokeWidth="4" fill="none" strokeLinecap="round" />
      <path d="M46 18c-6-4-14-2-18 6-6 12-14 22-24 26 14 4 30-6 38-18 4-6 6-10 4-14z" fill="#E64A35" />
      <path d="M38 22c-4 6-8 12-14 18" stroke="#fff" strokeOpacity=".35" strokeWidth="3" fill="none" strokeLinecap="round" />
    </svg>
  );
}

export function CurryLeaf({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} aria-hidden="true">
      <path d="M10 54C14 30 30 12 54 10 52 34 36 50 10 54z" fill="#3E9A5E" />
      <path d="M10 54C24 40 36 26 54 10" stroke="#246B40" strokeWidth="2.4" fill="none" strokeLinecap="round" />
    </svg>
  );
}

export function StarAnise({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} aria-hidden="true">
      {Array.from({ length: 8 }, (_, i) => (
        <ellipse key={i} cx="32" cy="17" rx="6" ry="14" fill="#9A5A2E" transform={`rotate(${i * 45} 32 32)`} />
      ))}
      <circle cx="32" cy="32" r="6" fill="#6E3B1C" />
      {Array.from({ length: 8 }, (_, i) => (
        <circle key={i} cx="32" cy="14" r="2.2" fill="#E9B44C" transform={`rotate(${i * 45} 32 32)`} />
      ))}
    </svg>
  );
}

export function Lemon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} aria-hidden="true">
      <circle cx="32" cy="32" r="24" fill="#F5D04B" />
      <circle cx="32" cy="32" r="19" fill="#FBE79A" />
      {Array.from({ length: 8 }, (_, i) => (
        <path key={i} d="M32 32 L32 15" stroke="#F5D04B" strokeWidth="2.2" transform={`rotate(${i * 45} 32 32)`} />
      ))}
    </svg>
  );
}

/** A davara-tumbler of filter coffee with rising steam. */
export function CoffeeTumbler({ className, steam = true }: { className?: string; steam?: boolean }) {
  return (
    <svg viewBox="0 0 64 72" className={className} aria-hidden="true">
      {steam &&
        [0, 1, 2].map((i) => (
          <path
            key={i}
            className="steam-rise"
            style={{ animationDelay: `${i * 0.8}s`, transformBox: "fill-box", transformOrigin: "50% 100%" } as CSSProperties}
            d={`M${24 + i * 8} 22c-4-5 4-8 0-14`}
            stroke="#C9B8A6"
            strokeWidth="2.6"
            fill="none"
            strokeLinecap="round"
          />
        ))}
      <ellipse cx="32" cy="64" rx="26" ry="6" fill="#C9C2B8" />
      <path d="M8 58c0 4 48 4 48 0l-2-6H10z" fill="#DCD6CC" />
      <path d="M18 26h28l-3 32H21z" fill="#E3DED6" />
      <ellipse cx="32" cy="26" rx="14" ry="4" fill="#C89B6D" />
      <ellipse cx="32" cy="26" rx="10" ry="2.6" fill="#E4C49A" />
      <path d="M22 32l1.6 22" stroke="#fff" strokeOpacity=".6" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}

export function DosaRoll({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 80 48" className={className} aria-hidden="true">
      <ellipse cx="40" cy="40" rx="36" ry="6" fill="#E9E2D6" />
      <path d="M6 30C10 16 70 8 74 22c2 8-62 18-68 8z" fill="#E1A04E" />
      <path d="M10 28C20 20 60 14 70 20" stroke="#B9732F" strokeWidth="2" fill="none" strokeLinecap="round" />
      <path d="M8 30c8 4 52-2 64-8" stroke="#F3C27A" strokeWidth="3" fill="none" strokeLinecap="round" />
    </svg>
  );
}

const DOODLES = { chilli: Chilli, leaf: CurryLeaf, anise: StarAnise, lemon: Lemon, coffee: CoffeeTumbler, dosa: DosaRoll };

export interface DecorItem {
  kind: keyof typeof DOODLES;
  className: string;
  rotate?: number;
  duration?: number;
}

/** Low-opacity floating illustrations around the page edges. */
export function FloatingDecor({ items, className }: { items: DecorItem[]; className?: string }) {
  return (
    <div className={cn("pointer-events-none absolute inset-0 overflow-hidden", className)} aria-hidden="true">
      {items.map((item, index) => {
        const Doodle = DOODLES[item.kind];
        return (
          <div
            key={index}
            className={cn("float-soft absolute", item.className)}
            style={{ "--r": `${item.rotate ?? 0}deg`, "--d": `${item.duration ?? 9}s`, animationDelay: `${-index * 1.7}s` } as CSSProperties}
          >
            <Doodle className="size-full" />
          </div>
        );
      })}
    </div>
  );
}
