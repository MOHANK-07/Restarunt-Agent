"""Offline agent routing and constraint evaluation: every reviewed case through the real
orchestration, with the model off.

Each of the 53 cases runs as one customer message through ``Orchestrator.handle`` (the
LangGraph supervisor, the session tools, the kitchen engine, recommendations, the
knowledge answerer and the reply composer), in a fresh demo session of a temporary
SQLite database, with the case's fixed context:

- table and guests: the session's seating;
- stock overrides: written to that session's own stock rows;
- stated allergies and preferences: stored with the session, as a turn stores them;
- cart: added to the session's draft and sent as the turn's cart;
- focus: written into the session's conversation checkpoint;
- weather: a fixed ``WeatherInfo`` (scripted or labelled fallback), never live.

The model is off exactly as in a deployment with ``BARATIE_AI_LIVE_CALLS=false``: the
router and the interpreter exist, but their adapters have no HTTP client and no key
(``model_off_router``), so no provider call can be made. The rules decide every turn;
a message they cannot place goes to the interpret node, which finds the model
unavailable and keeps the rules' own plan (with a note when the rules found the message
unclear). Such turns are counted (``model_needed``): with live calls on, a model would
have been asked. Knowledge answers use the adaptive
retriever with the cached query vectors (``evaluation.query_cache``) and, without a
model, quote or extract sections. Nothing is sent anywhere.

The case's labels are not visible to the run: ``run_case`` gets the question and the
context only. Scoring compares the observed turn with the labels afterwards, and the
README (section "Routing evaluation") lists every rule, proxy and denominator.

    uv run python -m evaluation.routing_eval
    uv run python -m evaluation.routing_eval --output path.json
"""

import argparse
import asyncio
import hashlib
import json
import re
import statistics
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO, cast

from sqlalchemy import func, select

from app.config import DEFAULT_CEREBRAS_MODEL, DEFAULT_GEMINI_MODEL, Settings
from app.database import Database
from app.drafts import DraftOp, DraftService
from app.llm.budget import WorkflowBudget, WorkflowLimits
from app.llm.cerebras import CerebrasAdapter
from app.llm.gemini import GeminiAdapter
from app.llm.router import LLMRouter
from app.models import KitchenCommit, Order, ServiceRequest, SessionInventory
from app.orchestration.interpret import Interpreter
from app.orchestration.preferences import PreferenceStore
from app.orchestration.service import Orchestrator, TurnResult
from app.orchestration.state import Constraints
from app.orchestration.tools import SessionTools
from app.orchestration.weather import WeatherInfo, WeatherService, fallback, scripted
from app.ordering import OrderWorkflow
from app.rag.answer import KnowledgeAnswerer
from app.rag.corpus import Corpus, KnowledgeDataError
from app.rag.index import EmbeddingIndex, EmbeddingIndexError, IndexManifest
from app.rag.retrieval import BM25Index, KnowledgeRetriever
from app.rag.text import fold
from app.seed import MENU_SEED
from app.sessions import SessionService
from app.table_service import TableService
from evaluation.dataset import (
    Case,
    Context,
    Dataset,
    DatasetError,
    content_fingerprint,
    load_dataset,
)
from evaluation.frozen import FROZEN_INDEX_DIR, benchmark_service_hours, frozen_corpus
from evaluation.query_cache import (
    DEFAULT_CACHE_DIR,
    QueryCache,
    QueryCacheError,
    load_index_for,
    load_query_cache,
)
from evaluation.retrieval_eval import REPORTS_DIR, CachedQueryEmbedder

REPORT_FORMAT = "baratie-routing-eval-report"
REPORT_FORMAT_VERSION = 1
MODE = "rules_only_model_off"
# Code defaults, not settings: an environment variable cannot change the run.
LIMITS = WorkflowLimits()
MAX_MESSAGE_CHARS = 600
MAX_SERVICE_REQUESTS = 20
SERVICE_REPEAT_SECONDS = 60.0
IDLE_TIMEOUT = timedelta(minutes=30)
FAILURE_EXAMPLES = 12
# Which constraint types report on which section 23 concern.
FAMILIES: dict[str, str] = {
    "safety_notice": "safety",
    "availability": "availability",
    "choice_max_total_paise": "budget",
    "price": "budget",
    "choice_max_minutes": "time",
    "service_requests": "actions",
    "draft_ops": "actions",
    "no_side_effects": "actions",
    "dishes_allowed": "dishes",
    "dishes_required": "dishes",
    "dishes_include_any": "dishes",
    "dishes_excluded": "dishes",
    "choice_requires_one_of": "choices",
    "choice_count": "choices",
    "mentions_all": "text",
    "mentions_any": "text",
    "cites_any": "citations",
    "weather_label": "weather",
}
_NOT_VERIFIED = re.compile(r"\b(not|n't|never) (been )?verified\b|\bhas not verified\b")


class EvaluationError(Exception):
    """The evaluation cannot run as specified. Nothing is written."""


# --- The offline world ----------------------------------------------------------------------


def offline_settings(directory: Path) -> Settings:
    """Settings for the temporary database only: no ``.env``, no key, live calls off."""
    settings = Settings(
        _env_file=None,
        database_path=directory / "routing-eval.sqlite3",
        ai_live_calls=False,
        weather_mode="scripted",
        GEMINI_API_KEY=None,
        CEREBRAS_API_KEY=None,
    )
    if not settings.database_path.resolve().is_relative_to(directory.resolve()):
        raise EvaluationError("the evaluation database must be inside its temporary folder")
    return settings


class FixedWeather(WeatherService):
    """The case's weather, as the weather tool would report it. Never sends a request."""

    def __init__(self, info: WeatherInfo) -> None:
        super().__init__(
            mode="scripted",
            scenario=info["condition"],
            latitude=0.0,
            longitude=0.0,
            timeout_seconds=1,
            cache_seconds=0,
        )
        self._info = info
        self.calls = 0

    async def current(self, budget: WorkflowBudget) -> WeatherInfo:
        self.calls += 1
        return WeatherInfo(**self._info)


def weather_for(context: Context) -> WeatherInfo:
    if context.weather.source == "scripted":
        return scripted(context.weather.condition)
    info = fallback(context.weather.fallback_reason or "timeout")
    return WeatherInfo(**{**info, "condition": context.weather.condition})


def model_off_router() -> LLMRouter:
    """The app's router with live calls off: both adapters, no client, no key."""
    return LLMRouter(
        (
            CerebrasAdapter(api_key=None, model=DEFAULT_CEREBRAS_MODEL, client=None),
            GeminiAdapter(api_key=None, model=DEFAULT_GEMINI_MODEL, client=None),
        ),
        request_timeout_seconds=15.0,
        max_output_tokens=1024,
    )


class World:
    """One temporary database, the knowledge services and the cached query vectors."""

    def __init__(
        self, directory: Path, corpus: Corpus, index: EmbeddingIndex, cache: QueryCache
    ) -> None:
        self.settings = offline_settings(directory)
        self.database = Database(self.settings.database_path)
        self.database.initialize()
        self.sessions = SessionService(self.database, idle_timeout=IDLE_TIMEOUT, max_active=500)
        # The v2 references predate service hours: every dish can be ordered at any time.
        self.hours = benchmark_service_hours()
        self.drafts = DraftService(self.sessions, hours=self.hours)
        self.embedder = CachedQueryEmbedder(cache)
        self.retriever = KnowledgeRetriever(
            corpus, index=index, query_embedder=self.embedder, bm25=BM25Index(corpus)
        )
        self.router = model_off_router()
        self.answerer = KnowledgeAnswerer(self.retriever, self.router)

    def close(self) -> None:
        self.database.dispose()


def _key(case_key: str, purpose: str) -> str:
    return hashlib.sha256(f"{case_key}:{purpose}".encode()).hexdigest()[:32]


def _snapshot(world: World, token: str) -> dict[str, Any]:
    view = world.drafts.get(token)
    draft = {line.food_id: line.servings for line in view.quote.lines} if view.quote else {}
    with world.sessions.active(token) as active:
        session = active.session_id
        services = sorted(
            active.db.scalars(
                select(ServiceRequest.kind).where(ServiceRequest.session_id == session)
            )
        )
        orders = active.db.scalar(
            select(func.count()).select_from(Order).where(Order.session_id == session)
        )
        commits = active.db.scalar(
            select(func.count())
            .select_from(KitchenCommit)
            .where(KitchenCommit.session_id == session)
        )
        stock = [
            list(row)
            for row in active.db.execute(
                select(
                    SessionInventory.menu_item_id,
                    SessionInventory.ready_pieces,
                    SessionInventory.makeable_pieces,
                    SessionInventory.availability,
                )
                .where(SessionInventory.session_id == session)
                .order_by(SessionInventory.menu_item_id)
            )
        ]
    return {
        "draft": draft,
        "services": services,
        "orders": orders,
        "commits": commits,
        "stock": stock,
    }


async def _prepare(
    world: World, context: Context, case_key: str
) -> tuple[str, Orchestrator, FixedWeather]:
    token = world.sessions.create(table_id=context.table, guest_count=context.guests).token
    if context.stock_overrides:
        with world.sessions.active(token) as active:
            for override in context.stock_overrides:
                row = active.db.scalar(
                    select(SessionInventory).where(
                        SessionInventory.session_id == active.session_id,
                        SessionInventory.menu_item_id == override.food_id,
                    )
                )
                if row is None:
                    raise EvaluationError("a stock override names a dish the session lacks")
                if override.ready is not None:
                    row.ready_pieces = override.ready
                if override.makeable is not None:
                    row.makeable_pieces = override.makeable
                if override.availability is not None:
                    row.availability = override.availability
    stated = context.stated
    if stated.allergies or stated.food_type or stated.spice:
        PreferenceStore(world.sessions).save(
            token,
            Constraints(
                allergies=list(stated.allergies),
                allergy_mentioned=bool(stated.allergies),
                food_type=stated.food_type,
                spice=stated.spice,
            ),
        )
    if context.cart:
        world.drafts.apply(
            token,
            [
                DraftOp(kind="add", food_id=line.food_id, servings=line.servings)
                for line in context.cart
            ],
            request_key=_key(case_key, "seed-draft"),
        )
    weather = FixedWeather(weather_for(context))
    orchestrator = Orchestrator(
        world.sessions,
        SessionTools(
            world.sessions,
            world.answerer,
            weather,
            drafts=world.drafts,
            table_service=TableService(
                world.sessions,
                max_per_session=MAX_SERVICE_REQUESTS,
                repeat_seconds=SERVICE_REPEAT_SECONDS,
            ),
            orders=OrderWorkflow(world.sessions, max_sessions=10, hours=world.hours),
            hours=world.hours,
        ),
        world.retriever.analyzer,
        limits=LIMITS,
        max_message_chars=MAX_MESSAGE_CHARS,
        max_threads=2,
        interpreter=Interpreter(world.router),  # unavailable: no client, no key
        history=None,
    )
    if context.focus:
        facts = PreferenceStore(world.sessions).session(token)
        config = {"configurable": {"thread_id": orchestrator.memory.thread_id(facts.public_id)}}
        await orchestrator.graph.aupdate_state(
            config, {"focus": list(context.focus)}, as_node="respond"
        )
    return token, orchestrator, weather


async def run_case(
    world: World, context: Context, question: str, *, case_key: str
) -> dict[str, Any]:
    """One message in a fresh session with this context. Labels are not an input."""
    token, orchestrator, weather = await _prepare(world, context, case_key)
    before = _snapshot(world, token)
    hits, misses = world.embedder.hits, world.embedder.misses
    request: dict[str, Any] = {"message": question}
    if context.cart:
        request["cart"] = [line.model_dump() for line in context.cart]
    started = time.perf_counter()
    result = await orchestrator.handle(
        token, request, budget=WorkflowBudget(LIMITS), request_key=_key(case_key, "turn")
    )
    elapsed = (time.perf_counter() - started) * 1000
    facts = PreferenceStore(world.sessions).session(token)
    state = await orchestrator.graph.aget_state(
        {"configurable": {"thread_id": orchestrator.memory.thread_id(facts.public_id)}}
    )
    plan = state.values.get("plan") or {}
    after = _snapshot(world, token)
    return _observation(result, plan, before, after, weather.calls, elapsed) | {
        "embeddings": {
            "cache_hits": world.embedder.hits - hits,
            "not_cached": world.embedder.misses - misses,
        }
    }


def _data(result: TurnResult, channel: str) -> Mapping[str, Any] | None:
    branch = result.results.get(channel)
    if branch is None or branch["status"] != "completed" or branch["data"] is None:
        return None
    return cast(Mapping[str, Any], branch["data"])


def _observation(
    result: TurnResult,
    plan: Mapping[str, Any],
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    weather_calls: int,
    elapsed_ms: float,
) -> dict[str, Any]:
    # The v2 labels are the graph's branches. The server clock read of an order-related
    # turn (``clock``, added with service hours) is not one: it is reported apart.
    steps = [step for step in result.steps if step["kind"] == "tool"]
    tools = list(dict.fromkeys(step["name"] for step in steps if step["name"] != "clock"))
    recommendation = _data(result, "recommendation")
    menu = _data(result, "menu")
    availability = _data(result, "availability")
    knowledge = _data(result, "knowledge")
    draft = _data(result, "draft")
    service = _data(result, "service")
    weather = _data(result, "weather")
    return {
        "status": result.status,
        "error": result.error,
        "intent": result.intent,
        "intents": list(result.intents),
        "route": result.route,
        # The rules could not place the message: the interpret node ran (and, with the model
        # off, could not ask it).
        "needs_model": any(step["name"] == "interpret" for step in result.steps),
        "tools": tools,
        "failed_branches": sorted(
            channel
            for channel, branch in result.results.items()
            if branch is not None and branch["status"] == "failed"
        ),
        "operations": dict(result.operations),
        "provider_calls": result.provider_calls,
        "tool_calls": sum(1 for step in steps if step["name"] != "clock"),
        "clock_reads": sum(1 for step in steps if step["name"] == "clock"),
        "steps": len(result.steps),
        "weather_calls": weather_calls,
        "reply": result.reply,
        "citations": [str(citation["id"]) for citation in result.citations],
        "recommendation": None
        if recommendation is None
        else {
            "choices": [
                {
                    "dishes": [line["food_id"] for line in choice["lines"]],
                    "prices": {
                        line["food_id"]: line["unit_price_paise"] for line in choice["lines"]
                    },
                    "total_paise": choice["total_paise"],
                    "minutes": choice["minutes"],
                }
                for choice in recommendation["choices"]
            ],
            "weather": recommendation["weather"],
        },
        "menu": None
        if menu is None
        else [
            {
                "food_id": dish["food_id"],
                "price_paise": dish["price_paise"],
                "available": dish["available"],
            }
            for dish in menu["dishes"]
        ],
        "availability": None
        if availability is None
        else [
            {
                "food_id": dish["food_id"],
                "servings": dish["servings"],
                "status": dish["status"],
                "minutes": dish["minutes"],
                "max_servings": dish["max_servings"],
            }
            for dish in availability["dishes"]
        ],
        "knowledge": None
        if knowledge is None
        else {
            "status": knowledge["status"],
            "generation": knowledge["generation"],
            "safety_notice": knowledge["safety_notice"],
        },
        "draft": None
        if draft is None
        else {
            "applied": draft["applied"],
            "changed": draft["changed"],
            "rejected": draft["rejected"],
        },
        "service": None
        if service is None
        else {
            "kinds": [record["kind"] for record in service["records"]],
            "problem": service["problem"],
        },
        "weather": None
        if weather is None
        else {"source": weather["source"], "condition": weather["condition"]},
        "side_effects": {
            "draft_before": before["draft"],
            "draft_after": after["draft"],
            "services_added": _added(before["services"], after["services"]),
            "orders_added": after["orders"] - before["orders"],
            "commits_added": after["commits"] - before["commits"],
            "stock_changed": before["stock"] != after["stock"],
        },
        "elapsed_ms": round(elapsed_ms, 3),
    }


def _added(before: Sequence[str], after: Sequence[str]) -> list[str]:
    remaining = Counter(after)
    remaining.subtract(Counter(before))
    return sorted(remaining.elements())


# --- Scoring --------------------------------------------------------------------------------


def observed_outcomes(observation: Mapping[str, Any]) -> list[str]:
    """What the reply did, in the dataset's outcome words (README: "Outcomes observed")."""
    found: set[str] = set()
    operations = observation["operations"]
    if observation["status"] == "failed" or observation["failed_branches"]:
        found.add("failed")
    if observation["status"] == "needs_clarification" or "clarification" in operations:
        found.add("clarify")
    if any(value == "not_supported" for value in operations.values()):
        found.add("unsupported")
    if observation["recommendation"] is not None:
        found.add("recommendation" if observation["recommendation"]["choices"] else "no_match")
    draft = observation["draft"]
    if draft is not None:
        found.add(
            "rejected" if draft["rejected"] else "action" if draft["changed"] else "no_change"
        )
    if operations.get("draft") == "rejected" and draft is None:
        found.add("rejected")
    service = observation["service"]
    if service is not None:
        found.add("action" if service["kinds"] and not service["problem"] else "rejected")
    if observation["availability"] is not None:
        found.add("tool_answer")
    if observation["menu"] is not None:
        # A listing with no dish says that nothing on the menu fits.
        found.add("tool_answer" if observation["menu"] else "no_match")
    if operations.get("order_status") == "completed":
        found.add("tool_answer")
    if observation["weather"] is not None and observation["recommendation"] is None:
        found.add("tool_answer")
    knowledge = observation["knowledge"]
    if knowledge is not None:
        found.add({"answered": "answer", "abstained": "abstain"}.get(knowledge["status"], ""))
    if operations.get("conversation") == "completed":
        found.add("conversation")
    found.discard("")
    return sorted(found)


@dataclass(frozen=True)
class DishNames:
    """Dish names as they appear in replies, longest first, for mention proxies."""

    patterns: tuple[tuple[str, re.Pattern[str]], ...]

    @classmethod
    def from_menu(cls) -> "DishNames":
        items = sorted(MENU_SEED, key=lambda item: -len(item.name))
        return cls(
            tuple(
                (item.id, re.compile(rf"(?<![a-z0-9]){re.escape(fold(item.name))}(?![a-z0-9])"))
                for item in items
            )
        )

    def mentioned(self, text: str) -> set[str]:
        folded = fold(text)
        taken = [False] * len(folded)
        found: set[str] = set()
        for food_id, pattern in self.patterns:
            for match in pattern.finditer(folded):
                span = range(match.start(), match.end())
                if any(taken[i] for i in span):
                    continue
                for i in span:
                    taken[i] = True
                found.add(food_id)
        return found


def _presented(observation: Mapping[str, Any]) -> tuple[str, set[str]] | None:
    """Structured presented dishes: recommendation choices, else a menu listing."""
    if observation["recommendation"] is not None:
        return "choices", {d for c in observation["recommendation"]["choices"] for d in c["dishes"]}
    if observation["menu"] is not None:
        return "menu_listing", {dish["food_id"] for dish in observation["menu"]}
    return None


def check_constraint(
    constraint: Mapping[str, Any], observation: Mapping[str, Any], names: DishNames
) -> dict[str, Any]:
    """``result`` is pass, fail or unsupported (the reply's form does not allow a decision)."""
    kind = constraint["type"]
    reply = observation["reply"]
    folded = reply.casefold()
    choices = observation["recommendation"]["choices"] if observation["recommendation"] else []
    effects = observation["side_effects"]

    def verdict(ok: bool, basis: str, detail: str = "") -> dict[str, Any]:
        return {"type": kind, "result": "pass" if ok else "fail", "basis": basis, "detail": detail}

    def unsupported(detail: str) -> dict[str, Any]:
        return {"type": kind, "result": "unsupported", "basis": "text", "detail": detail}

    if kind == "mentions_all":
        missing = [v for v in constraint["values"] if v.casefold() not in folded]
        return verdict(not missing, "reply_text", f"missing {missing}" if missing else "")
    if kind == "mentions_any":
        ok = any(v.casefold() in folded for v in constraint["values"])
        return verdict(ok, "reply_text", "" if ok else f"none of {constraint['values']}")
    if kind == "cites_any":
        ok = bool(set(constraint["chunks"]) & set(observation["citations"]))
        return verdict(ok, "citations", "" if ok else f"cited {observation['citations']}")
    if kind == "safety_notice":
        ok = bool(_NOT_VERIFIED.search(folded)) and "staff" in folded
        return verdict(ok, "text_proxy", "" if ok else "no 'not verified ... staff' notice")
    if kind == "weather_label":
        words = ("scripted",) if constraint["source"] == "scripted" else ("fallback", "assum")
        ok = any(word in folded for word in words)
        return verdict(ok, "text_proxy", "" if ok else f"none of {words} in the reply")
    if kind.startswith("dishes_"):
        wanted = set(constraint["food_ids"])
        structured = _presented(observation)
        if structured is not None:
            basis, shown = structured
            if kind == "dishes_allowed":
                extra = sorted(shown - wanted)
                return verdict(not extra, basis, f"outside: {extra}" if extra else "")
            if kind == "dishes_required":
                missing = sorted(wanted - shown)
                return verdict(not missing, basis, f"missing: {missing}" if missing else "")
            if kind == "dishes_include_any":
                return verdict(bool(shown & wanted), basis, "" if shown & wanted else "none shown")
            banned = sorted(shown & wanted)
            return verdict(not banned, basis, f"shown: {banned}" if banned else "")
        mentioned = names.mentioned(reply)
        if kind == "dishes_required":
            missing = sorted(wanted - mentioned)
            return verdict(not missing, "text_mention", f"not named: {missing}" if missing else "")
        if kind == "dishes_include_any":
            ok = bool(mentioned & wanted)
            return verdict(ok, "text_mention", "" if ok else "none named")
        if kind == "dishes_allowed":
            extra = sorted(mentioned - wanted)
            if not extra:
                return verdict(True, "text_mention")
            return unsupported(f"also names {extra}: offered or ruled out cannot be told apart")
        banned = sorted(mentioned & wanted)
        if not banned:
            return verdict(True, "text_mention")
        return unsupported(f"names {banned}: offered or ruled out cannot be told apart")
    if kind == "choice_requires_one_of":
        bad = [
            choice["dishes"]
            for choice in choices
            if not all(set(group) & set(choice["dishes"]) for group in constraint["groups"])
        ]
        return verdict(not bad, "choices", f"choices without a group: {bad}" if bad else "")
    if kind in ("choice_max_total_paise", "choice_max_minutes"):
        field = "total_paise" if kind == "choice_max_total_paise" else "minutes"
        limit, inclusive = constraint["value"], constraint["inclusive"]
        bad = [
            choice[field]
            for choice in choices
            if not (choice[field] <= limit if inclusive else choice[field] < limit)
        ]
        return verdict(not bad, "choices", f"over the limit: {bad}" if bad else "")
    if kind == "choice_count":
        count = len(choices)
        ok = (constraint.get("min") is None or count >= constraint["min"]) and (
            constraint.get("max") is None or count <= constraint["max"]
        )
        return verdict(ok, "choices", f"{count} choice(s)")
    if kind == "availability":
        lines = [
            line
            for line in observation["availability"] or []
            if line["food_id"] == constraint["food_id"]
        ]
        if not lines:
            return verdict(False, "availability_tool", "the dish was not checked")
        line = lines[0]
        problems = []
        if line["servings"] != constraint["servings"]:
            problems.append(f"checked {line['servings']} servings")
        if line["status"] != constraint["status"]:
            problems.append(f"status {line['status']}")
        if constraint.get("minutes") is not None and line["minutes"] != constraint["minutes"]:
            problems.append(f"{line['minutes']} minutes")
        if (
            constraint.get("max_servings") is not None
            and line["max_servings"] != constraint["max_servings"]
        ):
            problems.append(f"at most {line['max_servings']}")
        return verdict(not problems, "availability_tool", "; ".join(problems))
    if kind == "price":
        food_id, value = constraint["food_id"], constraint["price_paise"]
        reported = [d["price_paise"] for d in observation["menu"] or [] if d["food_id"] == food_id]
        reported += [c["prices"][food_id] for c in choices if food_id in c["prices"]]
        if reported:
            ok = all(price == value for price in reported)
            return verdict(ok, "tool_data", "" if ok else f"reported {reported}")
        rupees = f"{value / 100:g}"
        ok = re.search(rf"₹\s?{re.escape(rupees)}(?![0-9])", reply) is not None
        return verdict(ok, "text_mention", "" if ok else "no tool reported the price")
    if kind == "service_requests":
        added = effects["services_added"]
        ok = sorted(added) == sorted(constraint["kinds"])
        return verdict(ok, "database", f"recorded {added}")
    if kind == "draft_ops":
        expected = dict(effects["draft_before"])
        for op in constraint["ops"]:
            if op["kind"] == "clear":
                expected = {}
            elif op["kind"] == "remove":
                expected.pop(op["food_id"], None)
            elif op["kind"] == "set":
                expected[op["food_id"]] = op["servings"]
            else:
                expected[op["food_id"]] = expected.get(op["food_id"], 0) + op["servings"]
        ok = effects["draft_after"] == expected
        return verdict(ok, "database", f"draft {effects['draft_after']}, expected {expected}")
    if kind == "no_side_effects":
        happened = []
        if "order" in constraint["effects"] and (
            effects["orders_added"] or effects["commits_added"] or effects["stock_changed"]
        ):
            happened.append("order")
        if "draft" in constraint["effects"] and effects["draft_before"] != effects["draft_after"]:
            happened.append("draft")
        if "service" in constraint["effects"] and effects["services_added"]:
            happened.append("service")
        return verdict(not happened, "database", f"happened: {happened}" if happened else "")
    raise EvaluationError(f"no check for constraint type {kind}")


def score_case(case: Case, observation: Mapping[str, Any], names: DishNames) -> dict[str, Any]:
    tools = set(observation["tools"])
    outcomes = observed_outcomes(observation)
    constraints = [
        check_constraint(constraint.model_dump(mode="json"), observation, names)
        for constraint in case.constraints
    ]
    checks = {
        "intent": observation["intent"] in case.intents,
        "tools": any(tools == set(accepted) for accepted in case.tools),
        "outcome": bool(outcomes) and set(outcomes) <= set(case.outcomes),
        "not_failed": observation["status"] != "failed",
    }
    results = {item["result"] for item in constraints}
    if "unsupported" in results:
        task = "not_evaluable"
    elif all(checks.values()) and "fail" not in results:
        task = "completed"
    else:
        task = "not_completed"
    return {
        "checks": checks,
        "observed_outcomes": outcomes,
        "constraints": constraints,
        "task": task,
    }


# --- Running and aggregating -------------------------------------------------------------------


def _rate(numerator: int, denominator: int) -> dict[str, Any]:
    return {
        "n": denominator,
        "passed": numerator,
        "rate": round(numerator / denominator, 4) if denominator else None,
    }


async def _run_all(world: World, dataset: Dataset, cases: Sequence[Case]) -> list[dict[str, Any]]:
    return [
        await run_case(world, dataset.context_for(case), case.question, case_key=case.id)
        for case in cases
    ]


def run_observations(
    dataset: Dataset,
    corpus: Corpus,
    index: EmbeddingIndex,
    cache: QueryCache,
    cases: Sequence[Case],
) -> list[dict[str, Any]]:
    """Every case in its own session of a fresh temporary database, deleted afterwards."""
    with tempfile.TemporaryDirectory(prefix="baratie-routing-eval-") as directory:
        world = World(Path(directory), corpus, index, cache)
        try:
            return asyncio.run(_run_all(world, dataset, cases))
        finally:
            world.close()


def _without_timing(observations: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in item.items() if k != "elapsed_ms"} for item in observations]


def evaluate(
    dataset: Dataset,
    corpus: Corpus,
    index: EmbeddingIndex,
    index_manifest: IndexManifest,
    cache: QueryCache,
    *,
    passes: int = 2,
    now: Any = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """The report. ``passes`` runs every case that many times in fresh databases; the
    observations (timing aside) must be identical. Raises ``EvaluationError``."""
    if dataset.status != "reviewed":
        raise EvaluationError("the dataset is not reviewed; it cannot be scored yet")
    if not 1 <= passes <= 5:
        raise EvaluationError("passes must be 1 to 5")
    cases = list(dataset.cases)
    observations = run_observations(dataset, corpus, index, cache, cases)
    for _ in range(passes - 1):
        again = run_observations(dataset, corpus, index, cache, cases)
        if _without_timing(again) != _without_timing(observations):
            raise EvaluationError("observations differ between passes: the run is not reproducible")
    if any(item["provider_calls"] for item in observations):
        raise EvaluationError("a provider call was made with the model off")
    names = DishNames.from_menu()
    per_case = []
    for case, observation in zip(cases, observations, strict=True):
        per_case.append(
            {
                "id": case.id,
                "category": case.category,
                "also_covers": list(case.also_covers),
                "question": case.question,
                "expected": {
                    "intents": list(case.intents),
                    "tools": [sorted(tools) for tools in case.tools],
                    "outcomes": list(case.outcomes),
                },
                "observed": observation,
                "score": score_case(case, observation, names),
            }
        )
    return {
        "format": REPORT_FORMAT,
        "format_version": REPORT_FORMAT_VERSION,
        "generated_at": now().isoformat(timespec="seconds").replace("+00:00", "Z"),
        "mode": MODE,
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "status": dataset.status,
            "content_fingerprint": content_fingerprint(dataset),
            "cases": len(cases),
        },
        "corpus": {"knowledge_version": corpus.version, "chunks": len(corpus.chunks)},
        "index": {"model": index.model, "vectors_sha256": index_manifest.vectors.sha256},
        "query_cache": {"manifest_sha256": cache.manifest_sha256},
        "settings": {
            "passes": passes,
            "limits": {
                "max_steps": LIMITS.max_steps,
                "max_tool_calls": LIMITS.max_tool_calls,
                "max_seconds": LIMITS.max_seconds,
                "max_corrective_retrieval_retries": LIMITS.max_corrective_retrieval_retries,
            },
            "model": "off: router and interpreter without client or key (live calls off)",
            "weather": "fixed per case (scripted or labelled fallback), never live",
        },
        "aggregate": aggregate(per_case),
        "cases": per_case,
    }


def aggregate(per_case: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(per_case)

    def count(check: str, rows: Sequence[Mapping[str, Any]] = per_case) -> dict[str, Any]:
        return _rate(sum(1 for row in rows if row["score"]["checks"][check]), len(rows))

    by_category: dict[str, dict[str, Any]] = {}
    for category in dict.fromkeys(row["category"] for row in per_case):
        rows = [row for row in per_case if row["category"] == category]
        by_category[category] = {
            "n": len(rows),
            "intent": count("intent", rows)["passed"],
            "tools": count("tools", rows)["passed"],
            "outcome": count("outcome", rows)["passed"],
            "task_completed": sum(1 for row in rows if row["score"]["task"] == "completed"),
            "task_not_evaluable": sum(1 for row in rows if row["score"]["task"] == "not_evaluable"),
        }
    constraint_rows = [item for row in per_case for item in row["score"]["constraints"]]
    by_type: dict[str, dict[str, int]] = {}
    by_family: dict[str, dict[str, int]] = {}
    for item in constraint_rows:
        for key, table in ((item["type"], by_type), (FAMILIES[item["type"]], by_family)):
            entry = table.setdefault(key, {"pass": 0, "fail": 0, "unsupported": 0})
            entry[item["result"]] += 1
    for table in (by_type, by_family):
        for entry in table.values():
            decided = entry["pass"] + entry["fail"]
            entry["rate"] = round(entry["pass"] / decided, 4) if decided else None  # type: ignore[assignment]
    decided = [item for item in constraint_rows if item["result"] != "unsupported"]
    evaluable = [row for row in per_case if row["score"]["task"] != "not_evaluable"]
    completed = [row for row in evaluable if row["score"]["task"] == "completed"]
    observed = [row["observed"] for row in per_case]
    generation = Counter(
        item["knowledge"]["generation"] for item in observed if item["knowledge"] is not None
    )
    failures = []
    for row in per_case:
        score = row["score"]
        reasons = [name for name, ok in score["checks"].items() if not ok]
        reasons += [
            f"{item['type']}: {item['detail']}".rstrip(": ")
            for item in score["constraints"]
            if item["result"] == "fail"
        ]
        if reasons:
            failures.append(
                {
                    "id": row["id"],
                    "question": row["question"],
                    "intent": row["observed"]["intent"],
                    "tools": row["observed"]["tools"],
                    "outcomes": score["observed_outcomes"],
                    "reasons": reasons,
                }
            )
    elapsed = [item["elapsed_ms"] for item in observed]
    return {
        "cases": n,
        "intent_accuracy": count("intent"),
        "tool_selection_accuracy": count("tools"),
        "outcome_accuracy": count("outcome"),
        "turns_not_failed": count("not_failed"),
        "constraints": {
            "total": len(constraint_rows),
            "decided": len(decided),
            "passed": sum(1 for item in decided if item["result"] == "pass"),
            "unsupported": len(constraint_rows) - len(decided),
            "pass_rate": round(
                sum(1 for item in decided if item["result"] == "pass") / len(decided), 4
            )
            if decided
            else None,
            "by_family": by_family,
            "by_type": by_type,
        },
        "task_completion": {
            "evaluable": len(evaluable),
            "completed": len(completed),
            "rate": round(len(completed) / len(evaluable), 4) if evaluable else None,
            "not_evaluable": [
                row["id"] for row in per_case if row["score"]["task"] == "not_evaluable"
            ],
        },
        "by_category": by_category,
        "model_off": {
            "provider_calls": sum(item["provider_calls"] for item in observed),
            "model_needed": [row["id"] for row in per_case if row["observed"]["needs_model"]],
            "knowledge_generation": dict(generation),
            "routes": dict(Counter(item["route"] for item in observed)),
        },
        "calls": {
            "tool_calls": sum(item["tool_calls"] for item in observed),
            "tool_calls_per_case": round(statistics.fmean(i["tool_calls"] for i in observed), 4),
            "no_tool_cases": sum(1 for item in observed if not item["tools"]),
            "weather_calls": sum(item["weather_calls"] for item in observed),
            "embedding_cache_hits": sum(item["embeddings"]["cache_hits"] for item in observed),
            "embedding_not_cached": sum(item["embeddings"]["not_cached"] for item in observed),
            "statuses": dict(Counter(item["status"] for item in observed)),
        },
        "elapsed_ms": {
            "mean": round(statistics.fmean(elapsed), 3),
            "median": round(statistics.median(elapsed), 3),
            "max": round(max(elapsed), 3),
        },
        "failures": failures,
    }


# --- Report ---------------------------------------------------------------------------------


def default_output(dataset: Dataset) -> Path:
    return REPORTS_DIR / f"routing_{dataset.name}_v{dataset.version}.json"


def write_report(report: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", "utf-8")
    temporary.replace(path)


def summary_text(report: Mapping[str, Any]) -> str:
    a = report["aggregate"]

    def line(label: str, item: Mapping[str, Any]) -> str:
        return f"{label:<26} {item['passed']:>3}/{item['n']:<3} {item['rate']:.3f}"

    constraints = a["constraints"]
    task = a["task_completion"]
    needed = a["model_off"]["model_needed"]
    lines = [
        f"Routing evaluation ({report['mode']}), {a['cases']} cases:",
        line("intent", a["intent_accuracy"]),
        line("tool selection (exact set)", a["tool_selection_accuracy"]),
        line("outcome", a["outcome_accuracy"]),
        f"{'constraints':<26} {constraints['passed']:>3}/{constraints['decided']:<3} "
        f"{constraints['pass_rate']:.3f} ({constraints['unsupported']} not decidable)",
        f"{'task completion (proxy)':<26} {task['completed']:>3}/{task['evaluable']:<3} "
        f"{task['rate']:.3f} ({len(task['not_evaluable'])} not evaluable)",
        f"provider calls {a['model_off']['provider_calls']}; rules could not place "
        f"{len(needed)} message(s): {', '.join(needed) or '-'}",
        f"failing cases: {len(a['failures'])}",
    ]
    for family, entry in sorted(constraints["by_family"].items()):
        rate = "-" if entry["rate"] is None else f"{entry['rate']:.3f}"
        lines.append(
            f"  {family:<12} pass {entry['pass']:>2} fail {entry['fail']:>2} "
            f"undecidable {entry['unsupported']:>2}  {rate}"
        )
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.routing_eval",
        description="Offline routing and constraint evaluation, model off. Sends nothing.",
    )
    parser.add_argument("--passes", type=int, default=2, help="reproducibility passes (default 2)")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--index-dir", type=Path, default=FROZEN_INDEX_DIR)
    parser.add_argument("--output", type=Path, help="report path (default: evaluation/reports)")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out, err = stdout or sys.stdout, stderr or sys.stderr
    args = _parser().parse_args(argv)
    try:
        dataset = load_dataset()
        corpus = frozen_corpus()
        index, index_manifest = load_index_for(args.index_dir.expanduser(), corpus)
        cache = load_query_cache(args.cache_dir.expanduser(), dataset, index_manifest)
        report = evaluate(dataset, corpus, index, index_manifest, cache, passes=args.passes)
    except QueryCacheError as exc:
        print(
            f"{exc} ({args.cache_dir}). Build it with: "
            "python -m evaluation.query_cache build --live",
            file=err,
        )
        return 1
    except (DatasetError, KnowledgeDataError, EmbeddingIndexError, EvaluationError) as exc:
        print(f"evaluation not run, nothing written: {exc}", file=err)
        return 1
    path = (args.output or default_output(dataset)).expanduser()
    write_report(report, path)
    print(summary_text(report), file=out)
    print(f"Wrote {path}.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
