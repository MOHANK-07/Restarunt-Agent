"""Recommendations, constraint extraction, follow-ups, stored constraints and weather in the graph.

Offline. Kitchen data comes from real sessions in a temporary database; knowledge
answers from the shipped corpus by keyword. ``FakeProviders`` and ``FakeWeather``
fail the test on any request they were not told to expect, so "no model call"
and "no weather call" are checked, not assumed.
"""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from sqlalchemy import text

from app.database import Database
from app.kitchen import review
from app.orchestration import Intent, Orchestrator, TurnResult
from app.orchestration.criteria import CONFLICT_DIET, CONFLICT_SPICE, extract
from app.orchestration.recommend import RecommendationData, recommend
from app.orchestration.replies import RECOMMENDATION_FOOTER
from app.orchestration.state import Choice
from app.orchestration.supervisor import (
    CLARIFY_REFERENCE,
    CLARIFY_UNVERIFIED_DIET,
    CLARIFY_VEG_PREFERENCE,
)
from app.orchestration.tools import SessionTools
from app.rag.answer import SAFETY_NOTICE, KnowledgeAnswerer
from app.rag.corpus import default_corpus
from app.rag.retrieval import KnowledgeRetriever
from app.seed import MENU_SEED
from app.sessions import SessionService, hash_token

from .ai_support import FakeProviders
from .orchestration_support import (
    FakeTools,
    FakeWeather,
    World,
    budget,
    make_orchestrator,
    names,
    open_meteo,
    run_say,
    say,
    scripted_weather,
    seed_snapshot,
)
from .support import FakeClock, quote_for, seed_kitchen

MENU = {item.id: item for item in MENU_SEED}
SPEC_EXAMPLE = "I have ₹300 and only 15 minutes. Suggest something spicy and non-vegetarian."


@pytest.fixture(scope="module")
def retriever() -> KnowledgeRetriever:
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
    providers = FakeProviders()  # no reply queued: any model request fails the test
    orchestrator = make_orchestrator(sessions, retriever, providers=providers)
    return World(sessions, orchestrator, providers, clock)


def data(result: TurnResult) -> RecommendationData:
    branch = result.results["recommendation"]
    assert branch is not None and branch["status"] == "completed"
    return cast(RecommendationData, branch["data"])


def dish_ids(choice: Choice) -> list[str]:
    return [line["food_id"] for line in choice["lines"]]


def all_dishes(result: TurnResult) -> set[str]:
    return {food_id for choice in data(result)["choices"] for food_id in dish_ids(choice)}


def set_stock(database: Database, token: str, food_id: str, ready: int, makeable: int) -> None:
    with database.write() as db:
        db.execute(
            text(
                "UPDATE session_inventory SET ready_pieces = :ready, makeable_pieces = :makeable "
                "WHERE menu_item_id = :food_id AND session_id = "
                "(SELECT id FROM demo_sessions WHERE token_hash = :hash)"
            ),
            {"ready": ready, "makeable": makeable, "food_id": food_id, "hash": hash_token(token)},
        )


def rows(database: Database, sql: str) -> list[tuple[Any, ...]]:
    with database.read() as db:
        return [tuple(row) for row in db.execute(text(sql))]


# --- Constraint extraction ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (SPEC_EXAMPLE, {"price": {"value": 30000, "inclusive": True},
                        "time": {"value": 15, "inclusive": True},
                        "food_type": "non-veg", "spice_min": 2, "combos": True}),
        ("Suggest breakfast under ₹100", {"courses": ["breakfast"], "combos": True,
                                          "price": {"value": 10000, "inclusive": False}}),
        ("breakfast below 100", {"courses": ["breakfast"], "combos": True,
                                 "price": {"value": 10000, "inclusive": False}}),
        ("anything up to Rs. 85?", {"price": {"value": 8500, "inclusive": True}, "combos": True}),
        ("₹1,000 or less", {"price": {"value": 100000, "inclusive": True}, "combos": True}),
        ("something over ₹200", {}),  # a lower bound: not a budget
        ("ready in under 14 minutes", {"time": {"value": 14, "inclusive": False}}),
        ("within 14 mins", {"time": {"value": 14, "inclusive": True}}),
        ("I have half an hour", {"time": {"value": 30, "inclusive": True}}),
        ("something quick", {"quick": True}),
        ("not too spicy please", {"spice_max": 1}),
        ("no spice at all", {"spice_max": 0}),
        ("very spicy", {"spice_min": 3}),
        ("medium spicy", {"spice_min": 2, "spice_max": 2}),
        ("no meat", {"food_type": "veg"}),
        ("veg or non-veg is fine", {}),
        ("a meal with a drink", {"courses": ["main", "drink"], "combos": True}),
        ("a cool drink", {"courses": ["drink"], "temperature": "cold"}),
        ("something with chicken but without egg", {"ingredients": ["chicken"],
                                                    "avoid": ["egg"], "food_type": "non-veg"}),
        ("food for rainy weather", {"weather": "rainy", "combos": True}),
        ("something for this weather", {"use_current_weather": True, "combos": True}),
        ("for 2 people", {}),  # a party size is not a price
    ],
)  # fmt: skip
def test_constraints_are_extracted_with_strict_and_inclusive_limits(
    message: str, expected: dict[str, object]
) -> None:
    extracted = extract(message)

    assert extracted.conflict is None
    found = {
        key: value
        for key, value in extracted.criteria.items()
        if value is not None and value != [] and value is not False
    }
    assert found == expected


@pytest.mark.parametrize(
    ("message", "conflict"),
    [
        ("Suggest something vegetarian with chicken", CONFLICT_DIET),
        ("veg and non-veg", CONFLICT_DIET),
        ("something spicy but not spicy", CONFLICT_SPICE),
    ],
)
def test_contradictions_are_conflicts(message: str, conflict: str) -> None:
    assert extract(message).conflict == conflict


# --- The spec examples --------------------------------------------------------------------


def test_spicy_non_vegetarian_within_300_and_15_minutes(world: World, database: Database) -> None:
    result = run_say(world.orchestrator, world.token(), SPEC_EXAMPLE)

    assert (result.intent, result.route, result.status) == (
        Intent.FOOD_RECOMMENDATION,
        "rules",
        "completed",
    )
    assert names(result) == ["supervisor", "kitchen", "recommend", "respond"]
    # The server clock, then one read of the session's kitchen.
    assert names(result, "tool") == ["clock", "kitchen"]
    assert result.provider_calls == 0 and world.providers.requests == []
    found = data(result)
    choices = found["choices"]
    kitchen = seed_kitchen()
    assert [choice["kind"] for choice in choices] == ["dish"] * 3 + ["combination"] * 2
    for choice in choices:
        main = MENU[choice["lines"][0]["food_id"]]
        assert main.food_type == "non-veg" and main.spice_level >= 2
        prices = [MENU[line["food_id"]].price_paise for line in choice["lines"]]
        assert [line["unit_price_paise"] for line in choice["lines"]] == prices
        assert choice["total_paise"] == sum(prices) <= 30000
        # The combined wait is the kitchen engine's, for exactly these dishes together.
        reviewed = review(quote_for(kitchen, dict.fromkeys(dish_ids(choice), 1)), kitchen)
        assert choice["minutes"] == reviewed.estimated_minutes <= 15
        assert f"{choice['id']}. " in result.reply
    assert dish_ids(choices[0]) == ["chicken-65"]  # the spiciest first
    assert [miss["food_id"] for miss in found["near_misses"]] == ["fish-fry"]  # 17 minutes
    assert {dish["food_id"] for dish in found["unavailable"]} == {"prawn-pepper-fry"}
    assert "Vanjaram Fish Fry fits otherwise, but takes about 17 minutes" in result.reply
    assert RECOMMENDATION_FOOTER in result.reply  # nothing ordered
    assert rows(database, "SELECT count(*) FROM kitchen_commits") == [(0,)]
    assert "Sources: Frequently asked questions · How spicy is the food?" in result.reply


def test_breakfast_under_100_reports_sold_out_matches(world: World) -> None:
    result = run_say(world.orchestrator, world.token(), "Suggest breakfast under ₹100")

    found = data(result)
    for choice in found["choices"]:
        assert choice["total_paise"] < 10000
        assert MENU[choice["lines"][0]["food_id"]].category == "breakfast"
    assert [dish["food_id"] for dish in found["unavailable"]] == ["medu-vada"]
    assert "Medu Vada would fit, but it is sold out right now." in result.reply


def test_strict_and_inclusive_limits_decide_the_boundary(world: World) -> None:
    token = world.token()
    inclusive = run_say(world.orchestrator, token, "Suggest breakfast up to ₹85")
    strict = run_say(world.orchestrator, token, "Suggest breakfast under ₹85")
    within = run_say(world.orchestrator, token, "suggest something spicy within 14 minutes")
    under = run_say(world.orchestrator, token, "suggest something spicy in under 14 minutes")

    assert "ghee-roast" in all_dishes(inclusive)  # ₹85 itself is allowed
    assert "ghee-roast" not in all_dishes(strict)
    assert "Ghee Roast Dosa fits otherwise, but costs ₹85, which is not under ₹85." in strict.reply
    assert "chicken-65" in all_dishes(within)  # 14 minutes itself is allowed
    assert "chicken-65" not in all_dishes(under)
    assert {miss["food_id"] for miss in data(under)["near_misses"]} == {"gobi-65", "chicken-65"}


def test_vegetarian_requests_and_a_stated_preference(world: World) -> None:
    token = world.token()

    asked = run_say(world.orchestrator, token, "Suggest vegetarian dishes")
    assert all(MENU[food_id].food_type == "veg" for food_id in all_dishes(asked))
    assert not any(
        MENU[d].category in ("beverages", "desserts") for d in dish_ids(data(asked)["choices"][0])
    )  # dishes before drinks and desserts when nothing narrower was asked

    run_say(world.orchestrator, token, "I'm vegetarian")
    spicy = run_say(world.orchestrator, token, "Suggest something spicy")
    assert data(spicy)["criteria"]["preferences"] == ["veg"]
    assert all(MENU[food_id].food_type == "veg" for food_id in all_dishes(spicy))
    assert "vegetarian (as you told me earlier)" in spicy.reply

    conflict = run_say(world.orchestrator, token, "Suggest a non-veg dish")
    assert (conflict.intent, conflict.status) == (
        Intent.CLARIFICATION_REQUIRED,
        "needs_clarification",
    )
    assert conflict.reply == CLARIFY_VEG_PREFERENCE
    assert names(conflict, "tool") == []


def test_quick_means_ready_within_five_minutes(world: World) -> None:
    result = run_say(world.orchestrator, world.token(), "Recommend something quick")

    choices = data(result)["choices"]
    assert choices and all(choice["minutes"] <= 5 for choice in choices)
    assert [choice["minutes"] for choice in choices[:3]] == sorted(
        choice["minutes"] for choice in choices[:3]
    )


def test_no_match_and_conflicting_requirements(world: World) -> None:
    token = world.token()

    impossible = run_say(world.orchestrator, token, "Suggest a non-veg dessert")
    assert data(impossible)["choices"] == [] and data(impossible)["on_menu"] == 0
    assert "Nothing on Baratie's menu matches all of this" in impossible.reply

    too_cheap = run_say(world.orchestrator, token, "Suggest something under ₹10")
    assert data(too_cheap)["choices"] == []
    assert "Nothing on the menu matches all of this right now: under ₹10." in too_cheap.reply
    assert "Masala Tea fits otherwise, but costs ₹15, which is not under ₹10." in too_cheap.reply

    for message, question in (
        ("Suggest something vegetarian with chicken", CONFLICT_DIET),
        ("Suggest something spicy but not spicy", CONFLICT_SPICE),
    ):
        result = run_say(world.orchestrator, token, message)
        assert (result.intent, result.reply) == (Intent.CLARIFICATION_REQUIRED, question)
        assert names(result) == ["supervisor", "respond"]  # nothing looked up


def test_sold_out_dishes_are_skipped_in_that_session_only(world: World, database: Database) -> None:
    mine, theirs = world.token(), world.token()
    set_stock(database, mine, "chicken-65", ready=0, makeable=0)

    sold_out = run_say(world.orchestrator, mine, "Suggest something very spicy")
    other = run_say(world.orchestrator, theirs, "Suggest something very spicy")

    assert data(sold_out)["choices"] == []
    assert data(sold_out)["unavailable"] == [
        {"food_id": "chicken-65", "name": "Chicken 65", "status": "sold_out"}
    ]
    assert "Chicken 65 would fit, but it is sold out right now." in sold_out.reply
    assert all_dishes(other) == {"chicken-65"}


def test_unverified_diets_are_answered_from_knowledge_not_filtered(world: World) -> None:
    result = run_say(world.orchestrator, world.token(), "Suggest something vegan")

    assert "recommendation" not in result.results and names(result, "tool") == ["knowledge"]
    assert "Baratie does not label any dish as vegan." in result.reply
    assert CLARIFY_UNVERIFIED_DIET in result.reply


# --- Follow-ups and memory ----------------------------------------------------------------


def test_follow_ups_refer_to_the_last_recommendation(world: World) -> None:
    token = world.token()
    first = run_say(world.orchestrator, token, SPEC_EXAMPLE)
    top = data(first)["choices"][0]

    spicy = run_say(world.orchestrator, token, "Is it spicy?")
    assert (spicy.intent, names(spicy, "tool")) == (Intent.MENU_QUERY, ["clock", "menu"])
    assert spicy.reply.startswith("Chicken 65: spice level 3 of 3 (hot).")
    faq = "Frequently asked questions · How spicy is the food?"
    assert spicy.citations == ({"id": "restaurant_faq#spice-levels", "label": faq},)

    second = run_say(world.orchestrator, token, "Is the second one vegetarian?")
    assert second.reply.startswith("Chicken Biryani is marked non-vegetarian.")
    wait = run_say(world.orchestrator, token, "How long will it take?")
    assert wait.reply.startswith("Chicken Biryani: available, 1 serving in about 2 minutes.")
    nuts = run_say(world.orchestrator, token, "Does it contain nuts?")
    assert names(nuts, "tool") == ["knowledge"] and nuts.provider_calls == 0
    assert nuts.reply.startswith("Chicken Biryani is a non-vegetarian dish")
    assert "Aaru cannot confirm that any dish is safe for an allergy" in nuts.reply

    cheaper = run_say(world.orchestrator, token, "Anything cheaper?")
    criteria = data(cheaper)["criteria"]
    assert criteria["price"] == {"value": top["total_paise"], "inclusive": False}
    assert (criteria["food_type"], criteria["spice_min"]) == ("non-veg", 2)  # kept
    assert all(choice["total_paise"] < top["total_paise"] for choice in data(cheaper)["choices"])

    run_say(world.orchestrator, token, "What about vegetarian?")
    other = run_say(world.orchestrator, token, "Anything else?")
    shown = set(data(other)["criteria"]["exclude"])
    assert shown and not shown & all_dishes(other)


def test_a_reference_can_point_to_a_dish_named_earlier_in_the_message(world: World) -> None:
    result = run_say(
        world.orchestrator, world.token(), "Is the chicken 65 available and is it spicy?"
    )

    assert sorted(names(result, "tool")) == ["availability", "clock", "menu"]
    assert "Chicken 65: available" in result.reply
    assert "Chicken 65: spice level 3 of 3 (hot)." in result.reply


def test_a_reference_without_memory_asks_which_dish(world: World) -> None:
    result = run_say(world.orchestrator, world.token(), "Is it spicy?")

    assert (result.intent, result.reply) == (Intent.CLARIFICATION_REQUIRED, CLARIFY_REFERENCE)
    vague = run_say(world.orchestrator, world.token(), "Something cheaper?")
    assert vague.intent == Intent.CLARIFICATION_REQUIRED and names(vague, "tool") == []


def test_allergies_shape_recommendations_and_survive_a_restart(
    world: World, sessions: SessionService, retriever: KnowledgeRetriever, database: Database
) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm allergic to nuts")
    stored = rows(database, "SELECT allergies, allergy_mentioned FROM session_preferences")
    assert stored == [('["peanut", "tree-nuts"]', 1)]

    # A restart loses the in-memory checkpoints; the session and its allergies remain.
    restarted = make_orchestrator(sessions, retriever, providers=FakeProviders())
    memory = asyncio.run(restarted.session_memory(token))
    assert memory.messages == () and memory.constraints["allergies"] == ["peanut", "tree-nuts"]

    desserts = run_say(restarted, token, "Suggest a dessert")
    excluded = {"payasam", "badam-milk", "pongal", "paneer-butter-masala"}
    assert not all_dishes(desserts) & excluded  # their descriptions name tree nuts
    assert "Payasam" in data(desserts)["allergy_excluded"]
    assert "I left out dishes whose menu descriptions name any of them" in desserts.reply
    assert SAFETY_NOTICE in desserts.reply
    assert {citation["id"] for citation in desserts.citations} >= {
        "allergens#not-verified",
        "allergens#what-to-do",
    }
    lowered = desserts.reply.lower()
    assert "nut-free" not in lowered and "safe for" not in lowered

    spicy = run_say(restarted, token, "Is it spicy?")  # the focus is from this process
    assert spicy.reply.startswith(f"{MENU[dish_ids(data(desserts)['choices'][0])[0]].name}:")


def test_stored_constraints_end_with_the_session(
    world: World, sessions: SessionService, database: Database
) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I have a peanut allergy and I can't handle spicy food")
    assert rows(database, "SELECT allergies, spice FROM session_preferences") == [
        ('["peanut"]', "mild")
    ]
    spicy_free = run_say(world.orchestrator, token, "Suggest a snack")
    assert data(spicy_free)["criteria"]["spice_max"] == 1  # the stated preference applies

    renewed = sessions.reset(token).token
    assert rows(database, "SELECT count(*) FROM session_preferences") == [(0,)]
    memory = asyncio.run(world.orchestrator.session_memory(renewed))
    assert memory.constraints["allergies"] == [] and memory.recommendation is None

    run_say(world.orchestrator, renewed, "I'm allergic to fish")
    world.clock.advance(minutes=31)
    assert sessions.cleanup_expired() == 1
    assert rows(database, "SELECT count(*) FROM session_preferences") == [(0,)]


# --- Structured choices and actions -------------------------------------------------------


def test_choices_are_structured_for_a_later_order_review(world: World) -> None:
    token = world.token()
    result = run_say(world.orchestrator, token, "Suggest breakfast under ₹100")
    choices = data(result)["choices"]

    assert [choice["id"] for choice in choices] == [str(n) for n in range(1, len(choices) + 1)]
    for choice in choices:
        assert choice["kind"] == ("dish" if len(choice["lines"]) == 1 else "combination")
        assert all(line["servings"] == 1 for line in choice["lines"])
        assert choice["outcome"] in ("available", "partial", "busy")
    memory = asyncio.run(world.orchestrator.session_memory(token))
    assert memory.recommendation is not None and memory.recommendation["choices"] == choices

    action = {
        "type": "recommend",
        "courses": ["breakfast"],
        "max_price_paise": 10000,
        "price_inclusive": False,
    }
    clicked = asyncio.run(world.orchestrator.handle(token, {"action": action}))
    assert clicked.route == "action" and clicked.steps[0]["detail"].startswith("action:")
    assert data(clicked)["choices"] == choices


# --- Weather ------------------------------------------------------------------------------


def weather_world(
    sessions: SessionService, retriever: KnowledgeRetriever, fake: FakeWeather
) -> Orchestrator:
    return make_orchestrator(sessions, retriever, providers=FakeProviders(), weather=fake.service())


def test_a_named_weather_never_calls_the_weather_service(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    fake = FakeWeather()  # nothing queued: any weather request fails the test
    orchestrator = weather_world(sessions, retriever, fake)

    result = run_say(orchestrator, sessions.create().token, "Recommend food for rainy weather")

    found = data(result)
    assert found["weather"] == {"condition": "rainy", "source": "request", "label": "as you asked"}
    assert fake.requests == [] and "weather" not in names(result, "tool")
    for choice in found["choices"]:
        assert any("rainy weather" in reason for reason in choice["reasons"])
    combos = [choice for choice in found["choices"] if choice["kind"] == "combination"]
    assert combos and all(
        "hot drink" in MENU[dish_ids(choice)[1]].tags for choice in combos
    )  # a snack with a hot drink
    assert result.reply.startswith("For rainy weather, as you asked.")


def test_this_weather_runs_live_weather_beside_the_kitchen(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    fake = FakeWeather()
    fake.queue(open_meteo(code=63))
    orchestrator = weather_world(sessions, retriever, fake)

    result = run_say(orchestrator, sessions.create().token, "Suggest something for this weather")

    assert sorted(names(result, "tool")) == ["clock", "kitchen", "weather"]
    assert names(result)[-2:] == ["recommend", "respond"]
    tools = {step["name"]: step["detail"] for step in result.steps if step["kind"] == "tool"}
    assert tools.pop("clock").startswith("server clock ")
    assert tools == {
        "weather": "live (Open-Meteo request)",
        "kitchen": "36 dishes of this session",
    }
    assert data(result)["weather"] == {
        "condition": "rainy",
        "source": "live",
        "label": "live weather from Open-Meteo",
    }
    assert result.operations == {"weather": "completed", "recommendation": "completed"}
    assert "The weather is rainy (live weather from Open-Meteo)." in result.reply
    assert len(fake.requests) == 1


def test_weather_failure_is_labelled_fallback(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    fake = FakeWeather()
    fake.queue(httpx2.Response(503))
    orchestrator = weather_world(sessions, retriever, fake)
    token = sessions.create().token

    result = run_say(orchestrator, token, "Suggest something for this weather")

    weather = result.results["weather"]
    assert weather is not None and weather["data"]["fallback_reason"] == "http_503"  # type: ignore[index]
    assert data(result)["weather"]["source"] == "fallback"  # type: ignore[index]
    assert "I couldn't get live weather, so I assumed sunny weather" in result.reply
    assert "(fallback weather, not a reading)" in result.reply


def test_the_weather_question_and_unrelated_requests(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    fake = FakeWeather()
    orchestrator = weather_world(sessions, retriever, fake)
    token = sessions.create().token

    for message in (
        "Is the masala dosa available?",
        "Suggest breakfast under ₹100",
        "Can I pay with UPI?",
        "Hello!",
    ):
        result = run_say(orchestrator, token, message)
        assert "weather" not in names(result)
    assert fake.requests == []  # unrelated requests never ask

    fake.queue(open_meteo(code=2, temperature=28.0, precipitation=0.0))
    asked = run_say(orchestrator, token, "What's the weather like?")
    assert (asked.intent, names(asked, "tool")) == (Intent.GENERAL_CONVERSATION, ["weather"])
    assert asked.reply == (
        "Near the restaurant it is cloudy (partly cloudy, 28 °C) as of 20:15 local time, "
        "according to live weather from Open-Meteo."
    )


# --- Parallel branches and budgets --------------------------------------------------------


def test_weather_and_kitchen_branches_really_run_at_the_same_time(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    tools = FakeTools()

    async def scenario() -> TurnResult:
        barrier = asyncio.Barrier(2)

        async def meet() -> None:
            async with asyncio.timeout(5):  # sequential branches would never meet
                await barrier.wait()

        tools.hooks.update(weather=meet, kitchen=meet)
        orchestrator = make_orchestrator(sessions, retriever, tools=tools)
        return await say(orchestrator, sessions.create().token, "Suggest a snack for this weather")

    result = asyncio.run(scenario())

    assert result.status == "completed"
    (_, start_a, end_a), (_, start_b, end_b) = sorted(tools.calls)
    assert max(start_a, start_b) < min(end_a, end_b)
    assert data(result)["weather"]["condition"] == "rainy"  # type: ignore[index]


def test_budgets_bound_the_recommendation_path(world: World) -> None:
    token = world.token()
    one_tool = run_say(world.orchestrator, token, "Suggest something for this weather",
                       max_tool_calls=1)  # fmt: skip
    # The clock read spends no tool call; one branch got the only one.
    assert one_tool.status == "partial" and len(names(one_tool, "tool")) == 2
    refused = [step for step in one_tool.steps if step["detail"] == "budget: tool_calls"]
    assert len(refused) == 1

    steps = run_say(world.orchestrator, token, SPEC_EXAMPLE, max_steps=3)
    assert (steps.status, steps.error) == ("failed", "budget_steps")
    assert [step["name"] for step in steps.steps] == ["supervisor", "clock", "kitchen", "kitchen",
                                                      "recommend", "respond"]  # fmt: skip


def test_the_kitchen_snapshot_is_the_callers_and_stays_out_of_checkpoints(
    world: World, database: Database, sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    token = world.token()
    set_stock(database, token, "idli", ready=0, makeable=0)
    tools = SessionTools(sessions, KnowledgeAnswerer(retriever, None), scripted_weather())

    snapshot = asyncio.run(tools.kitchen(token, budget()))
    idli = next(dish for dish in snapshot["dishes"] if dish["food_id"] == "idli")
    assert (idli["ready_pieces"], idli["makeable_pieces"], idli["allergens"]) == (0, 0, ["coconut"])

    run_say(world.orchestrator, token, "Suggest breakfast under ₹100")
    saver = world.orchestrator.saver
    stored = repr((dict(saver.storage), saver.blobs, dict(saver.writes)))
    assert "makeable_pieces" not in stored and token not in stored


def test_recommend_is_pure_and_matches_the_seed_kitchen() -> None:
    criteria = extract("Suggest breakfast under ₹100").criteria
    found = recommend(seed_snapshot(), criteria, [], None)

    assert found["considered"] == len(MENU_SEED)
    assert [dish_ids(choice) for choice in found["choices"][:3]] == [
        ["idli"],
        ["masala-dosa"],
        ["ghee-roast"],
    ]
