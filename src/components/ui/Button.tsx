"use client";

import { motion, type HTMLMotionProps } from "motion/react";
import { Loader2 } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/utils/cn";

type Variant = "primary" | "secondary" | "ghost" | "soft" | "leaf";
type Size = "sm" | "md" | "lg";

const VARIANTS: Record<Variant, string> = {
  primary:
    "bg-brand text-white shadow-brand hover:bg-brand-dark aria-disabled:bg-sand-dark aria-disabled:text-muted aria-disabled:shadow-none",
  leaf: "bg-leaf text-white shadow-[0_10px_22px_-10px_rgb(31_109_60/0.7)] hover:bg-leaf-dark aria-disabled:bg-sand-dark aria-disabled:text-muted aria-disabled:shadow-none",
  secondary: "bg-surface text-ink border border-line shadow-soft hover:border-sand-dark hover:bg-sand/60",
  soft: "bg-sand text-ink hover:bg-sand-dark/70",
  ghost: "bg-transparent text-ink-soft hover:bg-sand/70",
};

const SIZES: Record<Size, string> = {
  sm: "h-10 px-4 text-sm gap-1.5 rounded-xl",
  md: "h-12 px-5 text-[15px] gap-2 rounded-2xl",
  lg: "h-14 px-6 text-base gap-2.5 rounded-2xl",
};

export interface ButtonProps extends Omit<HTMLMotionProps<"button">, "children"> {
  variant?: Variant;
  size?: Size;
  loading?: boolean;
  /** Visually and semantically disabled while still focusable (for helper hints). */
  softDisabled?: boolean;
  icon?: ReactNode;
  trailingIcon?: ReactNode;
  children?: ReactNode;
}

export function Button({
  variant = "primary",
  size = "md",
  loading = false,
  softDisabled = false,
  icon,
  trailingIcon,
  className,
  children,
  disabled,
  type = "button",
  ...rest
}: ButtonProps) {
  const inactive = softDisabled || loading;
  return (
    <motion.button
      type={type}
      whileTap={inactive || disabled ? undefined : { scale: 0.96 }}
      transition={{ type: "spring", stiffness: 520, damping: 30 }}
      disabled={disabled}
      aria-disabled={inactive || disabled ? true : undefined}
      aria-busy={loading || undefined}
      className={cn(
        "relative inline-flex select-none items-center justify-center overflow-hidden font-semibold transition-[background-color,color,box-shadow,border-color] duration-200 disabled:opacity-60",
        VARIANTS[variant],
        SIZES[size],
        className,
      )}
      {...rest}
    >
      {loading ? <Loader2 className="size-5 animate-spin" aria-hidden="true" /> : icon}
      {children}
      {!loading && trailingIcon}
    </motion.button>
  );
}
