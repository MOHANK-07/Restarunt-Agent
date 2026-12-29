import type { Metadata } from "next";
import { Suspense } from "react";
import { AssistantExperience } from "@/components/assistant/AssistantExperience";
import { BrowserOnly } from "@/components/layout/BrowserOnly";
import { PageTransition } from "@/components/layout/PageTransition";

export const metadata: Metadata = { title: "Aaru · Order review" };

function AssistantSkeleton() {
  return (
    <div className="paper flex h-dvh flex-col" aria-busy="true" aria-label="Loading assistant">
      <div className="h-16 border-b border-line/70" />
      <div className="mx-auto w-full max-w-3xl flex-1 space-y-3 px-4 py-6">
        <div className="h-16 w-3/4 animate-pulse rounded-[20px] bg-sand-dark/50" />
        <div className="ml-11 h-52 animate-pulse rounded-[22px] bg-sand-dark/40" />
      </div>
    </div>
  );
}

export default function AssistantPage() {
  return (
    <PageTransition>
      <Suspense fallback={<AssistantSkeleton />}>
        <BrowserOnly>
          <AssistantExperience />
        </BrowserOnly>
      </Suspense>
    </PageTransition>
  );
}
