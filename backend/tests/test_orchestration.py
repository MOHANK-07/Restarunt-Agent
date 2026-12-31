"""The LangGraph orchestration: routing, parallel branches, budgets, failures and memory.

Everything is offline. Kitchen and menu tools run on real sessions in a temporary
database; knowledge answers come from the shipped corpus by keyword. The model
router talks to ``FakeProviders``, which fails the test on any request it was not
told to expect, so "no model call" is checked, not assumed. Synthetic tools
replace the real ones where a test needs a barrier, a delay or a failure.
"""

import asyncio
import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langgraph.graph.state import CompiledStateGraph
from langsmith.utils import tracing_is_enabled
from pydantic import ValidationError

from app.database import Database
from app.main import create_app
from app.orchestration import Intent, Orchestrator, TurnInProgress, TurnResult
from app.orchestration.graph import Trace, TurnContext, build_graph
from app.orchestration.memory import BoundedInMemorySaver
from app.orchestration.replies import FAILED_TEXT
from app.orchestration.state import MAX_HISTORY_MESSAGES, TurnRequest, turn_input
from app.orchestration.supervisor import Stated, stated_constraints
from app.orchestration.tools import KnowledgeQuery, MenuQuery, SessionTools
from app.rag.answer import SAFETY_NOTICE, KnowledgeAnswerer
from app.rag.corpus import default_corpus
from app.rag.retrieval import KnowledgeRetriever
from app.sessions import SessionExpired, SessionService, hash_token, run_cleanup_loop

from .ai_support import FakeProviders, cerebras_text
from .orchestration_support import (
    KNOWLEDGE,
    MIXED,
    FakeTools,
    World,
    budget,
    make_orchestrator,
    names,
    say,
    scripted_weather,
)
from .support import FakeClock, SettingsFactory


@pytest.fixture(scope="module")
def retriever() -> KnowledgeRetriever:
    """Keyword retrieval over the shipped corpus. No settings, no index, no network."""
    return KnowledgeRetriever(default_corpus())


@pytest.fixture
def database(database_path: Path) -> Iterator[Database]:
    database = Database(database_path)
    database.initialize()
    yield database
    database.dispose()


@pytest.fixture
def sessions(database: Database, clock: FakeClock) -> SessionService:
    return SessionService(database, idle_timeout=timedelta(minutes=30), max_active=5, clock=clock)


@pytest.fixture
def world(sessions: SessionService, retriever: KnowledgeRetriever, clock: FakeClock) -> World:
    providers = FakeProviders()  # no reply queued: any provider request fails the test
    orchestrator = make_orchestrator(sessions, retriever, providers=providers)
    return World(sessions, orchestrator, providers, clock)


# --- The graph and routing ----------------------------------------------------------------


def test_the_graph_is_a_compiled_state_graph_with_conditional_branches(world: World) -> None:
    graph = world.orchestrator.graph
    assert isinstance(graph, CompiledStateGraph)
    drawn = graph.get_graph()
    assert set(drawn.nodes) >= {
        "supervisor",
        "availability",
        "menu",
        "knowledge",
        "weather",
        "kitchen",
        "recommend",
        "respond",
    }
    conditional = {(edge.source, edge.target) for edge in drawn.edges if edge.conditional}
    branches = {
        "availability", "menu", "knowledge", "weather", "kitchen", "draft", "service", "orders",
    }  # fmt: skip
    assert conditional == {
        *(("supervisor", branch) for branch in [*branches, "interpret", "respond"]),
        *(("interpret", branch) for branch in [*branches, "respond"]),
        ("weather", "recommend"),
        ("weather", "respond"),
    }
    plain = {(edge.source, edge.target) for edge in drawn.edges if not edge.conditional}
    assert {("kitchen", "recommend"), ("recommend", "respond")} <= plain
    assert {("draft", "respond"), ("service", "respond"), ("orders", "respond")} <= plain


@pytest.mark.parametrize(
    ("message", "intent", "branches", "status"),
    [
        ("Hello!", Intent.GENERAL_CONVERSATION, [], "completed"),
        ("Is the masala dosa available?", Intent.AVAILABILITY_QUERY, ["availability"], "completed"),
        (
            "How long for the chicken biryani?",
            Intent.AVAILABILITY_QUERY,
            ["availability"],
            "completed",
        ),
        ("How much is the idli?", Intent.MENU_QUERY, ["menu"], "completed"),
        ("What vegetarian breakfast dishes do you have?", Intent.MENU_QUERY, ["menu"], "completed"),
        ("Do you allow pets?", Intent.RESTAURANT_POLICY, ["knowledge"], "completed"),
        # No table chosen yet: the request is understood, recorded nowhere, and refused.
        ("Can I get some water?", Intent.SERVICE_REQUEST, ["service"], "rejected"),
        ("I want to order 2 idli", Intent.FOOD_ORDER, ["draft"], "completed"),
        # Read-only: the session's orders and open review. Nothing is placed or changed.
        ("Where is my order?", Intent.ORDER_STATUS, ["orders"], "completed"),
        # A placed order cannot be changed here: the draft can be cleared, if confirmed.
        ("Please cancel my order", Intent.ORDER_MODIFICATION, [], "needs_clarification"),
        ("How much is it?", Intent.CLARIFICATION_REQUIRED, [], "needs_clarification"),
    ],
)
def test_messages_route_to_their_intent_without_a_model_call(
    world: World, message: str, intent: Intent, branches: list[str], status: str
) -> None:
    result = asyncio.run(say(world.orchestrator, world.token(), message))

    assert (result.intent, result.route, result.status) == (intent, "rules", status)
    assert list(result.results) == branches
    assert names(result) == ["supervisor", *branches, "respond"]
    # One call per branch that ran, none otherwise; an order-related turn reads the server
    # clock first (app.service_hours), a local read recorded as a tool step.
    clock = ["clock"] if {"availability", "menu", "draft", "orders"} & set(branches) else []
    assert names(result, "tool") == [*clock, *branches]
    assert result.provider_calls == 0 and world.providers.requests == []
    assert result.reply


def test_the_chat_never_places_or_changes_an_order(world: World) -> None:
    for message in ("Place my order", "Please confirm my order now"):
        result = asyncio.run(say(world.orchestrator, world.token(), message))
        assert set(result.operations.values()) == {"not_supported"}
        assert result.reply.startswith("I can't place orders from the chat")
        assert "nothing was ordered" in result.reply
        assert result.results == {}


def test_explicit_actions_bypass_classification(world: World) -> None:
    class NoAnalysis:
        corpus = default_corpus()

        def analyze(self, question: str) -> None:
            raise AssertionError("a button click must not be classified")

    orchestrator = world.orchestrator
    answerer = KnowledgeAnswerer(KnowledgeRetriever(default_corpus()), None)
    orchestrator.graph = build_graph(
        SessionTools(world.sessions, answerer, scripted_weather()),
        NoAnalysis(),  # type: ignore[arg-type]
        checkpointer=orchestrator.saver,
    )
    token = world.token()
    actions: list[tuple[dict[str, Any], Intent, list[str]]] = [
        (
            {"type": "check_availability", "items": [{"food_id": "idli", "servings": 3}]},
            Intent.AVAILABILITY_QUERY,
            ["availability"],
        ),
        ({"type": "browse_menu", "category": "desserts"}, Intent.MENU_QUERY, ["menu"]),
        ({"type": "service_request", "request": "water"}, Intent.SERVICE_REQUEST, ["service"]),
        ({"type": "place_order"}, Intent.FOOD_ORDER, []),
        ({"type": "set_constraints", "allergies": ["milk"]}, Intent.GENERAL_CONVERSATION, []),
        (
            {"type": "recommend", "courses": ["breakfast"], "max_price_paise": 10000},
            Intent.FOOD_RECOMMENDATION,
            ["kitchen", "recommendation"],
        ),
    ]
    for action, intent, branches in actions:
        result = asyncio.run(orchestrator.handle(token, {"action": action}))  # no budget needed
        assert (result.intent, result.route) == (intent, "action")
        assert list(result.results) == branches
        assert result.steps[0]["detail"].startswith("action:")
    assert world.providers.requests == []


def test_availability_comes_from_the_kitchen_engine_for_this_session(world: World) -> None:
    token = world.token()
    action = {"type": "check_availability", "items": [{"food_id": "idli", "servings": 3}]}

    result = asyncio.run(world.orchestrator.handle(token, {"action": action}))

    dish = dict(result.results["availability"]["data"]["dishes"][0])  # type: ignore[index]
    assert dish.pop("hours")["served_now"] is True  # this suite's all-day service
    # The spec example: 6 idlis, 5 ready, one 12-minute batch after a 5-minute queue.
    assert dish == {
        "food_id": "idli",
        "name": "Idli",
        "servings": 3,
        "status": "partially_ready",
        "max_servings": 14,
        "ready_servings": 2,
        "minutes": 17,
    }
    assert "Idli: 2 of 3 servings ready now; all of them in about 17 minutes." in result.reply
    sold_out = asyncio.run(say(world.orchestrator, token, "Is the medu vada available?"))
    assert "Medu Vada: sold out right now." in sold_out.reply
    assert world.sessions.inventory(token)[0].ready_pieces == 5  # a lookup changes no stock


def test_menu_prices_come_from_the_database(world: World) -> None:
    result = asyncio.run(say(world.orchestrator, world.token(), "What desserts are under 70?"))

    data = result.results["menu"]["data"]  # type: ignore[index]
    assert data["filters"]["max_price_paise"] == 7000  # type: ignore[index]
    assert [dish["food_id"] for dish in data["dishes"]] == ["gulab-jamun", "payasam"]  # type: ignore[index]
    assert "Gulab Jamun (veg, plate of 2): ₹50, available now." in result.reply


def test_policy_answers_are_cited(world: World) -> None:
    result = asyncio.run(say(world.orchestrator, world.token(), "Can I pay with UPI?"))

    knowledge = result.results["knowledge"]["data"]  # type: ignore[index]
    assert knowledge["generation"] == "quoted"  # type: ignore[index]
    assert result.citations and "Sources: Restaurant policies" in result.reply
    assert world.providers.requests == []


def test_a_descriptive_question_may_use_one_model_call_within_the_budget(world: World) -> None:
    reply = {"answerable": False, "answer": "", "sources": []}
    world.providers.queue("cerebras", cerebras_text(json.dumps(reply)))

    result = asyncio.run(say(world.orchestrator, world.token(), "What is a masala dosa?"))

    assert result.route == "rules"  # classification itself never calls a model
    assert result.provider_calls == 1 and len(world.providers.requests) == 1
    assert result.results["knowledge"]["data"]["generation"] == "llm"  # type: ignore[index]


# --- Parallel branches, budgets and failures ----------------------------------------------


def test_a_mixed_question_runs_kitchen_and_knowledge_branches_and_joins(world: World) -> None:
    result = asyncio.run(say(world.orchestrator, world.token(), MIXED))

    assert result.intents == (Intent.AVAILABILITY_QUERY, Intent.RESTAURANT_POLICY)
    assert result.operations == {"availability": "completed", "knowledge": "completed"}
    assert sorted(names(result, "tool")) == ["availability", "clock", "knowledge"]
    assert names(result)[0] == "supervisor" and names(result)[-1] == "respond"
    assert "Masala Dosa: available" in result.reply
    assert "UPI" in result.reply and "Sources:" in result.reply
    assert world.providers.requests == []


def test_independent_branches_really_run_at_the_same_time(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    tools = FakeTools()

    async def scenario() -> TurnResult:
        barrier = asyncio.Barrier(2)

        async def meet() -> None:
            # Sequential branches would wait here forever; the timeout fails the test.
            async with asyncio.timeout(5):
                await barrier.wait()

        tools.availability_hook = tools.knowledge_hook = meet
        orchestrator = make_orchestrator(sessions, retriever, tools=tools)
        return await say(orchestrator, sessions.create().token, MIXED)

    result = asyncio.run(scenario())

    assert result.status == "completed"
    (first, start_a, end_a), (_, start_b, end_b) = sorted(tools.calls)
    assert first == "availability" and max(start_a, start_b) < min(end_a, end_b)


def test_a_failing_tool_is_reported_and_the_other_branch_still_answers(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    tools = FakeTools()

    async def broken() -> None:
        raise RuntimeError("kitchen database is down")

    tools.availability_hook = broken
    orchestrator = make_orchestrator(sessions, retriever, tools=tools)

    result = asyncio.run(say(orchestrator, sessions.create().token, MIXED))

    assert result.status == "partial"
    assert result.operations == {"availability": "failed", "knowledge": "completed"}
    assert result.results["availability"] == {
        "status": "failed",
        "error": "tool_error",
        "data": None,
    }
    assert FAILED_TEXT["availability"] in result.reply and KNOWLEDGE["text"] in result.reply
    assert "Masala" not in result.reply  # nothing made up for the failed lookup
    failed = [step for step in result.steps if step["status"] == "failed"]
    assert [(step["name"], step["kind"]) for step in failed] == [
        ("availability", "tool"),
        ("availability", "node"),
    ]


def test_a_slow_tool_is_stopped_by_the_workflow_deadline(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    tools = FakeTools()

    async def stuck() -> None:
        await asyncio.sleep(30)

    tools.availability_hook = stuck
    orchestrator = make_orchestrator(sessions, retriever, tools=tools)

    result = asyncio.run(say(orchestrator, sessions.create().token, MIXED, max_seconds=1.0))

    assert result.status == "partial" and result.elapsed_ms < 2_000
    assert result.results["availability"]["error"] == "timeout"  # type: ignore[index]
    assert result.operations["knowledge"] == "completed"


def test_the_tool_call_budget_limits_branches(world: World) -> None:
    result = asyncio.run(say(world.orchestrator, world.token(), MIXED, max_tool_calls=1))

    assert result.status == "partial"
    errors = sorted(str(result.results[b]["error"]) for b in ("availability", "knowledge"))  # type: ignore[index]
    assert errors == ["None", "budget_tool_calls"]
    # The refused branch never called its tool; the clock read spends no tool call.
    tools = names(result, "tool")
    assert tools[0] == "clock" and len(tools) == 2


def test_running_out_of_steps_stops_the_turn_and_keeps_history(world: World) -> None:
    token = world.token()

    result = asyncio.run(
        say(world.orchestrator, token, "I'm allergic to peanuts. Do you allow pets?", max_steps=2)
    )

    assert (result.status, result.error) == ("failed", "budget_steps")
    assert result.reply == "Sorry, I couldn't finish that just now. Please try again."
    assert result.steps[-1] == {
        "name": "respond",
        "kind": "node",
        "status": "failed",
        "duration_ms": result.steps[-1]["duration_ms"],
        "detail": "budget: steps",
    }
    memory = asyncio.run(world.orchestrator.session_memory(token))
    assert memory.messages == ()  # the unfinished exchange is not remembered
    assert memory.constraints["allergies"] == ["peanut"]  # the stated allergy is


def test_requests_and_tool_inputs_are_validated(world: World) -> None:
    token = world.token()
    invalid: list[dict[str, Any]] = [
        {},
        {"message": "hi", "action": {"type": "place_order"}},
        {"message": "   "},
        {"message": "hi", "price": 1},
        {"action": {"type": "check_availability", "items": [{"food_id": "pizza"}]}},
        {"action": {"type": "check_availability", "items": [{"food_id": "idli", "servings": 0}]}},
        {"action": {"type": "check_availability", "items": [{"food_id": "idli", "servings": "2"}]}},
        {"action": {"type": "browse_menu", "max_price_paise": True}},
        {"action": {"type": "set_constraints"}},
        {"action": {"type": "launch_rockets"}},
        {"message": "hi", "cart": [{"food_id": "idli"}, {"food_id": "idli"}]},
    ]
    for request in invalid:
        with pytest.raises(ValidationError):
            asyncio.run(world.orchestrator.handle(token, request))
    with pytest.raises(ValueError, match="budget"):
        asyncio.run(world.orchestrator.handle(token, {"message": "hi"}))
    with pytest.raises(ValueError, match="too long"):
        asyncio.run(say(world.orchestrator, token, "x" * 601))
    with pytest.raises(ValidationError):
        MenuQuery(limit=0)
    with pytest.raises(ValidationError):
        KnowledgeQuery(question="")
    assert len(world.orchestrator.memory) == 0  # nothing ran


def test_a_second_turn_of_the_same_session_is_refused_while_one_runs(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    tools = FakeTools()

    async def scenario() -> None:
        release = asyncio.Event()

        async def wait() -> None:
            await release.wait()

        tools.knowledge_hook = wait
        orchestrator = make_orchestrator(sessions, retriever, tools=tools)
        token = sessions.create().token
        first = asyncio.create_task(say(orchestrator, token, "Do you allow pets?"))
        while not tools.tracing:
            await asyncio.sleep(0)
        with pytest.raises(TurnInProgress):
            await say(orchestrator, token, "Hello!")
        other = await say(orchestrator, sessions.create().token, "Hello!")  # other sessions run
        assert other.status == "completed"
        release.set()
        assert (await first).status == "completed"

    asyncio.run(scenario())


def test_runs_are_never_traced_even_when_the_environment_asks(
    sessions: SessionService, retriever: KnowledgeRetriever, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
        monkeypatch.setenv(name, "true")
    assert tracing_is_enabled() is True
    tools = FakeTools()
    orchestrator = make_orchestrator(sessions, retriever, tools=tools)

    asyncio.run(say(orchestrator, sessions.create().token, MIXED))

    assert tools.tracing == [False, False]


# --- Memory -------------------------------------------------------------------------------


def test_history_is_bounded_and_allergies_survive_trimming(world: World) -> None:
    token = world.token()

    async def scenario() -> list[dict[str, int]]:
        sizes = []
        await say(world.orchestrator, token, "I'm allergic to peanuts")
        for index in range(12):
            await say(world.orchestrator, token, "Hello!")
            if index in (5, 11):
                sizes.append(world.orchestrator.saver.stats())
        return sizes

    sizes = asyncio.run(scenario())
    memory = asyncio.run(world.orchestrator.session_memory(token))

    assert len(memory.messages) == MAX_HISTORY_MESSAGES
    assert all("allergic" not in message["text"] for message in memory.messages)
    assert memory.constraints == {
        "allergies": ["peanut"],
        "allergy_mentioned": True,
        "food_type": None,
        "spice": None,
        "diets": [],
    }
    assert sizes[0] == sizes[1]  # storage stays the same size as turns go on
    assert sizes[1]["checkpoints"] == 1 and sizes[1]["writes"] == 0
    menu = asyncio.run(say(world.orchestrator, token, "What desserts do you have?"))
    assert SAFETY_NOTICE in menu.reply  # the remembered allergy still applies


def test_the_cart_and_vegetarian_preference_are_remembered(world: World) -> None:
    token = world.token()
    cart = [{"food_id": "idli", "servings": 3}]

    asyncio.run(
        world.orchestrator.handle(
            token, {"message": "I'm vegetarian", "cart": cart}, budget=budget()
        )
    )
    result = asyncio.run(say(world.orchestrator, token, "Is everything in my cart available?"))
    listing = asyncio.run(say(world.orchestrator, token, "What starters do you have?"))

    assert result.results["availability"]["data"]["dishes"][0]["servings"] == 3  # type: ignore[index]
    menu = listing.results["menu"]["data"]  # type: ignore[index]
    assert menu["filters"]["food_type"] == "veg"  # type: ignore[index]
    assert {dish["food_type"] for dish in menu["dishes"]} == {"veg"}  # type: ignore[index]
    memory = asyncio.run(world.orchestrator.session_memory(token))
    assert memory.cart == ({"food_id": "idli", "servings": 3},)


def test_sessions_never_share_memory_and_tokens_stay_out_of_checkpoints(world: World) -> None:
    first, second = world.token(), world.token()

    asyncio.run(say(world.orchestrator, first, "I'm allergic to cashews"))
    asyncio.run(say(world.orchestrator, second, "We're vegetarian. Hello!"))

    mine = asyncio.run(world.orchestrator.session_memory(first))
    theirs = asyncio.run(world.orchestrator.session_memory(second))
    assert mine.constraints == {
        "allergies": ["tree-nuts"],
        "allergy_mentioned": True,
        "food_type": None,
        "spice": None,
        "diets": [],
    }
    assert theirs.constraints == {
        "allergies": [],
        "allergy_mentioned": False,
        "food_type": "veg",
        "spice": None,
        "diets": [],
    }
    assert all("cashew" not in message["text"] for message in theirs.messages)
    saver = world.orchestrator.saver
    stored = repr((dict(saver.storage), saver.blobs, dict(saver.writes)))
    for token in (first, second):
        assert token not in stored and hash_token(token) not in stored


def test_reset_and_expiry_start_empty_and_free_the_memory(world: World) -> None:
    orchestrator = world.orchestrator
    token, other = world.token(), world.token()
    asyncio.run(say(orchestrator, token, "I'm allergic to peanuts"))
    asyncio.run(say(orchestrator, other, "Hello!"))
    assert len(orchestrator.memory) == 2

    renewed = world.sessions.reset(token).token
    fresh = asyncio.run(orchestrator.session_memory(renewed))
    assert fresh.messages == () and fresh.constraints["allergies"] == []
    assert asyncio.run(orchestrator.sweep()) == 1  # the reset session's thread
    assert len(orchestrator.memory) == 1

    world.clock.advance(minutes=31)
    with pytest.raises(SessionExpired):
        asyncio.run(say(orchestrator, other, "Hello!"))
    assert asyncio.run(orchestrator.sweep()) == 1
    assert len(orchestrator.memory) == 0
    assert orchestrator.saver.stats() == {"threads": 0, "checkpoints": 0, "blobs": 0, "writes": 0}


def test_a_full_memory_drops_ended_sessions_before_any_active_one(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    orchestrator = make_orchestrator(sessions, retriever, max_threads=2)
    kept, reset = sessions.create().token, sessions.create().token

    async def scenario() -> None:
        await say(orchestrator, kept, "I'm allergic to peanuts")
        await say(orchestrator, reset, "Hello!")
        renewed = sessions.reset(reset).token
        await say(orchestrator, renewed, "Hello!")  # a third thread: the ended one goes

    asyncio.run(scenario())

    assert len(orchestrator.memory) == 2
    memory = asyncio.run(orchestrator.session_memory(kept))
    assert memory.constraints["allergies"] == ["peanut"]


def test_pruning_keeps_a_resumable_latest_checkpoint(retriever: KnowledgeRetriever) -> None:
    saver = BoundedInMemorySaver()
    graph = build_graph(FakeTools(), retriever.analyzer, checkpointer=saver)
    config: Any = {"configurable": {"thread_id": "session-test"}}

    async def turn(text: str) -> None:
        context = TurnContext(token="not-a-real-token", budget=budget(), trace=Trace())
        # Default durability: a checkpoint after every step, as an unpruned thread has.
        await graph.ainvoke(
            turn_input(uuid.uuid4().hex, TurnRequest(message=text)), config, context=context
        )

    async def scenario() -> tuple[Any, Any, dict[str, int], dict[str, int]]:
        await turn("I'm allergic to fish")
        await turn("Hello!")
        before, unpruned = (await graph.aget_state(config)).values, saver.stats()
        saver.prune(["session-test"])
        after = (await graph.aget_state(config)).values
        await turn("Thanks")
        return before, after, unpruned, saver.stats()

    before, after, unpruned, resumed = asyncio.run(scenario())

    assert after == before
    assert unpruned["checkpoints"] > 2 and resumed["checkpoints"] < unpruned["checkpoints"]
    final = asyncio.run(graph.aget_state(config)).values
    assert len(final["messages"]) == 6 and final["constraints"]["allergies"] == ["fish"]


def test_stated_constraints_are_statements_not_questions() -> None:
    assert stated_constraints("I'm allergic to tree nuts and dairy") == Stated(
        frozenset({"tree-nuts", "milk"}), True
    )
    assert stated_constraints("I can't eat prawns") == Stated(frozenset({"shellfish"}), True)
    assert stated_constraints("I have a peanut allergy") == Stated(frozenset({"peanut"}), True)
    assert stated_constraints("I have a food allergy") == Stated(frozenset(), True)
    assert stated_constraints("Does the payasam contain nuts?") == Stated()
    assert stated_constraints("Do you handle allergies?") == Stated()
    assert stated_constraints("My son is allergic to eggs") == Stated(frozenset({"egg"}), True)
    assert stated_constraints("We're vegetarian") == Stated(food_type="veg")
    # Only the words of the statement: the fish is what they want, not an allergy.
    assert stated_constraints("I'm allergic to nuts, suggest fish") == Stated(
        frozenset({"peanut", "tree-nuts"}), True
    )
    assert stated_constraints("Is the fish fry good? I have a nut allergy") == Stated(
        frozenset({"peanut", "tree-nuts"}), True
    )
    assert stated_constraints("I can't handle spicy food") == Stated(spice="mild")
    assert stated_constraints("I love very spicy food") == Stated(spice="very_spicy")


# --- App wiring ---------------------------------------------------------------------------


def test_the_app_builds_the_orchestrator_at_startup(make_settings: SettingsFactory) -> None:
    app = create_app(make_settings())
    with TestClient(app) as client:
        assert isinstance(app.state.orchestrator, Orchestrator)
        assert client.get("/api/health").json() == {"status": "ok"}
    assert app.state.orchestrator is None


def test_the_cleanup_loop_also_sweeps_memory(sessions: SessionService) -> None:
    async def scenario() -> int:
        calls = 0

        async def sweep() -> None:
            nonlocal calls
            calls += 1

        task = asyncio.create_task(run_cleanup_loop(sessions, 0.01, after_cleanup=sweep))
        while calls < 2:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return calls

    assert asyncio.run(scenario()) >= 2
