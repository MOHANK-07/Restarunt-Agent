"""POST /api/assistant/message, GET /api/assistant/draft and POST /api/services/request.

The real app on a temporary database. Live AI calls are on with a dummy Cerebras
key, but every provider request goes to ``FakeProviders``, which fails the test on
any request it was not told to expect, and ``conftest`` blocks real sockets. No
test reads ``backend/.env``.
"""

import itertools
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.main as main_module
from app.llm.usage import MAX_STORED_RESULT_BYTES
from app.main import create_app

from .ai_support import CEREBRAS_KEY, FakeProviders, cerebras_tool_calls
from .support import SettingsFactory, visitor

_keys = itertools.count(1)


def new_key() -> str:
    return f"test-request-{next(_keys):08d}"


@pytest.fixture
def providers() -> FakeProviders:
    return FakeProviders()


@pytest.fixture
def make_app(
    make_settings: SettingsFactory, providers: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> Any:
    real = main_module.build_ai_services

    def build(settings: Any, database: Any, sessions: Any, *, clock: Any) -> Any:
        return real(settings, database, sessions, clock=clock, transport=providers.transport)

    monkeypatch.setattr(main_module, "build_ai_services", build)

    def factory(**overrides: Any) -> FastAPI:
        settings = {"ai_live_calls": True, "CEREBRAS_API_KEY": CEREBRAS_KEY, **overrides}
        return create_app(make_settings(**settings))

    return factory


@pytest.fixture
def app(make_app: Any) -> FastAPI:
    return make_app()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def seat(client: TestClient, table: str | None = "T3", guests: int = 1) -> None:
    assert (
        client.post("/api/sessions", json={"tableId": table, "guestCount": guests}).status_code
        == 201
    )


def send(client: TestClient, **body: Any) -> Any:
    body.setdefault("requestKey", new_key())
    return client.post("/api/assistant/message", json=body)


def act(client: TestClient, action: dict[str, Any], **extra: Any) -> dict[str, Any]:
    response = send(client, action=action, **extra)
    assert response.status_code == 200, response.text
    return response.json()


def say(client: TestClient, message: str, **extra: Any) -> dict[str, Any]:
    response = send(client, message=message, **extra)
    assert response.status_code == 200, response.text
    return response.json()


def rows(app: FastAPI, sql: str) -> list[tuple[Any, ...]]:
    with app.state.database.read() as db:
        return [tuple(row) for row in db.execute(text(sql))]


def tool_reply(name: str, arguments: dict[str, Any]) -> Any:
    return cerebras_tool_calls(("call_1", name, json.dumps(arguments)))


BREAKFAST = {"type": "recommend", "courses": ["breakfast"], "maxPricePaise": 10000,
             "priceInclusive": False}  # fmt: skip


# --- Actions ------------------------------------------------------------------------------


def test_actions_run_without_a_model_and_cost_no_ai_message(
    client: TestClient, app: FastAPI, providers: FakeProviders
) -> None:
    seat(client)

    body = act(client, BREAKFAST)

    assert (body["route"], body["status"], body["intent"]) == (
        "action",
        "completed",
        "FOOD_RECOMMENDATION",
    )
    recommendation = body["recommendation"]
    assert recommendation["basis"] == "one_serving_each" and recommendation["simulated"] is True
    for choice in recommendation["choices"]:
        assert choice["totalPaise"] < 10000
        assert all(line["quantity"] == 1 for line in choice["lines"])
        assert sum(line["subtotalPaise"] for line in choice["lines"]) == choice["totalPaise"]
    execution = body["execution"]
    assert (execution["providerCalls"], execution["modelCalls"]) == (0, 0)
    assert execution["steps"][0]["name"] == "supervisor"
    assert execution["ai"] == {"available": True, "reason": None}
    assert providers.requests == [] and rows(app, "SELECT count(*) FROM ai_requests") == [(0,)]


def test_a_choice_becomes_an_editable_draft_and_stale_choices_change_nothing(
    client: TestClient, app: FastAPI
) -> None:
    seat(client, guests=2)
    first = act(client, BREAKFAST)["recommendation"]
    second_choice = first["choices"][1]

    selected = act(
        client,
        {"type": "select_choice", "recommendationId": first["recommendationId"],
         "choiceId": second_choice["choiceId"]},
    )  # fmt: skip
    draft = selected["draft"]
    assert selected["operations"] == {"draft": "completed"}
    assert [(line["foodId"], line["quantity"]) for line in draft["lines"]] == [
        (line["foodId"], 1) for line in second_choice["lines"]
    ]
    assert draft["reviewed"] is False and draft["totalPaise"] == second_choice["totalPaise"]
    assert "one serving each" in selected["reply"]["text"]
    assert "seated as 2 guests" in selected["reply"]["text"]

    food_id = draft["lines"][0]["foodId"]
    changed = act(client, {"type": "update_draft_item", "foodId": food_id, "quantity": 3})
    assert changed["draft"]["lines"][0]["quantity"] == 3
    removed = act(client, {"type": "remove_from_draft", "foodId": food_id})
    assert food_id not in [line["foodId"] for line in removed["draft"]["lines"]]
    current = client.get("/api/assistant/draft").json()
    assert current == {**removed["draft"]}

    act(client, BREAKFAST)  # a newer recommendation replaces the one the old IDs point to
    stale = act(
        client,
        {"type": "select_choice", "recommendationId": first["recommendationId"], "choiceId": "1"},
    )
    assert (stale["status"], stale["operations"]) == ("rejected", {"draft": "rejected"})
    assert "no longer current" in stale["reply"]["text"] and stale["draft"] is None
    assert client.get("/api/assistant/draft").json() == current
    assert rows(app, "SELECT count(*) FROM kitchen_commits") == [(0,)]  # nothing deducted


def test_another_sessions_choice_or_draft_is_never_reachable(
    app: FastAPI, client: TestClient
) -> None:
    seat(client)
    mine = act(client, BREAKFAST)["recommendation"]
    act(client, {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 2}]})

    other = visitor(app)  # another browser; the app is already running
    seat(other)
    foreign = act(
        other,
        {"type": "select_choice", "recommendationId": mine["recommendationId"], "choiceId": "1"},
    )
    assert foreign["status"] == "rejected"
    assert other.get("/api/assistant/draft").json()["lines"] == []
    assert client.get("/api/assistant/draft").json()["lines"][0]["quantity"] == 2


def test_draft_actions_are_validated_and_replay_safe(client: TestClient) -> None:
    seat(client)
    key = new_key()
    add = {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 2}]}

    first = act(client, add, requestKey=key)
    again = act(client, add, requestKey=key)
    assert first["draft"]["lines"][0]["quantity"] == again["draft"]["lines"][0]["quantity"] == 2
    assert "already made" in again["reply"]["text"]

    refused = act(client, {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 19}]})
    assert refused["status"] == "rejected" and "at most 20 servings" in refused["reply"]["text"]
    for bad in (
        {"type": "add_to_draft", "items": [{"foodId": "pizza", "quantity": 1}]},
        {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 0}]},
        {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": "2"}]},
        {"type": "update_draft_item", "foodId": "idli", "quantity": 21},
        {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 1, "price": 1}]},
        {"type": "launch"},
    ):
        assert send(client, action=bad).status_code == 422


# --- Messages and usage protection --------------------------------------------------------


def test_messages_are_deduplicated_with_their_cart(client: TestClient, app: FastAPI) -> None:
    seat(client)
    key = new_key()
    cart = [{"foodId": "idli", "quantity": 3}]

    first = say(client, "Is everything in my cart available?", requestKey=key, cart=cart)
    again = say(client, "Is everything in my cart available?", requestKey=key, cart=cart)

    assert (first["replayed"], again["replayed"]) == (False, True)
    assert again["turnId"] == first["turnId"] and again["reply"] == first["reply"]
    changed_cart = send(client, message="Is everything in my cart available?", requestKey=key,
                        cart=[{"foodId": "idli", "quantity": 4}])  # fmt: skip
    changed_text = send(client, message="Is the idli available?", requestKey=key)
    for response in (changed_cart, changed_text):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "ai_request_key_conflict"
    # Deterministic: stored for replays, never charged as an AI message.
    assert rows(app, "SELECT status, charged, provider_calls FROM ai_requests") == [
        ("completed", 0, 0)
    ]


def test_guard_refusals_are_safe_errors(make_app: Any) -> None:
    app = make_app(max_ai_requests_per_minute_per_ip=2)
    with TestClient(app) as client:
        assert send(client, message="Hello").json()["error"]["code"] == "session_required"
        seat(client)
        too_long = send(client, message="x" * 601)
        assert too_long.status_code == 422
        assert too_long.json()["error"]["code"] == "ai_message_invalid"
        say(client, "Hello")
        say(client, "Hello")
        limited = send(client, message="Hello")
        assert limited.status_code == 429 and limited.headers["Retry-After"]
        assert limited.json()["error"]["code"] == "ai_rate_limited"
        assert act(client, BREAKFAST)["status"] == "completed"  # buttons are never rate-limited
        both = send(client, message="Hello", action={"type": "clear_draft"})
        assert both.status_code == 422


def test_when_ai_messages_run_out_deterministic_answers_keep_working(
    make_app: Any, providers: FakeProviders
) -> None:
    app = make_app(max_ai_messages_per_session=1)
    with TestClient(app) as client:
        seat(client)
        providers.queue("cerebras", tool_reply("restaurant_question", {"topic": "other"}))
        used = say(client, "Is there parking?")
        assert used["route"] == "model" and used["execution"]["providerCalls"] == 1

        after = say(client, "Is the masala dosa available?")
        assert after["execution"]["ai"] == {"available": False, "reason": "session_messages"}
        assert after["status"] == "completed" and "Masala Dosa: available" in after["reply"]["text"]
        vague = say(client, "what?")
        assert vague["execution"]["providerCalls"] == 0 and vague["status"] == "needs_clarification"
        assert "AI assistant isn't available" in vague["reply"]["text"]
        assert len(providers.requests) == 1
        assert rows(app, "SELECT charged FROM ai_requests ORDER BY id") == [(1,), (0,), (0,)]


def test_replays_are_bounded() -> None:
    from app.api.assistant import storable
    from app.schemas import AssistantMessageResponse

    response = AssistantMessageResponse.model_validate(
        {
            "requestKey": new_key(), "turnId": "a" * 32, "replayed": False, "status": "completed",
            "intent": "GENERAL_CONVERSATION", "intents": [], "route": "rules",
            "reply": {"text": "x" * 20_000, "citations": []}, "operations": {},
            "recommendation": None, "draft": None, "serviceRequests": [], "suggestedActions": [],
            "execution": {"steps": [{"name": "s", "kind": "node", "status": "completed",
                                     "durationMs": 1, "detail": "d" * 100}] * 50,
                          "toolCalls": 0, "modelCalls": 0, "providerCalls": 0, "elapsedMs": 1,
                          "ai": {"available": True, "reason": None}},
            "error": None,
        }
    )  # fmt: skip
    stored = storable(response)

    assert len(json.dumps(stored, separators=(",", ":")).encode()) <= MAX_STORED_RESULT_BYTES
    AssistantMessageResponse.model_validate(stored)  # still a valid response to replay


# --- Model-assisted routing ---------------------------------------------------------------


def test_an_unclear_message_is_routed_by_a_validated_tool_choice(
    client: TestClient, app: FastAPI, providers: FakeProviders
) -> None:
    seat(client)
    providers.queue(
        "cerebras",
        tool_reply(
            "suggest_dishes",
            {"courses": ["drink"], "food_type": None, "spice": None, "max_price_rupees": 50,
             "price_inclusive": True, "max_minutes": None, "time_inclusive": True,
             "quick": False, "current_weather": False},
        ),
    )  # fmt: skip

    body = say(client, "I fancy something warming")

    assert (body["route"], body["intent"]) == ("model", "FOOD_RECOMMENDATION")
    steps = body["execution"]["steps"]
    model = [step for step in steps if step["kind"] == "model"]
    assert model == [{**model[0], "name": "interpret", "status": "completed",
                      "detail": "cerebras gpt-oss-120b"}]  # fmt: skip
    assert body["execution"]["providerCalls"] == body["execution"]["modelCalls"] == 1
    for choice in body["recommendation"]["choices"]:
        assert choice["totalPaise"] <= 5000  # the facts are still the kitchen's
    sent = providers.body("cerebras")
    assert sent["tool_choice"] == "required" and sent["parallel_tool_calls"] is False
    assert {tool["function"]["name"] for tool in sent["tools"]} >= {
        "suggest_dishes",
        "conversation",
    }
    assert rows(app, "SELECT charged, provider_calls FROM ai_requests") == [(1, 1)]


def test_a_model_never_executes_a_side_effect(
    client: TestClient, app: FastAPI, providers: FakeProviders
) -> None:
    seat(client)
    providers.queue("cerebras", tool_reply("request_service", {"service": "water"}))
    providers.queue(
        "cerebras",
        tool_reply("change_draft", {"change": "add", "dishes": ["idli"], "servings": 2}),
    )

    water = say(client, "Surprise me")
    dish = say(client, "the usual")

    assert water["status"] == "needs_clarification" and water["serviceRequests"] == []
    assert water["suggestedActions"] == [
        {"label": "Ask for water", "action": {"type": "service_request", "request": "water"}}
    ]
    assert dish["draft"] is None and dish["suggestedActions"] == [
        {
            "label": "Add 2 servings of Idli",
            "action": {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 2}]},
        }
    ]
    assert rows(app, "SELECT count(*) FROM service_requests") == [(0,)]
    assert client.get("/api/assistant/draft").json()["lines"] == []

    confirmed = act(client, water["suggestedActions"][0]["action"])  # the guest's own click
    assert confirmed["serviceRequests"][0]["kind"] == "water"
    assert len(providers.requests) == 2


@pytest.mark.parametrize(
    "reply",
    [
        tool_reply("suggest_dishes", {"courses": ["pizza"]}),  # invalid arguments
        tool_reply("place_order", {}),  # a tool that was never offered
    ],
)
def test_invalid_model_output_gives_an_honest_clarification(
    client: TestClient, providers: FakeProviders, reply: Any
) -> None:
    seat(client)
    providers.queue("cerebras", reply)

    body = say(client, "what?")

    assert (body["status"], body["route"]) == ("needs_clarification", "rules")
    assert body["recommendation"] is None and body["suggestedActions"] == []
    interpret = [step for step in body["execution"]["steps"] if step["name"] == "interpret"]
    assert [step["status"] for step in interpret] == ["failed", "failed"]
    assert body["execution"]["providerCalls"] == 1


def test_explicit_requests_need_no_model(client: TestClient, providers: FakeProviders) -> None:
    seat(client)
    for message in ("Can I get some water?", "add 2 idli", "Suggest breakfast under ₹100",
                    "How long does it take to get a table?", "No water, thanks"):  # fmt: skip
        body = say(client, message)
        assert body["route"] == "rules" and body["execution"]["providerCalls"] == 0
    assert providers.requests == []


# --- Service requests ---------------------------------------------------------------------


def test_service_buttons_record_simulated_requests_for_the_table(
    client: TestClient, app: FastAPI
) -> None:
    seat(client, table=None)
    key = new_key()
    no_table = client.post("/api/services/request", json={"requestKey": key, "request": "water"})
    assert no_table.status_code == 409 and no_table.json()["error"]["code"] == "table_required"

    client.patch("/api/sessions/current", json={"tableId": "T5"})
    created = client.post("/api/services/request", json={"requestKey": key, "request": "water"})
    replay = client.post("/api/services/request", json={"requestKey": key, "request": "water"})
    conflict = client.post("/api/services/request", json={"requestKey": key, "request": "bill"})
    repeat = client.post(
        "/api/services/request", json={"requestKey": new_key(), "request": "water"}
    )

    assert created.status_code == 201
    record = created.json()
    assert (record["kind"], record["tableId"], record["status"], record["simulated"]) == (
        "water",
        "T5",
        "requested",
        True,
    )
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["requestId"] == record["requestId"]
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "service_request_conflict"
    assert repeat.status_code == 200 and repeat.json()["alreadyRequested"] is True
    assert rows(app, "SELECT kind, table_id, source FROM service_requests") == [
        ("water", "T5", "button")
    ]
    for bad in ({"requestKey": new_key(), "request": "massage"}, {"request": "water"},
                {"requestKey": new_key(), "request": "water", "tableId": "T1"}):  # fmt: skip
        assert client.post("/api/services/request", json=bad).status_code == 422


def test_chat_service_requests_are_explicit_and_negations_do_nothing(
    client: TestClient, app: FastAPI
) -> None:
    seat(client, table="T2")

    asked = say(client, "Could you bring us some tissues and cutlery please?")
    declined = say(client, "No water, thanks")
    later = say(client, "Can we get the bill later?")
    question = say(client, "Is water free?")

    assert [record["kind"] for record in asked["serviceRequests"]] == ["tissues", "cutlery"]
    assert asked["operations"] == {"service_request": "completed"}
    assert "no staff member is notified" in asked["reply"]["text"]
    for body in (declined, later, question):
        assert body["serviceRequests"] == []
    assert "won't ask for water" in declined["reply"]["text"]
    assert rows(app, "SELECT kind, source FROM service_requests ORDER BY id") == [
        ("tissues", "assistant"),
        ("cutlery", "assistant"),
    ]


def test_the_service_limit_is_a_safe_error(make_app: Any) -> None:
    app = make_app(max_service_requests_per_session=1)
    with TestClient(app) as client:
        seat(client)
        first = client.post(
            "/api/services/request", json={"requestKey": new_key(), "request": "bill"}
        )
        assert first.status_code == 201
        limited = client.post(
            "/api/services/request", json={"requestKey": new_key(), "request": "water"}
        )
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "service_request_limit"


def test_without_live_ai_an_unclear_message_gets_an_honest_clarification(
    make_app: Any, providers: FakeProviders
) -> None:
    app = make_app(ai_live_calls=False)
    with TestClient(app) as client:
        seat(client)
        body = say(client, "what?")

    assert body["status"] == "needs_clarification" and body["route"] == "rules"
    assert body["execution"]["ai"] == {"available": False, "reason": "disabled"}
    assert "AI assistant isn't available" in body["reply"]["text"]
    interpret = [step for step in body["execution"]["steps"] if step["name"] == "interpret"]
    assert [step["kind"] for step in interpret] == ["node"]  # no model step: nothing was sent
    assert providers.requests == []


def test_when_the_daily_ai_cap_is_reached_messages_still_get_deterministic_answers(
    make_app: Any, providers: FakeProviders
) -> None:
    app = make_app(max_ai_calls_per_day=1)
    with TestClient(app) as client:
        seat(client)
        providers.queue("cerebras", tool_reply("conversation", {"kind": "greeting"}))
        greeted = say(client, "the usual")
        capped = say(client, "Suggest breakfast under ₹100")

    assert greeted["route"] == "model" and greeted["reply"]["text"].startswith("Hello")
    assert capped["execution"]["ai"] == {"available": False, "reason": "daily_calls"}
    assert capped["recommendation"]["choices"] and capped["execution"]["providerCalls"] == 0
