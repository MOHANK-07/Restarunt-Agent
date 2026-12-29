"use client";

import Image from "next/image";
import { useState } from "react";
import { cn } from "@/utils/cn";

interface FoodImageProps {
  src: string;
  alt: string;
  sizes: string;
  className?: string;
  priority?: boolean;
  grayscale?: boolean;
}

/** Food photo with a warm illustrated fallback if the image cannot load. */
export function FoodImage({ src, alt, sizes, className, priority = false, grayscale = false }: FoodImageProps) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const failed = failedSrc === src;
  return (
    <div className={cn("relative overflow-hidden bg-sand", className)}>
      {failed ? (
        <div className="absolute inset-0 grid place-items-center bg-[radial-gradient(circle_at_50%_40%,#FBE7CF,#F1D6B6)]" role="img" aria-label={alt}>
          <svg viewBox="0 0 64 64" className="size-1/2 max-w-20 opacity-80" aria-hidden="true">
            <ellipse cx="32" cy="40" rx="26" ry="10" fill="#fff" />
            <ellipse cx="32" cy="38" rx="17" ry="6" fill="#F6EEE2" />
            <path d="M18 36c4-10 24-10 28 0" fill="#E9B15A" />
            <path d="M22 24c-3-4 3-6 0-10M32 22c-3-4 3-6 0-10M42 24c-3-4 3-6 0-10" stroke="#C9B8A6" strokeWidth="2" fill="none" strokeLinecap="round" />
          </svg>
        </div>
      ) : (
        <Image
          src={src}
          alt={alt}
          fill
          sizes={sizes}
          priority={priority}
          onError={() => setFailedSrc(src)}
          className={cn("object-cover transition-[transform,filter] duration-500 ease-out", grayscale && "grayscale-[0.85]")}
        />
      )}
    </div>
  );
}
