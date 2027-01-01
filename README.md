# Baratie: an AI dine-in ordering assistant

Baratie is a fictional South Indian restaurant in Madurai. This project lets a guest pick a table in an animated dining room, order from a 36-dish menu, and finish the order with **Aaru**, an AI dining assistant. Aaru checks the order against a simulated kitchen, asks the guest about anything that needs a decision, and places the order only when the guest confirms it.

The backend is FastAPI with two LangGraph workflows, deterministic routing rules with an optional model, cited answers from a small knowledge base, and SQLite. The browser can watch each workflow run live, step by step.

> **[Open the live Baratie demo](https://baratie-04pe.onrender.com/)** · Hosted on Render Free. The first visit after inactivity may take about a minute. AI model calls, tracing and live weather are **off by default**, so a fresh checkout answers with rules, quoted knowledge and scripted weather. See [Project status](#project-status) for exactly what has been verified, and how.

<p align="center">
  <img src="docs/images/review-decision-desktop.png" width="820" alt="Order review page: Aaru says 5 idlis are ready and one needs a fresh batch in about 17 minutes, and offers three choices: serve 5 now and 1 later, wait and serve all 6 together, or edit the order.">
</p>

## Contents

- [What it does](#what-it-does)
- [Screenshots](#screenshots)
- [Project status](#project-status)
- [Reviewer demo](#reviewer-demo)
- [Architecture](#architecture)
- [Agent workflow](#agent-workflow)
- [Knowledge retrieval (RAG)](#knowledge-retrieval-rag)
- [Human-in-the-loop ordering](#human-in-the-loop-ordering)
- [Data](#data)
- [API](#api)
- [Local setup](#local-setup)
- [Configuration](#configuration)
- [Deploying to Render](#deploying-to-render)
- [Testing](#testing)
- [Evaluation](#evaluation)
- [Limitations](#limitations)
- [Troubleshooting](#troubleshooting)
- [Documentation map](#documentation-map)
- [Photo credits](#photo-credits)

## What it does

- **Seating.** Choose one of seven tables and up to four guests. Animated guests walk in and sit down.
- **Menu.** 36 dishes with photos, search and filters. Five services follow the restaurant's clock in India Standard Time (morning, afternoon, evening, night, and overnight demo hours that reuse the night menu), so orders are possible at any hour. Prices always come from the server.
- **Order review.** Aaru streams a real kitchen check (availability, workload, timing) and pauses for the guest's decisions: serve a partly ready dish now or together, replace or remove a sold-out dish, or accept a longer wait. Confirmation is explicit, atomic and idempotent.
- **Chat.** Aaru recommends dishes within a budget, time, diet, spice level or the weather. It also answers availability and price questions, answers policy, ingredient and allergy questions with citations, changes the draft order only on an explicit request, and records simulated table service (water, tissues, cleaning, cutlery, bill).
- **Allergy safeguards.** Dishes whose description names a stated allergen are left out of suggestions. Allergen information is never called safe, and answers carry a fixed "not verified, tell a staff member" notice.
- **"Try asking" guide.** 17 example questions in three tabs (LLM, RAG, tool calling). The guide opens once per visit, and choosing an example only fills the message box.
- **Watch Your Order.** Kitchen and waiter scenes for a placed order, plus an **AI Workflow** view. It shows the recorded LangGraph nodes, tools, retrieval steps, kitchen checks and the guest's approvals with measured timings, live over Server-Sent Events, and can replay them.

Kitchen stock, waiting times and table service are simulated demo data. No payment is involved, and no staff member is notified.

## Screenshots

All screenshots are of the real app: the static export served by an isolated local backend with a temporary database, at a fixed restaurant time, with AI model calls off.

| | |
| --- | --- |
| ![Welcome page: an illustrated dining room with seven numbered tables; Table 3 is selected for 2 guests and two guests are seated there.](docs/images/welcome-desktop.png) | ![Menu at 1:00 PM IST on the afternoon menu: dish cards with photos and service filters, and an order panel with 3 Idli and 1 Filter Coffee totalling ₹115.](docs/images/menu-desktop.png) |
| **Welcome:** choose a table and party size | **Menu:** server prices and the current service |
| ![Chat answer to "I'm allergic to cashews. Suggest a dessert": the allergen notice, citation chips for the allergen sections, and two dessert suggestions (Gulab Jamun ₹50, Ice Cream ₹80) with Add to my order buttons.](docs/images/chat-desktop.png) | ![The Try asking guide on the order review page, Tool calling tab: example questions labelled with their tools, such as Weather, Weather + Kitchen, Availability and Kitchen recommendation.](docs/images/guide-desktop.png) |
| **Chat:** cited answer, allergen notice, selectable suggestions | **Try asking:** 17 editable examples |
| ![Watch your order: order confirmed with a 17-minute estimate, the kitchen illustration with cooks and the serving counter, an order ticket with 3 Idli and 1 Filter Coffee, and a completed checklist of kitchen steps.](docs/images/watch-kitchen-desktop.png) | ![AI Workflow tab: three recorded runs of the order (order review, serving choice decision, confirmation) and the confirmation's graph from request to human approval to order execution, with the selected step's details and run metrics.](docs/images/workflow-desktop.png) |
| **Watch Your Order:** simulated kitchen | **AI Workflow:** the backend's recorded runs |

| Phone (393 px wide) | |
| --- | --- |
| <img src="docs/images/menu-mobile.png" width="300" alt="Menu on a phone at 8:30 PM IST on the night menu: search, diet and service filters, the Idli card, and a View Order bar with 2 items for ₹95."> | <img src="docs/images/review-mobile.png" width="300" alt="Order review on a phone: the reviewed order with Filter Coffee, a 10-minute estimate, a ₹95 total, and Cancel Order and Confirm Order buttons above the service and chat controls."> |

## Project status

| Area | Status | Evidence |
| --- | --- | --- |
| Seating, menu, cart, order review, decisions, confirmation, cancellation, chat, service requests, service hours, Watch Your Order, AI Workflow view | **Implemented, tested locally** | Backend pytest suite, Vitest, and mock and live Playwright journeys in Chrome on desktop and a mobile profile ([Testing](#testing)) |
| Rules-based routing, recommendations, allergy and diet guards, quoted knowledge answers | **Implemented, tested locally** with the model off | Offline routing evaluation: 53 AI-written cases, 0 provider calls ([Evaluation](#evaluation)) |
| Cerebras `gpt-oss-120b` and Gemini `gemini-3.5-flash-lite` adapters | **Live-provider smoke test only** | One live text reply through each adapter. Structured output, tool calls, model routing, fallback and usage limits are tested with mock providers only |
| Gemini embedding index (`gemini-embedding-2`, 768 dimensions, 119 sections) | **Built live and verified** | `python -m app.rag check` reports the index current. The semantic path in tests uses mock query vectors |
| Live weather (Open-Meteo) | **Verified in a local preview** | A live reading and cached recommendations were checked through the browser. It is off (scripted) by default |
| LangSmith trace export | **Implemented, not verified live** | Tested through the real SDK against a capturing HTTP session. An earlier live attempt returned HTTP 403. Off by default |
| Single Render Free service (FastAPI serving the static export and `/api`) | **Deployed and tested locally** | 55 browser journeys against the export and 48 focused backend tests. With 0.1 CPU and 512 MiB emulated locally, the service was ready in 14.46 s and peaked at 131.9 MiB in the smoke test; 48 visits peaked at 149 MiB |
| [Render Free demo](https://baratie-04pe.onrender.com/) | **Verified over HTTPS** | Five pages, database readiness, Secure HttpOnly session cookie, menu, cart quote, cited policy response and nine order review events including the result |

## Reviewer demo

The demo takes about ten minutes. It runs the production configuration locally (the same build and settings as [render.yaml](render.yaml)) with a temporary database and no credentials. The steps are for Linux. They need Git, Node.js 20.9+ with npm (tested with Node 26.15.1), [uv](https://docs.astral.sh/uv/getting-started/installation/) and a browser (tested in Google Chrome).

**Python.** The backend needs Python 3.12 (`requires-python = ">=3.12,<3.13"`). [scripts/render-build.sh](scripts/render-build.sh) uses whatever `python3` is first on `PATH` and never downloads one (`UV_PYTHON_DOWNLOADS=never`). It also expects uv **0.13.14**: if `uv --version` reports another version, it runs `python3 -m pip install uv==0.13.14`, so that `python3` needs pip. A system `python3` that is 3.14 (or has no pip) therefore fails. The steps below make a small Python 3.12 environment with pip, outside the repository, and put it first on `PATH` for this shell only:

```bash
git clone https://github.com/MOHANK-07/Restarunt-Agent.git baratie && cd baratie

uv python install 3.12                                  # a uv-managed Python 3.12 (no-op if present)
uv venv --python 3.12 --seed ~/.cache/baratie-py312     # Python 3.12 with pip, outside the repository
export PATH="$HOME/.cache/baratie-py312/bin:$PATH"      # this shell only
python3 --version                                       # must print Python 3.12.x
python3 -m pip --version                                # must work: render-build.sh may install uv 0.13.14 with it
uv --version                                            # 0.13.14, or render-build.sh installs it into that environment

bash scripts/render-build.sh                            # npm ci, static export to out/, backend env from uv.lock
backend/.venv/bin/python backend/scripts/render_local.py --port 8400
# open http://127.0.0.1:8400, stop with Ctrl+C (the temporary database is deleted)
```

If `uv --version` is not 0.13.14, the build installs 0.13.14 into `~/.cache/baratie-py312` with pip, which is first on `PATH`, so your own uv is left as it is. If you installed uv with its standalone installer, `uv self update 0.13.14` pins it instead. The build downloads npm and Python packages from their registries; it sends no request to a model provider.

`render_local.py` reads process statistics from `/proc`, so it runs on Linux only. On other systems, serve the same build with the development defaults: `cd backend && BARATIE_FRONTEND_DIR=../out .venv/bin/python -m app`, then open http://127.0.0.1:8000. This uses `backend/data/` for the database.

The demo works at any hour, because the restaurant takes orders around the clock on its real schedule.

1. **Seat a party.** On the welcome page, pick **Table 3** and **2 People**, then **Explore Menu**.
2. **Build an order.** Add **Idli**, raise it to **3** (six idlis) and add **Filter Coffee**. Both are on every service's menu. The seeded kitchen has only 5 idlis ready.
3. **Review it.** Press **Review with AI Assistant**. The "Try asking" guide opens once; close it with Escape or the × button. Watch the kitchen steps stream in. Aaru then asks how to serve the idlis: choose **Serve 5 now, 1 later**.
4. **Confirm it.** Press **Confirm Order**. This is the only request that places an order and deducts stock. A repeat with the same key returns the same order.
5. **Chat.** Type these into the message box. Each works with the model off:

   | Message | What to expect |
   | --- | --- |
   | `What are your restaurant policies?` | A cited overview of the house rules |
   | `Are pets allowed inside?` | The pets rule, including that assistance animals are welcome |
   | `I'm allergic to cashews. Suggest a dessert` | Desserts without a cashew mention, the allergen notice and citations |
   | `How much is Masala Dosa?` · `Is Masala Dosa available?` | The menu price, and live availability with a waiting time |
   | `Suggest something for this weather` | Suggestions labelled with the weather source ("scripted demo weather") |
   | `What if my food is not good?` | The food-quality policy: tell your server |
   | `Add 2 idli` | The draft order changes only because you asked explicitly |
   | `Bring me some water` · `Where is my order?` | A simulated service request, and the status of the order you placed |

6. **Watch it.** Open **Watch Your Order**. Switch between **Kitchen**, **Waiter** and **AI Workflow**. In AI Workflow, the **This order** runs show the review, your serving decision and the confirmation. **Conversation** shows each chat turn's nodes and tools. **Replay the whole order** replays it from the record without sending anything.

`--limits` adds Render Free's 0.1 CPU and 512 MB, emulated with a systemd user scope on Linux. Expect a slow first start (the Phase 13 check measured 14.46 s to ready). To try the mock build without a backend, run `npm ci && npm run dev:mock`.

## Architecture

```mermaid
flowchart LR
    Guest["Guest's browser<br/>Next.js 16 static export, React 19<br/>visit state in sessionStorage"]

    subgraph Service["One web service: one Uvicorn worker, one process"]
        Static["Static files<br/>app/frontend.py serves out/"]
        API["FastAPI under /api<br/>sessions, menu, quotes, orders, chat, service, workflow"]
        Guard["UsageGuard<br/>message, rate and daily limits, replay keys"]
        Turn["Assistant turn graph<br/>LangGraph, rules first"]
        Order["Order review graph<br/>LangGraph interrupt"]
        Kitchen["Kitchen engine<br/>simulated stock and timings"]
        Knowledge["Knowledge retrieval<br/>BM25 and Gemini vectors, 119 sections"]
        History["Workflow history<br/>in memory, live over SSE"]
        DB[("SQLite, temporary<br/>sessions, stock, drafts, orders")]
    end

    Models["Cerebras and Gemini<br/>off by default"]
    Weather["Open-Meteo<br/>scripted by default"]
    Trace["LangSmith<br/>off by default"]

    Guest -->|"pages and assets"| Static
    Guest -->|"same-origin /api, session cookie"| API
    API --> Guard --> Turn
    API --> Order
    Turn --> Kitchen
    Turn --> Knowledge
    Order --> Kitchen
    Kitchen --> DB
    Order --> DB
    Turn --> DB
    Turn --> History
    Order --> History
    History -->|"SSE"| Guest
    Turn -.->|"only if BARATIE_AI_LIVE_CALLS=true"| Models
    Knowledge -.->|"query embedding, same switch"| Models
    Turn -.->|"only if BARATIE_WEATHER_MODE=live"| Weather
    History -.->|"only if BARATIE_LANGSMITH_TRACING=true"| Trace
```

- **Frontend:** Next.js 16 App Router (Turbopack), React 19.3, TypeScript, Tailwind CSS 4, Motion, Zustand. The browser only calls its own origin under `/api`, so no API URL or credential is built into the bundle. In local development, `next dev` or `next start` can proxy `/api` instead ([docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#build-modes)).
- **Backend:** Python 3.12, FastAPI, LangGraph 1.3, SQLAlchemy with SQLite, NumPy, plain async REST adapters for the model providers (no provider SDKs). Everything runs in one process, so one worker serves the app and the API ([backend/README.md](backend/README.md)).

## Agent workflow

One customer message is one run of a compiled LangGraph state graph (`backend/app/orchestration/graph.py`). The supervisor decides with rules. A model is asked only when the rules cannot place the message, and then only to choose a route. Every fact in the reply comes from a tool result or a cited knowledge section.

```mermaid
flowchart TD
    Start(["Guest message or button action"]) --> Sup
    Sup["supervisor<br/>rules, no model call<br/>splits clauses, reads stated constraints<br/>reads the restaurant clock for order-related turns"]

    Sup -->|"plan names branches"| Avail["availability<br/>kitchen engine per dish"]
    Sup --> Menu["menu<br/>prices and listings"]
    Sup --> Know["knowledge<br/>cited answer"]
    Sup --> Draft["draft<br/>explicit changes only"]
    Sup --> Serv["service<br/>simulated request"]
    Sup --> Ord["orders<br/>read-only status"]
    Sup --> Kit["kitchen<br/>session stock for every dish"]
    Sup --> Wx["weather<br/>scripted, live or labelled fallback"]
    Sup -->|"rules cannot place it"| Int["interpret<br/>1 model call, must pick 1 tool<br/>cannot run draft or service"]
    Sup -->|"small talk or clarification"| Resp

    Int -->|"validated choice, same planning code"| Avail
    Int --> Know
    Int --> Kit
    Int -->|"model unavailable: honest clarification"| Resp

    Kit --> Rec["recommend<br/>rank and validate, no tool or model"]
    Wx -->|"for suggestions"| Rec
    Wx -->|"weather question"| Resp
    Avail --> Resp
    Menu --> Resp
    Know --> Resp
    Draft --> Resp
    Serv --> Resp
    Ord --> Resp
    Rec --> Resp
    Resp["respond, deferred: runs once after every branch<br/>deterministic reply, allergen notice, memory update"] --> Done(["Reply, citations, suggested actions,<br/>steps as they ran"])
```

- **Branches run concurrently** in one LangGraph superstep. `recommend` waits for both `kitchen` and `weather`. A failed or timed-out branch is reported, and the other branches still answer (`partial`).
- **Per-turn budget** (`WorkflowBudget`): 12 graph steps, 6 tool calls, 4 generative calls, 1 provider fallback, 2 embedding requests, 1 corrective retrieval, 30 s. LangGraph's recursion limit is 6 supersteps.
- **Usage protection** before a message runs: 600 characters, 15 AI messages per session, 5 per minute per visitor address, 200 provider calls per day across all visitors, and 4 messages at once. When a limit is reached, rules, quoted knowledge, drafts and service requests keep working without a model.
- **Side effects need an explicit request.** A model's choice of `change_draft` or `request_service` only becomes a suggested action that the guest confirms with a button. No node confirms, resumes or changes an order.

## Knowledge retrieval (RAG)

`backend/app/rag/` answers restaurant questions from eight curated Markdown documents plus sections generated from the menu seed and the service schedule: 119 sections in all. Prices, stock, waiting times and order status are never in the knowledge base. Questions about them go to the database tools.

```mermaid
flowchart TD
    Q["Question"] --> A["Query analysis, deterministic<br/>topics, dishes, allergy, live-data needs<br/>broad policy question, food complaint"]
    A -->|"greeting"| NN["Not needed"]
    A -->|"only live data"| TO["Database tools answer"]
    A -->|"retrieve"| RW["Rewrite with the knowledge base's words<br/>metadata filters, allergen lists only if named"]
    RW --> BM["BM25 keyword search"]
    RW --> SEM["Semantic search: one cached Gemini query embedding<br/>only with live calls, a key and a current index"]
    BM --> RRF["Reciprocal Rank Fusion, k = 60"]
    SEM --> RRF
    RRF --> RR["Rerank the top 12<br/>hand-set features, not a learned model"]
    RR --> G{"Relevance gate<br/>coverage at least 0.5, or semantic z at least 3"}
    G -->|"insufficient"| CR["One corrective cycle<br/>spelling, relaxed filters"]
    CR --> G2{"Gate again"}
    G2 -->|"insufficient"| AB["Abstain: 'I won't guess'"]
    G2 -->|"sufficient"| EV
    G -->|"sufficient"| EV["Up to 4 sections<br/>plus allergen notice sections"]
    EV --> K{"Answer kind"}
    K -->|"policy, service, offers, dietary, allergen"| QT["Quote whole sections<br/>exceptions and negations kept"]
    K -->|"descriptive: menu, FAQ, history"| LLM["One generative call, if enabled"]
    LLM --> V{"Grounding validation<br/>sources, numbers, polarity, exceptions, allergens"}
    V -->|"passes"| OUT["Cited answer"]
    V -->|"fails, or no model"| EX["Extractive: quote the sections"]
    QT --> OUT
    EX --> OUT
```

- **Default behaviour:** with live calls off, retrieval runs by keyword and answers are quoted or extracted. No embedding or generation request is sent.
- **Broad and specific policy questions:** "What are your restaurant policies?" always gets the policy overview section alone. A specific question never sees the overview and gets its own rule's section.
- **The index** (`backend/knowledge/index/`) is used only if its manifest matches the current corpus, model, dimensions and formats. Otherwise retrieval falls back to keyword search and logs why. Rebuilding it takes about 6 explicit Gemini requests ([backend/README.md, Refreshing the index](backend/README.md#refreshing-the-index)).

## Human-in-the-loop ordering

The order review is its own LangGraph (`backend/app/ordering/graph.py`). No step calls a language model. The graph pauses with `interrupt()` and resumes only with the guest's own decision. Nothing confirms an order except the guest's explicit `POST /api/orders/confirm`.

```mermaid
sequenceDiagram
    autonumber
    actor Guest
    participant App as Browser app
    participant API as FastAPI /api/orders
    participant Graph as Order graph
    participant DB as SQLite

    Guest->>App: Review with AI Assistant
    App->>API: POST /review with dishes and note, as a stream
    API->>Graph: evaluate draft, seating and session stock
    Graph-->>App: kitchen steps as they happen
    Graph->>Graph: interrupt with the summary, version 1
    API-->>App: result, awaiting_customer, one open question
    Guest->>App: Serve 5 now, 1 later
    App->>API: POST /decision with version 1
    API->>Graph: resume with the decision, record it, evaluate again
    Graph->>Graph: interrupt, version 2, ready_to_confirm
    API-->>App: review version 2
    Guest->>App: Confirm Order
    App->>API: POST /confirm with version 2 and an idempotency key
    API->>Graph: execute
    Graph->>DB: one transaction: revalidate, deduct stock once, store order, clear draft
    API-->>App: 201 with the order, or the same order on a retry
    Note over API,Graph: An old version gets 409 review_stale. A changed draft, seating or kitchen gets 409 review_changed with the new review.
    Note over API,Graph: A review expires 15 minutes after its last recalculation, and the guest reviews again. The chat can report status but never confirms.
```

- **Decisions:** serve split or together for a partly ready dish; reduce, replace or remove a dish that is short, sold out or paused; continue with a busy kitchen's longer estimate; edit; or cancel. Each decision is recalculated into a new review version. There are at most 40 versions per review and 8 supersteps per run.
- **Safety:** one open review per session. The checkpoint binds the session, version, draft revision, lines, note, seating and kitchen fingerprint. The session token is never in a checkpoint or log. A restart loses open reviews, which never reserved stock; placed orders are in SQLite.

## Data

SQLite through SQLAlchemy, schema version 9, created and seeded on start and upgraded in place from older versions. Everything in it is temporary demo data. Each visitor's session has its own copy of the kitchen stock, so visitors never affect each other.

| Table | Holds |
| --- | --- |
| `menu_items`, `kitchen_seed` | The shared 36-dish catalog (prices in integer paise) and each dish's starting stock, rebuilt from `app/seed/` on every start |
| `demo_sessions`, `session_inventory` | Each visit (only the SHA-256 of its cookie token is stored) and that visit's own stock, in pieces |
| `order_drafts`, `session_preferences` | The editable draft order with a revision, and stated allergies, diet and spice preferences |
| `orders`, `order_items`, `kitchen_commits` | Confirmed orders with their serving choices, and one stock deduction per confirmation, unique by key |
| `service_requests` | Simulated water, tissues, cleaning, cutlery and bill requests |
| `ai_requests`, `ai_daily_usage` | One row per AI message (status, usage and the stored answer for replays, never the message text) and provider calls per UTC day |

Kept **in memory only**, and lost on restart: open order reviews (15-minute lifetime), the last 12 chat messages per session, and the workflow history (30 runs per session, 30 minutes). Sessions end after 30 idle minutes, with at most 50 active at once. The full schema and migrations are in [backend/README.md, Data](backend/README.md#data).

## API

JSON with camelCase fields, money in integer paise, one error shape with a `requestId`. Session routes use an HttpOnly cookie (`baratie_session`, `Path=/api`, `Secure` in production). The full contracts are in [backend/README.md, API](backend/README.md#api). With `BARATIE_API_DOCS=true` (the local default), interactive docs are at `/api/docs`.

| Area | Endpoints |
| --- | --- |
| Health | `GET /api/health` (liveness), `GET /api/ready` (database answers: the Render health check) |
| Menu and hours | `GET /api/menu`, `GET /api/service-hours`, `POST /api/cart/quote` |
| Sessions | `POST /api/sessions`, `GET` and `PATCH /api/sessions/current`, `POST /api/sessions/reset`, `GET /api/sessions/current/inventory` |
| Assistant | `POST /api/assistant/message` (a message or an explicit action), `GET` and `PUT /api/assistant/draft` |
| Service | `POST /api/services/request` |
| Orders | `POST /api/orders/review` (JSON or SSE), `/decision`, `/confirm`, `/cancel`, `GET /api/orders/{orderId}`, `GET /api/orders/reviews/{reviewId}` |
| Workflow | `GET /api/workflow/runs`, `GET /api/workflow/runs/{runId}`, `GET /api/workflow/events` (SSE, resumable with `Last-Event-ID`) |

## Local setup

Requirements: Node.js 20.9+ (tested with 26.15.1) and npm, [uv](https://docs.astral.sh/uv/) with Python 3.12 (`uv sync` finds or installs it for the backend), and Google Chrome for the browser tests. `bash scripts/render-build.sh` is stricter: it needs `python3` on `PATH` to be 3.12 with pip, and uv 0.13.14 (see the [reviewer demo](#reviewer-demo)). Nothing needs Docker or a database server.

```bash
npm ci
(cd backend && uv sync)
```

Choose how to run it:

| Goal | Commands | Open |
| --- | --- | --- |
| UI only, simulated kitchen, no backend | `npm run dev:mock` | http://localhost:3000 |
| Live app in development | Terminal 1: `cd backend && uv run python -m app`<br/>Terminal 2: `BARATIE_API_ORIGIN=http://127.0.0.1:8000 npm run dev` | http://localhost:3000 |
| Production configuration, one service | `bash scripts/render-build.sh`<br/>`backend/.venv/bin/python backend/scripts/render_local.py --port 8400` | http://127.0.0.1:8400 |
| Backend alone, with API docs | `cd backend && uv run python -m app` | http://127.0.0.1:8000/api/docs |

`uv run python -m app` stores its database in `backend/data/baratie.sqlite3`; delete the file to start fresh. `render_local.py` uses a temporary database that it deletes on exit.

**Optional: real models.** Keys are only read on the backend. Put them in `backend/.env` (copy [backend/.env.example](backend/.env.example)) or in the environment: set `BARATIE_AI_LIVE_CALLS=true` and `CEREBRAS_API_KEY` and/or `GEMINI_API_KEY`. Live calls spend provider quota. Cerebras's free trial and Google's free tier have their own limits ([backend/README.md, Provider notes](backend/README.md#provider-notes)). Never put a key in a `NEXT_PUBLIC_` variable.

## Configuration

Backend settings come from the environment, then `backend/.env`, then the defaults. [backend/.env.example](backend/.env.example) lists every setting with its default and range. An invalid value stops the server with exit code 2 and names the variable, never its value. The most important ones:

| Variable | Default | What it does |
| --- | --- | --- |
| `PORT`, `BARATIE_HOST` | `8000`, `127.0.0.1` | Where Uvicorn listens. Render sets `PORT`; render.yaml binds `0.0.0.0` |
| `BARATIE_ENVIRONMENT` | `development` | `production` marks the session cookie `Secure` (HTTPS only) |
| `BARATIE_DATABASE_PATH` | `data/baratie.sqlite3` | SQLite file, relative to `backend/` |
| `BARATIE_FRONTEND_DIR` | empty | Serve the static export, such as `../out`, on the same origin |
| `BARATIE_API_DOCS` | `true` | `/api/docs` and `/api/openapi.json` |
| `BARATIE_TRUSTED_PROXY_HOPS` | `0` | Proxies that append to `X-Forwarded-For`. `1` on Render. Used only for the per-address AI limit |
| `BARATIE_AI_LIVE_CALLS` | `false` | Allows model and embedding requests. Off means none can be sent, even with keys |
| `CEREBRAS_API_KEY`, `GEMINI_API_KEY` | empty | Provider keys, backend only |
| `BARATIE_RAG_SEMANTIC_SEARCH` | `true` | Semantic search (needs live calls, the Gemini key and a current index) |
| `BARATIE_WEATHER_MODE` | `scripted` | `live` asks Open-Meteo with a labelled fallback; scripted uses `BARATIE_WEATHER_SCENARIO` (`sunny`) |
| `BARATIE_LANGSMITH_TRACING`, `LANGSMITH_API_KEY` | `false`, empty | Optional sanitized trace export |
| `BARATIE_MAX_AI_MESSAGES_PER_SESSION`, `BARATIE_MAX_AI_REQUESTS_PER_MINUTE_PER_IP`, `BARATIE_MAX_AI_CALLS_PER_DAY` | `15`, `5`, `200` | Usage protection |

Frontend build variables ([.env.example](.env.example)):

| Variable | What it does |
| --- | --- |
| `NEXT_PUBLIC_BARATIE_MODE` | `live` (default) or `mock`, fixed at build time |
| `BARATIE_API_ORIGIN` | Server-side `/api` proxy for `npm run dev` and `npm start` |
| `BARATIE_STATIC_EXPORT=1` | Set by `npm run build:static`: writes the static export to `out/` |
| `NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO` | Mock builds only: `auto`, `available`, `partial`, `sold_out`, `busy` or `error` |

## Deploying to Render

[render.yaml](render.yaml) describes one [Render Free](https://render.com/docs/free) web service: 512 MB RAM and 0.1 CPU, an ephemeral disk, and sleep after 15 idle minutes. FastAPI serves both the API under `/api` and the customer app's static export. The [public demo](https://baratie-04pe.onrender.com/) uses this architecture. The resource measurements below come from local tests.

- **Build command:** `bash scripts/render-build.sh`. It runs `npm ci` and `npm run build:static` (live mode), installs uv 0.13.14, runs `uv sync --project backend --locked --no-dev --compile-bytecode` on the platform's Python 3.12.16 (uv downloads no Python), and checks that the backend imports. Node is pinned to 26.15.1 with `NODE_VERSION`.
- **Start command:** `cd backend && exec .venv/bin/python -m app`: one Uvicorn worker on `0.0.0.0:$PORT`. The health check is `/api/ready`.
- **Settings in render.yaml:**
  - `BARATIE_ENVIRONMENT=production`, `BARATIE_FRONTEND_DIR=../out`, `BARATIE_API_DOCS=false`, `BARATIE_TRUSTED_PROXY_HOPS=1`, `OPENBLAS_NUM_THREADS=1`.
  - The safe defaults: model calls off, tracing off, scripted weather.
  - `CEREBRAS_API_KEY`, `GEMINI_API_KEY` and `LANGSMITH_API_KEY` are named only (`sync: false`), so Render asks for them in the Dashboard. Leave them empty to run without them.
  - There is no keepalive.
- **Steps:**
  1. Push the repository to GitHub or GitLab.
  2. In the Render Dashboard, create a **Blueprint** from the repository; Render reads `render.yaml` from the root.
  3. Leave the three keys empty, or enter them and set `BARATIE_AI_LIVE_CALLS=true`.
  4. Deploy, and wait for `/api/ready` to pass.
  5. Run the [reviewer demo](#reviewer-demo) against the Render URL, and verify the items in [Project status](#project-status) marked outstanding.
- **Storage:** the SQLite file lives on the ephemeral disk. A restart, redeploy or wake-up starts with a fresh, seeded database. Open visits then get a clean "session expired" and start a new visit. Placed orders, chat memory and workflow history do not survive.
- **Static export vs `next start`:** Next does not support Cache Components, Partial Prefetching, rewrites or its image optimizer in an export, so the export build turns them off. Pages unmount on navigation instead of staying hidden in React `<Activity>`. The visit itself is kept, but Watch Your Order returns on its Kitchen tab after Back and Forward. Food photos are served as they are.
- **How files are served** (`backend/app/frontend.py`):
  - Only files inside `out/` can be reached (no dot files, symbolic links or source maps). `/menu` serves `menu.html`, `/menu/` redirects, and unknown paths get the export's 404 page.
  - `/_next/static/` is cached as immutable, and pages are revalidated.
  - `/api` keeps its own JSON errors and event streams.

**Verified locally in Phase 13.** An independent QA run reproduced the locked build. 55 browser journeys against the export and 48 focused backend tests passed, and a scan of 140 browser files found no credential. With Render Free's limits emulated locally (0.1 CPU, 512 MiB, no swap), the service was ready in **14.46 s** and peaked at **131.9 MiB** during the smoke test. A separate measurement of 48 visits through the API and the export peaked at **149 MiB**.

```bash
bash scripts/render-build.sh
backend/.venv/bin/python backend/scripts/render_local.py --check --limits   # render.yaml's settings, emulated limits, one smoke visit, JSON report
E2E_LIVE_FRONTEND_DIR=out npm run test:e2e:live                              # every live journey against the export
(cd backend && .venv/bin/python scripts/measure_memory.py --frontend-dir ../out --max-rss-mib 512)
npm run scan:bundle:static                                                  # clean checkout only: refuses where .next or out/ exists
```

## Testing

| Suite | Command | What it covers |
| --- | --- | --- |
| Backend | `cd backend && uv run pytest` | Every endpoint, both graphs, kitchen rules, retrieval and grounding, limits, restarts, schema upgrades, static serving, render.yaml. Each test uses its own temporary database, outbound sockets are blocked, and providers are mocked |
| Backend lint | `cd backend && uv run ruff check . && uv run ruff format --check .` | |
| Frontend unit | `npm test`, `npm run typecheck`, `npm run lint` | Vitest, TypeScript, ESLint |
| Mock browser | `npm run test:e2e` | Playwright against the in-browser kitchen, desktop and a 360×740 phone |
| Live browser | `npm run test:e2e:live` | Playwright against an isolated real backend on a temporary database, with model, semantic search and weather off |
| Static export | `E2E_LIVE_FRONTEND_DIR=out npm run test:e2e:live` | The same live journeys, plus direct loads, refresh, 404 and private paths on the export |
| Bundle safety | `npm run scan:bundle`, `npm run scan:bundle:static` | No credential-shaped string or canary in any browser file |

Run the browser suites one at a time: each uses one Chrome worker and one server. Details, options and the test clock are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Evaluation

The assistant was evaluated offline on 53 restaurant questions in `backend/evaluation/`. Every rule and result is in [backend/evaluation/README.md](backend/evaluation/README.md). Read the numbers with these limits in mind:

- **AI-only labels.** An AI assistant wrote the questions, references and labels, and another AI reviewed them. No person has reviewed them.
- **Small sample.** 53 cases, of which 22 are retrieval positives and 11 negatives. One case moves a rate by 2 to 9 points.
- **Model off.** No generative model was called. The bounded live generation command exists but has not been run, so answer quality with a live model is unmeasured.
- **Frozen scope.** The benchmark runs on a frozen copy of the knowledge base from before the service-hours and restaurant-policy updates (knowledge `5aed7262526b39e1`, 103 sections) with an all-day schedule. The current 119-section knowledge base has not been re-benchmarked.
- **Fixes after evaluation.** Two dietary defects the routing run found were fixed afterwards, so those two cases are not an unseen test.

**Retrieval** (K = 4, the same corpus, index, 33 questions and cached Gemini query vectors for every method):

| Method | Precision@4 | Recall@4 | MRR | Hit rate | Negatives with no unrelated chunk |
| --- | --- | --- | --- | --- | --- |
| Semantic | 0.295 | 0.909 | 0.924 | 1.000 | 1 / 11 |
| Hybrid BM25 + semantic (RRF) | 0.307 | 0.909 | 0.879 | 0.955 | 1 / 11 |
| Adaptive pipeline | 0.261 | 0.773 | 0.788 | 0.864 | 10 / 11 |

The adaptive pipeline returns fewer sections. Of what it returned, 0.779 was relevant. It trades recall for staying silent on questions the knowledge base cannot answer.

**Routing** (all 53 cases through the real orchestration, one fresh session each, model off):

| Measure | Result |
| --- | --- |
| Intent | 44 / 53 (0.830) |
| Tool selection (exact set) | 45 / 53 (0.849) |
| Outcome | 41 / 53 (0.774) |
| Constraints | 112 / 132 (0.849) |
| Task completion (every check passes) | 35 / 53 (0.660) |
| Provider calls | 0 |

There were no unexpected orders, draft changes or service requests. The weakest area is availability questions about quantities or the whole cart ("How long would six idlis take?"): three of five went to the knowledge base, which abstained.

```bash
cd backend
uv run python -m evaluation.dataset           # validate the dataset against its sources
uv run python -m evaluation.routing_eval      # offline, about 5 s
uv run python -m evaluation.retrieval_eval    # offline, uses the committed query cache and frozen index
uv run python -m evaluation.generation_eval   # dry run; --live would send bounded model calls
```

Both commands run offline and write their reports to `evaluation/reports/` unless `--output` is given. Rerun on the current code (with `--output` to temporary files), the routing and retrieval totals matched the stored reports. Because later changes added a `clock` tool and changed policy routing, individual cases can still differ ([backend/evaluation/README.md](backend/evaluation/README.md#frozen-knowledge-service-hours-phase-a)).

## Limitations

- **Rules first, model off by default.** A fresh checkout makes no model calls. Messages the rules cannot place get an honest clarification. Some phrasings are missed. For example, the guide's own example "Add two idlis" and "Please add 2 idlis" are not read as draft changes with the model off, while "Add 2 idli" is. Some questions about quantities go to the knowledge base instead of the kitchen. A peanut-allergy answer can cite an unrelated gluten section.
- **Live models barely exercised.** Providers have passed one live smoke reply each. How well a real model routes messages, and what its generated answers are like, are not measured.
- **Simulated restaurant.** Stock, waiting times, kitchen stages and service requests are simulated, with no payment and no staff notification. Recommendations are one serving of each dish, and party size in a request ("for 4 of us") is not read.
- **Temporary storage.** SQLite on an ephemeral disk. Open reviews, chat memory and workflow history are in memory. A restart ends every visit.
- **One process.** One Uvicorn worker on one SQLite file. This is meant for a demo, not for scale. Render Free sleeps when idle, and the first request after a sleep waits for a cold start (14.46 s to ready under emulated limits locally, and not yet measured on Render).
- **Hosting checks still open.** The proxy hop count, event timing and wake time after idle sleep remain unverified. The LangSmith export has not reached a live project.
- **Evaluation scope.** The evaluation uses AI-written and AI-reviewed labels, 53 cases, the model off and a frozen knowledge base ([Evaluation](#evaluation)).
- **Browser details.** Only Chrome is tested. A draft synced from one tab can overwrite edits made in another tab of the same visit.

The backend's full list is in [backend/README.md, Known limitations](backend/README.md#known-limitations).

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| Aaru says "The AI assistant isn't available right now" or asks for more detail | Expected with `BARATIE_AI_LIVE_CALLS=false`. Rephrase with a dish name or a clear request, use a guide example, or enable a provider |
| `429 ai_rate_limited` | 5 AI messages per minute per visitor address by default. Wait a minute. Buttons never count |
| The page keeps starting a new visit, or the API returns `401 session_required` | The cookie is `Secure` with `BARATIE_ENVIRONMENT=production`, so it is sent only over HTTPS or to a loopback address (checked in Chrome at `127.0.0.1`). Use `development` to test over plain HTTP from another device |
| `401 session_expired` after a restart | The database was recreated (as on Render Free). The app starts a new visit. Open reviews are lost on any restart |
| Exit code 2, "BARATIE_FRONTEND_DIR ... run npm run build:static" | The export is missing or unfinished. Run `npm run build:static` or `bash scripts/render-build.sh` |
| Exit code 2, "Invalid configuration" | A setting is out of range. The message names the variable |
| Next build error about `BARATIE_STATIC_EXPORT` | An export cannot be combined with `BARATIE_API_ORIGIN` or `BARATIE_DIST_DIR`. Unset them |
| The log says `embedding index stale` | The knowledge changed since the index was built. Retrieval runs by keyword. Rebuild with `uv run python -m app.rag build --live` (about 6 Gemini requests) |
| `npm run test:e2e` stops at once | Port 3100 is taken. Set `E2E_PORT` |
| `npm run test:e2e:live` cannot find Python | Run `cd backend && uv sync` first |
| `render-build.sh` fails in `uv sync` (Python 3.14 found) or with `No module named pip` | `python3` on `PATH` must be 3.12 with pip. Follow the Python steps in the [reviewer demo](#reviewer-demo) |
| `npm run scan:bundle:static` refuses | It needs a checkout without `.next` and `out/` |
| `render_local.py --limits` fails to start | It needs systemd with delegated cpu and memory controllers. Run it without `--limits` |
| A build reads unexpected variables | `next build` loads root `.env*` files. Move them aside for a clean build |

## Documentation map

| Document | Contents |
| --- | --- |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Build modes, scripts, test suites and the test clock, how the live app uses the backend, mock scenarios, frontend internals, project layout |
| [backend/README.md](backend/README.md) | Every endpoint and error, sessions, service hours, the kitchen engine, orders, workflow history, LangSmith, providers, usage protection, retrieval, orchestration, data, configuration, backend tests |
| [backend/evaluation/README.md](backend/evaluation/README.md) | The dataset, provenance and review, scoring rules, results and failure examples |
| [render.yaml](render.yaml), [scripts/render-build.sh](scripts/render-build.sh), [backend/scripts/render_local.py](backend/scripts/render_local.py) | Deployment configuration and the local production runner |

## Photo credits

Dish photos are from Wikimedia Commons under CC0, public domain, CC BY or CC BY-SA licences, cropped and resized. The attributions are listed on the app's `/credits` page, in [public/food/CREDITS.md](public/food/CREDITS.md) and in `src/data/foodImageCredits.json`. Baratie, its history and its staff are fictional.
