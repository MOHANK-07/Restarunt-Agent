import { ArrowLeft, ExternalLink } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import credits from "@/data/foodImageCredits.json";
import { MENU } from "@/data/menu";

export const metadata: Metadata = { title: "Photo credits" };

type Credit = { title: string; author: string; license: string; licenseUrl: string; sourceUrl: string; modified: string };

export default function CreditsPage() {
  const entries = credits as Record<string, Credit>;
  return (
    <main className="paper min-h-dvh px-4 pt-[max(env(safe-area-inset-top),1rem)] pb-16 sm:px-6">
      <div className="mx-auto max-w-3xl">
        <Link href="/menu" className="inline-flex h-11 items-center gap-2 rounded-full px-3 text-sm font-semibold text-ink-soft hover:bg-sand">
          <ArrowLeft className="size-4" aria-hidden="true" /> Back to menu
        </Link>
        <h1 className="mt-4 font-display text-3xl font-semibold">Photo credits</h1>
        <p className="mt-2 text-muted">
          Food photos come from Wikimedia Commons under free licences. Each photo was cropped and resized for this menu.
        </p>
        <ul className="mt-6 divide-y divide-line rounded-[22px] border border-line bg-surface px-4 shadow-soft">
          {MENU.map((item) => {
            const credit = entries[item.id];
            if (!credit) return null;
            return (
              <li key={item.id} className="flex flex-col gap-0.5 py-3 text-sm sm:flex-row sm:items-baseline sm:gap-3">
                <span className="w-44 shrink-0 font-semibold text-ink">{item.name}</span>
                <span className="min-w-0 flex-1 text-muted">
                  {credit.author} ·{" "}
                  {credit.licenseUrl ? (
                    <a href={credit.licenseUrl} className="underline decoration-sand-dark underline-offset-2 hover:text-ink" rel="noopener noreferrer" target="_blank">
                      {credit.license}
                    </a>
                  ) : (
                    credit.license
                  )}{" "}
                  ·{" "}
                  <a href={credit.sourceUrl} className="inline-flex items-center gap-0.5 underline decoration-sand-dark underline-offset-2 hover:text-ink" rel="noopener noreferrer" target="_blank">
                    Source <ExternalLink className="size-3" aria-hidden="true" />
                  </a>
                </span>
              </li>
            );
          })}
        </ul>
      </div>
    </main>
  );
}
