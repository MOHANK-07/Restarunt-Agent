"""Remembered suggestions go stale when the session's allergies or diets become stricter, and
named draft additions are kept with their known conflicts flagged. Real sessions, no model."""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.database import Database
from app.drafts import DraftService
from app.orchestration import TurnResult
from app.orchestration.supervisor import STALE_CHOICE
from app.rag.answer import SAFETY_NOTICE
from app.rag.corpus import default_corpus
from app.rag.retrieval import KnowledgeRetriever
from app.sessions import SessionService

from .ai_support import FakeProviders
from .orchestration_support import World, make_orchestrator, run_say
from .support import FakeClock

STALE = "Those suggestions were made before you told me about"
ORDINALS = ("first", "second", "third", "fourth", "fifth")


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
    """The model off: any provider request would fail the test."""
    return World(sessions, make_orchestrator(sessions, retriever), FakeProviders(), clock)


def draft(world: World, token: str) -> dict[str, int]:
    view = DraftService(world.sessions).get(token)
    return {line.food_id: line.servings for line in view.quote.lines} if view.quote else {}


def choice_with(result: TurnResult, food_id: str) -> str:
    branch = result.results["recommendation"]
    assert branch is not None and branch["data"] is not None
    for choice in branch["data"]["choices"]:
        if any(line["food_id"] == food_id for line in choice["lines"]):
            return str(choice["id"])
    raise AssertionError(f"{food_id} was not suggested")


def dishes(result: TurnResult) -> set[str]:
    branch = result.results.get("recommendation")
    if branch is None or branch["data"] is None:
        return set()
    return {line["food_id"] for c in branch["data"]["choices"] for line in c["lines"]}


def select(
    world: World, token: str, result: TurnResult, choice_id: str, key: str | None = None
) -> TurnResult:
    action: dict[str, Any] = {
        "type": "select_choice",
        "recommendation_id": result.recommendation_id,
        "choice_id": choice_id,
    }
    return asyncio.run(world.orchestrator.handle(token, {"action": action}, request_key=key))


def assert_refused(world: World, token: str, result: TurnResult, before: dict[str, int]) -> None:
    assert result.operations.get("draft") == "rejected"
    # "rejected"; "partial" when the same message also recorded the allergy.
    assert result.status in ("rejected", "partial")
    assert STALE in result.reply and "Ask me for suggestions again" in result.reply
    assert "I added" not in result.reply and "I updated your draft" not in result.reply
    assert draft(world, token) == before


# --- Stale choices ---------------------------------------------------------------------------


def test_the_reported_case_an_old_button_after_an_allergy_adds_nothing(world: World) -> None:
    token = world.token()
    suggested = run_say(world.orchestrator, token, "Suggest a dessert")
    payasam = choice_with(suggested, "payasam")
    run_say(world.orchestrator, token, "I'm allergic to cashews.")

    result = select(world, token, suggested, payasam)

    assert_refused(world, token, result, {})
    assert "your allergy to tree nuts" in result.reply


def test_an_old_text_reference_after_an_allergy_adds_nothing(world: World) -> None:
    token = world.token()
    suggested = run_say(world.orchestrator, token, "Suggest a dessert")
    ordinal = ORDINALS[int(choice_with(suggested, "payasam")) - 1]
    run_say(world.orchestrator, token, "I'm allergic to cashews.")

    result = run_say(world.orchestrator, token, f"I'll take the {ordinal} one")

    assert_refused(world, token, result, {})


def test_an_allergy_stated_in_the_same_message_as_the_selection_counts(world: World) -> None:
    token = world.token()
    suggested = run_say(world.orchestrator, token, "Suggest a dessert")
    ordinal = ORDINALS[int(choice_with(suggested, "payasam")) - 1]

    result = run_say(
        world.orchestrator, token, f"I'm allergic to cashews. I'll take the {ordinal} one"
    )

    assert_refused(world, token, result, {})


def test_even_a_choice_without_the_allergen_is_stale_after_the_change(world: World) -> None:
    """The whole set was ranked without the allergy: ask again rather than guess."""
    token = world.token()
    suggested = run_say(world.orchestrator, token, "Suggest a dessert")
    run_say(world.orchestrator, token, "I'm allergic to cashews.")

    result = select(world, token, suggested, choice_with(suggested, "gulab-jamun"))

    assert_refused(world, token, result, {})


@pytest.mark.parametrize(
    ("statement", "words"),
    [
        ("I'm vegan.", "your vegan diet"),
        ("I follow a Jain diet.", "your Jain diet"),
        ("I'm vegetarian.", "your vegetarian preference"),
        ("I have an allergy.", "your allergy"),
    ],
)
def test_a_new_diet_or_preference_makes_old_choices_stale(
    world: World, statement: str, words: str
) -> None:
    token = world.token()
    suggested = run_say(world.orchestrator, token, "Suggest a main course")
    run_say(world.orchestrator, token, statement)

    result = select(world, token, suggested, "1")

    assert_refused(world, token, result, {})
    assert words in result.reply


def test_choices_stay_valid_while_the_constraints_do_not_get_stricter(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm allergic to cashews.")
    suggested = run_say(world.orchestrator, token, "Suggest a dessert")
    run_say(world.orchestrator, token, "I like it spicy.")  # not an allergy or a diet
    run_say(world.orchestrator, token, "I'm allergic to cashews.")  # the same again

    result = select(world, token, suggested, "1")

    assert "payasam" not in dishes(suggested)
    assert result.operations.get("draft") == "completed"
    assert "I added suggestion 1" in result.reply
    assert len(draft(world, token)) == 1


def test_relaxing_a_preference_keeps_the_choices_valid(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm vegetarian.")
    suggested = run_say(world.orchestrator, token, "Suggest a main course")
    asyncio.run(
        world.orchestrator.handle(
            token, {"action": {"type": "set_constraints", "food_type": "any"}}
        )
    )

    result = select(world, token, suggested, "1")

    assert result.operations.get("draft") == "completed" and draft(world, token)


def test_fresh_suggestions_after_the_change_work_and_the_old_ones_stay_stale(
    world: World,
) -> None:
    token = world.token()
    old = run_say(world.orchestrator, token, "Suggest a dessert")
    run_say(world.orchestrator, token, "I'm allergic to cashews.")
    fresh = run_say(world.orchestrator, token, "Suggest a dessert")

    taken = select(world, token, fresh, "1")
    again = select(world, token, old, choice_with(old, "payasam"))

    assert "payasam" not in dishes(fresh)
    assert taken.operations.get("draft") == "completed"
    assert "payasam" not in draft(world, token)
    assert again.operations.get("draft") == "rejected" and STALE_CHOICE in again.reply


def test_a_retry_of_an_applied_selection_is_still_a_replay(world: World) -> None:
    token = world.token()
    suggested = run_say(world.orchestrator, token, "Suggest a dessert")
    payasam = choice_with(suggested, "payasam")
    first = select(world, token, suggested, payasam, key="select-payasam-0001")
    run_say(world.orchestrator, token, "I'm allergic to cashews.")

    retry = select(world, token, suggested, payasam, key="select-payasam-0001")
    new = select(world, token, suggested, payasam, key="select-payasam-0002")

    assert first.operations.get("draft") == "completed"
    assert "That change was already made." in retry.reply
    assert draft(world, token) == {"payasam": 1}  # applied once, not again
    assert new.operations.get("draft") == "rejected" and STALE in new.reply
    assert draft(world, token) == {"payasam": 1}


def test_another_session_never_selects_these_choices(world: World) -> None:
    token = world.token()
    suggested = run_say(world.orchestrator, token, "Suggest a dessert")
    other = world.token()

    result = select(world, other, suggested, "1")

    assert result.operations.get("draft") == "rejected" and STALE_CHOICE in result.reply
    assert draft(world, other) == {}


# --- Named additions -------------------------------------------------------------------------


def test_a_named_dish_is_added_and_its_named_allergen_flagged(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm allergic to cashews.")

    result = run_say(world.orchestrator, token, "Add one payasam")

    assert draft(world, token) == {"payasam": 1}
    assert "Payasam's menu description names tree nuts" in result.reply
    assert SAFETY_NOTICE in result.reply
    for claim in ("safe to eat", "nut-free", "free of"):
        assert claim not in result.reply.lower()


def test_a_named_dish_with_a_stated_diet_gets_the_staff_check(world: World) -> None:
    token = world.token()
    run_say(world.orchestrator, token, "I'm vegan.")

    result = run_say(world.orchestrator, token, "Add one idli")

    assert draft(world, token) == {"idli": 1}
    assert "Baratie doesn't verify dishes for your vegan diet" in result.reply
    assert "staff member" in result.reply


def test_named_dishes_without_a_conflict_get_no_caveat(world: World) -> None:
    plain = world.token()
    allergic = world.token()
    run_say(world.orchestrator, allergic, "I'm allergic to cashews.")

    no_constraint = run_say(world.orchestrator, plain, "Add one payasam")
    no_conflict = run_say(world.orchestrator, allergic, "Add one idli")

    assert draft(world, plain) == {"payasam": 1} and draft(world, allergic) == {"idli": 1}
    assert "menu description names" not in no_constraint.reply
    assert SAFETY_NOTICE not in no_constraint.reply
    assert "menu description names" not in no_conflict.reply
