# Developing Baratie

The engineering reference for the frontend, the test suites and how the live app talks to the backend. The [README](../README.md) is the overview. The [backend README](../backend/README.md) documents every endpoint, rule and setting of the FastAPI service. The [evaluation README](../backend/evaluation/README.md) documents the offline benchmark.

- [Build modes](#build-modes)
- [Scripts](#scripts)
- [Unit tests and mock browser journeys](#unit-tests-and-mock-browser-journeys)
- [Live browser journeys](#live-browser-journeys)
- [How the live app uses the backend](#how-the-live-app-uses-the-backend)
- [Kitchen scenarios in mock mode](#kitchen-scenarios-in-mock-mode)
- [Frontend internals](#frontend-internals)
- [Services and project layout](#services-and-project-layout)

## Build modes

`NEXT_PUBLIC_BARATIE_MODE` fixes the mode at build time:

- **live** (default): the menu, cart prices, kitchen review, decisions, confirmation, cancellation, order status, chat with Aaru and table service come from the FastAPI backend in `backend/`, under same-origin `/api`. Nothing is simulated in the browser, and nothing falls back to mock data.
- **mock** (`NEXT_PUBLIC_BARATIE_MODE=mock`): a deterministic in-browser kitchen and predefined chat replies, for the mock Playwright journeys and for UI work without a backend.

There are three ways to build a live app:

| Build | Command | Served by | Notes |
| --- | --- | --- | --- |
| Next server | `npm run build`, then `npm start` | `next start`. Set `BARATIE_API_ORIGIN` to proxy `/api` to the backend | Cache Components on: visited pages stay mounted but hidden (React `<Activity>`) |
| Static export | `npm run build:static` (`BARATIE_STATIC_EXPORT=1`) | The backend itself, with `BARATIE_FRONTEND_DIR=../out` | Writes `out/`. Cache Components, Partial Prefetching and the image optimizer are off, because Next does not support them in an export. Pages unmount on navigation |
| Dev server | `npm run dev` with `BARATIE_API_ORIGIN` | `next dev` | Hot reload |

The browser only calls its own origin under `/api`, so no API URL is built into the bundle. `BARATIE_API_ORIGIN` is read on the server only. The proxy waits up to 100 s, so a backend cold start is not cut off (the browser itself waits up to 90 s). A static export cannot proxy, which is why the backend serves it. `next.config.ts` refuses `BARATIE_STATIC_EXPORT` together with `BARATIE_API_ORIGIN` or `BARATIE_DIST_DIR`.

## Scripts

| Command | What it does |
| --- | --- |
| `npm run local` | The whole live app from a fresh clone: `npm ci`, `uv sync --locked --python 3.12`, the static export, and one FastAPI worker on 127.0.0.1 serving it with `/api` ([README, Local setup](../README.md#local-setup)) |
| `npm run dev:mock` | Dev server in mock mode, no backend needed |
| `npm run dev` | Dev server in live mode. Set `BARATIE_API_ORIGIN=http://127.0.0.1:8000` |
| `npm run build` / `npm run build:mock` | Production build in live or mock mode. All routes are static, so building needs no backend |
| `npm run build:static` | Static export in live mode into `out/` |
| `npm start` | Serve the production build |
| `npm test` | Unit tests (Vitest, `src/**/*.test.ts`) |
| `npm run typecheck`, `npm run lint` | TypeScript, ESLint |
| `npm run test:e2e` | Mock browser journeys (Playwright) |
| `npm run test:e2e:live` | Live browser journeys against an isolated real backend |
| `npm run scan:bundle` / `npm run scan:bundle:static` | Builds with fake canary credentials and checks that no browser file contains one |

## Unit tests and mock browser journeys

`npm test` runs Vitest: the seating engine, pathfinding, cart maths, filters, the stores, the mock kitchen, the live controllers and the API adapters.

`npm run test:e2e` builds in mock mode and runs `e2e/*.spec.ts` with your installed Google Chrome (no browser download) and one worker. It serves the app on `127.0.0.1:3100` and stops straight away if that port is taken. Set `E2E_PORT` to use another port. Shared steps are in `e2e/support/journey.ts`. Every journey runs as a guest who has already seen the "Try asking" guide in this visit (`e2e/support/fixtures.ts`); the guide's own journeys opt out.

```bash
npm run test:e2e                                       # build + all journeys
E2E_SKIP_BUILD=1 npx playwright test e2e/menu.spec.ts  # reuse a current mock build (npm run build:mock), one file
npx playwright show-report                             # HTML report of the last run
```

Results go to `test-results/` and `playwright-report/`, both git-ignored.

## Live browser journeys

`npm run test:e2e:live` runs `e2e-live/*.live.ts` (config `playwright.live.config.ts`) against the real backend. It needs the backend's environment (`cd backend && uv sync`) and Google Chrome. [scripts/e2e-live.mjs](../scripts/e2e-live.mjs) does the following:

1. It picks two free ports on 127.0.0.1, or uses `E2E_LIVE_API_PORT` / `E2E_LIVE_PORT`, which must be free.
2. It starts one isolated backend, [backend/scripts/e2e_server.py](../backend/scripts/e2e_server.py):
   - settings are explicit and `backend/.env` is switched off;
   - the database is in a fresh temporary directory, and its path is asserted to be inside it before start-up;
   - provider keys and tracing variables are removed;
   - live AI, semantic search and live weather are off;
   - any non-loopback connection is refused.
3. It builds the app once in live mode into `.next-e2e-live`, with `/api` proxied to that backend, and serves it with `next start`. Your `.next` is untouched, and `E2E_LIVE_DIST_DIR=.next-e2e-<name>` picks another directory. `next-env.d.ts` and `tsconfig.json` are restored afterwards.
4. It runs Playwright with one Chrome worker. Every test is a new browser context, so a new visit with its own backend session.
5. It always stops both servers and deletes the temporary data, also when a step fails or on Ctrl+C.

With `E2E_LIVE_FRONTEND_DIR=<path to out/>`, step 3 is skipped. The backend serves that finished static export next to `/api`, as the single Render service does, and the journeys run against the backend's own URL. `e2e-live/static.live.ts` and `e2e-live/mobile-static.live.ts` run only in this mode. They cover direct loads and refreshes of every page, client navigation from the exported payloads, assets, the 404 page and private paths.

```bash
npm run test:e2e:live                                  # build + all live journeys
npm run test:e2e:live -- e2e-live/orders.live.ts       # one file (Playwright arguments pass through)
E2E_LIVE_FRONTEND_DIR=out npm run test:e2e:live        # every live journey against the static export
npx playwright show-report playwright-report/live      # HTML report of the last live run
```

Service hours never depend on the machine's clock in these journeys. The isolated backend runs them on a test clock (`PUT /__e2e/service-clock` on the backend's own port, outside `/api`, so the app's proxy never forwards it). It starts on an all-day schedule. `e2e-live/hours.live.ts` and `e2e-live/mobile-hours.live.ts` set Baratie's real schedule and fixed restaurant times, then put the all-day schedule back. A test-only `day_only` schedule covers a closed kitchen.

The journeys use the real endpoints and the seeded demo kitchen, where Idli is partly ready and Medu Vada is sold out. Network faults are injected per test with `page.route` on real requests: a confirmation the server placed whose answer is dropped, a review stream cut before its result, a slow first start, and a failing menu or price check. An ended session is produced for real: the session is reset from "another tab" and the browser keeps its old cookie. Two things are not covered here. A backend restart is covered by the backend suite instead. Real AI answers are not covered, because the model is off and Aaru answers with its rules.

## How the live app uses the backend

- **Session.** The backend session (an HttpOnly cookie) starts once a table is chosen and follows the latest table and guests. After it times out, a banner offers **Continue my visit**. The table, guests, dishes and notes are kept. Everything tied to the old session is cleared: the review, the confirmation key, the placed order and the sold-out marks.
- **Prices.** Cart totals are the server's quote for exactly the current cart. **Review with AI Assistant** waits for it.
- **Review.** The review streams the kitchen's steps, then asks the server's open questions one at a time: serve split or together; reduce, replace or remove; accept a longer wait. Every answer names the review version, and the cart and note follow the server's review.
- **Confirm Order.**
  - It sends one idempotency key per review version, stored before sending, so retrying after a lost answer or a reload never orders twice.
  - `/orders/confirm` is only ever sent for the guest's own tap on Confirm Order. Confirmation and cancellation are only shown once the server has answered.
  - When a cancel finds the review gone (a backend restart loses open reviews), the read-only lookup `GET /api/orders/reviews/{id}` settles what happened.
- **Edit order.** It closes the review on the server, so a confirmation whose answer was lost can never place the old version later. Before an edited order is reviewed, such a confirmation is settled first.
- **Ask Aaru.**
  - It opens the chat without reviewing anything, also with an empty order.
  - Before every chat turn, the server's draft is set to the cart and note (`PUT /api/assistant/draft`). A turn's new draft replaces the dishes only if they did not change while it was answered.
  - Suggestions are sent as explicit actions. Nothing is ordered from the chat.
  - An unanswered turn can be retried with its request key, also after a reload. Its effect applies once, and only in the session it was sent in.
- **Try asking guide.** It opens by itself once per dining visit on the order review page, after the page transition, with 17 example questions in three tabs (LLM, RAG, tool calling). Choosing one fills the message box and never sends it. The header button reopens it.
- **Service.** The buttons (water, tissues, cleaning, cutlery, bill) record a simulated request for the table. No staff member is notified.
- **Watch Your Order.** It shows the kitchen and waiter scenes for a placed order and the **AI Workflow** tab: the backend's recorded runs for this visit (LangGraph nodes, tools, retrieval, kitchen checks and the guest's approvals, with measured timings), followed live over Server-Sent Events and replayable from the record.

## Kitchen scenarios in mock mode

In mock builds the simulated kitchen outcome is deterministic and configurable:

| Scenario | How to get it |
| --- | --- |
| `auto` (default) | The inventory rules in `src/config/mockConfig.ts`: more than 5 idlis gives a partial-availability choice, Mutton Biryani is sold out, and 12 or more servings makes the kitchen busy |
| `available` · `partial` · `sold_out` · `busy` · `error` | Add `?kitchen=<scenario>` to any URL (remembered for the tab), use the dashed **Mock** pill on the assistant page in `npm run dev`, or set `NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO` (see `.env.example`) |

The `error` scenario fails the first check of each order, so **Retry** succeeds.

## Frontend internals

Next.js 16 (App Router, Turbopack), React 19.3, TypeScript, Tailwind CSS 4, Motion for React, Zustand, Lucide icons, Web Audio API, Vitest, Playwright.

- **Restaurant scene.**
  - Hand-built SVG furniture and articulated characters (front, back and side views), drawn in a 1000×900 logical coordinate space and scaled to fit.
  - A single `requestAnimationFrame` loop writes transforms straight to the DOM, with no React render per frame, and sleeps when nobody moves.
  - Walking uses A* on an occupancy grid with string-pulling and corner rounding, so guests never cross tables or walls.
- **State.** One Zustand store is persisted to `sessionStorage`: it survives a refresh and is cleared with the tab, and live and mock builds use separate keys. Only the sound preference uses `localStorage`. Any change to the table, guests or dishes invalidates the kitchen review.
- **Sound.** Short original tones synthesised with Web Audio, started from a user gesture. Visual feedback works without sound.
- **Accessibility.** Keyboard-operable custom selects (a listbox on desktop, a bottom sheet on phones), focus-trapped dialogs, live regions for seating and chat, 44 px touch targets, and `prefers-reduced-motion` support (guests are seated instantly).

## Services and project layout

The UI talks to typed interfaces in `src/services/contracts.ts`:

```
src/config/appMode.ts       live or mock, fixed at build time
src/services/
  contracts.ts              mock contracts and the server-authoritative ones
  api/                      real adapters: HTTP, SSE, sessions, menu, orders, assistant
  menuService.ts            the backend menu (live) or the simulated one (mock)
  orderService.ts           the simulated kitchen (mock only; refuses in live builds)
  assistantService.ts       predefined chat replies (mock only; refuses in live builds)
  mockRestaurantService.ts  the simulated kitchen (deterministic)
src/features/live/          live controllers: visit/session, cart quotes, order review flow
src/features/assistant/     useAssistantFlow (mock) and useLiveAssistantFlow (live)
src/config/mockConfig.ts    scenarios, delays, mock inventory
src/data/mockResponses.ts   assistant copy and predefined chat replies
src/data/assistantGuide.ts  the 17 "Try asking" examples
src/data/menu.ts            the mock menu (the backend seeds the same dishes)
```

```
src/app/                         pages: /, /menu, /assistant, /experience, /credits
src/features/restaurant-scene/   welcome scene, characters, seating and movement, pathfinding
src/features/kitchen-scene/      kitchen scene of Watch Your Order
src/features/waiter-scene/       waiter scene and table service
src/features/workflow/           AI Workflow view: graph, feed, replay
src/features/live/               live controllers (session, quotes, review, chat)
src/components/                  ui, welcome, menu, cart, assistant, experience, hours, layout
src/store/                       session and preferences stores
public/food/                     800×600 dish photos and 240×240 thumbnails, with CREDITS.md
e2e/, e2e-live/                  mock and live browser journeys
backend/                         FastAPI service (see backend/README.md)
scripts/                         live journey runner, bundle scan, Render build
```
