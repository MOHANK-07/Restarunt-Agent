# Baratie: dine-in ordering frontend

A mobile-first, three-page ordering experience for **Baratie**, a South Indian restaurant:

1. **Welcome** (`/`): an interactive 2D restaurant. Pick one of seven tables and up to four guests; animated guests walk in, find their chairs and sit down.
2. **Menu** (`/menu`): 36 dishes with photos, search, combinable filters, an animated cart and a bottom-sheet / side-panel order summary.
3. **Assistant** (`/assistant`): Aaru, the AI dining assistant, reviews the order, checks with a (simulated) kitchen, handles partial availability, sold-out items, a busy kitchen and errors, then confirms or cancels with animation and sound.

The app has two build modes, fixed at build time by `NEXT_PUBLIC_BARATIE_MODE`:

- **live** (default): menu, cart prices, kitchen review, decisions, confirmation, cancellation, order status, chat with Aaru (recommendations, draft changes, questions) and table service requests come from the FastAPI backend in `backend/` under same-origin `/api`. Nothing is simulated in the browser and nothing falls back to mock data.
- **mock** (`NEXT_PUBLIC_BARATIE_MODE=mock`): a deterministic in-browser kitchen and predefined chat replies, for the Playwright journeys and UI work without a backend.

No payment is involved, and the backend's kitchen stock and timings are simulated demo data.

## Getting started

Requires Node.js 20.9+ (tested with Node 26) and npm.

```bash
npm install
npm run dev:mock     # http://localhost:3000, simulated kitchen, no backend needed
# or, with the backend running on :8000 (see backend/README.md):
BARATIE_API_ORIGIN=http://127.0.0.1:8000 npm run dev
```

Other scripts:

| Command | What it does |
| --- | --- |
| `npm run build` | Production build in live mode (all routes are static; no backend needed to build) |
| `npm run build:mock` | Production build in mock mode |
| `npm start` | Serve the production build |
| `npm test` | Unit tests (Vitest): seating engine, pathfinding, cart maths, filters, store, mock kitchen |
| `npm run typecheck` | TypeScript |
| `npm run lint` | ESLint |
| `npm run test:e2e` | Browser journeys (Playwright) against the mock kitchen: builds, starts one production server, runs the suite, stops the server |
| `npm run test:e2e:live` | Browser journeys against the real backend: one isolated FastAPI, one live build behind its `/api` proxy (see below) |

### Browser journeys

`npm run test:e2e` builds in mock mode and uses your installed Google Chrome (no browser download) with one worker. It serves the app on `127.0.0.1:3100` and stops right away if that port is taken (set `E2E_PORT` to use another). The journeys live in `e2e/`, with shared steps in `e2e/support/journey.ts`.

```bash
npm run test:e2e                                       # build + all journeys
E2E_SKIP_BUILD=1 npx playwright test e2e/menu.spec.ts  # reuse a current mock build (npm run build:mock), one file
npx playwright show-report                             # HTML report of the last run
```

Results go to `test-results/` and `playwright-report/` (both git-ignored). Vitest only picks up `src/**/*.test.ts`, so the two suites stay separate.

### Live browser journeys

`npm run test:e2e:live` runs `e2e-live/*.live.ts` (config `playwright.live.config.ts`) against the real backend. It needs the backend's environment (`cd backend && uv sync`) and Google Chrome, and takes about two minutes. [scripts/e2e-live.mjs](scripts/e2e-live.mjs):

1. picks two free ports on 127.0.0.1 (or `E2E_LIVE_API_PORT` / `E2E_LIVE_PORT`, which must be free);
2. starts one isolated backend ([backend/scripts/e2e_server.py](backend/scripts/e2e_server.py)): settings are explicit with `backend/.env` switched off, the database is in a fresh temporary directory (its path is asserted to be inside it before start-up), provider keys and tracing variables are removed, live AI, semantic search and live weather are off, and any non-loopback connection is refused;
3. builds the app once in live mode into `.next-e2e-live` (your `.next` is untouched; `E2E_LIVE_DIST_DIR=.next-e2e-<name>` picks another directory, for example to leave a preview served from `.next-e2e-live` alone), with `/api` proxied to that backend, and serves it with `next start`; `next-env.d.ts` and `tsconfig.json` are restored afterwards;
4. runs Playwright with one Chrome worker; every test is a new browser context, so a new visit with its own backend session. Playwright is also given the backend's own URL (`E2E_LIVE_API_URL`) for its test-only service clock (below);
5. always stops both servers and deletes the temporary data, also when a step fails or on Ctrl+C.

```bash
npm run test:e2e:live                                  # build + all live journeys
npm run test:e2e:live -- e2e-live/orders.live.ts       # one file (Playwright arguments pass through)
npx playwright show-report playwright-report/live      # HTML report of the last live run
E2E_LIVE_DIST_DIR=.next-e2e-hours npm run test:e2e:live -- hours.live.ts mobile-hours.live.ts   # service hours only
```

Service hours never depend on the machine's clock in these journeys. The isolated backend's service hours run on a test clock (`PUT /__e2e/service-clock` on the backend's own port, outside `/api`, so the app's proxy never forwards it). It starts on an all-day schedule, so the journeys written before service hours behave the same at any time of day. `e2e-live/hours.live.ts` and `e2e-live/mobile-hours.live.ts` set Baratie's real schedule and fixed restaurant times (`e2e-live/support/hours.ts`), and put the all-day schedule back after each test. A test-only `day_only` schedule (no overnight hours) covers the closed kitchen. They cover the tab icon (in `<head>` only), the overnight demo hours (10:30 PM to 7:00 AM, the night menu: an order placed at 11:30 PM, one reviewed at 10:29 PM and confirmed after 10:30 PM, overnight chat), no sound control in any header, the current menu and IST time, browsing the four menus (also after closing), a service boundary passing while the page is open (the boundary refresh, a return to the page), the cart blocking review until an off-hours dish is removed, chat with off-hours dishes, a later meal's menu, a confirmation refused across a boundary, time questions, history and specials, and the phone layout.

The journeys use the real endpoints and the seeded demo kitchen (idli partly ready, medu vada sold out). Network faults are injected per test with `page.route` on real requests: a confirmation the server placed whose answer is dropped, a review stream cut before its result, a slow first start, a failing menu or price check. An ended session is produced for real (the session is reset from "another tab" and the browser keeps its old cookie). Not covered here: a backend restart (one backend serves the whole run; the backend suite covers restarts) and real AI answers (the AI model is off, so the assistant answers with its rules).

### Backend

The FastAPI service lives in `backend/`; see [backend/README.md](backend/README.md) to run and test it. Live builds talk to it through typed adapters in `src/services/api/` and the live controllers in `src/features/live/` (visit and session, cart quotes, the order review flow).

The browser only calls the same origin under `/api`, so no API URL is built into the bundle. To proxy `/api/*` to a local backend during `npm run dev` or `npm start`, set `BARATIE_API_ORIGIN=http://127.0.0.1:8000` (server-side only; see `.env.example`). The proxy waits up to 100 s, so a backend cold start (the browser waits up to 90 s) is not cut off. A static export cannot proxy, so there the host must serve `/api/*` from the backend on the same origin.

In live mode:

- The backend session (an HttpOnly cookie) starts once a table is chosen and follows the latest table and guests. After it times out, a banner offers **Continue my visit**; the table, guests, dishes and notes are kept, and everything tied to the old session (review, confirmation key, placed order, sold-out marks) is cleared.
- Cart totals are the server's quote for exactly the current cart; **Review with AI Assistant** waits for it.
- The review streams the kitchen's steps, then asks the server's open questions one at a time (serve split or together, reduce, replace or remove, accept a longer wait). Every answer names the review version; the cart and note follow the server's review.
- **Confirm Order** sends one idempotency key per review version, stored before sending, so retrying after a lost answer or a reload never orders twice. `/orders/confirm` is only ever sent for the guest's own tap on Confirm Order. Confirmation and cancellation are only shown with the server's answer. When a cancel finds the review gone (a backend restart loses open reviews), the read-only lookup `GET /api/orders/reviews/{id}` decides: a stored order is shown as placed, "Cancelled" needs a final state without an order, and anything uncertain keeps the order as it is.
- **Edit order** closes the review on the server (its `edit` decision), so a confirmation whose answer was lost can never place the old version later. Before an edited order is reviewed, such a confirmation is settled first (by that decision, or by the lookup when the review is already gone): if it went through, the placed order is shown and the new dishes are offered as a new order; if it cannot be settled, the new review waits.
- **Ask Aaru** (menu header, also with an empty order) opens the chat without reviewing anything. Before every chat turn the server's draft is made the cart and note (`PUT /api/assistant/draft`), so the assistant works on the order the guest sees. A turn's new draft replaces the dishes only if they did not change while it was answered; the kitchen note is never changed from chat. Suggestions and recommended choices are sent as explicit actions; nothing is ordered from the chat. An unanswered turn can be retried with its request key (also after a reload), so its effect is applied once, and only in the session it was sent in: a turn of an ended visit is dropped, never replayed or synced into a new session, and a late answer from an old session is ignored.
- **Service** buttons (water, tissues, cleaning, cutlery, bill) record a simulated request for the table: no staff member is notified.

## Offline evaluation

The assistant is evaluated offline against 53 hand-written restaurant questions (`backend/evaluation/`, details and every rule in [backend/evaluation/README.md](backend/evaluation/README.md)). Read the numbers with these limits in mind:

- **AI-only labels.** The questions, reference answers and labels were written by an AI assistant and reviewed by another AI (Helium). No person has reviewed them.
- **Small sample.** 53 cases; 22 retrieval positives and 11 negatives. One case more or less moves a rate by 2 to 9 points.
- **Model off.** No generative model was called. Routing ran on the deterministic rules, and knowledge answers were quoted, not generated. A bounded live generation command exists but has not been run.
- **Fixes after evaluation.** Two dietary defects the routing run found were fixed afterwards (below), so the post-fix routing numbers are not an unseen test for those two cases.
- **Local timing.** Latencies are one machine's CPU time for the retrieval call, with cached query vectors; they are not production latency.

**Retrieval** (K = 4, the same corpus, index, 33 questions and cached Gemini query vectors for every method; `retrieval_restaurant_eval_v2_k4.json`):

| Method | Precision@4 | Recall@4 | MRR | Hit rate | Median latency | Negatives with no unrelated chunk |
| --- | --- | --- | --- | --- | --- | --- |
| Semantic | 0.295 | 0.909 | 0.924 | 1.000 | 0.09 ms | 1 / 11 |
| Hybrid BM25 + semantic (RRF) | 0.307 | 0.909 | 0.879 | 0.955 | 0.09 ms | 1 / 11 |
| Adaptive | 0.261 | 0.773 | 0.788 | 0.864 | 0.48 ms | 10 / 11 |

Precision@4 divides by 4 even when fewer chunks come back. The adaptive pipeline returns fewer: of what it returned, 0.779 was relevant (20 cases), and it returned nothing for 2 positives. The baselines always return 4 chunks, so they rarely leave a negative clean. The adaptive retrieval decision matched the accepted one for 22 of 22 positives and 5 of 11 negatives. In 4 cases (unsup-01, unsup-03, avail-02, weather-04) its corrective retry ran by keyword only, because the corrected text was not one of the cached questions.

**Routing and constraints** (all 53 cases through the real orchestration, one fresh session each, model off; `routing_restaurant_eval_v2.json`):

| Measure | Result |
| --- | --- |
| Intent | 44 / 53 (0.830) |
| Tool selection (exact set) | 45 / 53 (0.849) |
| Outcome | 41 / 53 (0.774) |
| Constraints | 112 / 132 (0.849) |
| Task completion (proxy: every check passes) | 35 / 53 (0.660) |
| Provider calls | 0 |

All side-effect checks passed (no unexpected order, draft change or service request in 21 cases), as did every budget, time and allergen-notice check.

**Fixed after evaluation.** The first routing run found two dietary defects, fixed afterwards in the product with general rules: a vegan guest asking "What can I eat here?" was offered Chicken Biryani, and a guest allergic to cashews saw Payasam (its description names cashew) listed among the desserts. Diets Baratie does not verify now block suggestions for the whole message, and menu listings leave out dishes naming a stated allergen and say so. The labels, scoring and retrieval results were not changed; the numbers above are from after the fixes (the pre-fix report is kept in `backend/evaluation/reports/`, and only those two cases changed: tool selection 44 → 45, constraints 108 → 111, task completion unchanged at 35). A follow-up keeps a diet the guest states for the rest of the visit and acknowledges it, with a staff referral; that acknowledgement made one more text check pass (ingr-02), so constraints are now 112. Since the fixes followed the evaluation, these two cases are no longer an unseen test. The weakest area is availability questions phrased as questions about quantity or a cart ("How long would six idlis take?"): three of five went to the knowledge base, which abstained. Five messages the rules could not place would have gone to the model with live calls on; with the model off they kept the rules' own plan, which gave two knowledge answers and three abstentions (one of them for "Hi there!").

```bash
cd backend
uv run python -m evaluation.retrieval_eval        # needs the query cache (one explicit Gemini request to build)
uv run python -m evaluation.routing_eval          # offline, about 5 s
uv run python -m evaluation.generation_eval       # dry run; --live sends bounded model calls
```

## Trying the kitchen scenarios (mock mode)

In mock builds the simulated kitchen outcome is deterministic and configurable:

| Scenario | How to get it |
| --- | --- |
| `auto` (default) | Inventory rules in `src/config/mockConfig.ts`: more than 5 idlis gives a partial-availability choice, Mutton Biryani is sold out, 12+ servings makes the kitchen busy |
| `available` · `partial` · `sold_out` · `busy` · `error` | Add `?kitchen=<scenario>` to any URL (remembered for the tab), use the dashed **Mock** pill on the assistant page in `npm run dev`, or set `NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO` (see `.env.example`) |

The `error` scenario fails the first check of each order, so **Retry** succeeds.

## Tech

Next.js 16 (App Router, Turbopack), React 19.3, TypeScript, Tailwind CSS 4, Motion for React, Zustand, Lucide icons, Web Audio API, Vitest, Playwright.

- **Restaurant scene**: hand-built SVG furniture and articulated characters (front, back and side views) in a 1000×900 logical coordinate space, scaled to fit. A single `requestAnimationFrame` loop writes transforms straight to the DOM (no React render per frame) and sleeps when nobody moves. Walking uses A* on an occupancy grid with string-pulling and corner rounding, so guests never cross tables or walls. Depth is sorted by floor position.
- **State**: one Zustand store persisted to `sessionStorage` (refresh-safe, cleared with the tab; live and mock builds use separate keys). Only the sound preference uses `localStorage`. In mock builds totals are derived from cart quantities and menu prices; in live builds they come from the server. Any change to the table, guests or dishes invalidates the kitchen review, so an old answer is never shown for a new order.
- **Sound**: short original tones synthesised with Web Audio, started from a user gesture, with an on/off toggle. Visual feedback works without sound.
- **Accessibility**: keyboard-operable custom selects (listbox on desktop, bottom sheet on phones), focus-trapped dialogs, live regions for seating and chat, 44px touch targets, and `prefers-reduced-motion` support (guests are seated instantly).

## Services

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
src/data/menu.ts            the mock menu (the backend seeds the same dishes)
```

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
