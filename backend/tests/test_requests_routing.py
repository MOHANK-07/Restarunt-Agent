"""Rules for explicit requests: draft changes, table service, tables vs dishes, groups.

Offline, on real sessions. No model is configured: nothing here may need one.
"""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from app.database import Database
from app.orchestration import Intent
from app.orchestration.requests import draft_changes, service_requests
from app.orchestration.supervisor import CLARIFY_CANCEL, CLARIFY_GROUP_BUDGET
from app.rag.corpus import default_corpus
from app.rag.retrieval import KnowledgeRetriever
from app.sessions import SessionService

from .ai_support import FakeProviders
from .orchestration_support import World, budget, make_orchestrator, names, run_say
from .support import FakeClock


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
    providers = FakeProviders()
    return World(
        sessions, make_orchestrator(sessions, retriever, providers=providers), providers, clock
    )


def seated(world: World, guests: int = 1) -> str:
    return world.sessions.create(table_id="T4", guest_count=guests).token


def draft(result: Any) -> list[tuple[str, int]]:
    data = result.results["draft"]["data"]
    return [(line["food_id"], line["servings"]) for line in data["lines"]]


@pytest.mark.parametrize(
    ("message", "kinds", "negated", "later"),
    [
        ("Can I get some water?", ("water",), (), ()),
        ("Bring the bill and some napkins please", ("tissues", "bill"), (), ()),
        ("We need more spoons", ("cutlery",), (), ()),
        ("Please clean the table, I spilled something", ("cleaning",), (), ()),
        ("Can I get clean cutlery?", ("cutlery",), (), ()),
        ("No water, thanks", (), ("water",), ()),
        ("I don't need tissues", (), ("tissues",), ()),
        ("Can we get the bill later?", (), (), ("bill",)),
        ("Is water free?", (), (), ()),
        ("Can you check if the idli is available?", (), (), ()),
    ],
)
def test_service_requests_need_affirmative_wording(
    message: str, kinds: tuple[str, ...], negated: tuple[str, ...], later: tuple[str, ...]
) -> None:
    found = service_requests(message)
    assert (set(found.kinds), found.negated, found.later) == (set(kinds), negated, later)


@pytest.mark.parametrize(
    ("message", "kind", "ops"),
    [
        ("I want to order 2 idli", "add", [("add", "idli", 2)]),
        ("add three plates of idli and a masala dosa", "add",
         [("add", "idli", 3), ("add", "masala-dosa", 1)]),
        ("one more filter coffee", "add", [("add", "filter-coffee", 1)]),
        ("change the idli to 4", "set", [("set", "idli", 4)]),
        ("just 2 idli", "set", [("set", "idli", 2)]),
        ("remove the masala dosa", "remove", [("remove", "masala-dosa", 1)]),
        ("clear my draft", "clear", [("clear", None, 1)]),
        ("place my order", "place", []),
        ("I'd like to know if the idli is spicy", None, []),
        ("I have ₹300 and only 15 minutes", None, []),
        ("don't add the idli", "add", []),  # refused: negated, nothing to apply
        ("cancel my order", None, []),
    ],
)  # fmt: skip
def test_draft_changes_from_messages(
    retriever: KnowledgeRetriever, message: str, kind: str | None, ops: list[tuple[Any, ...]]
) -> None:
    found = draft_changes(message, retriever.analyzer, referenced=(), choice=None)

    assert found.kind == kind
    assert [(op["kind"], op["food_id"], op["servings"]) for op in found.ops] == ops


def test_chat_edits_the_draft_and_never_orders(world: World) -> None:
    token = seated(world)
    added = run_say(world.orchestrator, token, "I want to order 2 idli and a filter coffee")
    changed = run_say(world.orchestrator, token, "change the idli to 3")
    removed = run_say(world.orchestrator, token, "remove the filter coffee")
    declined = run_say(world.orchestrator, token, "don't add the masala dosa")
    placed = run_say(world.orchestrator, token, "place my order")

    assert (added.intent, draft(added)) == (Intent.FOOD_ORDER, [("idli", 2), ("filter-coffee", 1)])
    assert draft(changed) == [("idli", 3), ("filter-coffee", 1)]
    assert draft(removed) == [("idli", 3)] and removed.intent == Intent.ORDER_MODIFICATION
    assert "haven't added Masala Dosa" in declined.reply and "draft" not in declined.results
    assert placed.operations == {"order": "not_supported"} and "nothing was ordered" in placed.reply
    assert all(step["name"] != "interpret" for step in placed.steps)
    assert world.sessions.inventory(token)[0].ready_pieces == 5  # no stock touched


def test_choices_are_selected_by_ordinal_from_this_sessions_latest_recommendation(
    world: World,
) -> None:
    token = seated(world, guests=3)
    suggested = run_say(world.orchestrator, token, "Suggest breakfast under ₹100")
    choices = suggested.results["recommendation"]["data"]["choices"]  # type: ignore[index]

    taken = run_say(world.orchestrator, token, "I'll take the second one")
    spicy = run_say(world.orchestrator, token, "Is it spicy?")

    expected = [(line["food_id"], 1) for line in choices[1]["lines"]]
    assert draft(taken) == expected
    assert "seated as 3 guests" in taken.reply
    assert spicy.reply.startswith(f"{choices[1]['lines'][0]['name']}: spice level")
    fresh = seated(world)
    nothing = run_say(world.orchestrator, fresh, "I'll take the second one")
    assert "draft" not in nothing.results  # no recommendation in this session to take from


def test_tables_are_never_dish_follow_ups(world: World) -> None:
    token = seated(world)
    run_say(world.orchestrator, token, "Suggest something spicy")

    wait = run_say(world.orchestrator, token, "How long does it take to get a table?")
    group = run_say(world.orchestrator, token, "How about a table for 4?")

    for result in (wait, group):
        assert result.intent == Intent.RESTAURANT_POLICY
        assert names(result, "tool") == ["knowledge"]
        assert "recommendation" not in result.results and "availability" not in result.results
    assert "seats up to four guests" in group.reply


def test_group_requests_state_the_one_serving_basis(world: World) -> None:
    token = seated(world)

    noted = run_say(world.orchestrator, token, "Suggest a breakfast for 4 people")
    budget = run_say(world.orchestrator, token, "Suggest breakfast for 4 people under ₹400")

    assert "Each suggestion is one serving. For 4 people" in noted.reply
    assert (budget.intent, budget.reply) == (Intent.CLARIFICATION_REQUIRED, CLARIFY_GROUP_BUDGET)
    assert names(budget, "tool") == []


def test_cancelling_an_order_offers_to_clear_the_draft_without_doing_it(world: World) -> None:
    token = seated(world)
    run_say(world.orchestrator, token, "add 2 idli")

    result = run_say(world.orchestrator, token, "cancel my order")

    assert (result.status, CLARIFY_CANCEL in result.reply) == ("needs_clarification", True)
    assert result.suggested == ({"label": "Clear my draft", "action": {"type": "clear_draft"}},)
    assert "draft" not in result.results


def test_a_message_without_a_table_records_no_service_request(world: World) -> None:
    token = world.sessions.create().token  # not seated

    result = run_say(world.orchestrator, token, "Can I get some water?")

    assert result.status == "rejected"
    assert result.results["service"]["data"] == {"records": [], "problem": "table_required"}  # type: ignore[index]
    assert "choose your table first" in result.reply


def test_a_repeated_message_key_never_requests_twice(world: World) -> None:
    token = seated(world)

    async def twice() -> list[Any]:
        return [
            await world.orchestrator.handle(
                token,
                {"message": "Bring water please"},
                budget=budget(),
                request_key="same-request-key-0001",
            )
            for _ in range(2)
        ]

    first, second = asyncio.run(twice())
    one = first.results["service"]["data"]["records"][0]  # type: ignore[index]
    two = second.results["service"]["data"]["records"][0]  # type: ignore[index]
    assert (one["replayed"], two["replayed"]) == (False, True)
    assert one["request_id"] == two["request_id"]
