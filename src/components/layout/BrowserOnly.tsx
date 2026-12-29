"use client";

import { use, type ReactNode } from "react";
import { browser } from "react-dom";

/**
 * Renders children only in the browser. The dining session lives in
 * sessionStorage, so server HTML could never match it; wrap in <Suspense>
 * with a skeleton fallback.
 */
export function BrowserOnly({ children, reason }: { children: ReactNode; reason?: string }) {
  use(browser(reason ?? "Reads the dining session from browser storage."));
  return children;
}
