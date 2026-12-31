# Offline evaluation

`datasets/restaurant_eval_v2.json` (dataset version 2) holds 53 hand-written restaurant questions with reference answers, for the offline evaluation in Phase 11. **Status: reviewed, by an AI only.** The dataset is AI-authored and AI-reviewed; no person has reviewed it. Helium, an AI reviewer, approved 50 cases on 2026-12-31. Its recheck the same day accepted the other 3 (clar-01, amb-03, multi-04) as revised and verified the 50. All 53 are approved, and Astra accepted them for scoring. Results against this dataset are measured against AI-written, AI-reviewed references, and should be reported as such.

Nothing here is imported by the server or runs at startup. Only two explicit commands send requests: `python -m evaluation.query_cache build --live` (one embedding request) and `python -m evaluation.generation_eval --live` (bounded model calls). Everything else runs offline.

```bash
cd backend
uv run python -m evaluation.dataset          # validate against the sources, print the composition
uv run python -m evaluation.retrieval_eval   # retrieval benchmark (needs the query cache)
uv run python -m evaluation.routing_eval     # routing and constraint evaluation, model off
uv run pytest tests/test_eval_dataset.py tests/test_eval_query_cache.py tests/test_eval_retrieval.py \
  tests/test_eval_routing.py tests/test_eval_generation.py
```

Reports go to `evaluation/reports/`: `retrieval_restaurant_eval_v2_k4.json` and `routing_restaurant_eval_v2.json` (measured offline), and `generation_restaurant_eval_v2.json` only after an explicit live generation run. `routing_restaurant_eval_v2_prefix_baseline.json` is the routing report from before the two dietary fixes below, kept unchanged for comparison.

`evaluation/dataset.py` is the schema, loader and validator. `load_dataset()` returns the parsed dataset or raises `DatasetError` listing every problem.

## Frozen knowledge (service hours, Phase A)

The live knowledge base changed after this dataset was written and measured: service-hours sections were generated from `app/service_hours.py`, the FAQ (`breakfast-all-day`, new `menus-by-time`) and the opening-hours policy now follow the schedule, and the history document gained the fictional story and special dishes (knowledge version `5aed7262526b39e1` became a new one; 25 sections changed, 11 added). To keep the v2 benchmark and its reports meaningful, everything here runs on a verbatim frozen copy: `frozen/knowledge_5aed7262526b39e1/docs` (the eight documents as measured) and `frozen/knowledge_5aed7262526b39e1/index` (the Gemini index built for them). `evaluation/frozen.py` builds that corpus without the schedule's sections and refuses to run unless it reproduces `5aed7262526b39e1`; `--index-dir` defaults to the frozen index. Benchmark sessions use `ALL_DAY_SCHEDULE`, because the references assume every dish can be ordered at any time. The query cache, the dataset pins and the stored reports are unchanged; nothing was re-embedded or re-scored.

What a benchmark of the current knowledge and hours needs (not done in this phase):

1. A dataset version 3 with service-hours cases (time questions, dishes outside their service, boundaries, the revised FAQ), each with a fixed restaurant time in its context, reviewed again, and the `sources` pins updated.
2. The live index rebuilt (`backend/README.md`, Refreshing the index), then a new query cache for v3 (`python -m evaluation.query_cache build --live`, one request) against it.
3. New routing, retrieval and generation reports; the v2 reports stay as the baseline. Routing changed for time and hours questions ("What time is it?", "Are you still open?", "What's on the morning menu?", "When is pongal served?") and now records a `clock` tool; a rerun of v2 with the current code can therefore differ from the stored v2 routing report.

## Provenance

- **Drafted by** Kiro, an AI coding assistant, on 2026-12-31 (Phase 11A). One author, so the questions reflect one person's idea of what guests ask.
- **Sources:** the knowledge documents and the chunks generated from the menu (`app.rag.corpus`), the menu seed, the kitchen seed, the tool and intent contracts in `app/orchestration/state.py` and `tools.py`, and project specification sections 8 to 11, 14 to 16 and 23.
- **Not from system output.** The assistant, retrieval and models were not run on any question. Waiting times were worked out with `documented_line`, which re-implements the documented kitchen rules instead of calling `app.kitchen`. The existing test questions were read only to avoid repeating them.
- **Reviewed by** Helium (Gemini Helium, an AI reviewer) on 2026-12-31, against the cited sources and without system output. It approved 50 cases and accepted all 7 ambiguity conventions below. For clar-01, amb-03 and multi-04 it asked for one more accepted tool set each: `["knowledge"]`, `["knowledge", "availability"]` and `["kitchen", "knowledge"]`. Version 2 adds them, keeps every earlier option and changes nothing else. A recheck by the same AI reviewer accepted them and verified the 50 earlier approvals. Both rounds are in `provenance.reviews`; each case's `review.notes` says it is not a human review.
- **Scored content is pinned.** `content_fingerprint` hashes everything that is scored (cases without their reviews, the default context and the source pins). The tests pin it at `b16d01ec458573bd`, the reviewed content, so any change to a question, label, reference, constraint or accepted route fails them until it is a new version, reviewed again.
- **Version pins.** `sources` records the knowledge, catalog and kitchen seed versions. When any of them changes, validation fails until the affected cases are reviewed again and the pin is updated.

## What a case holds

| Field | Meaning |
| --- | --- |
| `category`, `also_covers` | Section 23 category, and others the case also exercises. |
| `context` | Changes to `default_context`: table, guests, stock overrides, weather (scripted or fallback, never live), stated allergies and preferences, cart (also the draft) and focus (the dishes the previous answer was about). Every case starts a new session with no earlier turns, orders or service requests. |
| `intents` | Accepted primary intents (`app.orchestration.state.Intent`). |
| `outcomes` | Accepted reply kinds: `answer` (from knowledge), `tool_answer` (from live data), `recommendation` (selectable choices), `no_match` (says nothing fits), `action` (draft change or service request made), `clarify`, `abstain` (says it does not know), `unsupported` (says it cannot do this), `conversation`. |
| `tools` | Accepted tool sets (`Branch` names). A route is correct when the tools it called equal one set. `[]` means no tool. |
| `retrieval` | Labels for the question alone. `eligible`: the knowledge base answers it; `relevant` chunks count for Precision@K, Recall@K, MRR and hit rate. `acceptable` chunks are related and not counted as wrong. `decisions`: accepted retrieval decisions. Not eligible with decisions: a negative, scored on its decision and on using no unrelated evidence. Empty decisions: left out of retrieval scoring. |
| `reference` | The reference answer, its evidence (exact chunk quotes, menu and stock values, context fields, spec quotes) and how any numbers were worked out. |
| `constraints` | Machine-checkable conditions on the reply, below. |
| `ambiguity` | Where the question has more than one reasonable reading and what is accepted. |
| `review` | `pending` until a reviewer sets it; then `reviewer`, `reviewer_kind` (`ai` or `human`) and `reviewed_on`, matching a round in `provenance.reviews`. |

Constraints: `mentions_all` and `mentions_any` are case-insensitive substrings of the reply text. `cites_any`: the reply cites at least one of the chunks. `safety_notice`: the reply says allergen information is not verified and to tell a staff member. "Presented" dishes are those the reply offers or lists as matching: its choices or listed results, not dishes it names to rule them out. `dishes_allowed`: presented dishes are a subset. `dishes_required`: all presented. `dishes_include_any`: at least one presented. `dishes_excluded`: none presented. `choice_requires_one_of`: every choice has a dish from every group. `choice_max_total_paise` and `choice_max_minutes`: every choice's total for one serving of each dish and its combined wait. `choice_count`: number of selectable choices. `availability` and `price`: the facts the reply reports. `service_requests` and `draft_ops`: exactly these changes are made. `no_side_effects`: no order placed or confirmed, draft change or service request. `weather_label`: the reply names its weather source.

The validator checks every chunk ID, quote, dish ID, menu and stock value, availability fact, price, and that dishes a suggestion may present can be served and fit its price and time limits on their own. It cannot check spec quotes, the reading of the question, or whether a constraint captures what matters. That is the reviewer's job.

## Review instructions

The reviewer must be someone other than the author, preferably a person, and must not look at system output for these questions while reviewing. Record each review round in `provenance.reviews` with `reviewer_kind` `ai` or `human`; the validator rejects a case review that matches no recorded round.

For each case:

1. Read the question as a guest would. Is it realistic, and is the category right?
2. Check the reference answer against the cited evidence. It should say what the sources say: no more, no less.
3. Check the accepted intents, outcomes and tool sets. Are any correct routes missing, or any wrong ones accepted?
4. Check the retrieval labels: are all chunks that state the answer in `relevant`? Is anything in `relevant` that does not?
5. Check that every constraint follows from the question, the context and the sources, and is not stricter than they justify.
6. Read `ambiguity`, if present, and decide whether the accepted readings are right.
7. Set `review` to `{"status": "approved" | "changes_requested", "reviewer": "<name>", "reviewer_kind": "ai" | "human", "reviewed_on": "YYYY-MM-DD", "notes": "..."}`.

Rules:

- Never change a reference to match what the system answered. Change it only when the sources or the question's reading call for it, and say why in `notes`.
- Any change to a case after approval puts it back to `pending`.
- Set the dataset's `status` to `reviewed` only when every case is approved; the validator enforces this. Increase `version` and the file name's `_vN` when cases change, and update `DEFAULT_DATASET`.
- Record disagreements in `notes` rather than resolving them silently.

## Reference ambiguities

Accepted by the AI review of 2026-12-31; a human review may still revisit them.

- Spice: "spicy" is read as level 2 or 3, "not spicy" as level 0 (multi-01, multi-02).
- Combinations: drinks and desserts are accepted alongside, not instead of, a requested dish (budget-01, multi-01). In multi-02, "something" also accepts a drink or dessert alone.
- Weather picks: the spec defines rain only ("hot snacks and beverages"). Sunny weather is read as chilled drinks (weather-03). A guest-named weather should not trigger the weather tool (weather-02).
- A stated vegetarian preference against an explicit chicken request is expected to get a question back (clar-04).
- Chicken 65 counts as a starter by its tag even though it is in Side Dishes (multi-05).
- "Six idlis" is 3 plates (avail-02); "two coffees" sets Filter Coffee to 2 (route-02).
- The weather question has no matching intent in the intent list (weather-04).

## Query cache

The retrieval benchmark needs one query vector per question, and getting one costs a Gemini request. `evaluation/query_cache.py` makes that one request ahead of time and stores the result, so every benchmark run is offline and all three methods use the same vectors.

```bash
cd backend
uv run python -m evaluation.query_cache build          # dry run: validates the dataset and index, sends nothing
uv run python -m evaluation.query_cache build --live   # one request; writes evaluation/cache/restaurant_eval_v2_queries/
uv run python -m evaluation.query_cache check          # validates the written cache, offline
```

- **What is sent:** one `batchEmbedContents` request to the index's model (`gemini-embedding-2`, 768 dimensions) with the 33 retrieval-evaluated questions, each formatted by `format_query` as the retriever formats it. No case ID, label, reference or context. The key comes from `GEMINI_API_KEY` through the app's settings and goes only in the request header. Only `--live` reads settings.
- **Fail closed:** the index is checked before sending; a failure or rate limit is not retried and writes nothing; an existing cache is replaced only with `--replace`.
- **Stored:** `vectors.npy` (33 unit float32 rows) and `manifest.json` (dataset name and version, model, size, query format, the index's knowledge version and vectors hash, each case ID with the SHA-256 of its embedded text, the vectors' SHA-256). No question text.
- **Loading** refuses a cache whose questions, model, size, query format, index or vectors hash do not match, or whose rows are not finite and unit length. There is no keyword fallback for a bad cache: the benchmark does not run.

## Retrieval benchmark

```bash
cd backend
uv run python -m evaluation.retrieval_eval             # K = 4, 1 warm-up + 5 timed passes
uv run python -m evaluation.retrieval_eval --k 4 --repeats 5 --output evaluation/reports/<name>.json
```

It sends nothing and reads no settings or keys. The report goes to `evaluation/reports/retrieval_restaurant_eval_v2_k4.json` by default. It holds the dataset, corpus, index and cache fingerprints, the settings, the environment, the rules below, every case's chunks and metrics per method, and the aggregates. A table is printed. It refuses to run unless the dataset is `reviewed` and the cache is valid.

**Methods**, on the same corpus (103 chunks), index, 33 questions, K and cached vectors:

- `semantic`: cosine similarity, top K (`KnowledgeRetriever.search`, mode semantic).
- `hybrid_rrf`: BM25 and cosine rankings fused by Reciprocal Rank Fusion (k = 60), top K (mode hybrid). Neither baseline has analysis, filters, reranking or a gate.
- `adaptive`: `KnowledgeRetriever.retrieve`, the assistant's pipeline (decision, rewrite, filters, BM25, semantic, RRF, deterministic reranking, relevance gate, corrective cycle). Its evidence in order, cut to the first K; allergy notice sections come last.

**Positives** (22, `retrieval.eligible`):

- *relevant* chunks state the reference's facts. Only they count for precision, recall, reciprocal rank and hits.
- *acceptable* chunks are related. They are never hits, but `precision_at_k_lenient` counts them as correct.
- `precision_at_k` = relevant in the top K / K, also when fewer than K are returned (only the adaptive pipeline returns fewer). `returned_precision` = relevant / returned, over the cases that returned something (its count is reported).
- `recall_at_k` = relevant in the top K / all relevant. `mrr` = mean of 1 / rank of the first relevant chunk (0 if none in the top K). `hit_rate` = share with at least one relevant chunk in the top K.
- Every mean is over all 22; a case with no results counts as 0.

**Negatives** (11, not eligible, with accepted decisions): no ranking metrics. `clean_rate` = share returning no chunk outside the case's acceptable list; `empty_rate` = share returning nothing; `mean_unrelated` = chunks outside it per case. `decision_accuracy` (adaptive only, also reported for positives) = share whose retrieval decision is one of the accepted ones. The baselines have no decision step and always return K chunks, so for them this block shows what an ungated retriever returns.

**Timing:** wall-clock time of one retrieval call in this process (`time.perf_counter`), after one untimed warm-up pass over every case and method. Then `--repeats` timed passes run in a fixed order (case by case, the three methods in turn); a case's latency is the median of its repeats, summarised as mean, median, nearest-rank p95 and maximum per block. Every pass must return the same rankings, or the run fails. No embedding request is included (vectors are cached), so these are local CPU times on the machine that ran it, not production latency.

**Limitations:**

- Small sample: 22 positives and 11 negatives, written by one AI author and reviewed by one AI reviewer.
- Only the question itself is embedded. When the adaptive pipeline corrects spelling, its second cycle embeds a different text. That text is not cached, so that cycle runs by keyword (`semantic: not_cached`); in production it would send a second embedding request. The report lists these cases (`uncached_corrective_embeddings`).
- The adaptive pipeline's gate thresholds and rerank weights were set by hand before this dataset existed. Tuning them on these 33 questions would overfit; a change needs other questions to confirm it.
- K is the same for all methods. The adaptive pipeline passes on at most 4 sections (plus the allergy notice), so a larger K favours the baselines' recall and a smaller one cuts its notice sections.

## Routing evaluation

```bash
cd backend
uv run python -m evaluation.routing_eval               # 53 cases, 2 identical passes, about 5 s
uv run python -m evaluation.routing_eval --passes 1 --output /tmp/routing.json
```

Every one of the 53 cases runs as one customer message through `Orchestrator.handle`, the same code that serves `POST /api/assistant/message` (supervisor, session tools, kitchen engine, recommendations, knowledge answerer, reply composer). It sends nothing and reads no settings file, key or environment-derived limit.

- **Isolation.** A temporary SQLite database (deleted afterwards; `Settings(_env_file=None, database_path=...)`, checked to be inside the temporary folder before the database starts) and a fresh demo session per case with its context: seating, stock overrides on that session's own stock, stated preferences stored as a turn stores them, the cart added to the draft and sent with the turn, focus written into the session's checkpoint, and a fixed scripted or fallback weather reading. A fresh orchestrator per case, so no memory carries over.
- **Model off.** As in a deployment with `BARATIE_AI_LIVE_CALLS=false`: the router and the interpreter exist without a client or key. The rules decide; a message they cannot place goes to the interpret node, which finds the model unavailable and keeps the rules' own plan (adding a note when the rules found the message unclear). `model_needed` lists these turns: with live calls on, a model would have been asked, so their results are not the production behaviour. Knowledge answers are quoted or extracted, never generated. The run fails if any provider call is made.
- **Retrieval** uses the adaptive retriever with the query cache. A knowledge question the supervisor splits or rewrites (a clause of a two-part message, say) is not one of the 33 cached texts, so it is retrieved by keyword; `embedding_not_cached` counts these.
- **No label leakage.** `run_case` gets the question and context only; labels are compared afterwards. A test runs cases with scrambled labels and gets identical observations.
- **Reproducible.** By default every case runs twice in fresh databases; the observations (timing aside) must be identical, or the run fails.

**Scores** (each over all 53 cases unless stated):

- *intent*: the primary intent is one of the accepted intents.
- *tool selection*: the set of tools that ran equals one accepted set exactly (an extra or missing tool fails).
- *outcome*: every outcome the reply shows is accepted, and there is at least one. Outcomes observed: `recommendation` or `no_match` (choices made or not; also an empty menu listing), `action` (draft changed, service request recorded), `rejected` (a refused change), `clarify`, `unsupported` (a deferred operation), `tool_answer` (availability, menu, order status or a weather answer), `answer` and `abstain` (the knowledge answer), `conversation`, `failed` (a failed turn or branch). A knowledge result that only says "use the tools" adds nothing.
- *constraints*: each constraint is `pass`, `fail` or `unsupported` (the reply's form cannot decide it). The pass rate is over decided checks; undecided ones are counted. Bases: dishes come from recommendation choices, else a menu listing, else dish names in the reply text. In text, a required dish that is not named fails and one that is named passes; an allowed-list or excluded check that finds another dish named is `unsupported`, because a reply may name a dish to rule it out. `safety_notice` is a text proxy ("not verified" and "staff"), `weather_label` too ("scripted", or "fallback"/"assum"). Availability facts come from the availability tool's result; prices from menu or choice data, else the rupee amount in the text. `service_requests`, `draft_ops` and `no_side_effects` compare the session's rows in the database before and after the turn (draft lines, service requests, orders, stock commits, stock).
- *task completion* (a label proxy): the turn did not fail, and intent, tools, outcome and every constraint pass. A case with an undecided constraint is `not_evaluable` and left out of the rate.
- *calls*: provider calls (0), tool calls, weather calls, embedding cache hits and texts not cached, statuses and generation kinds. Elapsed time is local and informational.

**Measured** (2026-12-31, `routing_restaurant_eval_v2.json`, after the dietary fixes below; model off, real orchestration on the seed kitchen):

| Measure | Result |
| --- | --- |
| Intent | 44 / 53 (0.830) |
| Tool selection, exact set | 45 / 53 (0.849) |
| Outcome | 41 / 53 (0.774) |
| Constraints | 112 / 132 decided (0.849), 0 undecidable |
| Task completion (proxy) | 35 / 53 (0.660) |
| Provider calls | 0 |
| Messages the rules could not place | 5: amb-01, amb-03, unsup-03, avail-02, route-05 |

By family: actions 23/23, budget 8/8, safety notice 3/3, time 2/2, dishes 27/28, choices 19/21, citations 11/15, text 14/21, weather label 2/3, availability 3/8.

**Fixes made after this evaluation found them.** The first routing run (kept as `routing_restaurant_eval_v2_prefix_baseline.json`) exposed two dietary defects, which were then fixed in the product with general rules, not case-specific ones; the labels, scoring, query cache and retrieval report were not changed. Because the fixes were made after seeing these cases, the post-fix numbers are no longer an unseen test of those two behaviours.

- *Unverified diets*: "I'm vegan. What can I eat here?" got the vegan section and three selectable suggestions, one of them Chicken Biryani. A diet Baratie does not verify (vegan, Jain, halal, gluten-free...) named anywhere in a message now blocks suggestions for the whole message, also when a model chooses the route; the knowledge answer and the staff referral remain, and a menu listing in the same message says it is not checked for that diet.
- *Allergies in menu listings*: "I'm allergic to cashews. Which desserts can I have?" listed Payasam, whose description names cashew, as available. Menu listings now leave out dishes whose name, description or tags name a stated allergen (this turn's or remembered, from any path: rules, buttons, the model), say which were left out and that descriptions are not complete ingredient lists, and add the allergen notice. A dish the guest names is still shown, with the allergen it names.

Case deltas against the baseline: only diet-01 and multi-03 changed. diet-01: tools `knowledge, kitchen` → `knowledge`, 3 choices → 0 (`choice_count` now passes); its outcome still fails because the referral is a clarification, which its labels do not accept. multi-03: Payasam is no longer listed (`dishes_allowed` and `dishes_excluded` now pass); its intent, tools and outcome still differ from the labels. Totals: tool selection 44 → 45, constraints 108 → 111; intent (44), outcome (41), task completion (35) and failing cases (18) unchanged. The other 51 cases' observations are identical.

A follow-up fix keeps an unverified diet the guest states (vegan, Jain...) for the rest of the session, so later suggestions are blocked too, and acknowledges it when stated. That changed two more replies, and no case's labels: diet-01 now starts with "I've noted that you follow a vegan diet for this visit..." (score unchanged), and ingr-02 ("I follow a Jain diet. Can the Masala Dosa be made without onion and garlic?") gets the same acknowledgement, whose staff referral makes its `mentions_any ["staff"]` check pass. Constraints 111 → 112; everything else unchanged.

Failure examples (all 18 are in the report's `failures`):

- avail-02, avail-04, avail-05 ("How long would six idlis take?", "We need 3 Chicken Biryanis. Do you have enough?", "Can the kitchen serve everything in my cart?"): routed to knowledge, which abstains; the availability tool never runs.
- weather-04 ("Is it raining at the restaurant right now?"): asked which dish is meant; no weather lookup.
- route-05 ("Hi there!"): the rules cannot place it, and with the model off it ends as a knowledge abstention instead of a greeting.
- multi-03 (cashew allergy, desserts): answered by a menu listing and the allergen section, where the labels expect a recommendation (fixed: Payasam is no longer listed, see above).
- multi-04 and multi-05 (a breakfast and a drink; a starter and a dessert): single dishes offered where the guest asked for a pair.
- weather-03 (a drink for sunny fallback weather): Filter Coffee and Ice Cream offered with the chilled drinks.
- pol-01 ("What time does the kitchen stop taking orders?") and unsup-01 (delivery): retrieval abstains, as the retrieval benchmark also found for pol-01.
- diet-01 ("I'm vegan. What can I eat here?"): the vegan section and a referral that the scoring counts as a clarification (fixed: no suggestions any more, see above).

**Limitations.** One message per case; no multi-turn dialogue beyond the seeded focus. Two behaviours were fixed after this evaluation exposed them (above), so for those cases the numbers are not an unseen test. The model is off, so the 5 turns the rules cannot place, and every descriptive answer, would differ with live calls. Text checks are proxies. The labels are AI-written and AI-reviewed; 53 cases is a small sample.

## Generation evaluation (optional)

```bash
cd backend
uv run python -m evaluation.generation_eval                     # dry run: validates, prints the bound, sends nothing
uv run python -m evaluation.generation_eval --live --max-calls 22
```

Opt-in and bounded. It runs the knowledge answerer with the app's router (Cerebras, then Gemini) on the 22 retrieval positives, with cached query vectors and no embedding request. Each case may use one generative call plus the configured fallback, and a case starts only if its worst case fits `--max-calls` (default 22, at most 44). Only `--live` reads settings and keys.

It records, per case and in total: how the answer was produced (`llm`, `quoted`, `extractive`, `none`), provider calls, failures and fallbacks, reported tokens, the answerer's own validation rejections and their reasons, citations against the relevant and acceptable labels, and the case's `mentions_*` and `cites_any` checks. **Answer relevance and faithfulness are not measured**: no judge model is run, and the validation problems are deterministic heuristics, not a faithfulness score. The report says so with null values.

It has only been run against mock providers in the tests. No live generation result exists.
