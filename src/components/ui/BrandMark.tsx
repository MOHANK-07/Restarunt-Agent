import { cn } from "@/utils/cn";

/** Baratie brand mark: a serving cloche resting on a wave. */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 48 48" className={cn("shrink-0", className)} aria-hidden="true">
      <rect x="1" y="1" width="46" height="46" rx="14" fill="#E64A35" />
      <path d="M15,1 L33,1 C19,8 9,19 1,33 L1,15 C1,7 7,1 15,1 Z" fill="#fff" opacity="0.14" />
      <circle cx="24" cy="13.5" r="2.4" fill="#F5B942" />
      <path d="M11.5,28 C11.5,20.5 17,15.8 24,15.8 C31,15.8 36.5,20.5 36.5,28 Z" fill="#FFF7EC" />
      <path d="M15.5,25.5 C16.3,21.8 19.2,19.4 22.8,18.9" stroke="#E64A35" strokeOpacity="0.35" strokeWidth="1.6" fill="none" strokeLinecap="round" />
      <rect x="9" y="28" width="30" height="3" rx="1.5" fill="#FFF7EC" />
      <path d="M8,36.5 Q12,33.5 16,36.5 T24,36.5 T32,36.5 T40,36.5" stroke="#F5B942" strokeWidth="2.4" fill="none" strokeLinecap="round" />
    </svg>
  );
}

export function BrandLockup({ className, compact = false }: { className?: string; compact?: boolean }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <BrandMark className={compact ? "size-8" : "size-10"} />
      <span className="flex flex-col leading-none">
        <span className={cn("font-display font-semibold text-ink", compact ? "text-lg" : "text-[22px]")}>Baratie</span>
        {!compact && <span className="mt-1 text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">South Indian Kitchen</span>}
      </span>
    </span>
  );
}
