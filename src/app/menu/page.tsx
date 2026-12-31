import type { Metadata } from "next";
import { Suspense } from "react";
import { BrowserOnly } from "@/components/layout/BrowserOnly";
import { LoadBoundary, SlowLoadHint } from "@/components/layout/LoadBoundary";
import { PageTransition } from "@/components/layout/PageTransition";
import { MenuExperience } from "@/components/menu/MenuExperience";

export const metadata: Metadata = { title: "Menu" };

function MenuSkeleton() {
  return (
    <div className="paper min-h-dvh" aria-busy="true" aria-label="Loading menu">
      <div className="h-16 border-b border-line/70" />
      <div className="mx-auto max-w-7xl px-4 pt-8 sm:px-6">
        <div className="h-9 w-72 max-w-full animate-pulse rounded-xl bg-sand-dark/60" />
        <div className="mt-3 h-4 w-60 animate-pulse rounded bg-sand-dark/50" />
        <div className="mt-6 h-12 animate-pulse rounded-2xl bg-sand-dark/40" />
        <div className="mt-4 flex gap-2">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="h-10 w-24 shrink-0 animate-pulse rounded-full bg-sand-dark/40" />
          ))}
        </div>
        <div className="mt-8 grid gap-4 sm:grid-cols-2 xl:grid-cols-3 lg:max-w-[calc(100%-392px)]">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="h-36 animate-pulse rounded-[22px] bg-sand-dark/40 sm:h-72" />
          ))}
        </div>
      </div>
      <SlowLoadHint />
    </div>
  );
}

export default function MenuPage() {
  return (
    <PageTransition>
      <LoadBoundary what="menu">
        <Suspense fallback={<MenuSkeleton />}>
          <BrowserOnly>
            <MenuExperience />
          </BrowserOnly>
        </Suspense>
      </LoadBoundary>
    </PageTransition>
  );
}
