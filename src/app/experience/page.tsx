import type { Metadata } from "next";
import { Suspense } from "react";
import { ExperienceView } from "@/components/experience/ExperienceView";
import { BrowserOnly } from "@/components/layout/BrowserOnly";
import { PageTransition } from "@/components/layout/PageTransition";

export const metadata: Metadata = { title: "Watch your order" };

function ExperienceSkeleton() {
  return (
    <div className="paper min-h-dvh" aria-busy="true" aria-label="Loading your order">
      <div className="h-16 border-b border-line/70" />
      <div className="mx-auto max-w-6xl px-3 pt-7 sm:px-6 xl:max-w-7xl">
        <div className="h-6 w-56 animate-pulse rounded-full bg-sand-dark/60" />
        <div className="mt-3 h-9 w-72 max-w-full animate-pulse rounded-xl bg-sand-dark/60" />
        <div className="mt-6 h-12 w-full animate-pulse rounded-2xl bg-sand-dark/40 sm:w-[480px]" />
        <div className="mt-4 aspect-[1100/640] animate-pulse rounded-[22px] border-[5px] border-white bg-sand-dark/50 shadow-lift sm:rounded-[30px] lg:w-[calc(100%-340px)]" />
      </div>
    </div>
  );
}

export default function ExperiencePage() {
  return (
    <PageTransition>
      <Suspense fallback={<ExperienceSkeleton />}>
        <BrowserOnly>
          <ExperienceView />
        </BrowserOnly>
      </Suspense>
    </PageTransition>
  );
}
