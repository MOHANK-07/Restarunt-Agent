import { Sparkles } from "lucide-react";
import { Suspense } from "react";
import { FloatingDecor } from "@/components/animations/FoodDoodles";
import { BrowserOnly } from "@/components/layout/BrowserOnly";
import { VisitBanner } from "@/components/layout/LiveVisit";
import { PageTransition } from "@/components/layout/PageTransition";
import { BrandLockup } from "@/components/ui/BrandMark";
import { WelcomeControls, WelcomeScene } from "@/components/welcome/WelcomeExperience";
import { IS_LIVE } from "@/config/appMode";

function SceneSkeleton() {
  return <div className="aspect-[1000/900] animate-pulse rounded-[22px] border-[5px] border-white bg-sand-dark/60 shadow-lift sm:rounded-[30px] sm:border-[7px]" aria-hidden="true" />;
}

function ControlsSkeleton() {
  return <div className="relative z-10 mx-auto -mt-3 h-44 max-w-3xl rounded-[26px] border border-line bg-surface shadow-lift sm:-mt-10 sm:h-32 lg:mx-0 lg:mt-7 lg:h-52" aria-hidden="true" />;
}

export default function WelcomePage() {
  return (
    <PageTransition>
      <main className="paper relative min-h-dvh overflow-x-clip pb-12">
        <FloatingDecor
          items={[
            { kind: "chilli", className: "left-[-14px] top-40 size-16 opacity-25 sm:left-6 sm:size-20", rotate: -20 },
            { kind: "leaf", className: "right-[-10px] top-24 size-14 opacity-25 sm:right-10 sm:size-20", rotate: 30, duration: 11 },
            { kind: "coffee", className: "hidden lg:block left-10 top-[58%] size-20 opacity-30", duration: 10 },
            { kind: "anise", className: "hidden lg:block right-12 top-[62%] size-16 opacity-25", rotate: 12, duration: 12 },
            { kind: "dosa", className: "hidden xl:block left-24 bottom-16 w-28 h-16 opacity-25", rotate: -8 },
          ]}
        />
        <div className="relative mx-auto max-w-6xl px-3 pt-[max(env(safe-area-inset-top),0.75rem)] sm:px-6 xl:max-w-7xl">
          <header className="flex min-h-[60px] items-center py-2">
            <BrandLockup />
          </header>
          {IS_LIVE && (
            <Suspense fallback={null}>
              <BrowserOnly reason="The visit's backend session is kept in a browser cookie.">
                <VisitBanner className="mt-1" />
              </BrowserOnly>
            </Suspense>
          )}

          <div className="mt-3 grid gap-x-10 sm:mt-5 lg:mt-8 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)] lg:grid-rows-[auto_1fr] xl:gap-x-14">
            <div className="mx-auto max-w-2xl text-center lg:col-start-1 lg:row-start-1 lg:mx-0 lg:pt-6 lg:text-left">
              <p className="rise-in inline-flex items-center gap-1.5 rounded-full bg-gold-50 px-3 py-1 text-xs font-bold uppercase tracking-[0.16em] text-[#8A5A10]">
                <Sparkles className="size-3.5" aria-hidden="true" />
                Dine-in ordering
              </p>
              <h1 className="rise-in mt-3 font-display text-[34px] leading-[1.05] font-semibold sm:text-5xl xl:text-[56px]" style={{ animationDelay: "80ms" }}>
                Welcome to <span className="text-brand italic">Baratie</span>
              </h1>
              <p className="rise-in mx-auto mt-3 max-w-md text-[15px] leading-relaxed text-muted sm:text-lg lg:mx-0" style={{ animationDelay: "160ms" }}>
                Choose your table, settle in and discover something delicious.
              </p>
            </div>

            <div className="mt-5 lg:col-start-2 lg:row-span-2 lg:row-start-1 lg:mt-0">
              <Suspense fallback={<SceneSkeleton />}>
                <BrowserOnly>
                  <WelcomeScene />
                </BrowserOnly>
              </Suspense>
            </div>

            <div className="lg:col-start-1 lg:row-start-2">
              <Suspense fallback={<ControlsSkeleton />}>
                <BrowserOnly>
                  <WelcomeControls />
                </BrowserOnly>
              </Suspense>
            </div>
          </div>
        </div>
      </main>
    </PageTransition>
  );
}
