"use client";

import { ArrowLeft, Loader2, RefreshCw } from "lucide-react";
import { catchError, type ErrorInfo } from "next/error";
import Link from "next/link";
import { useTransition } from "react";
import { BrandMark } from "@/components/ui/BrandMark";
import { Button } from "@/components/ui/Button";
import { IS_LIVE } from "@/config/appMode";
import { useDelayedFlag } from "@/hooks/useDelayedFlag";
import { ApiError } from "@/services/api/errors";
import { forgetFailedMenu } from "@/services/menuService";

/** Shown when the menu (or anything else the page needs) could not be loaded; Retry asks again. */
function LoadFailed({ what }: { what: string }, { error, retry }: ErrorInfo) {
  const [retrying, startRetry] = useTransition();
  const message = error instanceof ApiError ? error.message : "Something went wrong while loading. Please try again.";
  return (
    <main className="paper grid min-h-dvh place-items-center px-5" role="alert">
      <div className="max-w-sm text-center">
        <BrandMark className="mx-auto size-14" />
        <h1 className="mt-5 font-display text-2xl font-semibold">We couldn&apos;t load the {what}</h1>
        <p className="mt-2 text-muted">{message}</p>
        <p className="mt-1 text-sm text-muted">Your table, guests and dishes are saved on this device.</p>
        {error instanceof ApiError && error.requestId && <p className="mt-1 text-xs text-muted">Reference {error.requestId}</p>}
        <div className="mt-6 flex flex-col items-center gap-2">
          <Button
            size="lg"
            loading={retrying}
            onClick={() =>
              startRetry(() => {
                // A failed request stays cached so the error shows; ask again now.
                forgetFailedMenu();
                retry();
              })
            }
            icon={<RefreshCw className="size-5" aria-hidden="true" />}
          >
            Try again
          </Button>
          <Link href="/" transitionTypes={["nav-back"]} className="inline-flex h-11 items-center gap-2 rounded-full px-4 text-sm font-semibold text-muted hover:bg-sand hover:text-ink">
            <ArrowLeft className="size-4" aria-hidden="true" /> Back to tables
          </Link>
        </div>
      </div>
    </main>
  );
}

export const LoadBoundary = catchError(LoadFailed);

/** Inside a loading skeleton (live builds): explains a slow first load while the backend wakes up. */
export function SlowLoadHint() {
  const slow = useDelayedFlag(IS_LIVE, 4000);
  if (!slow) return null;
  return (
    <p className="fixed inset-x-0 bottom-6 z-50 mx-auto flex w-fit max-w-[calc(100vw-2rem)] items-center gap-2 rounded-full bg-ink/85 px-4 py-2 text-sm font-semibold text-white shadow-lift" role="status">
      <Loader2 className="size-4 shrink-0 animate-spin" aria-hidden="true" />
      Still loading. The first visit can take up to a minute while the kitchen wakes up.
    </p>
  );
}
