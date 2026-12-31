"use client";

import { AnimatePresence, motion } from "motion/react";
import { ArrowLeft, ChevronRight, Pencil, Search, ShoppingBag, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useDeferredValue, useLayoutEffect, useMemo, useRef, useState, useTransition, type FormEvent } from "react";
import { AaruAvatar } from "@/components/assistant/AaruAvatar";
import { CoffeeTumbler, FloatingDecor } from "@/components/animations/FoodDoodles";
import { CartLines, CartSummary, EmptyCart, SpecialInstructions } from "@/components/cart/CartContents";
import { MealWindowPicker, ServiceHoursStatus, type MealView } from "@/components/hours/ServiceHours";
import { FlyToCartProvider } from "@/components/cart/FlyToCart";
import { VisitBanner } from "@/components/layout/LiveVisit";
import { BrandMark } from "@/components/ui/BrandMark";
import { Button } from "@/components/ui/Button";
import { Sheet } from "@/components/ui/Sheet";
import { TableChipContent } from "@/components/ui/TableChip";
import { IS_LIVE } from "@/config/appMode";
import { useCartPricing, useCartQuoteSync } from "@/hooks/useCartPricing";
import { useServiceHours } from "@/features/hours/useServiceHours";
import { useMenu } from "@/hooks/useMenu";
import { useAudioUnlock } from "@/hooks/useSound";
import { selectCartCount, useRestaurantStore } from "@/store/restaurantStore";
import { CATEGORY_LABELS } from "@/types/menu";
import { cn } from "@/utils/cn";
import { formatRupees, pluralize } from "@/utils/currency";
import { filterMenu, groupByCategory, hasActiveFilters } from "@/utils/menuFilters";
import { FilterBar } from "./FilterBar";
import { FoodCard } from "./FoodCard";

const SUGGESTIONS = ["Dosa", "Biryani", "Coffee", "Paneer"];

function BasketButton({ onClick }: { onClick: () => void }) {
  const count = useRestaurantStore(selectCartCount);
  return (
    <button
      type="button"
      onClick={onClick}
      data-cart-target
      aria-label={count > 0 ? `View order, ${pluralize(count, "item", "items")}` : "View order (empty)"}
      className="relative grid size-11 place-items-center rounded-full bg-ink text-white shadow-soft transition hover:bg-ink-soft lg:hidden"
    >
      <ShoppingBag className="size-5" aria-hidden="true" />
      <AnimatePresence>
        {count > 0 && (
          <motion.span
            key={count}
            initial={{ scale: 0.4 }}
            animate={{ scale: [1.35, 1] }}
            exit={{ scale: 0 }}
            transition={{ duration: 0.3 }}
            className="absolute -top-1 -right-1 grid h-5 min-w-5 place-items-center rounded-full bg-brand px-1 text-[11px] font-bold tabular"
          >
            {count}
          </motion.span>
        )}
      </AnimatePresence>
    </button>
  );
}

export function NoTableNotice() {
  return (
    <main className="paper grid min-h-dvh place-items-center px-5">
      <div className="max-w-sm text-center">
        <BrandMark className="mx-auto size-14" />
        <h1 className="mt-5 font-display text-2xl font-semibold">Let&apos;s find you a table first</h1>
        <p className="mt-2 text-muted">Choose your table and party size, then the menu is all yours.</p>
        <Link
          href="/"
          transitionTypes={["nav-back"]}
          className="mt-6 inline-flex h-12 items-center gap-2 rounded-2xl bg-brand px-6 font-semibold text-white shadow-brand transition hover:bg-brand-dark"
        >
          <ArrowLeft className="size-5" aria-hidden="true" /> Choose a table
        </Link>
      </div>
    </main>
  );
}

export function MenuExperience() {
  useAudioUnlock();
  const router = useRouter();
  const { items, byId } = useMenu();
  const tableId = useRestaurantStore((s) => s.tableId);
  const guestCount = useRestaurantStore((s) => s.guestCount);
  const cart = useRestaurantStore((s) => s.cart);
  const filters = useRestaurantStore((s) => s.filters);
  const setFilters = useRestaurantStore((s) => s.setFilters);
  const clearFilters = useRestaurantStore((s) => s.clearFilters);
  const setAssistantIntent = useRestaurantStore((s) => s.setAssistantIntent);
  const [query, setQuery] = useState("");
  const [mealView, setMealView] = useState<MealView>("all");
  const { snapshot: hours } = useServiceHours();
  const [sheetOpen, setSheetOpen] = useState(false);
  // Pending only while the navigation runs (this page stays mounted when hidden).
  const [continuing, startNavigation] = useTransition();
  const [askingAaru, startAskNavigation] = useTransition();
  const deferredQuery = useDeferredValue(query);
  // Sticky elements below the header follow its height (it grows while a visit notice shows).
  const headerRef = useRef<HTMLElement>(null);
  const [headerHeight, setHeaderHeight] = useState<number | null>(null);
  useLayoutEffect(() => {
    const header = headerRef.current;
    if (!header || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => setHeaderHeight(header.offsetHeight));
    observer.observe(header);
    return () => observer.disconnect();
  }, []);

  useCartQuoteSync();
  const { total } = useCartPricing(byId);
  const quantities = useMemo(() => new Map(cart.map((item) => [item.foodId, item.quantity])), [cart]);
  const count = cart.reduce((sum, item) => sum + item.quantity, 0);
  const mealPeriod = mealView === "all" ? null : (hours?.periods.find((period) => period.id === mealView) ?? null);
  const results = useMemo(() => {
    const matching = filterMenu(items, filters, deferredQuery);
    if (!mealPeriod) return matching;
    const served = new Set(mealPeriod.foodIds);
    return matching.filter((item) => served.has(item.id));
  }, [items, filters, deferredQuery, mealPeriod]);
  const groups = useMemo(() => groupByCategory(results), [results]);
  const filtering = hasActiveFilters(filters) || deferredQuery.trim().length > 0;
  const mealLabel = mealPeriod ? `${mealPeriod.label.toLowerCase()} menu` : null;

  if (!tableId) return <NoTableNotice />;

  const goToAssistant = () => {
    setSheetOpen(false);
    setAssistantIntent("review");
    startNavigation(() => router.push("/assistant", { transitionTypes: ["nav-forward"] }));
  };

  /** Live: chat with Aaru first (recommendations, questions); nothing is reviewed until asked. */
  const askAaru = () => {
    setSheetOpen(false);
    setAssistantIntent("chat");
    startAskNavigation(() => router.push("/assistant", { transitionTypes: ["nav-forward"] }));
  };

  const onSearchSubmit = (event: FormEvent) => {
    event.preventDefault();
    (document.activeElement as HTMLElement | null)?.blur();
    document.getElementById("menu-results")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  return (
    <FlyToCartProvider>
      <div className="paper relative min-h-dvh">
        <FloatingDecor
          className="fixed"
          items={[
            { kind: "leaf", className: "hidden md:block left-2 top-[38%] size-12 opacity-20", rotate: 20 },
            { kind: "chilli", className: "hidden md:block right-3 top-[70%] size-12 opacity-20 lg:right-[400px]", rotate: -30, duration: 11 },
            { kind: "anise", className: "hidden xl:block left-6 top-[80%] size-12 opacity-20", duration: 13 },
          ]}
        />

        <header ref={headerRef} className="sticky top-0 z-40 border-b border-line/70 bg-cream/90 pt-[env(safe-area-inset-top)] backdrop-blur-md">
          <div className="mx-auto flex h-16 max-w-7xl items-center gap-2 px-3 sm:gap-3 sm:px-6">
            <Link
              href="/"
              transitionTypes={["nav-back"]}
              aria-label="Back to table selection"
              className="grid size-11 shrink-0 place-items-center rounded-full border border-line bg-surface text-ink-soft transition hover:bg-sand"
            >
              <ArrowLeft className="size-5" aria-hidden="true" />
            </Link>
            <Link href="/" transitionTypes={["nav-back"]} className="hidden items-center gap-2 min-[420px]:flex" aria-label="Baratie home">
              <BrandMark className="size-8" />
              <span className="hidden font-display text-lg font-semibold sm:inline">Baratie</span>
            </Link>
            <Link
              href="/"
              transitionTypes={["nav-back"]}
              className="group ml-auto inline-flex h-10 min-w-0 items-center gap-1.5 rounded-full border border-line bg-surface px-3 shadow-soft transition hover:border-sand-dark sm:ml-4 lg:mr-auto"
              aria-label={`Change table or guests. Currently table ${tableId.slice(1)}, ${guestCount} guests`}
            >
              <TableChipContent tableId={tableId} guestCount={guestCount} className="min-w-0 truncate text-[13px] sm:text-sm" />
              <Pencil className="size-3.5 shrink-0 text-muted transition group-hover:text-ink" aria-hidden="true" />
            </Link>
            {IS_LIVE && (
              <button
                type="button"
                onClick={askAaru}
                aria-busy={askingAaru || undefined}
                aria-label="Ask Aaru, the AI dining assistant"
                className="inline-flex h-11 shrink-0 items-center gap-1.5 rounded-full border border-line bg-surface pr-1.5 pl-1 text-sm font-semibold text-ink shadow-soft transition hover:border-sand-dark sm:pr-3.5"
              >
                <AaruAvatar mood="idle" size={36} />
                <span className="hidden sm:inline">Ask Aaru</span>
              </button>
            )}
            <BasketButton onClick={() => setSheetOpen(true)} />
          </div>
          <VisitBanner className="mx-auto max-w-7xl px-3 sm:px-6" />
        </header>

        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:grid lg:grid-cols-[minmax(0,1fr)_360px] lg:gap-8 xl:grid-cols-[minmax(0,1fr)_380px]">
          <div className={cn("min-w-0", count > 0 ? "pb-32 lg:pb-16" : "pb-16")}>
            <section className="relative flex items-end justify-between gap-4 pt-6 sm:pt-8">
              <div>
                <h1 className="font-display text-[28px] leading-tight font-semibold sm:text-4xl">What would you like to eat?</h1>
                <p className="mt-1.5 text-[15px] text-muted">Freshly made South Indian favourites, cooked to order.</p>
              </div>
              <CoffeeTumbler className="hidden h-20 w-16 shrink-0 sm:block" />
            </section>

            <ServiceHoursStatus className="mt-4" />

            <form role="search" onSubmit={onSearchSubmit} className="mt-5 flex gap-2">
              <label className="relative flex h-12 min-w-0 flex-1 items-center rounded-2xl border border-line bg-surface shadow-soft focus-within:border-brand">
                <span className="sr-only">Search dishes</span>
                <Search className="ml-3.5 size-5 shrink-0 text-muted" aria-hidden="true" />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search for dosa, biryani, coffee..."
                  enterKeyHint="search"
                  className="h-full min-w-0 flex-1 bg-transparent px-2.5 text-[15px] placeholder:text-muted/80 focus:outline-none [&::-webkit-search-cancel-button]:hidden"
                />
                {query && (
                  <button
                    type="button"
                    onClick={() => setQuery("")}
                    aria-label="Clear search"
                    className="mr-1.5 grid size-9 place-items-center rounded-full text-muted transition hover:bg-sand hover:text-ink"
                  >
                    <X className="size-4" aria-hidden="true" />
                  </button>
                )}
              </label>
              <Button type="submit" variant="secondary" className="w-12 shrink-0 px-0 sm:w-auto sm:px-5" aria-label="Search">
                <Search className="size-5 sm:hidden" aria-hidden="true" />
                <span className="hidden sm:inline">Search</span>
              </Button>
            </form>

            <div
              className="sticky top-[calc(4rem+env(safe-area-inset-top))] z-30 -mx-4 mt-3 border-b border-transparent bg-cream/90 px-4 py-2 backdrop-blur-md sm:mx-0 sm:px-0"
              style={headerHeight ? { top: headerHeight } : undefined}
            >
              <FilterBar filters={filters} onChange={setFilters} />
            </div>

            <MealWindowPicker className="mt-2" value={mealView} onChange={setMealView} />

            <div id="menu-results" className="scroll-mt-36">
              <p className="mt-2 mb-1 text-sm text-muted" aria-live="polite">
                {mealLabel
                  ? `${pluralize(results.length, "dish", "dishes")} on the ${mealLabel}`
                  : filtering
                    ? `${pluralize(results.length, "dish", "dishes")} found`
                    : `${items.length} dishes on the menu`}
              </p>

              {results.length === 0 ? (
                <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} className="mt-6 rounded-[26px] border border-dashed border-sand-dark bg-surface/70 px-6 py-10 text-center">
                  <svg viewBox="0 0 120 80" className="mx-auto w-28" aria-hidden="true">
                    <ellipse cx="60" cy="62" rx="46" ry="12" fill="#fff" stroke="#EADFD2" strokeWidth="2" />
                    <circle cx="82" cy="30" r="14" fill="none" stroke="#C9B8A6" strokeWidth="4" />
                    <path d="M92 40l10 10" stroke="#C9B8A6" strokeWidth="5" strokeLinecap="round" />
                  </svg>
                  <p className="mt-4 font-display text-xl font-semibold">No dishes found</p>
                  <p className="mx-auto mt-1 max-w-xs text-sm text-muted">
                    {query.trim() ? <>We couldn&apos;t find &ldquo;{query.trim()}&rdquo; with these filters.</> : "Nothing matches this combination of filters."}{" "}
                    Try one of these:
                  </p>
                  <div className="mt-4 flex flex-wrap justify-center gap-2">
                    {SUGGESTIONS.map((suggestion) => (
                      <button
                        key={suggestion}
                        type="button"
                        onClick={() => {
                          clearFilters();
                          setMealView("all");
                          setQuery(suggestion);
                        }}
                        className="h-10 rounded-full border border-line bg-surface px-4 text-sm font-semibold hover:border-sand-dark"
                      >
                        {suggestion}
                      </button>
                    ))}
                  </div>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="mt-3"
                    onClick={() => {
                      clearFilters();
                      setMealView("all");
                      setQuery("");
                    }}
                  >
                    Clear search and filters
                  </Button>
                </motion.div>
              ) : (
                <AnimatePresence mode="popLayout" initial={false}>
                  {groups.map((group, groupIndex) => (
                    <motion.section
                      key={group.category}
                      layout="position"
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      exit={{ opacity: 0 }}
                      aria-labelledby={`cat-${group.category}`}
                      className="mt-5"
                    >
                      <h2 id={`cat-${group.category}`} className="mb-3 flex items-baseline gap-2 font-display text-xl font-semibold">
                        {CATEGORY_LABELS[group.category]}
                        <span className="font-sans text-sm font-medium text-muted">{group.items.length}</span>
                      </h2>
                      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                        <AnimatePresence mode="popLayout" initial={false}>
                          {group.items.map((item, index) => (
                            <FoodCard key={item.id} item={item} quantity={quantities.get(item.id) ?? 0} priority={groupIndex === 0 && index < 3} />
                          ))}
                        </AnimatePresence>
                      </div>
                    </motion.section>
                  ))}
                </AnimatePresence>
              )}
            </div>
            <p className="mt-10 text-center text-xs text-muted">
              Food photos from Wikimedia Commons contributors ·{" "}
              <Link href="/credits" className="font-semibold underline decoration-sand-dark underline-offset-2 hover:text-ink">
                Photo credits
              </Link>
            </p>
          </div>

          {/* Desktop cart panel */}
          <aside className="hidden lg:block" aria-label="Your order">
            <div
              className="sticky top-[calc(5rem+env(safe-area-inset-top))] mt-8 flex max-h-[calc(100dvh-6.5rem)] flex-col rounded-[26px] border border-line bg-surface shadow-lift"
              style={headerHeight ? { top: headerHeight + 16, maxHeight: `calc(100dvh - ${headerHeight + 40}px)` } : undefined}
            >
              <div className="flex items-center justify-between border-b border-line px-5 py-4">
                <h2 className="font-display text-xl font-semibold">Your order</h2>
                <span data-cart-target className="inline-flex items-center gap-1.5 rounded-full bg-sand px-3 py-1 text-sm font-semibold">
                  <ShoppingBag className="size-4" aria-hidden="true" />
                  {count}
                </span>
              </div>
              <div className="min-h-0 flex-1 overflow-y-auto px-5">
                {count === 0 ? (
                  <EmptyCart onAskAaru={IS_LIVE ? askAaru : undefined} />
                ) : (
                  <>
                    <CartLines menu={byId} />
                    <SpecialInstructions />
                  </>
                )}
              </div>
              <div className="border-t border-line px-5 py-4">
                <CartSummary menu={byId} onContinue={goToAssistant} continuing={continuing} />
              </div>
            </div>
          </aside>
        </div>

        {/* Mobile sticky cart bar */}
        <AnimatePresence>
          {count > 0 && (
            <motion.div
              initial={{ y: 120 }}
              animate={{ y: 0 }}
              exit={{ y: 120 }}
              transition={{ type: "spring", stiffness: 420, damping: 36 }}
              className="fixed inset-x-0 bottom-0 z-40 px-3 pb-safe lg:hidden"
            >
              <motion.button
                type="button"
                whileTap={{ scale: 0.98 }}
                onClick={() => setSheetOpen(true)}
                className="mx-auto flex h-16 w-full max-w-xl items-center justify-between rounded-[22px] bg-leaf px-5 text-white shadow-[0_16px_30px_-12px_rgb(31_109_60/0.8)]"
              >
                <span className="flex flex-col items-start leading-tight">
                  <span className="text-xs font-semibold text-white/80">{pluralize(count, "item", "items")}</span>
                  <AnimatePresence mode="popLayout" initial={false}>
                    <motion.span
                      key={total}
                      initial={{ y: 8, opacity: 0 }}
                      animate={{ y: 0, opacity: 1 }}
                      exit={{ y: -8, opacity: 0 }}
                      className="text-lg font-extrabold tabular"
                    >
                      {formatRupees(total)}
                    </motion.span>
                  </AnimatePresence>
                </span>
                <span className="inline-flex items-center gap-1 text-[15px] font-bold">
                  View Order <ChevronRight className="size-5" aria-hidden="true" />
                </span>
              </motion.button>
            </motion.div>
          )}
        </AnimatePresence>

        <Sheet
          open={sheetOpen}
          onClose={() => setSheetOpen(false)}
          title="Your order"
          description={`${tableId ? `Table ${tableId.slice(1)}` : ""} · ${guestCount} ${guestCount === 1 ? "guest" : "guests"}`}
          footer={<CartSummary menu={byId} onContinue={goToAssistant} continuing={continuing} />}
        >
          {count === 0 ? (
            <EmptyCart onAskAaru={IS_LIVE ? askAaru : undefined} />
          ) : (
            <>
              <CartLines menu={byId} />
              <SpecialInstructions />
            </>
          )}
        </Sheet>
      </div>
    </FlyToCartProvider>
  );
}
