"""Draft changes by message are safe: invalid quantities, negations and questions change nothing.

Through POST /api/assistant/message on the real app. Live AI calls are on with a dummy
key and ``FakeProviders`` fails on any request it was not told to expect, so these
turns are shown to need no model and cause no model side effect. Every case starts
from a draft of 7 Idli and 1 Tea, so a silent default (1) or clamp (20) shows.
"""

import itertools
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as main_module
from app.main import create_app

from .ai_support import CEREBRAS_KEY, FakeProviders
from .support import SettingsFactory

_keys = itertools.count(1)
START = [("idli", 7), ("tea", 1)]


def add(food_id: str, quantity: int) -> dict[str, Any]:
    return {"type": "add_to_draft", "items": [{"foodId": food_id, "quantity": quantity}]}


def remove(food_id: str) -> dict[str, Any]:
    return {"type": "remove_from_draft", "foodId": food_id}


def change(food_id: str, quantity: int) -> dict[str, Any]:
    return {"type": "update_draft_item", "foodId": food_id, "quantity": quantity}


@pytest.fixture
def providers() -> FakeProviders:
    return FakeProviders()  # nothing queued: any provider request fails the test


@pytest.fixture
def app(
    make_settings: SettingsFactory, providers: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    real = main_module.build_ai_services

    def build(settings: Any, database: Any, sessions: Any, *, clock: Any) -> Any:
        return real(settings, database, sessions, clock=clock, transport=providers.transport)

    monkeypatch.setattr(main_module, "build_ai_services", build)
    settings = make_settings(
        ai_live_calls=True,
        CEREBRAS_API_KEY=CEREBRAS_KEY,
        max_ai_messages_per_session=200,
        max_ai_requests_per_minute_per_ip=600,
    )
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        assert test_client.post("/api/sessions", json={"tableId": "T2"}).status_code == 201
        yield test_client


def post(client: TestClient, **body: Any) -> dict[str, Any]:
    body.setdefault("requestKey", f"draft-safety-{next(_keys):08d}")
    response = client.post("/api/assistant/message", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def draft(client: TestClient) -> list[tuple[str, int]]:
    lines = client.get("/api/assistant/draft").json()["lines"]
    return [(line["foodId"], line["quantity"]) for line in lines]


@pytest.fixture
def started(client: TestClient) -> TestClient:
    items = [{"foodId": food_id, "quantity": count} for food_id, count in START]
    post(client, action={"type": "add_to_draft", "items": items})
    assert draft(client) == START
    return client


def unchanged(client: TestClient, body: dict[str, Any], providers: FakeProviders) -> None:
    assert draft(client) == START
    assert body["draft"] is None
    assert body["execution"]["providerCalls"] == 0 and providers.requests == []
    assert "draft" not in [step["name"] for step in body["execution"]["steps"]]


# --- D1 / D4: invalid quantities are refused, never clamped or defaulted ----------------


@pytest.mark.parametrize(
    "message",
    [
        "add 0 idli",
        "add -2 idli",
        "add \u22122 idli",  # a Unicode minus sign
        "add 1.5 idli",
        "add 21 idli",
        "add 100 idli",
        "add 1,000 idli",
        "add zero idli",
        "add twenty one idli",
        "add 2 and a half idli",
        "add half a plate of idli",
        "Can I get -1 idli?",
        "I'd like 25 idli",
        "change idli to 0",
        "change idli to 21",
        "change idli to -3",
        "change idli to 100",
        "change idli to 2.5",
        "can you change the idli to 0?",
        "just -1 idli",
        "Could you remove 1.5 idli?",
    ],
)
def test_invalid_quantities_are_refused_and_change_nothing(
    started: TestClient, providers: FakeProviders, message: str
) -> None:
    body = post(started, message=message)

    unchanged(started, body, providers)
    assert (body["status"], body["operations"]) == ("rejected", {"draft": "rejected"})
    assert "whole numbers from 1 to 20" in body["reply"]["text"]


@pytest.mark.parametrize(
    "message",
    [
        "add 2 masala dosa and -1 filter coffee",
        "add 2 masala dosa and 0 filter coffee",
        "add 2 masala dosa. change idli to 0",
        "change idli to 3 and tea to 25",
        "add 15 idli and 10 idli",
    ],
)
def test_one_invalid_quantity_refuses_the_whole_message(
    started: TestClient, providers: FakeProviders, message: str
) -> None:
    body = post(started, message=message)

    unchanged(started, body, providers)  # nothing written in part
    assert body["status"] == "rejected"


def test_a_total_over_the_limit_is_refused_by_the_draft(
    started: TestClient, providers: FakeProviders
) -> None:
    body = post(started, message="add 14 idli")  # 7 + 14 = 21

    assert draft(started) == START and body["operations"] == {"draft": "rejected"}
    assert "at most 20 servings of Idli" in body["reply"]["text"]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("add 13 idli", [("idli", 20), ("tea", 1)]),  # the upper boundary
        ("change the idli to 20", [("idli", 20), ("tea", 1)]),
        ("change idli to 1", [("idli", 1), ("tea", 1)]),  # the lower boundary
        ("please add idli", [("idli", 8), ("tea", 1)]),  # no number: one serving
        ("add 2 masala dosa", [*START, ("masala-dosa", 2)]),
        ("Can you add 2 masala dosas?", [*START, ("masala-dosa", 2)]),
        ("Can I get a filter coffee?", [*START, ("filter-coffee", 1)]),
        ("I'd like 3 masala dosa", [*START, ("masala-dosa", 3)]),
        ("add twelve masala dosa", [*START, ("masala-dosa", 12)]),
        ("change idli to 3 and tea to 2", [("idli", 3), ("tea", 2)]),
        ("remove the tea", [("idli", 7)]),
        ("Could you please remove the tea?", [("idli", 7)]),
        ("I want to remove the tea", [("idli", 7)]),
        ("clear my draft", []),
        # A dish the guest excludes is left out; the rest of the request is applied.
        ("add 2 masala dosa and don't add filter coffee", [*START, ("masala-dosa", 2)]),
        ("remove the tea and not the idli", [("idli", 7)]),
        ("add 2 masala dosa at 5 pm", [*START, ("masala-dosa", 2)]),
    ],
)
def test_valid_requests_still_work(
    started: TestClient, providers: FakeProviders, message: str, expected: list[tuple[str, int]]
) -> None:
    body = post(started, message=message)

    assert draft(started) == expected
    assert body["operations"].get("draft") == "completed"
    assert providers.requests == []


# --- D2: negated requests never change the draft -----------------------------------------


@pytest.mark.parametrize(
    ("message", "reply"),
    [
        ("don't remove the idli", "haven't removed Idli"),
        ("do not delete idli", "haven't removed Idli"),
        ("please don't drop idli", "haven't removed Idli"),
        ("don\u2019t remove the idli", "haven't removed Idli"),  # a curly apostrophe
        ("dont remove the idli", "haven't removed Idli"),
        ("never remove the idli", "haven't removed Idli"),
        ("I don't want to remove the idli", "haven't removed Idli"),
        ("don't change idli to 5", "haven't changed Idli"),
        ("do not update idli to 4", "haven't changed Idli"),
        ("don't add more idli", "haven't added Idli"),
        ("don't clear my draft", "haven't cleared your draft"),
        ("no need to remove the idli", "haven't removed Idli"),
        ("don't add idli, add masala dosa instead", "haven't added Idli"),
    ],
)
def test_negated_requests_change_nothing(
    started: TestClient, providers: FakeProviders, message: str, reply: str
) -> None:
    body = post(started, message=message)

    unchanged(started, body, providers)
    assert reply in body["reply"]["text"]
    assert body["suggestedActions"] == []


# --- D3: questions and advice never change the draft --------------------------------------


@pytest.mark.parametrize(
    ("message", "suggested"),
    [
        ("should I add idli?", add("idli", 1)),
        ("Should I remove the idli?", remove("idli")),
        ("should I change idli to 3?", change("idli", 3)),
        ("Shouldn\u2019t I remove the idli?", remove("idli")),
        ("should I clear my draft?", {"type": "clear_draft"}),
        ("can I remove the idli?", remove("idli")),
        ("can I add 2 idli?", add("idli", 2)),
        ("is it ok to add idli?", add("idli", 1)),
        ("what if I add 2 idli?", add("idli", 2)),
        ("do you think I should remove the idli?", remove("idli")),
        ("would it be better to remove the tea?", remove("tea")),
        ("how do I add idli?", add("idli", 1)),
        ("add idli?", add("idli", 1)),
        ("add 2 idli later", add("idli", 2)),
    ],
)  # fmt: skip
def test_questions_about_a_change_only_offer_it(
    started: TestClient, providers: FakeProviders, message: str, suggested: dict[str, Any]
) -> None:
    body = post(started, message=message)

    unchanged(started, body, providers)
    assert body["status"] == "needs_clarification"
    assert [item["action"] for item in body["suggestedActions"]] == [suggested]
    assert "Nothing changes until you confirm" in body["reply"]["text"]


def test_a_confirmed_suggestion_is_applied_by_the_guests_own_action(
    started: TestClient, providers: FakeProviders
) -> None:
    asked = post(started, message="should I add 2 idli?")
    assert draft(started) == START

    post(started, action=asked["suggestedActions"][0]["action"])

    assert draft(started) == [("idli", 9), ("tea", 1)]
    assert providers.requests == []


@pytest.mark.parametrize(
    "message",
    [
        "remove 2 idli",  # all of it, or 2 fewer?
        "add a few idli",
        "add 2 pieces of idli",  # pieces are not servings
        "add 2 idli, remove the tea",  # two changes in one sentence
        "remove everything except the idli",
    ],
)
def test_unclear_requests_ask_and_change_nothing(
    started: TestClient, providers: FakeProviders, message: str
) -> None:
    body = post(started, message=message)

    unchanged(started, body, providers)
    assert body["status"] == "needs_clarification"
    assert "Nothing has changed yet" in body["reply"]["text"]


def test_quantity_actions_outside_1_to_20_are_422(started: TestClient) -> None:
    for bad in (0, -2, 21, 100, 1.5, "2", True):
        for action in (
            {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": bad}]},
            {"type": "update_draft_item", "foodId": "idli", "quantity": bad},
        ):
            response = started.post(
                "/api/assistant/message",
                json={"requestKey": f"draft-safety-{next(_keys):08d}", "action": action},
            )
            assert response.status_code == 422, (bad, action)
    assert draft(started) == START
