# Baratie: dine-in ordering frontend

A mobile-first, three-page ordering experience for **Baratie**, a South Indian restaurant:

1. **Welcome** (`/`): an interactive 2D restaurant. Pick one of seven tables and up to four guests; animated guests walk in, find their chairs and sit down.
2. **Menu** (`/menu`): 36 dishes with photos, search, combinable filters, an animated cart and a bottom-sheet / side-panel order summary.
3. **Assistant** (`/assistant`): Aaru, the AI dining assistant, reviews the order, checks with a (simulated) kitchen, handles partial availability, sold-out items, a busy kitchen and errors, then confirms or cancels with animation and sound.

This phase is **frontend only**. Kitchen checks, order placement, order status and chat replies come from a deterministic mock service. No backend, AI model or payment is involved.

## Getting started

Requires Node.js 20.9+ (tested with Node 26) and npm.

```bash
npm install
npm run dev          # http://localhost:3000
```

Other scripts:

| Command | What it does |
| --- | --- |
| `npm run build` | Production build (all routes are static) |
| `npm start` | Serve the production build |
| `npm test` | Unit tests (Vitest): seating engine, pathfinding, cart maths, filters, store, mock kitchen |
| `npm run typecheck` | TypeScript |
| `npm run lint` | ESLint |
| `npm run test:e2e` | Browser journeys (Playwright): builds, starts one production server, runs the suite, stops the server |

### Browser journeys

`npm run test:e2e` uses your installed Google Chrome (no browser download) with one worker. It serves the app on `127.0.0.1:3100` and stops right away if that port is taken (set `E2E_PORT` to use another). The journeys live in `e2e/`, with shared steps in `e2e/support/journey.ts`.

```bash
npm run test:e2e                                       # build + all journeys
E2E_SKIP_BUILD=1 npx playwright test e2e/menu.spec.ts  # reuse a current .next build, one file
npx playwright show-report                             # HTML report of the last run
```

Results go to `test-results/` and `playwright-report/` (both git-ignored). Vitest only picks up `src/**/*.test.ts`, so the two suites stay separate.

### Backend (in progress)

A FastAPI service is being built in `backend/`. The UI does not call it yet. See [backend/README.md](backend/README.md) to run and test it.

## Trying the kitchen scenarios

The simulated kitchen outcome is deterministic and configurable:

| Scenario | How to get it |
| --- | --- |
| `auto` (default) | Inventory rules in `src/config/mockConfig.ts`: more than 5 idlis gives a partial-availability choice, Mutton Biryani is sold out, 12+ servings makes the kitchen busy |
| `available` · `partial` · `sold_out` · `busy` · `error` | Add `?kitchen=<scenario>` to any URL (remembered for the tab), use the dashed **Mock** pill on the assistant page in `npm run dev`, or set `NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO` (see `.env.example`) |

The `error` scenario fails the first check of each order, so **Retry** succeeds.

## Tech

Next.js 16 (App Router, Turbopack), React 19.3, TypeScript, Tailwind CSS 4, Motion for React, Zustand, Lucide icons, Web Audio API, Vitest, Playwright.

- **Restaurant scene**: hand-built SVG furniture and articulated characters (front, back and side views) in a 1000×900 logical coordinate space, scaled to fit. A single `requestAnimationFrame` loop writes transforms straight to the DOM (no React render per frame) and sleeps when nobody moves. Walking uses A* on an occupancy grid with string-pulling and corner rounding, so guests never cross tables or walls. Depth is sorted by floor position.
- **State**: one Zustand store persisted to `sessionStorage` (refresh-safe, cleared with the tab). Only the sound preference uses `localStorage`. Totals are always derived from cart quantities and menu prices. Any change to the table, guests or dishes invalidates the kitchen review, so an old answer is never shown for a new order.
- **Sound**: short original tones synthesised with Web Audio, started from a user gesture, with an on/off toggle. Visual feedback works without sound.
- **Accessibility**: keyboard-operable custom selects (listbox on desktop, bottom sheet on phones), focus-trapped dialogs, live regions for seating and chat, 44px touch targets, and `prefers-reduced-motion` support (guests are seated instantly).

## Where to plug in the backend

The UI only talks to typed interfaces in `src/services/contracts.ts`:

```
src/services/
  contracts.ts              MenuService, OrderService, AssistantService
  menuService.ts            active MenuService (currently the mock)
  orderService.ts           active OrderService
  assistantService.ts       active AssistantService
  mockRestaurantService.ts  the simulated kitchen (deterministic)
src/config/mockConfig.ts    scenarios, delays, mock inventory
src/data/mockResponses.ts   assistant copy and predefined chat replies
src/data/menu.ts            editable menu and prices
```

To go live, implement the same interfaces against FastAPI/LangGraph and swap the exports in `menuService.ts`, `orderService.ts` and `assistantService.ts`. `reviewOrder()` already returns an `AsyncIterable` of progress events ending in a `result`, so it can be fed by SSE or WebSockets without changing the UI.

## Project layout

```
src/app/                         pages: /, /menu, /assistant, /credits
src/features/restaurant-scene/   scene, characters, seating + movement engine, pathfinding
src/features/assistant/          conversation flow (useAssistantFlow)
src/components/                  ui, welcome, menu, cart, assistant, animations
src/store/                       session + preferences stores
src/hooks/  src/utils/  src/types/
public/food/                     800×600 dish photos + 240×240 thumbnails
```

## Photo credits

Dish photos are from Wikimedia Commons under CC0, public domain, CC BY or CC BY-SA licences, cropped and resized. Attributions are listed at `/credits`, in `public/food/CREDITS.md` and in `src/data/foodImageCredits.json`.
