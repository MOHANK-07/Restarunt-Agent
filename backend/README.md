# Baratie backend

FastAPI service for the Baratie ordering app. It serves the menu with authoritative prices, isolated demo sessions with their own simulated kitchen stock, and server-side cart quotes. An internal kitchen engine reviews availability and waiting times and deducts stock exactly once per confirmation. An internal AI layer has REST adapters for Cerebras and Gemini, cost-aware routing and usage protection, an internal knowledge retrieval service answers restaurant questions with citations, and a LangGraph workflow behind `POST /api/assistant/message` routes each customer turn to them, recommends dishes from the session's kitchen, keeps an editable draft order, records simulated table service requests, uses weather when asked and keeps short-term session memory. Live provider calls are off by default; a model is only asked to route a message the rules cannot place. Order review pauses at a genuine LangGraph interrupt for the guest's explicit decisions, and confirmation deducts stock and stores the order atomically, exactly once (`/api/orders`). The frontend does not call this service yet.

## Run locally

Requires [uv](https://docs.astral.sh/uv/), which also provides Python 3.12.

```bash
cd backend
uv sync                 # create .venv from uv.lock
uv run python -m app    # one Uvicorn worker on http://127.0.0.1:8000
```

Interactive docs are at `/api/docs` (schema at `/api/openapi.json`).

## API

JSON field names are camelCase to match the frontend types. Money is integer paise (₹30 = `3000`). Quantities are servings (menu units such as "Plate of 2") unless a field says pieces (the stock unit, such as one idli).

| Endpoint | Session | What it does |
| --- | --- | --- |
| `GET /api/health` | no | Liveness: `{"status":"ok"}` while the process serves requests |
| `GET /api/ready` | no | Readiness: 200 when the database answers a query, 503 otherwise |
| `GET /api/menu` | no | All 36 dishes in menu order, with `pricePaise` |
| `POST /api/cart/quote` | no | Prices dishes and serving counts; read-only |
| `POST /api/sessions` | sets it | Starts a session (201); ends one the caller already holds |
| `GET /api/sessions/current` | yes | The caller's session |
| `PATCH /api/sessions/current` | yes | Changes `tableId` and/or `guestCount` |
| `POST /api/sessions/reset` | yes | Replaces the session: new cookie, fresh stock, same seating |
| `GET /api/sessions/current/inventory` | yes | The caller's simulated kitchen stock, in pieces |
| `POST /api/assistant/message` | yes | One assistant turn: a typed message or an explicit action (below) |
| `GET /api/assistant/draft` | yes | The caller's draft order, priced from the menu; never ordered by itself |
| `POST /api/services/request` | yes | A simulated water, tissues, cleaning, cutlery or bill request for the session's table |
| `POST /api/orders/review` | yes | Syncs the order into the draft, reviews it and waits for the guest; JSON or SSE |
| `POST /api/orders/decision` | yes | Answers one open question: serve split or together, reduce, replace, remove, continue, edit |
| `POST /api/orders/confirm` | yes | Places the reviewed version: the only stock deduction, once per review |
| `POST /api/orders/cancel` | yes | Cancels the review; never touches stock |
| `GET /api/orders/{orderId}` | yes | A placed order and its simulated kitchen stage |

### Menu

`GET /api/menu` returns `{"catalogVersion", "currency": "INR", "items": [...]}`. Each item has the frontend `FoodItem` fields (`id`, `name`, `description`, `category`, `foodType`, `image`, `thumbnail`, `preparationTime`, `servingUnit`, `piecesPerServing`, `pieceName`, `isBestSeller`, `isAvailable`, `tags`, `spiceLevel`), except that `price` in rupees is `pricePaise`. `catalogVersion` is a hash of the menu data and changes whenever a price or field changes. The catalog is shared and read-only; no ingredient or allergen data is published because none has been verified.

### Cart quote

```http
POST /api/cart/quote
{"items": [{"foodId": "idli", "quantity": 3}]}
```

```json
{
  "catalogVersion": "d1782108297f45dc", "currency": "INR",
  "lines": [{ "foodId": "idli", "name": "Idli", "thumbnail": "/food/thumb/idli.webp", "foodType": "veg",
              "servingUnit": "Plate of 2", "piecesPerServing": 2, "pieceName": {"one": "idli", "many": "idlis"},
              "quantity": 3, "pieces": 6, "unitPricePaise": 3000, "subtotalPaise": 9000 }],
  "totalServings": 3, "totalPaise": 9000
}
```

- `items`: 1 to 36 lines, each dish at most once. `foodId` must be on the menu. `quantity` is a JSON integer from 1 to 20 (the frontend's cart limit); `3.0`, `"3"` and `true` are rejected.
- Any other field, such as `price`, `subtotal`, `total` or `estimatedMinutes`, is rejected with 422. Prices only ever come from the database.
- Unknown dishes get 422 with `type: "unknown_menu_item"` at `["body", "items", <index>, "foodId"]`. Submitted values are never echoed.

### Sessions

Each visitor gets an isolated session with its own copy of the kitchen stock. Any number of sessions may choose the same table; there is no occupancy.

- **Cookie.** `POST /api/sessions` and `POST /api/sessions/reset` set `baratie_session`: a random 256-bit token, `HttpOnly`, `SameSite=Lax`, `Path=/api`, and `Secure` when `BARATIE_ENVIRONMENT=production`. It has no `Max-Age`, so the browser drops it when closed. The token is never in a response body, URL or log, and only its SHA-256 hash is stored. Session data is only reachable through the cookie; no route takes a session ID. Use `fetch(..., { credentials: "include" })` from the browser. Session responses are `Cache-Control: no-store`.
- **Body.** `POST /api/sessions` takes an optional `{"tableId": "T1"…"T7" | null, "guestCount": 1…4}` (defaults `null` and `1`, as in the frontend store). `PATCH /api/sessions/current` takes either field or both; `"tableId": null` clears the table.
- **Response.** `{"sessionId", "tableId", "guestCount", "createdAt", "lastActiveAt", "expiresAt", "idleTimeoutMinutes"}`. `sessionId` is public and grants nothing. Times are UTC ISO 8601.
- **Expiry.** A session ends `BARATIE_SESSION_IDLE_TIMEOUT_MINUTES` (30) after its last request; every session request extends it. Expired sessions and their stock are deleted when touched and by a cleanup task every 60 seconds.
- **Limit.** At most `BARATIE_MAX_ACTIVE_DEMO_SESSIONS` (50) sessions are active. Beyond that `POST /api/sessions` returns 503 `session_limit_reached` with `Retry-After` (seconds until the oldest session expires). Replacing or resetting your own session always works.
- **Recovery.** A cookie whose session expired, was reset, or was lost with the database gets 401 `session_expired`, and the response deletes the cookie. A request without a cookie gets 401 `session_required`. Either way, call `POST /api/sessions` again.

The inventory response is `{"simulated": true, "items": [...]}` with, per dish, `readyPieces`, `makeablePieces`, `batchPieces`, `batchMinutes`, `minPrepMinutes`, `queueDelayMinutes`, `availability` (`available` or `temporarily_unavailable`), `piecesPerServing` and `pieceName`. A dish is sold out when ready plus makeable is less than one serving. The starting values and their meaning are documented in `app/seed/kitchen.py`; the rules that use them are below.

### Assistant

```http
POST /api/assistant/message
{"requestKey": "c0ffee-0001-request", "message": "I have ₹300 and only 15 minutes. Suggest something spicy and non-vegetarian.",
 "cart": [{"foodId": "idli", "quantity": 2}]}
```

- **Request.** `requestKey` (16 to 128 of `A-Z a-z 0-9 . _ : -`, new for every request), exactly one of `message` (up to `BARATIE_MAX_CUSTOMER_MESSAGE_LENGTH` characters) or `action`, and an optional `cart` (the client's cart, for context only). Actions, by `type`: `check_availability` (`items`: `foodId`, `quantity`), `browse_menu`, `recommend` (`courses`, `foodType`, `spice`, `maxPricePaise`, `priceInclusive`, `maxMinutes`, `timeInclusive`, `quick`, `weather`), `set_constraints` (`allergies`, `foodType`, `spice`), `select_choice` (`recommendationId`, `choiceId`), `add_to_draft` (`items`), `update_draft_item` (`foodId`, `quantity`), `remove_from_draft` (`foodId`), `clear_draft`, `service_request` (`request`), `order_status` (optional `orderId`: reads the session's orders and open review), and `place_order`, `modify_order` (answered with where to do it; nothing is ordered or changed from the chat). Unknown fields, unknown dishes and non-integer quantities are 422.
- **Actions** never call a model, never pass through usage protection and never cost an AI message. **Messages** go through `UsageGuard` first (below).
- **Response.** `requestKey`, `turnId`, `replayed`, `status` (`completed`, `partial`, `needs_clarification`, `rejected`, `not_supported`, `failed`), `intent` and `intents`, `route` (`action`, `rules` or `model`), `reply` (`text`, `citations`), `operations` (each operation's outcome), `recommendation` (`recommendationId`, `basis: "one_serving_each"`, `choices` with `choiceId`, `kind`, `lines`, `totalPaise`, `estimatedMinutes`, `outcome`, `reasons`), `draft` when it changed (`revision`, `lines`, `totalServings`, `totalPaise`, `specialInstructions`, and `reviewed`: true only while an open order review shows exactly this revision), `serviceRequests` recorded this turn, `orderStatus` for a status question or action (`orders` with `orderId`, `stage`, `minutesRemaining`, `estimatedMinutes`, `placedAt`, `totalServings`, `totalPaise`; `pendingReview` with `reviewId`, `version`, `status`, `totalPaise`; `unknownOrder`; `simulated: true`), `suggestedActions` (`label` and an `action` the client can send as is to confirm; nothing ran) and `execution`: the steps that actually ran (`node`, `tool` or `model`, status, milliseconds, a detail without customer text), `toolCalls`, `modelCalls`, `providerCalls`, `elapsedMs` and `ai` (`available`, and `reason` when not: `session_messages`, `daily_calls`, `disabled`, `not_configured`, `cooling_down`).
- **Replays.** A message's completed response is stored (at most 16 KiB; execution steps, then most of the reply text are dropped from a larger one) and returned with `replayed: true` for the same `requestKey`, message and cart. The same key with another message or cart is 409 `ai_request_key_conflict`. Draft changes and service requests from actions are replay-safe by the key as well.
- **Errors.** 401 `session_required`/`session_expired`; 409 `turn_in_progress` (one turn per session at a time), `ai_request_in_progress`, `ai_request_key_conflict`, `ai_request_failed`; 422 validation and `ai_message_invalid`; 429 `ai_rate_limited` and 503 `ai_busy`, both with `Retry-After`.

### Draft order

`GET /api/assistant/draft` returns the session's draft. It changes only through explicit actions and explicit messages ("add 2 idli", "change the idli to 3", "remove the masala dosa", "clear my draft", "I'll take the second one"), never from a model's choice. A message changes the draft only when it positively asks for it: an imperative ("please add idli"), a request to the assistant ("can you remove the tea?"), a stated choice ("I'd like 2 idli", "I want to remove the tea") or "can I get ...". Negated requests ("don't remove the idli", "do not update idli to 4") change nothing and say so; questions and advice ("should I add idli?", "can I remove it?", "what if I add 2 idli?", "add idli?") change nothing and offer the change as a suggested action to confirm. Quantities are read with signs and decimal points intact: anything but a whole number of servings from 1 to 20 (0, -2, 1.5, 21, 100, "twenty one", "half") refuses every draft change of the message (`rejected`), never clamped or defaulted; a number that cannot be tied to one dish, a vague one ("a few"), pieces instead of servings, "remove 2 idli" and two kinds of change in one sentence get a question. Without a number, an addition is one serving. Prices are quoted from the catalog on every read; a dish is 1 to 20 servings and a draft holds at most 36 dishes; a change that breaks a rule changes nothing and is reported as `rejected`. `select_choice` takes one serving of each dish of a choice of the session's own latest recommendation; a choice of an older recommendation, of another session or from before a restart selects nothing (`rejected`, "no longer current"). Stock is not checked, reserved or deducted, and nothing is ordered here: the order review (see [Orders](#orders)) replaces the draft with the order the guest submits, and any later change, from the chat or a review decision, gives a new revision that invalidates an open review (`reviewed` turns false). The response also holds the guest's `specialInstructions`.

### Service requests

```http
POST /api/services/request
{"requestKey": "c0ffee-0002-request", "request": "water"}
```

`request` is `water`, `tissues`, `cleaning`, `cutlery` or `bill`. The request is recorded for the session's table (the client never names a table): 201 with `{"requestId", "kind", "tableId", "status": "requested", "simulated": true, "createdAt", "replayed", "alreadyRequested"}`. Simulated: no staff member is notified. The same `requestKey` again returns the stored record (200, `replayed`); the same key for another service is 409 `service_request_conflict`; the same service again within `BARATIE_SERVICE_REQUEST_REPEAT_SECONDS` (60) returns the open request (200, `alreadyRequested`); without a table it is 409 `table_required`; beyond `BARATIE_MAX_SERVICE_REQUESTS_PER_SESSION` (20) it is 429 `service_request_limit`. Buttons never cost an AI message. Explicit chat requests ("Could you bring some tissues please?") are recorded the same way, with `source: assistant`; negated ("no water, thanks"), deferred ("the bill later") and questions ("is water free?") record nothing.

## Kitchen engine

Internal Python services; no route exposes them directly. The order routes (`/api/orders`) review and deduct through them, and the assistant's availability, menu and kitchen tools read through them. `app/kitchen.py` holds the pure rules (no database, clock, randomness or LLM), and its docstring is the authoritative statement of them. `app/kitchen_service.py` runs them on the caller's own session. A language model never computes quantities or times and never changes stock.

- **`KitchenService.review(token, lines)`** prices the cart with `quote_cart` and reviews every line against the session's current stock. It only reads. Previews, abandoned reviews and cancelled drafts change nothing, and nothing is reserved, so nothing has to expire or be released. Each call reads current stock, so after the customer changes the order, the next review reflects the change.
- **Line status**, checked in this order: `temporarily_unavailable` (paused, or hidden from the menu), `sold_out` (less than one serving left), `insufficient` (more pieces than ready plus makeable), `available` (all ready, or none ready and all cookable), `partially_ready` (some ready, the rest cookable). Each line reports the requested pieces, the session's ready and makeable pieces, the shortage (pieces not ready), the uncovered pieces (pieces that cannot be supplied at all), the most servings possible, and the plan: pieces from ready stock, pieces cooked fresh, batches and minutes.
- **Choices** are typed values. A `partially_ready` line offers `split` (ready pieces now, the rest later, with both times) and `together`. An `insufficient` line offers `reduce` (to the most servings possible), `replace` and `remove`. A sold-out or paused line offers `replace` and `remove`. At order level, a busy kitchen offers `continue`, and any order that needs a decision offers `edit`.
- **Order outcome**, most urgent first: `unavailable` > `partial` > `busy` > `available`. Phase 8 maps `unavailable` to the frontend's `sold_out`; the other outcomes have the same names there.
- **Replacements** are dishes not already in the order that can serve the same number of servings now. A vegetarian dish is only replaced by a vegetarian one. Ranking: same category, same food type, more shared catalog tags, closer price, closer spice level, then menu order; at most 3. Each replacement reports its status, its minutes, and the catalog tags it shares with the original. No ingredient is assumed.

### Waiting time

Whole minutes. The estimates are informational: nothing waits for them, and no timer or background job runs.

| Case | Rule |
| --- | --- |
| Ready pieces | `min_prep_minutes` (plating). No queue. |
| Fresh pieces | `queue_delay_minutes + ceil(fresh / batch_pieces) × batch_minutes`. Batches of one dish cook one after another; plating is part of the batch time. |
| Spec example | 3 plates of idli = 6 idlis. 5 ready, 1 short, one 12-minute batch after a 5-minute queue: **17 minutes**. |
| More than one batch | 13 fresh idlis are 2 batches of up to 12: 5 + 2 × 12 = 29 minutes. |
| One line served together | When its fresh pieces are ready, or after plating if it needs no cooking. |
| Split serving | Ready pieces after plating, the rest when cooked. The line's finish time is the same. |
| Several dishes | Dishes cook at separate stations in parallel. The order takes as long as its slowest servable line; times are never summed. |
| Busy kitchen | 3 stations. If more than 3 dishes need cooking, each of them queues 10 minutes longer. `normal_minutes` is the estimate without that delay. Each session's `queue_delay_minutes` is its own simulated workload. |
| Unavailable lines | Left out of the estimate and the workload until the customer reduces, replaces or removes them; then the order is reviewed again. |

### Stock deduction (internal)

`commit_stock` (or `KitchenService.commit`) is the only code that deducts stock. `POST /api/orders/confirm` calls it through the order workflow, in the transaction that stores the order (see [Orders](#orders)). No route calls it directly, and it requires the `fingerprint` of a review, which identifies the plan the customer was shown (dishes, prices, statuses, pieces and minutes). In one SQLite write transaction it:

1. Looks up the idempotency key (16 to 128 of `A-Z a-z 0-9 . _ : -`) within the session. The same request again returns the stored result with `replayed=True` and deducts nothing. The same key with other dishes, servings or fingerprint raises `IdempotencyConflict`.
2. Reviews the order again from current stock. It raises `StockUnavailable` if a dish cannot be served as ordered, and `ReviewChanged` if the plan no longer matches the fingerprint. Both carry the current review.
3. Takes ready pieces first, then makeable pieces, with conditional updates that cannot go below zero, and stores the result in `kitchen_commits`.

Any error rolls back the whole transaction, so stock is never partly deducted and a failed attempt leaves no record. Callers can add their own writes to the same transaction through `SessionService.active(token)`, so an order row and its stock deduction will commit or fail together. Write transactions take the lock up front: concurrent duplicates deduct once, and competing orders see each other's deductions, so stock is never oversold. Records survive restarts, are deleted with their session, and are never shared between sessions.

## Orders

`app/ordering/` holds a LangGraph workflow with a genuine human-in-the-loop pause; `app/api/orders.py` serves it. No step calls a language model, and nothing confirms an order except the guest's explicit `POST /api/orders/confirm`. The chat can report order status but never confirms, resumes or changes a review.

**Flow.** `evaluate` reads the session's table, guest count and draft (with its revision and special instructions), prices it from the catalog, reviews it against the session's stock and builds the summary; `await_customer` pauses with `interrupt(summary)`; each decision resumes the checkpoint with `Command(resume=...)`. Every decision is followed by a new evaluation, so each change is recalculated and gets a new review `version`. Status is `awaiting_customer` while a decision is open and `ready_to_confirm` when none is; closed reviews are `confirmed`, `cancelled` or `editing`.

| Kitchen situation | Decision (`POST /api/orders/decision`) | Effect |
| --- | --- | --- |
| Partly ready dish | `{"kind": "serve", "foodId", "mode": "split" \| "together"}` | Recorded with the exact option offered; kept after a recalculation only if the same option is offered again |
| Insufficient dish | `reduce` (to the offered quantity), `replace` (`replacementId` from the offered list) or `remove` | Written to the draft at the reviewed revision, then recalculated |
| Sold out or paused dish | `replace` or `remove` | As above. Removing the last dish ends the review (`editing`, reason `empty`) |
| Busy kitchen | `{"kind": "continue"}` | Accepts that exact longer estimate |
| Any | `{"kind": "edit"}` | Closes the review; the draft stays for editing |
| Any | `POST /api/orders/cancel` | Closes the review and clears the draft only if it is still the reviewed revision. Never touches stock |

### Requests

```http
POST /api/orders/review
{"requestKey": "c0ffee-0003-review", "items": [{"foodId": "idli", "quantity": 3}],
 "specialInstructions": "Less spicy", "tableId": "T3", "guestCount": 2}

POST /api/orders/decision
{"reviewId": "…", "version": 1, "decision": {"kind": "serve", "foodId": "idli", "mode": "split"}}

POST /api/orders/confirm
{"reviewId": "…", "version": 2, "idempotencyKey": "c0ffee-0004-confirm"}

POST /api/orders/cancel
{"reviewId": "…", "version": 2}
```

- **Review.** `items` (1 to 36 dishes, each once, 1 to 20 servings) and `specialInstructions` (at most 300 characters; runs of whitespace become one space; control and format characters are 422) replace the session's draft; the change is a no-op when they are the same, so retries do not bump the revision. Omit `items` to review the draft as it is (for example one built in the chat). `tableId` and `guestCount`, when sent, must be the session's (409 `seating_mismatch`); seating is changed with `PATCH /api/sessions/current`. If the draft changes while the review is being built (a chat edit), the review is discarded: 409 `cart_changed`. 201 for a new review; the same `requestKey` and order returns the same review (200, `replayed: true`) while it can still be answered: an open review within 15 minutes of its latest recalculation, or a closed one in its final state (`confirmed`, `cancelled`, `editing`). A repeat of an open review that timed out is 410 `review_expired` (before any stream event) and changes nothing; the review is dropped, so a retry with the same or a new key reviews afresh from current stock (201, version 1). The same key with another order is 409 `review_key_conflict`. A new key replaces the open review, so the older one is 404 afterwards.
- **Server authority.** Requests carry dish IDs, serving counts, the note, and the `reviewId` and `version` the guest answered. Any price, total, time, serving note or other field is 422 (`extra` fields are forbidden), as are non-integer, boolean or out-of-range quantities and versions.
- **Every decision names the version**, edit and cancel included; an older one is 409 `review_stale` with the current `review`. A decision the review does not offer is 409 `decision_rejected` (`details[0].type` is `not_applicable`, `not_offered`, `not_in_order`, `not_ready`, `too_many_changes`), with the review it was checked against.
- **Confirm** revalidates in the transaction that deducts stock and stores the order, its items with their serving choices and the note, and clears the draft. When the draft, seating or kitchen changed since that version, nothing is written: 409 `review_changed` with the recalculated `review` (`details[0].type`: `draft_changed`, `seating_changed`, `kitchen_changed`). 201 for a new order; the same `idempotencyKey` returns it (200, `replayed: true`), also after a restart; another key for a confirmed review is 409 `review_closed` with the `order`. A failure writes nothing: 503 `order_unavailable` with `Retry-After` and the same `review`; retry with the same key.
- **Cancel** is 200 `{"cancelled": true, "replayed", "review"}`; a repeat is `replayed: true`. A confirmed review cannot be cancelled (409 `review_closed` with the `order`), also when the cancel races the confirmation.
- **Status.** `GET /api/orders/{orderId}` returns `orderId`, `stage` (`received` for the first 30 seconds, `preparing`, `almost_ready` with 3 or fewer minutes left, then `ready`), `minutesRemaining`, `estimatedMinutes`, `placedAt`, `totalServings`, `totalPaise`, `simulated: true` and the placed `order`. It is computed from the clock on each request; no timer runs. Another session's order, or a malformed ID, is 404 `order_not_found`.

Responses: review and decision return `{"outcome", "reason", "replayed", "review", "result"}`. `outcome` is `started`, `replayed`, `applied`, `changed` (the decision could not be applied because the draft changed; recalculated), `editing` or `cancelled`. `review` holds `reviewId`, `version`, `status`, `tableId`, `guestCount`, `draftRevision`, `specialInstructions`, `outcome` (`available`, `partial`, `unavailable`, `busy`), `lines` (servings as `quantity`, pieces, unit price and subtotal, status, ready and fresh pieces, shortage, `maxQuantity`, minutes, the chosen `serving` and structured `options`), `totalServings`, `totalPaise`, `estimatedMinutes`, `normalMinutes`, `busy`, `busyAccepted`, `options` (`continue`), `pending` (open decisions), `actions` (decisions accepted now) and `simulated`. `result` is the frontend's `KitchenReviewResult` shape for an open review (`unavailable` is `sold_out`; the first dish needing a decision is shown; prices are `pricePaise`), and null once the review is closed.

Errors use the shared shape, plus `review` and `order` next to `error` when the request was answered against them: 401 `session_required`/`session_expired`; 404 `review_not_found` (another session's review, a replaced one, or one lost on restart: they look alike) and `order_not_found`; 409 as above, `review_busy` (another request of the session held its lock for 5 s; `Retry-After`), `order_key_conflict`, `table_required`, `order_empty`, `order_needs_edit`; 410 `review_expired` (15 minutes without a recalculation); 422 `validation_error` (unknown dishes report `body.items[i].foodId`).

### Review stream (SSE)

`POST /api/orders/review` with `Accept: text/event-stream` takes the same body and streams the work as it happens. Each event has an `id` (1, 2, ...), an `event` name and one JSON `data` line. Event shapes follow the frontend's `ReviewEvent`:

```text
id: 1
event: step_started
data: {"type":"step_started","step":{"id":"review","label":"Reviewing your order"}}

id: 2
event: step_completed
data: {"type":"step_completed","stepId":"review","detail":{"dishes":1,"draftRevision":1,"draftChanged":true}}

…  availability, kitchen and timing: started, then completed with
   {"dishes","partlyReady","unavailable"}, {"freshDishes","stations","busy"}, {"estimatedMinutes","normalMinutes"}

id: 9
event: result
data: {"type":"result","outcome":"started","reason":null,"replayed":false,"review":{…},"result":{…}}
```

- Steps are sent when the work they name starts and finishes, with what it found; nothing is delayed or invented. `review` is the request check and draft synchronization. One kitchen engine run finds availability, workload and timing, so those three start together and complete together.
- Exactly one `result` event ends every stream. A failure after streaming began ends with `{"type":"result","result":{"outcome":"error","message"},"status","error":{"code","message","requestId",...}}`: the HTTP status and error body the JSON request would have had (for example 409 `order_empty`).
- Failures before the first event (no session, a reused key, a busy session, a repeat of a timed-out review, invalid or unknown dishes) are ordinary JSON error responses with their status.
- **Disconnects and recovery.** If the client goes away, the review still finishes in the background: it only reads stock and writes the draft. Retry with the same `requestKey` (JSON or SSE) to get the same review (`replayed: true`, a stream of one `result` event), without new work. After 15 minutes the retry is 410 `review_expired`; retry again (same or new key) for a fresh review. Nothing is ever deducted by a review, so a dropped or repeated stream cannot order twice.

### Safety

- **Ownership and binding.** A review is found only through the caller's session (one open review per session); the checkpoint must name the same review and session. The checkpoint binds the session's public ID, the version, the draft revision, the lines and note, the table and guest count, the kitchen fingerprint and the status. The session token is run context only: no checkpoint, write, event or log holds it or its hash (tested).
- **Atomic confirmation.** In one write transaction: no order may exist for the key or the review; the seating, draft revision, lines and note must still be the reviewed ones; `commit_stock` reviews again and refuses a plan other than the reviewed fingerprint; then the order, its items and the cleared draft are written. The stock deduction's key is derived from the review, so one review deducts once whatever keys callers send.
- **Races and restarts.** Requests of one session queue on its lock; concurrent confirmations place one order; a cancel and a confirm racing each other give exactly one outcome, and the cancel's own transaction refuses a review that already has an order. A restart loses only open reviews (in-memory checkpoints), which were never deducted; placed orders and their replays are in SQLite.
- **Abandoned reviews.** Nothing is reserved, so nothing expires or is released. The session cleanup loop drops the reviews of ended sessions and reviews past 15 minutes.

**Bounds.** LangGraph's in-memory saver with the bounded pruning used for chat memory: one thread per review, pruned to its latest checkpoint after each run, at most one review per session and `BARATIE_MAX_ACTIVE_DEMO_SESSIONS` sessions (least recently used first). At most 8 supersteps per run and 40 versions per review; after that only confirm, edit and cancel are accepted. Runs never report to LangSmith. `OrderWorkflow` (synchronous; routes call it in a worker thread) is built at startup as `app.state.orders`.

## AI providers (internal)

`app/llm/` holds the provider layer. There is no public inference endpoint: only `POST /api/assistant/message` reaches a model, through `UsageGuard`, for model-assisted routing, cited knowledge answers and query embeddings. Provider wire formats were checked against the official documentation in Phase 4 and are noted in the docstrings of `app/llm/cerebras.py` and `app/llm/gemini.py`.

- **Live calls are off by default.** No HTTP client exists, and no request can reach a provider, unless `BARATIE_AI_LIVE_CALLS=true` and at least one key is set. With keys but live calls off, both providers report `disabled`. Every test uses mock transports, and the test suite blocks outbound sockets.
- **Adapters.** Plain async REST over `httpx2` (no SDKs): Cerebras chat completions (`gpt-oss-120b`) and Gemini `generateContent` (`gemini-3.5-flash-lite`). Each call is one HTTP request: the transport does not retry and redirects are not followed. Keys go in a request header (`Authorization: Bearer` or `x-goog-api-key`), never in a URL, log line or exception. Replies are read up to 512 KiB.
- **Requests** (`GenerationRequest`) are validated when built: text, structured output (a Pydantic model) or tools (Pydantic argument models with `extra="forbid"`), never tools and structured output together. Both providers get the same strict JSON Schema subset; every reply is validated again with the full Pydantic model, tool arguments strictly. Calls to undeclared tools, invalid arguments, malformed or truncated output and empty replies are `invalid_output`.
- **Deterministic tasks** (cart and inventory calculations, quantity updates, service, confirm and cancel buttons, known order status, waiting times) have no route and cannot be turned into a model call.
- **Routing.** `Task.SIMPLE` tries Cerebras, then Gemini; `Task.COMPLEX` the reverse. Simple tasks ask for less reasoning (`reasoning_effort: low`, `thinkingLevel: minimal`). A provider without a key, with live calls off, or cooling down is skipped without a request.
- **Fallback** to the other provider happens at most `BARATIE_MAX_PROVIDER_FALLBACKS` times per workflow, never after a safety refusal. Each attempt is bounded by `BARATIE_AI_REQUEST_TIMEOUT_SECONDS` and by the time left in the workflow (`BARATIE_MAX_WORKFLOW_SECONDS`).
- **Cooldowns** stop retry storms for every visitor at once: a 429 skips the provider for its `Retry-After` (or Google's `RetryInfo`, default 30 s, at most 1 hour), a rejected key or unknown model (401, 403, 404) for 15 minutes, exhausted credits (402) for 1 hour, and timeouts, network errors and 5xx for 15 seconds.
- **Errors.** Provider failures are classified (`timeout`, `network`, `rate_limited`, `unavailable`, `auth`, `quota`, `bad_request`, `invalid_output`, `content_blocked`) without keeping response bodies. When no provider answers, `AIUnavailable` is raised with a customer-safe message; nothing is made up, and the cart, stock and session are untouched.
- **Usage** is recorded for every call that was sent, including failed ones, as the provider reported it. Tokens a provider did not report stay unknown rather than zero.

### Usage protection

`UsageGuard.admit(token, client_ip=..., message=..., request_key=..., context=..., deterministic_fallback=...)` wraps one customer message to the assistant (`POST /api/assistant/message`). Deterministic operations never pass through it and never cost an AI message. In order:

1. The message must be 1 to `BARATIE_MAX_CUSTOMER_MESSAGE_LENGTH` (600) characters.
2. At most `BARATIE_MAX_CONCURRENT_AI_REQUESTS` (4) messages run at once; beyond that the answer is `ai_busy` at once.
3. In one write transaction on the caller's own session: a request key already used for the same message and `context` (the assistant passes the cart) returns its stored result without calling a provider, and is refused for another message or context (`ai_request_key_conflict`) or while it runs (`ai_request_in_progress`). One message runs per session at a time. Then `BARATIE_MAX_AI_MESSAGES_PER_SESSION` (15), `BARATIE_MAX_AI_CALLS_PER_DAY` (200 provider calls per UTC day, all visitors) and `BARATIE_MAX_AI_REQUESTS_PER_MINUTE_PER_IP` (5, IPv6 per /64) are checked. With `deterministic_fallback` (the assistant uses it), the session and daily limits do not refuse the message: it is admitted uncharged with `Admission.ai_unavailable` set and a budget of no generative call and no embedding request, so menu, kitchen, quoted knowledge, drafts and service requests keep working and the reply says AI help is unavailable.

Each provider call is counted against the daily cap before it is sent. A message is charged only if it reached a provider; one that failed without a call leaves no record, so its key can be sent again. Per-workflow budgets (`WorkflowBudget`) also cap generative calls (4), tool calls (6), graph steps (12), embedding requests (2) and corrective retrieval retries (1). Every limit raises an `AIError` with a stable `code`, a suggested HTTP status, a customer-safe message and, where useful, `retry_after_seconds`.

Session and daily counters are stored in SQLite and survive restarts on the same disk. A host with an ephemeral disk (such as Render Free) resets them on restart, together with sessions; the per-address window is in memory and always resets on restart. Set quota limits in the Cerebras and Google AI Studio consoles too.

### Provider notes

- Cerebras `gpt-oss-120b` on the free trial: 5 requests per minute, 30K uncached tokens per minute, 1M tokens per day. The trial is $5 of credits that expire after 30 days, so live calls spend them.
- Gemini `gemini-3.5-flash-lite` on the free tier: free of charge if the Google Cloud project is eligible; limits are shown per project in Google AI Studio. Google's free tier may use prompts and replies to improve its products.
- Behind a reverse proxy, the client address is only correct if Uvicorn trusts the proxy (`FORWARDED_ALLOW_IPS`); otherwise every visitor shares one per-address bucket.

## Knowledge retrieval (internal)

`app/rag/` answers restaurant questions from curated knowledge: `knowledge/docs/*.md` plus chunks generated from the menu seed, 103 sections in all. No route exposes it directly: the assistant's `knowledge` branch (`POST /api/assistant/message`) calls it through `app.state.knowledge` (`retriever.retrieve` and `answerer.answer`, both taking the message's `WorkflowBudget`). Prices, stock, availability, waiting times and order or service request status are not in the knowledge base: questions about them are marked for database tools.

### Pipeline

`KnowledgeRetriever.retrieve` runs these steps and records each one (name, status, duration, a short detail without question text) for the workflow visualization:

1. **Query analysis** (deterministic, no model call): content terms, dishes named by menu name, menu section, vegetarian mark, topics, allergy questions, and live data needed (`menu_price`, `availability`, `wait_time`, `order_status`, `service_status`, `weather`). Email addresses, UPI IDs and long numbers are removed first.
2. **Retrieval decision.** `not_needed` for greetings and thanks, `tools_only` when only live data is asked for ("How much is the masala dosa?"), otherwise `retrieve`.
3. **Rewrite, only when useful.** Words the knowledge says differently get the canonical words added for keyword search ("GPay" adds payment, "dog" adds pets). The original question is embedded unchanged.
4. **Metadata filters** when no dish is named: a menu section or vegetarian mark removes chunks whose own metadata contradicts it. Policies and FAQ sections always stay. The generated lists of allergens named in menu descriptions are only used by an allergen question that names that allergen ("nuts" opens the tree-nut list; "peanuts" none, since no description names them).
5. **BM25** (Okapi, k1 1.2, b 0.75; title and heading count twice) and **semantic search** (one cached query embedding, cosine similarity over the index in NumPy).
6. **Reciprocal Rank Fusion** (k = 60) of both top-20 rankings.
7. **Reranking** of the fused top 12 by a weighted sum of hand-set features: fused rank 0.35, IDF-weighted share of query terms covered 0.30 (synonyms count), heading match 0.10, named dish 0.10, topic 0.10, safety section for allergy questions 0.05. It is deterministic scoring, not a learned model or cross-encoder.
8. **Relevance gate.** A named dish's own section is primary evidence. Otherwise the best section is, if it covers at least half of the query terms by IDF weight or stands out semantically (cosine at least 3 standard deviations above the mean over all sections). Another section joins (up to 4 in all) only if it repeats the primary's direct support at least as well, in its text and its own heading, or directly contains key terms no chosen section covers (a quarter of the question by IDF weight). A section that only matches through a synonym or shares one broad word ("offer", "food") stays out. Allergy questions always add `allergens#not-verified` and `allergens#what-to-do`. A "why" question about live data ("Why is the mutton biryani sold out?") ranks the general explanation first; the dish stays in the analysis for the stock tool.
9. **Corrective retrieval**, at most once (`BARATIE_MAX_CORRECTIVE_RETRIEVAL_RETRIES`): words corrected to the nearest knowledge word (one edit for 5 to 7 letters, two from 8) and filters relaxed, then assessed again. It is skipped when neither changes anything. If evidence is still insufficient, the result says so.

`KnowledgeAnswerer.answer` then answers in one of four ways (`generation`):

- **`quoted`, no model call**, wherever a paraphrase could change a rule. Allergy questions get the named dishes' identity and description sentences (or, without a dish, the best allergen or dietary section), two sentences of `allergens#not-verified` and the fixed notice. Questions that also need live data get the general explanation, which never states current stock or a reason for one dish. When the quoted sections include a policy, table service, offer, dietary or allergen section, the complete sections are quoted, so exceptions ("Assistance animals are welcome", "except food for babies and young children") and negations stay intact.
- **`llm`**: one generative call (`Task.SIMPLE`, structured output: `answerable`, `answer`, `sources`) for descriptive topics (menu, FAQ, ingredients, history), with the numbered sections in the system instruction and the scrubbed question as the only user text. Nothing is regenerated.
- **`extractive`**: the complete sections, quoted, when no model answers or its answer is rejected.
- **`none`**: greetings, live-data-only questions and abstentions.

A model answer is checked deterministically and fails closed. Only the cited sections count as evidence; the question and the rewrite never support a claim. It must cite given sources only; every number, in digits or words, must be in them; no prices, minutes or order status; no clause about availability or stock, and no clause about allergies, safety, allergen-free food or a missing allergen, unless it is a sentence of the sources (a negation elsewhere in the sentence never excuses it); no allergen or dairy ingredient the sources do not name; no word the knowledge base never uses ("valet", "lobster"); at least 60 % of its content words from the sources; no clause that flips the negation of the source clause it is closest to ("Pets are allowed"); and no prohibition without the exception its source gives ("Dogs cannot enter" without assistance animals). These checks are heuristics, not proof of faithfulness; whatever they cannot confirm is replaced by quoted sections.

| Outcome | `status` / `generation` | Model call |
| --- | --- | --- |
| Greeting or thanks | `not_needed` / `none` | no |
| Live data only | `needs_tools` / `none` | no |
| Insufficient evidence | `abstained` / `none`, fixed "I couldn't find that" text | no |
| Allergy question, live-data explanation, or a rule section | `answered` / `quoted` (`quote_reason` says which) | no |
| The model says the sources do not answer | `abstained` / `llm` | one |
| Valid grounded answer | `answered` / `llm`, with citations | one |
| No provider, provider failure, budget used up, or answer rejected | `answered` / `extractive`: the complete sections, quoted | at most one (plus one provider fallback) |

Allergy answers always end with a fixed notice that allergen information is not verified and to tell a staff member, and cite the allergen sections. Citations are compact: `Sources: Restaurant policies · Paying the bill`. `summary()` on a retrieval or answer gives a JSON-safe record of the strategy actually used (method, semantic status, corrections, evidence, steps) without question text.

### Semantic search and fallback

- **Model.** Gemini `gemini-embedding-2` at 768 dimensions (`BARATIE_GEMINI_EMBEDDING_MODEL`, `BARATIE_EMBEDDING_DIMENSIONS`), over REST: `batchEmbedContents` with the key in `x-goog-api-key` and `embedContentConfig.outputDimensionality`. This model has no `taskType`, so the task goes into the text, in Google's asymmetric format: chunks are `title: {document}: {section} | text: {text}` and questions `task: question answering | query: {question}`.
- **Index.** `knowledge/index/embeddings.npy` holds one float32 row of length 1 per chunk, read with `allow_pickle=False`. `knowledge/index/manifest.json` records the format version, model, dimensions, both text formats, the knowledge version, every chunk's ID and hash, and the SHA-256 of the vectors. An index is used only if all of them match the running code, settings and corpus; otherwise it is `missing`, `corrupt`, `incompatible` or `stale`, and no part of it is used. The index in `knowledge/index` was built with `gemini-embedding-2` for knowledge version `5aed7262526b39e1`; `tests/test_rag_corpus.py` fails if the documents or menu change without a rebuild.
- **Startup** loads and checks the index and builds BM25 in memory. It never builds the index and sends no request. The log line reports `embedding index ok|missing|stale|...` and `semantic search ready|disabled|off|index_...`.
- **Query embeddings** need `BARATIE_AI_LIVE_CALLS=true`, `GEMINI_API_KEY` and `BARATIE_RAG_SEMANTIC_SEARCH=true`, and share the AI layer's HTTP client. Each one counts against `BARATIE_MAX_EMBEDDING_REQUESTS_PER_WORKFLOW` (2: the first search and one correction) and the daily call cap, is bounded by `BARATIE_EMBEDDING_TIMEOUT_SECONDS` (5 s) and the time left, and is recorded as a provider call. Up to `BARATIE_EMBEDDING_CACHE_SIZE` (256) vectors are cached in memory, least recently used out; keys are SHA-256 hashes, so the cache holds no question text.
- **Keyword fallback.** Without a usable index, with live calls off, without a key, during a cooldown after a failure (the generative router's rules), on a timeout or error, with the embedding budget or daily cap used up, or with under a second left, retrieval runs by keyword and metadata only and records why (`semantic: index_stale`, `disabled`, `cooling_down`, `timeout`, `embedding_budget`, `no_time`, ...).
- **Baselines.** `KnowledgeRetriever.search(..., mode=keyword|semantic|hybrid)` runs one plain method without analysis, filters, reranking or correction, for the offline comparison in Phase 11.
- **Smoke-tested live, not calibrated.** In Phase 5 QA, the shipped index (103 chunks, 768 dimensions) loaded live, and a hybrid retest of the pet-policy question with a live Gemini query embedding passed. That is a smoke test of the live path, not a calibration: the gate thresholds (coverage 0.5, semantic z 3.0), the evidence rules and rerank weights were set by hand on sample questions in keyword mode, the test suite runs hybrid mode only on mock query vectors, and no set of live query embeddings has been scored. Heuristic relevance and grounding checks can reject valid paraphrases. The Phase 11 evaluation should measure them.

### Commands

```bash
uv run python -m app.rag build                          # dry run: checks the corpus, sends nothing
uv run python -m app.rag build --live                   # embeds every chunk, writes and checks the index
uv run python -m app.rag check                          # offline: validates the index against the corpus
uv run python -m app.rag query --live "Is there Wi-Fi?" # one request; prints the 5 closest chunks
uv run python -m app.rag ask "Can I pay with GPay?"     # offline: keyword retrieval, quoted answer, trace
uv run python -m app.rag ask --live "Can I pay with GPay?"  # hybrid retrieval and one generative call
```

`--live` is these commands' own switch; `BARATIE_AI_LIVE_CALLS` guards customer traffic and does not apply to them. `build` and `query` need `GEMINI_API_KEY`; `ask --live` needs `GEMINI_API_KEY` or `CEREBRAS_API_KEY` (semantic search needs the Gemini key). Index builds send one request per batch of up to 20 chunks (`--batch-size`, at most 100), each bounded by `--timeout` (30 s), without transport retries or redirects; a batch that gets a 429 is retried once if Google asks to wait at most 60 s, and a failed build writes nothing. Exit codes: 0 done, 1 failed, 2 usage or configuration error. Rebuild after any change to `knowledge/docs` or the menu seed; `check` reports how many chunks changed, were added or were removed.

## Orchestration

`app/orchestration/` runs one customer turn as a compiled LangGraph (`langgraph` 1.3) state graph. The app builds it at startup as `app.state.orchestrator`; `POST /api/assistant/message` calls `Orchestrator.handle(token, request, budget=admission.budget, request_key=..., ai_unavailable=...)` after `UsageGuard.admit`, or without the guard for an action.

```text
START -> supervisor -+-> availability / menu / knowledge / draft / service --+
                     +-> weather --+-> recommend ---------------------------+-> respond -> END
                     +-> kitchen --+                                        |   (deferred)
                     +-> interpret -> (any branch above, or respond) -------+
                     +------------------------------------------------------+
```

- **Request.** `TurnRequest` (Pydantic, unknown fields rejected): exactly one of `message` (1 to `BARATIE_MAX_CUSTOMER_MESSAGE_LENGTH` characters) or `action`, plus an optional `cart` (known dishes, each once, 1 to 20 servings). Actions: `check_availability` (1 to 8 dishes with servings), `browse_menu` (dishes, section, `veg`/`non-veg`, price limit in paise), `recommend` (courses, diet, spice, price and time limits with `price_inclusive`/`time_inclusive`, `quick`, `weather`), `set_constraints` (canonical allergens, `veg`/`any`, a spice preference), `service_request` (`water`, `tissues`, `cleaning`, `cutlery`, `bill`), `place_order`, `order_status`, `modify_order`. A message must come with a `WorkflowBudget` from the usage guard, so it cannot reach a provider outside the daily cap; an action runs on a fresh budget and never calls a model.
- **Supervisor**, no model call. An action names its intent and skips classification (`route: "action"`). A message is split into clauses ("Is the dosa available and can I pay by UPI?") and each clause is classified by rules over the knowledge layer's query analysis (`route: "rules"`): tables, seats and bookings (always a restaurant question, never a dish follow-up: "How long does it take to get a table?", "How about a table for 4?"), explicit service requests and draft changes (`app/orchestration/requests.py`), placing and changing orders (answered, never done), order status (the read-only `orders` branch), weather questions, recommendations, follow-ups about one fact of a dish ("is it spicy?"), availability and waiting time, prices and menu listings, restaurant knowledge, and small talk.
- **Model-assisted routing** (`app/orchestration/interpret.py`). Only a message the rules cannot place (nothing recognised, or only an open knowledge search on no recognised subject) reaches the `interpret` node: one generative call (`Task.SIMPLE`, at most 300 output tokens, within the workflow budget and the daily cap) that must call exactly one tool (`tool_choice: required`, no parallel calls). The tools are routing choices with strict argument models (menu dish IDs as an enum, bounded numbers): `suggest_dishes`, `dish_question`, `restaurant_question`, `request_service`, `change_draft` and `conversation`. The router rejects undeclared tools and invalid arguments. The validated choice is planned by the same deterministic code as the rules, so facts still come from the kitchen, the menu and the cited knowledge base; `request_service` and `change_draft` never run: they become `suggestedActions` the guest confirms with an explicit action, and the node removes any draft or service branch from a model plan. Conversation replies are fixed texts. When the model cannot be used (live calls off, no provider, the session's or the day's AI limit) or answers invalidly, the guest gets an honest clarification, or the open knowledge search runs as before; `execution` shows whether a model call was sent (`kind: "model"`). The intents are those of spec section 10; a request that names no dish where one is needed, or that contradicts itself, gets `CLARIFICATION_REQUIRED` and a question.
- **Follow-ups.** A clause that names no dish but refers to one ("it", "that", "they", "the second one", "option 2") is about the session's focus: the dishes the previous answer was about (a recommendation's choices, or the dishes named or looked up). "it" is the first of them, "they" all of them (at most 3), an ordinal that choice of the last recommendation. "Is it spicy?" answers the spice level from the menu with the FAQ's spice scale cited; "is it vegetarian?" the menu's mark; price, availability and waiting-time follow-ups go to those tools; ingredient and allergy follow-ups go to the knowledge answerer with the dish named, so they are quoted with the allergen notice. Without a focus (a new session, or after a restart) the guest is asked which dish they mean.
- **Drafts and service requests.** The `draft` branch applies explicit changes together (`app/drafts.py`) and the `service` branch records explicit requests for the session's table (`app/table_service.py`); both use the turn's request key, so a repeated request never applies twice. Negated or deferred requests only get an acknowledgement. "cancel my order" changes nothing: an open review is cancelled with its own button (`/api/orders/cancel`), and a `clear_draft` suggestion is offered. Suggestions and draft selections state the one-serving basis; a group request ("for 4 people") gets a note, and a group request with a budget gets a question (per person or for everyone?).
- **Branches** the plan names run in the same superstep, so LangGraph runs them concurrently. `availability` reviews each named dish on its own with the kitchen engine against the caller's session stock; `menu` lists catalog dishes matching the filter, with database prices and whether one serving can be served now in that session; `knowledge` calls `KnowledgeAnswerer.answer` (cited, quoted or abstaining, at most one generative call); `kitchen` reads every dish with the caller's session stock for `recommend`; `weather` asks the weather service. `recommend` runs after `kitchen` and `weather` (both in one superstep, so it waits for both) and calls no tool or model. `respond` is deferred, so it runs once after every branch whatever their length. Tool inputs are validated again (`AvailabilityQuery`, `MenuQuery`, `KnowledgeQuery`). Lookups only read; nothing is reserved, deducted or ordered.
- **Reply.** `respond` composes the answer deterministically: every price, minute and spice level is copied from a tool result and every knowledge sentence from a cited answer or section. It adds the fixed allergen notice when the guest mentioned an allergy and dishes are shown, appends the exchange to the history, and updates the focus and the remembered recommendation. Placing orders and changing placed orders are recognised but never done from the chat: the reply says to review and press Confirm, and that nothing was ordered or changed (`operations: {"order": "not_supported"}`), even while a review is ready to confirm.
- **Order status.** "Where is my order?" and the `order_status` action run the `orders` branch: the session's newest orders (at most 3, or the one named by `orderId`) with their simulated stage and minutes left, and whether a review is waiting for the guest. It reads only, waits for no lock and resumes nothing (`operations: {"order_status": "completed"}`, structured `orderStatus` in the response). Another session's order ID reads as unknown.
- **Result.** `TurnResult`: `status` (`completed`, `partial`, `needs_clarification`, `not_supported`, `failed`), primary `intent` and all `intents`, `route`, `reply`, `citations`, the outcome of each operation, each branch's structured result (including `recommendation`), the steps that actually ran (node and tool, status, milliseconds, a detail without customer text, such as `scripted (no request)` or `live (cached, no request)` for weather), provider calls and elapsed time. `summary()` is JSON-safe for the workflow view.

### Recommendations

- **Constraints** (`app/orchestration/criteria.py`, deterministic). Budget for the whole choice in paise: "under", "below", "less than" and "cheaper than" are strict (₹100 itself is too much); "up to", "within", "at most", "max", "no more than", "or less", "I have ₹300" and a bare amount are inclusive; "over ₹200" (a lower bound) is ignored, and a bare number only counts after a budget word and never before a time unit. Time until everything is served, with the same strict and inclusive words ("in under 14 minutes" excludes a 14-minute dish, "within 14 minutes" allows it; "half an hour", "an hour"). "quick", "fast" or "in a hurry" sorts fastest first and allows at most 5 minutes without a number. Also diet (`veg`, `non-veg`, "no meat"), spice (not spicy 0, mild ≤ 1, medium 2, spicy ≥ 2, very spicy 3), courses (breakfast, snack, main, biryani, side, drink, dessert), hot or cold drinks and desserts, wanted and avoided ingredients ("with chicken", "without egg"), a named weather condition or the current weather, and combinations (with a budget, "a meal", "with a drink", or weather). Constraints come from every clause no other operation answers, with dish names removed ("Veg Biryani" is a dish, not a diet), so "I have ₹300 and only 15 minutes. Suggest something spicy and non-vegetarian." is one request.
- **Conflicts and preferences.** Contradictions in one message ("vegetarian chicken", "spicy but not spicy") get a question and no lookup. Stated preferences (vegetarian, spice) fill what a request leaves open, and the reply says so; a non-vegetarian request from a guest who said they are vegetarian gets a question. Diets the restaurant does not verify (vegan, Jain, halal, gluten-free, "nut-free") are answered from the knowledge base, never filtered as if the menu said so.
- **Refinements.** With a remembered recommendation, "something cheaper" (strictly under the top choice's total), "quicker", "less spicy", "spicier", "what about vegetarian?" and "anything else?" (leaving out what was shown) change the remembered request; named constraints replace their old values. Without one, the guest is asked what they would like.
- **Ranking and validation** (`app/orchestration/recommend.py`, pure). Every dish is checked for course, diet, spice, ingredients, temperature, the weather's picks, stated allergies, whether one serving can be served now (the kitchen engine on the session's stock), price and time. The weather's picks first when weather is in play, then spicier first for a spicy request, fastest first for a quick one, dishes before drinks and desserts when nothing narrower was asked, best sellers, shorter waits, menu order. At most 3 single dishes and 2 combinations: a top dish with a drink or dessert (or a dish of another course the guest named), priced from the catalog and reviewed together by the kitchen engine, so the total and the combined wait (slowest dish plus any busy-kitchen delay) are real; pairs over the budget or time, or that cannot be served, are dropped. About 1 to 4 ms per recommendation.
- **Allergies.** Dishes whose name, description or tags name a stated allergen are left out, and the reply names some of them; the rest are never called safe or free of anything. Recommendations add the fixed notice and cite `allergens#not-verified` and `allergens#what-to-do`.
- **No match.** The reply says so and why: dishes that would fit but are sold out or paused in this session, the closest dishes that miss only the budget or only the time (with the actual price or minutes), and whether the menu has no such dish at all ("non-vegetarian dessert").
- **Choices** are structured: `id`, `kind` (`dish` or `combination`), `lines` (`food_id`, `name`, `servings` 1, `unit_price_paise`), `total_paise`, `minutes`, the kitchen `outcome` and `reasons`. They are remembered with the recommendation's ID (the turn's ID) for follow-ups and for `select_choice`, which moves one into the draft; nothing is ever ordered automatically.

### Weather

`app/orchestration/weather.py`, used only when the guest asks about it: "something for this weather" and "what's the weather like?" run the `weather` branch; a named condition ("for rainy weather") is used as stated without a lookup; any other request never touches it. The location is the restaurant's (`BARATIE_RESTAURANT_LATITUDE`/`LONGITUDE`, a fictional restaurant in Madurai, Tamil Nadu); the customer's location is never asked for.

- **Scripted** (default, `BARATIE_WEATHER_MODE=scripted`): always `BARATIE_WEATHER_SCENARIO` (`rainy`, `sunny`, `cloudy` or `cool`), labelled "scripted demo weather". Nothing is sent.
- **Live** (`BARATIE_WEATHER_MODE=live`): one GET to Open-Meteo's forecast API (`current=temperature_2m,precipitation,weather_code`, no key), bounded by `BARATIE_WEATHER_TIMEOUT_SECONDS` (3) and the workflow's remaining time, no retries or redirects, replies read up to 32 KiB and validated. A reading is reused for `BARATIE_WEATHER_CACHE_SECONDS` (600; at most 4 locations), concurrent requests share one fetch, and after a failure no request is sent for 60 seconds. WMO codes map to conditions: rain, drizzle, showers and thunderstorms (or more than 0.2 mm) rainy; snow or under 22 °C cool; clear sky sunny; partly cloudy, overcast and fog cloudy.
- **Fallback.** When a live reading cannot be had (`timeout`, `network`, `http_503`, `invalid_reply`, `cooling_down`, `no_time`), sunny weather is assumed and labelled as an assumption, not a reading.
- **Use.** Rainy: hot drinks and snacks (a snack with a hot drink as the combination). Cool: hot drinks and comfort food. Cloudy: hot drinks, snacks and comfort food. Sunny: cold drinks and desserts and light dishes. The picks come from catalog tags and sections, and the reply always names the source. Weather counts as one tool call of the workflow budget, not as an AI provider call.

### Budgets and failures

- Every node takes one step of the turn's `WorkflowBudget` (`BARATIE_MAX_WORKFLOW_STEPS`), each branch one tool call (`BARATIE_MAX_TOOL_CALLS_PER_WORKFLOW`), and a branch's tool runs within the workflow's remaining time (`BARATIE_MAX_WORKFLOW_SECONDS`) minus 0.25 s kept for the reply. The run has LangGraph's recursion limit of 6 supersteps and is cancelled 1 s after the deadline. Branch nodes have no retry policy; the knowledge answerer keeps its own bounded provider fallback and corrective retrieval.
- A branch that fails, times out or is refused a tool call reports it (`error`: `tool_error`, `timeout`, `budget_tool_calls`, ...), the reply says what could not be checked, and the other branches still answer (`status: "partial"`): without `kitchen` there is no recommendation, and without `weather` recommendations are made without it and say so. When the supervisor, `recommend` or `respond` cannot take a step, or the run hits the deadline or the recursion limit, the turn returns `status: "failed"` with a fixed apology; its exchange is not added to the history, and constraints it stated (an allergy) are kept.
- Only one turn per session runs at a time; a second gets `TurnInProgress` at once. Every run sets LangSmith tracing off, whatever `LANGSMITH_TRACING` says.

### Short-term memory

- **What is kept.** Per session: the last 12 messages (customer and assistant, at most 1,000 characters each, with emails, UPI IDs and long numbers removed from customer text), the stated constraints (canonical allergens such as `peanut` or `tree-nuts`, "allergy mentioned" when someone at the table has an allergy but none is named, a vegetarian and a spice preference), the latest cart the client sent, the follow-up focus (at most 3 dishes) and the last recommendation (its criteria and at most 6 choices). Constraints are separate from the messages, so trimming never drops an allergy, and allergies are only added during a session. Orders, stock and prices are database state, never memory.
- **Where.** LangGraph checkpoints in an `InMemorySaver`, one thread per active session, in this process only (the single worker). Checkpoints hold plain data only and are read with LangGraph's strict deserialization allowlist. The session token, the budget and services are LangGraph run context, never state, so no checkpoint or checkpoint metadata contains them; the kitchen snapshot is dropped from the state before the turn's checkpoint is saved.
- **Stored constraints.** A restart loses the checkpoints but not the SQLite session, so the session's constraints are also stored in `session_preferences` whenever a turn changes them, and read at the start of every turn (`app/orchestration/preferences.py`). An allergy stated before a restart therefore still applies after it, for the whole active session; the conversation, focus and last recommendation do not survive a restart. The row is found only through the caller's cookie, holds canonical values only, and is deleted with the session on reset or expiry.
- **Bounds.** Turns are saved with `durability="exit"` (one checkpoint per turn), and after each turn the thread is pruned to its latest checkpoint and the values it references (`BoundedInMemorySaver.prune`, LangGraph's `keep_latest` strategy, which `InMemorySaver` does not implement itself). At most `BARATIE_MAX_ACTIVE_DEMO_SESSIONS` threads exist; the session cleanup loop deletes the threads of expired and reset sessions every 60 seconds, and a new thread first triggers that cleanup when the limit is reached, so an active session's memory is never evicted for an ended one.
- **Isolation.** A thread is found only through the caller's cookie (the session's public ID); no input names a thread. A reset or new session gets a new public ID and starts empty, and an expired session's token is refused before the graph runs.
- **Footprint.** Importing LangGraph and its dependencies (`langchain-core`, `langsmith`, `langgraph-checkpoint` and others; 26 packages) adds about 33 MiB of resident memory and half a second of import time on this machine; the recommendation and weather modules add no dependency. 20 sessions after 16 turns each held 20 checkpoints and 300 channel values, with the process at 123 MiB (measured in Phase 6 part A).

## Data

The SQLite file (`backend/data/baratie.sqlite3` by default) and its folder are created on start and reused on restart. It holds temporary demo data only; delete it to start fresh.

- **Tables.** `order_drafts` holds each session's draft (dishes and servings, the guest's special instructions, a revision and the last 20 request keys applied); `service_requests` holds each simulated service request (kind, table, source, request key unique per session). `menu_items` and `kitchen_seed` hold the shared catalog and each dish's starting stock. `demo_sessions` and `session_inventory` hold each session and its own stock. `kitchen_commits` holds one row per stock deduction, unique per session and idempotency key. `ai_requests` holds one row per AI message (status, usage and the stored answer, never the message text), unique per session and request key. `ai_daily_usage` holds provider calls and tokens per UTC day. `session_preferences` holds the constraints a session's guest stated (canonical allergens, vegetarian and spice preferences). `orders` holds each confirmed order (review ID and version, idempotency key, stock deduction, table, guests, totals, estimate, special instructions), unique per session by key and by review; `order_items` holds its dishes as confirmed, with the serving choice. Deleting a session deletes its stock, commits, AI requests, preferences, draft, service requests and orders. CHECK constraints refuse negative stock and unknown tables or guest counts.
- **Schema versions.** `app_metadata.schema_version` is `8`. Older files (versions `1` to `7`) are upgraded in place on start, keeping their rows; version 3 added `kitchen_commits`, version 4 `ai_requests` and `ai_daily_usage`, version 5 `session_preferences`, version 6 `order_drafts` and `service_requests`, version 7 `orders` and `order_items`, and version 8 adds `special_instructions` to drafts and orders (empty for existing rows). The upgrade and seed load run in one transaction, so a failure leaves the file unchanged. Unknown or newer versions stop the server without touching the file. Steps live in `MIGRATIONS` in `app/database.py`.
- **Seed data.** `app/seed/menu.py` and `app/seed/kitchen.py`. Every start makes the catalog tables match them exactly. Existing sessions keep their stock.
- **Menu parity.** `tests/test_menu.py` exports `src/data/menu.ts` with `node --no-warnings scripts/frontend_menu.mjs` (Node 22.18+ or 23.6+) and compares every field with `GET /api/menu`. It is skipped when Node is not installed.

## Configuration

Settings come from environment variables, then `backend/.env`, then defaults. Copy `.env.example` to `.env` to change them; it lists every setting with its default and range. `PORT`, `CEREBRAS_API_KEY` and `GEMINI_API_KEY` have no prefix: hosting platforms set `PORT`, and the keys use the providers' own names. An invalid value stops the server with exit code 2 and a message that names the variable but not its value.

| Variable | Default | Meaning |
| --- | --- | --- |
| `BARATIE_ENVIRONMENT` | `development` | `production` marks the session cookie `Secure` |
| `BARATIE_SESSION_IDLE_TIMEOUT_MINUTES` | `30` | Idle minutes before a session ends (1 to 1440) |
| `BARATIE_MAX_ACTIVE_DEMO_SESSIONS` | `50` | Sessions active at once (1 to 10000) |
| `BARATIE_AI_LIVE_CALLS` | `false` | Allows requests to providers; off means none can be sent |
| `CEREBRAS_API_KEY`, `GEMINI_API_KEY` | empty | Provider keys; empty means not configured. Backend only, never `NEXT_PUBLIC_` |
| `BARATIE_CEREBRAS_MODEL`, `BARATIE_GEMINI_MODEL` | `gpt-oss-120b`, `gemini-3.5-flash-lite` | Model IDs |
| `BARATIE_MAX_AI_*`, `BARATIE_MAX_*_PER_WORKFLOW` and others | see `.env.example` | Usage protection limits (above) |
| `BARATIE_MAX_SERVICE_REQUESTS_PER_SESSION`, `BARATIE_SERVICE_REQUEST_REPEAT_SECONDS` | `20`, `60` | Simulated service requests per session; window in which a repeat returns the open request |
| `BARATIE_WEATHER_MODE`, `BARATIE_WEATHER_SCENARIO` | `scripted`, `sunny` | `live` asks Open-Meteo; scripted uses the scenario (`rainy`, `sunny`, `cloudy`, `cool`) |
| `BARATIE_RESTAURANT_LATITUDE`, `BARATIE_RESTAURANT_LONGITUDE` | `9.9252`, `78.1198` | The restaurant's coordinates for live weather |
| `BARATIE_WEATHER_TIMEOUT_SECONDS`, `BARATIE_WEATHER_CACHE_SECONDS` | `3`, `600` | One Open-Meteo request; how long a reading is reused |

## Test and lint

```bash
uv run pytest                 # every test uses its own temporary database
uv run ruff check .
uv run ruff format --check .
```

`tests/test_server.py` starts the real server on a free local port in a subprocess, with `backend/.env` switched off and every setting explicit. `tests/test_kitchen.py` covers the pure kitchen rules, and `tests/test_kitchen_service.py` covers reviews and stock deductions on real sessions, including concurrent and restarted duplicates. `tests/test_llm_adapters.py`, `tests/test_llm_router.py` and `tests/test_llm_usage.py` cover the AI layer against mock transports with dummy keys. `tests/test_rag_embeddings.py`, `tests/test_rag_index.py` and `tests/test_rag_cli.py` cover the embedding client, the index and its commands against a mock embedding endpoint. `tests/test_rag_corpus.py` checks the knowledge documents (stable IDs, menu consistency, no prices, waiting times or stock, the shipped index); `tests/test_rag_analysis.py`, `tests/test_rag_retrieval.py`, `tests/test_rag_answer.py` and `tests/test_rag_service.py` cover analysis, hybrid and corrective retrieval on the shipped index with mock query embeddings, grounded answers and their validation against mock providers, and startup wiring. `tests/test_orchestration.py` covers the graph on real sessions with mock providers and synthetic tools: routing of every intent, action bypass, parallel branches (a barrier both must reach), tool failures, timeouts, step and tool-call budgets, input validation, memory bounds, isolation, reset and expiry, and that runs are never traced. `tests/test_recommendations.py` covers constraint extraction (strict and inclusive limits, conflicts), the spec's recommendation scenarios on real sessions (spicy non-vegetarian within ₹300 and 15 minutes, breakfast under ₹100, vegetarian, quick, rainy and current weather, sold out, no match, conflicts), follow-ups, stored allergies across a simulated restart, reset and expiry, structured choices, parallel weather and kitchen branches and budgets; `tests/test_weather.py` covers scripted, live and fallback weather against a mock Open-Meteo endpoint (parameters, code mapping, cache, single fetch, failures, cooldown, timeout). `tests/test_assistant_api.py` covers the assistant and service endpoints on the real app with a mock provider: contracts and validation, actions without model calls, replay and conflicts with a changed cart, rate and message-length refusals, deterministic answers after the session and daily AI limits, model routing by validated tool choice, side effects only as suggestions, invalid model output, AI turned off, choice selection, stale and foreign choices, draft edits and service requests. `tests/test_requests_routing.py` covers the rules for explicit draft and service requests, negations, tables vs dishes and group requests; `tests/test_drafts_and_services.py` the draft and service stores (rules, replay, repeat window, limits, isolation, deletion with the session). `tests/test_order_workflow.py` covers the order workflow on real sessions: the genuine LangGraph pause and resume, every decision, stale versions, chat edits, seating and stock changes, cancel and edit, the review timeout and replays, ownership, reset, expiry and restart, concurrent confirmations, cancel racing confirm, rollback and retry, a run failing midway, and that no checkpoint or log holds the session token. `tests/test_orders_api.py` covers `/api/orders` on the real app: request validation and forged totals, times and notes, item and note synchronization, decisions, confirmation and status, stale and changed reviews, competing confirmations from several clients, idempotent cancellation, failures, restart, ownership, the review stream (event order, one result, errors before and after the first event, a dropped stream), replays before, at and after the 15-minute timeout with a fake clock, assistant order status that never confirms, and startup and cleanup wiring. `tests/test_schema.py` covers a fresh database, every upgrade from schema 1 to 8 with existing rows kept, failed upgrades leaving the file unchanged, and refused unknown versions. No test reads real keys or `backend/.env`, and an autouse fixture refuses every non-loopback connection, so no test can reach a provider.

## Errors

Every error response has the same shape, and `requestId` matches the `X-Request-ID` response header:

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request is invalid.",
    "requestId": "4f1c2a…",
    "details": [{ "location": ["body", "items", 0, "quantity"], "message": "Input should be a valid integer", "type": "int_type" }]
  }
}
```

- Codes: `bad_request`, `not_found`, `method_not_allowed`, `payload_too_large`, `unsupported_media_type`, `validation_error`, `session_required` (401), `session_expired` (401), `session_limit_reached` (503), `service_unavailable` (503, database not ready), `internal_error`, `http_error`, plus the assistant, service request and order codes listed in their sections. `details` never echo submitted values; validation errors always have them, and `decision_rejected` and `review_changed` use them for the reason. Order errors may add the current `review` and the placed `order` next to `error`.
- Request bodies over `BARATIE_MAX_BODY_BYTES` (64 KiB by default) get a 413, with or without a `Content-Length` header.
- Unexpected errors return a generic 500. The server log gets the request ID and a redacted traceback: file, line and function of each frame, exception types, and safe codes such as `errno=EEXIST`, `sqlite_error=SQLITE_ERROR` or `sqlalchemy_code=e3q8`. Exception messages, SQL text, SQL parameters, cookies and request bodies are never logged, from this app or from Uvicorn and SQLAlchemy.
- A client may send its own `X-Request-ID` (8 to 128 letters, digits, `.`, `_`, `:` or `-`). Anything else is replaced by a generated ID.

## Known limitations

- Deleting the database file while the server runs makes `/api/ready` report 503, but pooled connections may keep using the deleted file until the process restarts. A restart creates a fresh database, and old cookies then get `session_expired`.
- Session state lives in the SQLite file, so a restart on a fresh disk (such as a Render redeploy) ends every session.
- A live smoke test through each adapter returned the expected one-word reply from Cerebras `gpt-oss-120b` and Gemini `gemini-3.5-flash-lite`. Structured outputs, tool calls, routing, fallback and usage controls have only been tested with mocks. Multi-turn tool conversations sent to Gemini rely on Google's documented placeholder signature for calls that another provider made.
- The supervisor's rules handle the phrasings in the tests and close variants; other messages go to model-assisted routing when AI is available. Model routing has only been tested with mock providers; how well `gpt-oss-120b` picks tools for real messages is not measured yet (Phase 11). Draft edits by message understand dish names, numbers before a dish and "it" or an ordinal; unusual phrasings get no change rather than a guessed one.
- A replayed assistant response is the stored one: its `draft` is the draft as it was then. Service requests are simulated; there is no endpoint yet to list a session's requests or mark them done.
- Open order reviews are lost when the process restarts (placed orders are not): the customer reviews again. Kitchen stages are simulated from the clock. The review stream needs `fetch` with a streaming body, not `EventSource` (which cannot POST).
- Conversation memory is lost when the process restarts, like the sessions on an ephemeral disk. `BoundedInMemorySaver.prune` relies on the storage layout of `langgraph-checkpoint` 4.4; its tests check that a pruned thread resumes with the same state, and should be rerun when that package is upgraded.
- Recommendations are one serving of each dish for one guest; party size ("for 4 of us") is not read, and combinations are pairs. Recommendations are explained by fixed templates, not by a model. Live weather has only been tested against a mock endpoint, and the weather picks (hot drinks and snacks for rain, cold drinks for sun) are hand-set from catalog tags.
- The per-session AI message limit belongs to the session: starting a new session (or resetting) starts a new count. The per-address limit, the daily cap and the session limit bound the total.
