# Baratie: an AI dine-in ordering assistant

Baratie is a fictional South Indian restaurant in Madurai. This project lets a guest pick a table in an animated dining room, order from a 36-dish menu, and finish the order with **Aaru**, an AI dining assistant. Aaru checks the order against a simulated kitchen, asks the guest about anything that needs a decision, and places the order only when the guest confirms it.

The backend is FastAPI with two LangGraph workflows, deterministic routing rules with an optional model, cited answers from a small knowledge base, and SQLite. The browser can watch each workflow run live, step by step.

<p align="center">
  <img src="docs/images/review-decision-desktop.png" width="820" alt="Order review page: Aaru says 5 idlis are ready and one needs a fresh batch in about 17 minutes, and offers three choices: serve 5 now and 1 later, wait and serve all 6 together, or edit the order.">
</p>

## Contents

- [What it does](#what-it-does)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Agent workflow](#agent-workflow)
- [Knowledge retrieval (RAG)](#knowledge-retrieval-rag)
- [Data](#data)
- [Local setup](#local-setup)
- [Configuration](#configuration)
- [Evaluation](#evaluation)
- [Limitations](#limitations)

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

## Local setup

Tested on a Linux laptop whose system `python3` is 3.14. You need:

- Git, and Node.js 20.9+ with npm (tested with Node 26.15.1).
- [uv](https://docs.astral.sh/uv/getting-started/installation/) (tested with 0.13.14). uv installs Python 3.12 for the backend if it is missing. The system Python is not used, and nothing is installed with pip.
- Internet access on the first run, to download the npm and Python packages (and Python 3.12, if needed).
- Google Chrome, only for the browser tests.

No Docker, database server, API key or `.env` file is needed for the basic demo. From a fresh clone:

```bash
git clone https://github.com/MOHANK-07/Restarunt-Agent.git
cd Restarunt-Agent
cp backend/.env.example backend/.env   # optional: only to change settings (see Configuration)
npm run local
```

Open http://127.0.0.1:8000. Ctrl+C stops the server. For a process manager, run `node scripts/local.mjs` directly so SIGTERM reaches the server. Stopping only the npm parent can leave the server running.

`npm run local` ([scripts/local.mjs](scripts/local.mjs)) does the following:

1. It checks Node.js and uv. It refuses to run if a root `.env`, `.env.local`, `.env.production` or `.env.production.local` exists, because `next build` would load it into the browser build. Only the names are checked; the files are not read.
2. It runs `npm ci` from `package-lock.json`.
3. It runs `uv sync --locked --python 3.12` in `backend/`, which creates `backend/.venv` from `backend/uv.lock`.
4. It builds the live app as a static export into `out/` (`npm run build:static`). The build gets a minimal environment, so no backend setting or key can reach the browser bundle.
5. It starts one FastAPI worker on `127.0.0.1`, serving the pages and `/api` on the same origin. The SQLite database (`backend/data/baratie.sqlite3`) is created and seeded with the menu and kitchen stock if it is missing.

Running it again is quick:

- `npm ci` is skipped while `node_modules` matches the lock file.
- The static build is skipped while the app's sources are unchanged.
- The database is kept, so sessions and placed orders survive a restart. Open order reviews, chat memory and workflow history are in memory, so they do not.

Options: `npm run local -- --port 8400`, `--rebuild` (force the static build) and `--reinstall` (force `npm ci`). The static build uses `.next/` and `out/`. After it, rebuild with `npm run build` or `npm run build:mock` before using `npm start` or `E2E_SKIP_BUILD=1`.

Other ways to run it, after `npm ci` and `(cd backend && uv sync --python 3.12)`:

| Goal | Commands | Open |
| --- | --- | --- |
| UI only, simulated kitchen, no backend | `npm run dev:mock` | http://localhost:3000 |
| Live app with hot reload | Terminal 1: `cd backend && uv run python -m app`<br/>Terminal 2: `BARATIE_API_ORIGIN=http://127.0.0.1:8000 npm run dev` | http://localhost:3000 |
| Render's build and settings, temporary database | `bash scripts/render-build.sh`, then `backend/.venv/bin/python backend/scripts/render_local.py --port 8400`. This needs `python3` on `PATH` to be 3.12 with pip, and uv 0.13.14 | http://127.0.0.1:8400 |
| Backend alone, with API docs | `cd backend && uv run python -m app` | http://127.0.0.1:8000/api/docs |

### Starting over

- **Recreated automatically:** `node_modules/`, `backend/.venv/`, `out/`, `.next/` and a new, seeded database. To start with an empty database, stop the server and delete `backend/data/baratie.sqlite3*`.
- **In Git, restored by a clone:**
  - the source code, and the menu and kitchen seeds (`backend/app/seed/`);
  - the schema migrations (`backend/app/database.py`);
  - the knowledge documents and their embedding index (`backend/knowledge/`);
  - the evaluation dataset, query cache, frozen baseline and reports;
  - the dish photos, screenshots, both lock files and both example settings files.
- **Not recoverable from the repository:**
  - an old local database: its sessions, drafts, placed orders, service requests and AI usage counters;
  - chat memory and workflow history, which every restart clears anyway;
  - `backend/.env` and any provider keys in it. Copy the example again, and get keys again from the provider consoles;
  - uncommitted or unpushed changes, local test reports, and git-ignored local notes.

## Configuration

Local settings live in **one file, `backend/.env`**. Create it with `cp backend/.env.example backend/.env`.

- It is git-ignored, and only the backend reads it. The frontend build never sees it, and `npm run local` refuses root `.env` files.
- Real environment variables override it, and the defaults apply to anything it leaves out. [backend/.env.example](backend/.env.example) lists every setting with its default and range. An unchanged copy runs the basic demo with no key and no network use.
- An invalid value stops the server with exit code 2 and names the variable, never its value.
- `npm run local` sets three values itself and ignores them in the file: `PORT` (from `--port`, default 8000), `BARATIE_HOST=127.0.0.1` and `BARATIE_FRONTEND_DIR=../out`.
- No hosting credential belongs in it. [render.yaml](render.yaml) asks for the provider keys in the Render Dashboard instead.

**Optional live features.** Change only these lines in `backend/.env`, then restart `npm run local`:

```bash
BARATIE_AI_LIVE_CALLS=true     # allow model and embedding requests (spends provider quota)
CEREBRAS_API_KEY=...           # one or both keys
GEMINI_API_KEY=...             # Gemini also enables semantic search over the knowledge base
BARATIE_WEATHER_MODE=live      # Open-Meteo weather near the restaurant; no key needed
```

Leave `BARATIE_LANGSMITH_TRACING=false` and the `LANGSMITH_*` keys empty unless you want the optional trace export. Cerebras's free trial and Google's free tier have their own limits ([backend/README.md, Provider notes](backend/README.md#provider-notes)). Never put a key in a `NEXT_PUBLIC_` variable or in a root `.env` file.

The most important settings:

| Variable | Default | What it does |
| --- | --- | --- |
| `PORT`, `BARATIE_HOST` | `8000`, `127.0.0.1` | Where Uvicorn listens. `npm run local` sets both; Render sets `PORT` and render.yaml binds `0.0.0.0` |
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

Frontend build variables. These are set on the command line, not in a file; [.env.example](.env.example) only documents them:

| Variable | What it does |
| --- | --- |
| `NEXT_PUBLIC_BARATIE_MODE` | `live` (default) or `mock`, fixed at build time |
| `BARATIE_API_ORIGIN` | Server-side `/api` proxy for `npm run dev` and `npm start` |
| `BARATIE_STATIC_EXPORT=1` | Set by `npm run build:static`: writes the static export to `out/` |
| `NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO` | Mock builds only: `auto`, `available`, `partial`, `sold_out`, `busy` or `error` |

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
