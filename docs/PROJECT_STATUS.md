# Baratie: project status

## Current phase
- Phase 13 approved for local production readiness. One FastAPI worker serves the Next.js static export and API. Helium reproduced the locked build, passed 55 browser and 48 backend tests, and scanned 140 client files with no canary leaks. At 0.1 CPU and 512 MiB locally, readiness took 14.46 s and peak smoke-test RSS was 131.9 MiB. Opus measured 149 MiB across 48 visits. Live AI and tracing default off, weather scripted. Static Back/Forward resets the Watch Your Order tab to Kitchen but preserves the visit.
- Phase 14 approved. Independent QA checked 76 links, nine screenshots, four diagrams and the evaluation results. Repository public. [Render Free demo](https://baratie-04pe.onrender.com/) live at app commit 0e715b5. Verified HTTPS pages, readiness, secure cookie, menu, quote, policy chat and review SSE result. Auto-deploy off. Proxy hop count, stream timing and idle wake time remain unverified.
- Restaurant policies approved locally. General questions return a cited overview. Specific answers cover assistance animals, outside food, food quality, privacy, social media and staff discipline. Gemini index refreshed and validated (119 sections). Opus passed 1,708 backend tests. Helium passed 174 focused tests and 16 offline chat probes, including all six fixes. A peanut allergy response still cites an unrelated gluten section. Deployment remains paused.
- Guide entrance approved locally. On first entry to chat or order review each visit, the guide waits for the page transition to finish and opens once. Reloads and table changes keep it dismissed. Helium passed 13 mock and 6 local API browser tests in Chrome. Mobile animation was checked on the mock build.
- Assistant guide approved locally. The first seated visit to order review opens 17 editable examples. The header button reopens the guide. Selecting a question never sends it. Live weather enabled for the local preview. Verified an Open-Meteo reading, cached recommendations and a named-weather request without a lookup through the browser. Helium passed 28 offline weather checks, including mock mobile coverage. Deployment remains paused.
- Overnight preview approved locally on 2027-01-01. All visitors can order around the clock. Overnight (10:30 PM to 7 AM IST) uses the night menu. Header sound controls removed, sound effects unchanged. Helium passed 114 backend, 16 frontend and 13 browser tests. The refreshed index passed validation with 115 knowledge sections.
- Earlier preview update added the tab-only favicon, fictional Madurai history, house specials and server-side Asia/Kolkata meal schedule. Helium passed 777 tests plus boundary probes. The v2 evaluation remains a frozen pre-schedule baseline. Deployment paused for user review.
- Phase 12 preview reviewed by the user. Helium passed 1,440 backend, 327 frontend, 21 mock browser and 32 local API browser tests. 46 scenarios fully verified, 9 partial (6, 7, 22, 25, 26, 27, 29, 30, 49). Model-off chat gaps remain. The production Next build passed. Phase 13 verified static hosting locally. Bundle scan found no leaks in 148 files. Backend alone peaked at 147.4 MiB with 48 sessions and AI off. Deployment was paused for review at this stage.
- Phase 11 approved by Astra. Helium reproduced both offline reports, verified dietary fixes and passed 77 tests plus 7 final probes. Old suggestions are rejected after new diet or allergy restrictions. AI-only reviewed v2 dataset, model off, 45/53 exact tool sets, 112/132 constraints, 35/53 complete by proxy. 18 cases missed at least one target, including availability, weather and combo requests. See backend/evaluation/reports. Live generation quality unmeasured. Corrections and some numbered selections can still be misread.
- Phase 10 approved by Astra after Helium passed 139 retests. Live and recorded workflow views, bounded history and optional tracing verified. Both 250-run overflow probes held at 200 browser runs. SDK cleanup passed forced garbage collection. Server history is memory-only. External exports were tested with mock transport only.
- Phase 9 approved by Astra. Helium passed 289 checks (274 unit, 8 mock browser, 7 isolated API browser). Kitchen and waiter simulations, replay and five services verified. Minor polish pending: queued notice can outlast the queue. Service retry keys are in memory only, with server deduplication for 60 seconds. The kitchen draws up to six plates and the waiter shows up to four dishes. Reload retains service history but resets the scene.
- Phase 8 approved by Astra. Helium passed 246 checks (208 unit, 12 backend, 13 mock browser, 13 isolated browser against FastAPI with external models off). Live API is the default. Busy continuation and changed-cart session retry lack dedicated live browser cases. Draft sync uses the sending tab’s cart, which can overwrite another tab’s edits.
- Phase 0 (inspection and planning): complete 2026-12-30.
- Phase 0.5 (frontend regression protection: permanent Playwright suite): approved by Astra on 2026-12-30 after independent QA by Helium.
- Phase 1 approved by Astra. Helium passed 64 backend tests, 10 independent probes and 3 tooling checks. Verified restart and recovery after loss of the stopped database. Live file removal can leave pooled connections reading the old inode until restart.
- Phase 2 approved by Astra. Helium passed 225 backend tests (0 skipped), 8 live probes, lint and formatting. Confirmed all 36 dishes match, session isolation and capacity hold, and exception logging is redacted. Live database removal returns readiness 503 and requires restart.
- Phase 3 approved by Astra. Helium passed 127 focused tests and 9 independent probes. Opus reported 324 backend passes. Kitchen review and transaction services. More than three fresh dishes adds a simulated 10-minute queue penalty. Phase 7 binds the reviewed order to the stock transaction.
- Phase 4 approved by Astra. Helium passed 190 focused tests, then 19 targeted tests and 28 independent probes after fixing structured output and nested tool argument validation. Routing, fallback and usage guards verified with mocks.
- Phase 5 approved by Astra. Helium passed 221 targeted retests and verified all six defects fixed. Live Gemini index (103 chunks, 768 dimensions) and hybrid pet-policy retest passed. Safety and policy answers quote source sections. Heuristic relevance and grounding can reject valid paraphrases. Calibrate in Phase 11.
- Phase 6 approved by Astra. Helium passed 137 focused retests, verified all four draft fixes and both quota fallbacks with mock HTTP. Unfocused “add 2 more” may give irrelevant advice without changing the draft. Model routing and live weather remain mock-tested.
- QA isolation incident: scratch probes wrote to ignored backend/data/baratie.sqlite3. Preserved file. Always assert Settings(_env_file=None, database_path=...) resolves inside a new temp directory before test startup.
- Phase 7 approved by Astra. Full backend suite passed (1,147 tests). Helium passed 239 focused tests, then 13 targeted retests after the expired-review replay fix. JSON and SSE retries at 15 minutes returned 410 before streaming, with no stock or draft changes. Retrying again starts a new review. Confirmation is explicit, atomic and idempotent.
- Schema v9 (adds active-visit dietary restrictions). Confirmed orders persist in SQLite. Open reviews live in memory for 15 minutes and require a fresh review after restart. Session preferences, drafts and simulated service requests persist in SQLite. Conversation checkpoints are in memory. Cookie baratie_session authenticates visitors, public sessionId does not. Idle timeout 30 min, 50 active sessions by default. GET /api/menu and POST /api/cart/quote use integer paise, serving quantities 1–20 and explicit stock pieces. The live adapter converts paise and ISO timestamps for display, reuses the session and streams POST reviews with fetch.
- Backend: Python 3.12/uv, FastAPI, SQLite via SQLAlchemy. GET /api/health checks liveness, GET /api/ready checks DB readiness. Errors use camelCase requestId matching X-Request-ID. See backend/README.md.
- Phase 7 pushed to private origin/main at 7b611a7. Paid services remain out of scope.
- Sequence: 2 sessions/menu → 3 kitchen → 4 providers → 5 retrieval → 6 LangGraph → 7 human decisions/orders → 8 live UI integration → 9 restaurant experience → 10 workflow visualization → 11 evaluation → 12 end-to-end QA → 13 Render preparation → 14 documentation.
- Target: one Uvicorn worker, same-origin static export. [Render Free](https://render.com/docs/compute-plans) has 512 MB and 0.1 CPU. [Ephemeral storage](https://render.com/docs/free) requires automatic recovery after spin-down or restart. Local resource checks passed. The public deployment passed an HTTPS smoke test.
- Lead: a dedicated top-level Codex Astra thread (user approved Option A on 2026-12-30). The original Kiro Opus thread stopped working.

## Agent setup (verified with T3 `orchestrator_capabilities`, 2026-12-30)
| Role | Provider instance | Model id | Setting |
| --- | --- | --- | --- |
| Lead (Astra) | `codex` | `gpt-6.3-astra` | `reasoningEffort: medium` (default is low, set explicitly) |
| Implementation (Opus) | `kiro` | `claude-opus-5.5` | `reasoningEffort: xhigh` (default is medium) |
| QA (Helium) | `antigravity` | `gemini-helium` | `thought_level: medium` (default is high) |

- Cross-provider delegation is supported for `codex`, `kiro` and `antigravity`. Children use the shared checkout by default.
- Reuse sessions: create each child once with `delegate_task`, then continue it with `t3_thread_send`; use `freshContext: true` to drop old context.
- No read-only runtime mode exists. "QA does not edit code" and "no commit/push" are rules only; the lead checks `git status`/`git diff` after each step.
- Both configured providers completed Phase 0.5 tasks.

## Approved architecture (existing frontend)
- Next.js 16 App Router (Turbopack, `cacheComponents: true`), React 19.3, TypeScript, Tailwind 4, Motion, Zustand, Vitest. All routes are static.
- `cacheComponents` keeps visited pages mounted but hidden (React Activity). Pending/loading UI must use `useTransition`, not a boolean flag.
- Session state: Zustand store in `sessionStorage`; only the sound preference uses `localStorage`.
- Pages: `/` seating scene, `/menu`, `/assistant`, `/credits`. Food photos are in `public/food/` and need attribution (`src/data/foodImageCredits.json`).

## Integration contract (frontend ↔ backend)
- The UI depends only on `src/services/contracts.ts`:
  - `MenuService.getMenu()`
  - `OrderService.reviewOrder(order) → AsyncIterable<ReviewEvent>` (steps, then one `result`; SSE-ready), `checkFoodAvailability`, `confirmOrder`, `cancelDraftOrder`, `getOrderStatus`
  - `AssistantService.sendAssistantMessage(message, context)`
- Swap points: `src/services/{menu,order,assistant}Service.ts`. Mock: `src/services/mockRestaurantService.ts`; config in `src/config/mockConfig.ts`.
- Types: `src/types/{order,menu,assistant,restaurant}.ts`. `KitchenReviewResult` outcomes: `available | partial | sold_out | busy | error`.

## Frontend integration baseline before Phase 1
1. Table and guest choice is client-only. Visitors may share a table number. Isolate inventory and orders by demo session, with no occupancy tracking.
2. Customer decisions (serve split/together, replace, remove, continue when busy) are resolved in the client (`src/features/assistant/useAssistantFlow.ts`). The contract has no decision endpoint.
3. `confirmOrder` sends client-side `estimatedMinutes`/`servingNote`, and totals are computed client-side. The server must be authoritative.
4. The menu is static (`src/data/menu.ts`), but `getMenu()` is already async.
5. Order IDs come from the mock. There is no dining-session id, API base URL or HTTP client.
6. Order status is polled every 15 s.

## Environment
- Python 3.14 system (no pip); `uv` 0.13 with Python 3.12 available. No Docker, PostgreSQL, Redis or sqlite3 CLI (Python's `sqlite3` module works).
- 6.9 GB RAM; two out-of-memory kills on 2026-12-29. Run agents, servers and browser tests one at a time.

## Frontend baseline (2026-12-30, Phase 0.5 working tree)
- Helium independently passed 46/46 Vitest tests and 13/13 Playwright journeys in one full run. Production build passed and the server stopped. Opus also passed TypeScript and ESLint.
- Run `npm test` and `npm run test:e2e` separately. The second uses installed Chrome, one worker, and one local production server. See README for options.
- Coverage includes seating changes, menu filters, cart totals, kitchen outcomes and retry, confirmation, cancellation, Back navigation and spinner reset. 12 desktop journeys and one 360×740 mobile emulation use reduced motion and local mocks.
- Frontend and mock contracts unchanged. Minor follow-ups from Opus include partial-order grammar, the Veg chip accessible name and nested mobile table buttons.

## Configuration and external verification
- Created ignored owner-only backend/.env for manual configuration. Do not inspect its contents. User confirmed free-tier access. Cerebras and Gemini live text smoke tests passed. Live inference defaults off. Optional LangSmith previously returned HTTP 403. Export is disabled by default and live delivery remains unverified.
- Approved database: temporary SQLite via SQLAlchemy, versioned seeds, server-authoritative prices in integer paise.
