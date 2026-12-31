"""Dietary guards on real sessions: no suggestions for a diet Baratie does not verify, and
menu listings that leave out dishes naming a stated allergen. Mock providers only."""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from app.config import Settings
from app.database import Database
from app.llm import WorkflowLimits
from app.orchestration import Orchestrator, TurnResult
from app.orchestration.interpret import Interpreter, Route, SuggestDishes
from app.orchestration.preferences import PreferenceStore
from app.orchestration.state import (
    MAX_HISTORY_MESSAGES,
    Constraints,
    TurnInput,
    diets_of,
    no_constraints,
)
from app.orchestration.supervisor import (
    CLARIFY_UNVERIFIED_DIET,
    UNVERIFIED_DIET_LISTING,
    Memory,
    merge_constraints,
    plan_from_route,
    session_constraints,
    supervise,
)
from app.orchestration.tools import MenuData, SessionTools
from app.rag.answer import SAFETY_NOTICE, KnowledgeAnswerer
from app.rag.corpus import default_corpus
from app.rag.retrieval import KnowledgeRetriever
from app.sessions import SessionService

from .ai_support import FakeProviders, gemini_parts, json_reply, make_router
from .orchestration_support import World, make_orchestrator, names, run_say, scripted_weather
from .support import FakeClock

LEFT_OUT = "I left out"
INCOMPLETE = "Menu descriptions are not complete ingredient lists"
SAFETY_CLAIMS = ("nut-free", "safe to eat", "safe for you", "free from", "no nuts")


@pytest.fixture(scope="module")
def retriever() -> KnowledgeRetriever:
    return KnowledgeRetriever(default_corpus())


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    settings = Settings(_env_file=None, database_path=tmp_path / "data" / "baratie.sqlite3")
    assert settings.database_path.resolve().is_relative_to(tmp_path.resolve())
    database = Database(settings.database_path)
    database.initialize()
    yield database
    database.dispose()


@pytest.fixture
def sessions(database: Database, clock: FakeClock) -> SessionService:
    return SessionService(database, idle_timeout=timedelta(minutes=30), max_active=5, clock=clock)


@pytest.fixture
def world(sessions: SessionService, retriever: KnowledgeRetriever, clock: FakeClock) -> World:
    """The model off: no router, so knowledge answers are quoted or extracted."""
    return World(sessions, make_orchestrator(sessions, retriever), FakeProviders(), clock)


def model_routed(
    sessions: SessionService, retriever: KnowledgeRetriever, providers: FakeProviders
) -> Orchestrator:
    """Rules first; a message they cannot place goes to the model through the mock router.
    Knowledge answers use no model, so every queued reply is a routing reply."""
    return Orchestrator(
        sessions,
        SessionTools(sessions, KnowledgeAnswerer(retriever, None), scripted_weather()),
        retriever.analyzer,
        limits=WorkflowLimits(),
        max_message_chars=600,
        max_threads=5,
        interpreter=Interpreter(make_router(providers)),
    )


def menu(result: TurnResult) -> MenuData:
    branch = result.results["menu"]
    assert branch is not None and branch["status"] == "completed"
    return cast(MenuData, branch["data"])


def listed(result: TurnResult) -> list[str]:
    return [dish["food_id"] for dish in menu(result)["dishes"]]


def choices(result: TurnResult) -> list[list[str]]:
    branch = result.results.get("recommendation")
    if branch is None or branch["data"] is None:
        return []
    return [[line["food_id"] for line in c["lines"]] for c in branch["data"]["choices"]]


def plan_for(text: str, retriever: KnowledgeRetriever) -> dict[str, Any]:
    memory = Memory(constraints=no_constraints())
    plan, _ = supervise(
        TurnInput(kind="message", text=text, action=None), memory, retriever.analyzer
    )
    return dict(plan)


# --- Unverified diets -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "I'm vegan. What can I eat here?",
        "I'm vegan, what do you recommend?",
        "What should I order? I'm vegan.",
        "I follow a Jain diet. Any suggestions?",
        "Gluten-free please. What's good here?",
        "I need halal food. Suggest something for dinner.",
        "We're vegan and hungry. Ideas?",
    ],
)
def test_an_unverified_diet_anywhere_in_the_message_blocks_suggestions(
    world: World, message: str
) -> None:
    result = run_say(world.orchestrator, world.token(), message)

    assert "recommendation" not in result.results
    assert "kitchen" not in names(result, "tool")
    assert choices(result) == [] and result.recommendation_id is None
    assert CLARIFY_UNVERIFIED_DIET in result.reply
    assert "staff" in result.reply.lower()


def test_the_vegan_facts_are_still_answered_from_the_knowledge_base(world: World) -> None:
    result = run_say(world.orchestrator, world.token(), "I'm vegan. What can I eat here?")

    assert names(result, "tool") == ["knowledge"]
    assert "Baratie does not label any dish as vegan." in result.reply
    assert "Chicken Biryani" not in result.reply


def test_a_listing_for_an_unverified_diet_says_it_is_not_checked(world: World) -> None:
    result = run_say(world.orchestrator, world.token(), "I'm vegan. Which desserts do you have?")

    assert listed(result)  # the menu facts are kept
    assert UNVERIFIED_DIET_LISTING in result.reply
    assert choices(result) == []


def test_suggestions_without_an_unverified_diet_are_unchanged(
    world: World, retriever: KnowledgeRetriever
) -> None:
    plain = run_say(world.orchestrator, world.token(), "What can I eat here?")
    vegetarian = run_say(world.orchestrator, world.token(), "I'm vegetarian. What can I eat here?")

    assert choices(plain)
    assert choices(vegetarian)
    veg_ids = {item.id for item in default_corpus().menu if item.food_type == "veg"}
    assert {dish for choice in choices(vegetarian) for dish in choice} <= veg_ids
    assert plan_for("What can I eat here?", retriever)["recommendation"] is not None


def test_the_model_cannot_suggest_dishes_for_an_unverified_diet(
    retriever: KnowledgeRetriever,
) -> None:
    arguments = SuggestDishes(
        courses=["main"], food_type=None, spice=None, max_price_rupees=None,
        price_inclusive=True, max_minutes=None, time_inclusive=True, quick=False,
        current_weather=False,
    )  # fmt: skip
    route = Route(tool="suggest_dishes", arguments=arguments, provider="gemini", model="m")
    memory = Memory(constraints=no_constraints())
    fallback = cast(Any, plan_for("Surprise me", retriever))

    vegan = plan_from_route(
        route, "Something warming, I'm vegan", memory, retriever.analyzer, fallback
    )
    plain = plan_from_route(route, "Something warming", memory, retriever.analyzer, fallback)

    assert vegan["recommendation"] is None and vegan["clarify"] == CLARIFY_UNVERIFIED_DIET
    assert vegan["branches"] == ["knowledge"] and vegan["source"] == "model"
    assert plain["recommendation"] is not None


# --- Stated allergies and menu listings ------------------------------------------------------


def test_a_current_turn_allergy_leaves_out_listed_dishes_that_name_it(world: World) -> None:
    result = run_say(
        world.orchestrator, world.token(), "I'm allergic to cashews. Which desserts can I have?"
    )

    assert listed(result) == ["gulab-jamun", "ice-cream"]
    assert menu(result)["allergy_excluded"] == ["Payasam"]
    assert "Payasam (veg" not in result.reply  # not listed as a match
    assert f"{LEFT_OUT} Payasam" in result.reply and INCOMPLETE in result.reply
    assert "not verified" in result.reply.lower() or SAFETY_NOTICE in result.reply
    for claim in SAFETY_CLAIMS:
        assert claim not in result.reply.lower()


def test_a_remembered_allergy_filters_later_listings_and_buttons(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm allergic to cashews.")

    later = run_say(world.orchestrator, token, "Which desserts do you have?")
    button = asyncio.run(
        world.orchestrator.handle(
            token, {"action": {"type": "browse_menu", "category": "desserts"}}
        )
    )

    for result in (later, button):
        assert listed(result) == ["gulab-jamun", "ice-cream"]
        assert f"{LEFT_OUT} Payasam" in result.reply
        assert SAFETY_NOTICE in result.reply


@pytest.mark.parametrize(
    ("statement", "question", "excluded"),
    [
        ("I can't eat almonds.", "What drinks do you have?", ["Badam Milk"]),
        ("I'm allergic to nuts.", "Which desserts do you have?", ["Payasam"]),
        (
            "I have a dairy allergy.",
            "What drinks do you have?",
            ["Filter Coffee", "Masala Tea", "Rose Milk", "Badam Milk"],
        ),
        ("I'm allergic to prawns.", "What starters do you have?", ["Prawn Pepper Fry"]),
        ("I'm coeliac, wheat makes me ill.", "What main courses do you have?", ["Chapati"]),
    ],
)
def test_allergy_aliases_map_to_the_same_exclusions(
    world: World, statement: str, question: str, excluded: list[str]
) -> None:
    result = run_say(world.orchestrator, world.token(), f"{statement} {question}")

    assert menu(result)["allergy_excluded"] == excluded
    shown = {dish["name"] for dish in menu(result)["dishes"]}
    assert not shown & set(excluded)


def test_when_every_match_names_the_allergen_nothing_is_listed_but_the_reason_is(
    world: World,
) -> None:
    result = run_say(
        world.orchestrator, world.token(), "I'm allergic to dairy. Which drinks are under ₹30?"
    )

    assert listed(result) == []
    assert menu(result)["allergy_excluded"] == ["Filter Coffee", "Masala Tea"]
    assert "No dishes on the menu match that." in result.reply
    assert f"{LEFT_OUT} Filter Coffee and Masala Tea" in result.reply
    assert SAFETY_NOTICE in result.reply


def test_factual_questions_about_a_named_dish_are_kept_and_flagged(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm allergic to cashews.")

    price = run_say(world.orchestrator, token, "How much is the payasam?")
    ingredients = run_say(world.orchestrator, token, "What is in the payasam?")

    assert listed(price) == ["payasam"] and menu(price)["allergy_excluded"] == []
    assert "Payasam's menu description names tree nuts." in price.reply
    assert SAFETY_NOTICE in price.reply
    assert "cashew" in ingredients.reply.lower()  # the description is still quoted


def test_listings_without_an_allergy_and_other_sessions_are_unchanged(world: World) -> None:
    allergic = world.token()
    run_say(world.orchestrator, allergic, "I'm allergic to cashews.")

    other = run_say(world.orchestrator, world.token(), "Which desserts do you have?")
    still = run_say(world.orchestrator, allergic, "Which desserts do you have?")

    assert listed(other) == ["gulab-jamun", "payasam", "ice-cream"]
    assert menu(other)["allergy_excluded"] == []
    assert LEFT_OUT not in other.reply and SAFETY_NOTICE not in other.reply
    assert listed(still) == ["gulab-jamun", "ice-cream"]


def test_an_unnamed_allergy_filters_nothing_but_keeps_the_notice(world: World) -> None:
    result = run_say(
        world.orchestrator, world.token(), "I have an allergy. Which desserts do you have?"
    )

    assert listed(result) == ["gulab-jamun", "payasam", "ice-cream"]
    assert SAFETY_NOTICE in result.reply


def test_a_model_routed_lookup_after_a_provider_fallback_is_filtered_too(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    providers = FakeProviders()
    orchestrator = model_routed(sessions, retriever, providers)
    token = sessions.create().token
    run_say(orchestrator, token, "I'm allergic to cashews.")
    providers.queue("cerebras", json_reply({"error": {"message": "overloaded"}}, 503))
    providers.queue(
        "gemini",
        gemini_parts(
            {
                "functionCall": {
                    "name": "dish_question",
                    "args": {"dishes": ["payasam", "gulab-jamun"], "about": "price"},
                }
            }
        ),
    )

    result = run_say(orchestrator, token, "Surprise me")

    assert result.route == "model" and result.provider_calls == 2  # Cerebras failed, Gemini chose
    assert listed(result) == ["gulab-jamun", "payasam"]  # named by the model: kept, flagged
    assert "Payasam's menu description names tree nuts." in result.reply
    assert SAFETY_NOTICE in result.reply


def test_a_model_suggestion_after_a_provider_fallback_leaves_the_allergen_out(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    providers = FakeProviders()
    orchestrator = model_routed(sessions, retriever, providers)
    token = sessions.create().token
    run_say(orchestrator, token, "I'm allergic to cashews.")
    providers.queue("cerebras", json_reply({"error": {"message": "overloaded"}}, 503))
    providers.queue(
        "gemini",
        gemini_parts(
            {
                "functionCall": {
                    "name": "suggest_dishes",
                    "args": {
                        "courses": ["dessert"], "food_type": None, "spice": None,
                        "max_price_rupees": None, "price_inclusive": True, "max_minutes": None,
                        "time_inclusive": True, "quick": False, "current_weather": False,
                    },
                }
            }
        ),
    )  # fmt: skip

    result = run_say(orchestrator, token, "Surprise me")

    assert result.route == "model" and result.provider_calls == 2
    dishes = {dish for choice in choices(result) for dish in choice}
    assert dishes and "payasam" not in dishes
    assert SAFETY_NOTICE in result.reply


# --- Diets stated in an earlier turn ---------------------------------------------------------

STORED = "You told me you follow a"


def remembered(world: World, token: str) -> list[str]:
    view = asyncio.run(world.orchestrator.session_memory(token))
    return diets_of(view.constraints)


@pytest.mark.parametrize(
    ("statement", "diet"),
    [
        ("I'm vegan.", "vegan"),
        ("I'm a strict vegan.", "vegan"),
        ("We're vegan.", "vegan"),
        ("I follow a Jain diet.", "jain"),
        ("We only eat halal.", "halal"),
        ("My daughter is gluten-free.", "gluten_free"),
        ("I've been vegan for years.", "vegan"),
    ],
)
@pytest.mark.parametrize(
    "request_text", ["What can I eat?", "Suggest something spicy", "Any ideas under ₹200?"]
)
def test_a_diet_stated_earlier_blocks_later_suggestions(
    world: World, statement: str, diet: str, request_text: str
) -> None:
    token = world.token()
    first = run_say(world.orchestrator, token, statement)

    later = run_say(world.orchestrator, token, request_text)

    assert remembered(world, token) == [diet]
    assert "I've noted that you follow a" in first.reply  # acknowledged when stated
    assert "recommendation" not in later.results and choices(later) == []
    assert "kitchen" not in names(later, "tool")
    assert STORED in later.reply and "staff member" in later.reply
    assert later.recommendation_id is None


def test_buttons_and_listings_respect_a_stored_diet(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm vegan.")

    button = asyncio.run(world.orchestrator.handle(token, {"action": {"type": "recommend"}}))
    browse = asyncio.run(
        world.orchestrator.handle(
            token, {"action": {"type": "browse_menu", "category": "desserts"}}
        )
    )

    assert "recommendation" not in button.results and STORED in button.reply
    assert listed(browse) == ["gulab-jamun", "payasam", "ice-cream"]  # the menu facts stay
    assert "not dishes checked for a vegan diet" in browse.reply


def test_lookups_answers_and_allergies_still_work_with_a_stored_diet(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm vegan and allergic to cashews.")

    price = run_say(world.orchestrator, token, "How much is the idli?")
    stock = run_say(world.orchestrator, token, "Is the masala dosa available?")
    facts = run_say(world.orchestrator, token, "What do I get with the Chicken Meals?")
    desserts = run_say(world.orchestrator, token, "Which desserts do you have?")
    add = run_say(world.orchestrator, token, "Add one idli to my order")

    assert listed(price) == ["idli"] and STORED not in price.reply
    assert names(stock, "tool") == ["clock", "availability"]
    assert "kuzhambu" in facts.reply.lower()  # the description is quoted
    assert listed(desserts) == ["gulab-jamun", "ice-cream"]  # allergy exclusion kept
    assert "I left out Payasam" in desserts.reply
    assert "not dishes checked for a vegan diet" in desserts.reply
    assert names(add, "tool") == ["clock", "draft"]  # an explicit change is not a suggestion


@pytest.mark.parametrize(
    "correction",
    ["I'm not vegan any more.", "I am no longer vegan.", "I have no dietary restrictions."],
)
def test_an_explicit_correction_removes_the_diet(world: World, correction: str) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm vegan.")

    corrected = run_say(world.orchestrator, token, correction)
    later = run_say(world.orchestrator, token, "What can I eat?")

    assert remembered(world, token) == []
    assert "I won't treat this visit as vegan any more" in corrected.reply
    assert choices(later)


def test_a_correction_and_a_request_in_one_message(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm vegan.")

    result = run_say(world.orchestrator, token, "I'm not vegan any more. What can I eat?")

    assert choices(result) and remembered(world, token) == []


@pytest.mark.parametrize(
    "question",
    [
        "Do you have vegan dishes?",
        "Is the payasam vegan?",
        "What does Jain food mean?",
        "I'm asking for a vegan friend.",
        "Is anything here halal?",
        "I love vegan food.",
    ],
)
def test_questions_about_diets_are_not_personal_restrictions(world: World, question: str) -> None:
    token = world.token()
    run_say(world.orchestrator, token, question)

    later = run_say(world.orchestrator, token, "What can I eat?")

    assert remembered(world, token) == []
    assert choices(later) and STORED not in later.reply


def test_the_diet_survives_history_trimming(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I follow a Jain diet.")
    for _ in range(MAX_HISTORY_MESSAGES):  # far more turns than the history keeps
        run_say(world.orchestrator, token, "How much is the idli?")
    view = asyncio.run(world.orchestrator.session_memory(token))
    assert not any("Jain" in message["text"] for message in view.messages)

    later = run_say(world.orchestrator, token, "What can I eat?")

    assert diets_of(view.constraints) == ["jain"]
    assert choices(later) == [] and "Jain" in later.reply


def test_the_diet_survives_a_restart_but_not_a_reset_or_another_visit(
    world: World, sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm vegan.")

    restarted = make_orchestrator(sessions, retriever)  # process memory is gone
    after_restart = run_say(restarted, token, "What can I eat?")
    other = run_say(restarted, sessions.create().token, "What can I eat?")
    reset = sessions.reset(token).token
    after_reset = run_say(restarted, reset, "What can I eat?")

    assert choices(after_restart) == [] and STORED in after_restart.reply
    assert choices(other) and STORED not in other.reply
    assert choices(after_reset) and STORED not in after_reset.reply


def test_stored_diets_are_bounded_to_known_names_and_old_records_read_as_none(
    sessions: SessionService,
) -> None:
    token = sessions.create().token
    store = PreferenceStore(sessions)
    store.save(
        token,
        Constraints(
            allergies=[], allergy_mentioned=False, food_type=None, spice=None,
            diets=["vegan", "paleo", "<script>"],
        ),
    )  # fmt: skip

    _, stored = store.load(token)
    old = Constraints(allergies=["milk"], allergy_mentioned=True, food_type=None, spice=None)

    assert stored is not None and stored["diets"] == ["vegan"]
    assert diets_of(old) == []
    assert diets_of(session_constraints(old, stored)) == ["vegan"]  # an old checkpoint
    assert diets_of(merge_constraints(old)) == []


def test_the_model_cannot_suggest_dishes_after_a_stored_diet(
    sessions: SessionService, retriever: KnowledgeRetriever
) -> None:
    providers = FakeProviders()
    orchestrator = model_routed(sessions, retriever, providers)
    token = sessions.create().token
    run_say(orchestrator, token, "I'm vegan.")
    providers.queue("cerebras", json_reply({"error": {"message": "overloaded"}}, 503))
    providers.queue(
        "gemini",
        gemini_parts(
            {
                "functionCall": {
                    "name": "suggest_dishes",
                    "args": {
                        "courses": ["main"], "food_type": None, "spice": None,
                        "max_price_rupees": None, "price_inclusive": True, "max_minutes": None,
                        "time_inclusive": True, "quick": False, "current_weather": False,
                    },
                }
            }
        ),
    )  # fmt: skip

    result = run_say(orchestrator, token, "Surprise me")

    assert result.route == "model" and result.provider_calls == 2  # after a provider fallback
    assert "recommendation" not in result.results and choices(result) == []
    assert STORED in result.reply
