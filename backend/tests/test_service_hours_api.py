"""Service hours on the real app: the server clock decides what can be ordered.

Each test builds the app on its own temporary database (``Settings(_env_file=None,
database_path=...)``, checked to be inside the test's folder before start-up) with an
injected, settable service clock in place of the real one. Sessions run on a separate
fixed clock, so moving the service time never expires a session or a review. AI live
calls are off and ``conftest`` refuses every outbound connection: no provider, embedding
or weather request can be sent.
"""

import itertools
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.seed import MENU_SEED
from app.service_hours import RESTAURANT_TZ, SERVICE_SCHEDULE, ServiceHours, ServiceSchedule

from .hours_support import DAY_ONLY_SCHEDULE
from .support import FakeClock

pytestmark = pytest.mark.service_hours  # real schedule; the clock is injected below

_keys = itertools.count(1)
MORNING_ONLY = {"pongal", "poori-masala"}
AFTERNOON = set(SERVICE_SCHEDULE.served_in("afternoon"))


def key(prefix: str = "key") -> str:
    return f"hours-{prefix}-{next(_keys):08d}"


def ist(hour: int, minutes: int = 0, seconds: int = 0, *, day: int = 30) -> datetime:
    return datetime(2026, 12, day, hour, minutes, seconds, tzinfo=RESTAURANT_TZ).astimezone(UTC)


class ServiceClock:
    """The server's clock for service hours, set by the test."""

    def __init__(self, now: datetime) -> None:
        self._now = now
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self._now

    def set(self, now: datetime) -> None:
        with self._lock:
            self._now = now


@pytest.fixture
def service_clock() -> ServiceClock:
    return ServiceClock(ist(14, 30))


@pytest.fixture
def schedule() -> ServiceSchedule:
    """Baratie's real schedule; closing-time tests parametrize the test-only day-only one."""
    return SERVICE_SCHEDULE


# The kitchen never closes on the real schedule (overnight demo hours), so the closing
# paths run on the test-only schedule without them.
day_only = pytest.mark.parametrize("schedule", [DAY_ONLY_SCHEDULE], ids=["day_only"])


@pytest.fixture
def client(
    tmp_path: Path, service_clock: ServiceClock, schedule: ServiceSchedule
) -> Iterator[TestClient]:
    settings = Settings(_env_file=None, database_path=tmp_path / "data" / "baratie.sqlite3")
    assert settings.database_path.resolve().is_relative_to(tmp_path.resolve())
    assert settings.ai_live_calls is False
    hours = ServiceHours(schedule, clock=service_clock)
    app = create_app(settings, clock=FakeClock(), service_hours=hours)
    with TestClient(app) as test_client:
        yield test_client


def seat(client: TestClient, table: str = "T3") -> None:
    response = client.post("/api/sessions", json={"tableId": table, "guestCount": 2})
    assert response.status_code == 201, response.text


def say(client: TestClient, message: str) -> dict[str, Any]:
    response = client.post(
        "/api/assistant/message", json={"requestKey": key("say"), "message": message}
    )
    assert response.status_code == 200, response.text
    return response.json()


def act(client: TestClient, action: dict[str, Any], request_key: str | None = None) -> Any:
    response = client.post(
        "/api/assistant/message",
        json={"requestKey": request_key or key("act"), "action": action},
    )
    assert response.status_code == 200, response.text
    return response.json()


FOOD_TYPES = {item.name: item.food_type for item in MENU_SEED}
FOOD_NAMES = {item.id: item.name for item in MENU_SEED}


def alternatives(text: str) -> list[str]:
    """The dishes a reply offers after "Served now instead:"."""
    if "Served now instead: " not in text:
        return []
    listed = text.split("Served now instead: ", 1)[1].split(".\n")[0].split(".")[0]
    return [name.strip() for name in listed.replace(" and ", ", ").split(",") if name.strip()]


def tools(body: dict[str, Any]) -> list[str]:
    return [step["name"] for step in body["execution"]["steps"] if step["kind"] == "tool"]


def draft(client: TestClient) -> dict[int | str, int]:
    body = client.get("/api/assistant/draft").json()
    return {line["foodId"]: line["quantity"] for line in body["lines"]}


def put_draft(client: TestClient, items: dict[str, int]) -> httpx.Response:
    return client.put(
        "/api/assistant/draft",
        json={
            "requestKey": key("sync"),
            "items": [{"foodId": food, "quantity": count} for food, count in items.items()],
            "specialInstructions": "",
        },
    )


def stock(client: TestClient) -> dict[str, tuple[int, int]]:
    items = client.get("/api/sessions/current/inventory").json()["items"]
    return {item["foodId"]: (item["readyPieces"], item["makeablePieces"]) for item in items}


def open_review(client: TestClient, items: dict[str, int], **extra: Any) -> dict[str, Any]:
    response = client.post(
        "/api/orders/review",
        json={
            "requestKey": extra.pop("requestKey", key("review")),
            "items": [{"foodId": food, "quantity": count} for food, count in items.items()],
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["review"]


def decide(client: TestClient, review: dict[str, Any], **decision: Any) -> httpx.Response:
    return client.post(
        "/api/orders/decision",
        json={"reviewId": review["reviewId"], "version": review["version"], "decision": decision},
    )


def settle(client: TestClient, review: dict[str, Any]) -> dict[str, Any]:
    """Answer the serving and busy questions until the review is ready to confirm."""
    for _ in range(10):
        if review["status"] == "ready_to_confirm":
            return review
        pending = review["pending"][0]
        if pending["kind"] == "serving":
            response = decide(
                client, review, kind="serve", foodId=pending["foodId"], mode="together"
            )
        elif pending["kind"] == "busy":
            response = decide(client, review, kind="continue")
        else:
            raise AssertionError(f"unexpected decision {pending}")
        assert response.status_code == 200, response.text
        review = response.json()["review"]
    raise AssertionError("the review never became ready")


def confirm(client: TestClient, review: dict[str, Any], idem: str) -> httpx.Response:
    return client.post(
        "/api/orders/confirm",
        json={"reviewId": review["reviewId"], "version": review["version"], "idempotencyKey": idem},
    )


# --- The clock and hours for the frontend ---------------------------------------------------


def test_service_hours_expose_the_server_clock_services_and_each_dish(
    client: TestClient, service_clock: ServiceClock
) -> None:
    # A client's own idea of the time is never read: headers and parameters change nothing.
    response = client.get(
        "/api/service-hours?time=08:00",
        headers={"Date": "Wed, 30 Dec 2026 02:30:00 GMT", "X-Client-Time": "08:00"},
    )

    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["clock"] == {
        **body["clock"],
        "timezone": "Asia/Kolkata",
        "instant": "2026-12-30T09:00:00Z",
        "localTime": "2026-12-30T14:30:00+05:30",
        "phase": "ordering",
        "period": "afternoon",
        "orderingOpen": True,
        "alwaysOpen": True,
        "periodDemo": False,
        "periodEndsAt": "2026-12-30T16:00:00+05:30",
    }
    rows = [(p["id"], p["starts"], p["ends"], p["lastOrder"], p["demo"]) for p in body["periods"]]
    assert rows == [
        ("morning", "07:00", "11:00", "10:59", False),
        ("afternoon", "11:00", "16:00", "15:59", False),
        ("evening", "16:00", "19:00", "18:59", False),
        ("night", "19:00", "22:30", "22:29", False),
        ("overnight", "22:30", "07:00", "06:59", True),  # across midnight
    ]
    night = {p["id"]: p["foodIds"] for p in body["periods"]}
    assert night["overnight"] == night["night"]
    assert (body["diningOpens"], body["diningCloses"]) == ("00:00", "00:00")
    items = {item["foodId"]: item for item in body["items"]}
    assert len(items) == 36
    assert items["pongal"] == {
        "foodId": "pongal",
        "periods": ["morning"],
        "servedNow": False,
        "hoursText": "the morning menu (7:00 AM to 11:00 AM)",
        "nextPeriod": "morning",
        "nextServedAt": "2026-12-31T07:00:00+05:30",
        "nextText": "7:00 AM tomorrow",
        "servedUntil": None,
    }
    assert items["chicken-biryani"]["servedNow"] is True
    assert items["chicken-biryani"]["servedUntil"] == "2026-12-30T16:00:00+05:30"

    service_clock.set(ist(22, 45))  # read afresh on the next request
    late = client.get("/api/service-hours").json()
    assert {key: late["clock"][key] for key in ("phase", "period", "periodLabel", "periodUntil",
                                                 "periodDemo", "orderingOpen", "nextOpening")} == {
        "phase": "ordering", "period": "overnight", "periodLabel": "Overnight",
        "periodUntil": "7:00 AM tomorrow", "periodDemo": True, "orderingOpen": True,
        "nextOpening": None,
    }  # fmt: skip
    late_items = {item["foodId"]: item for item in late["items"]}
    assert late_items["chicken-biryani"]["servedUntil"] == "2026-12-31T07:00:00+05:30"
    assert late_items["pongal"]["nextText"] == "7:00 AM tomorrow"
    assert late_items["veg-meals"]["servedNow"] is False
    service_clock.set(ist(0, 30, day=31))  # after midnight
    after = client.get("/api/service-hours").json()
    assert (after["clock"]["period"], after["clock"]["periodUntil"]) == ("overnight", "7:00 AM")
    assert {i["foodId"]: i for i in after["items"]}["pongal"]["nextText"] == "7:00 AM today"
    service_clock.set(ist(7, 0, day=31))
    assert client.get("/api/service-hours").json()["clock"]["period"] == "morning"


@day_only
def test_a_closed_kitchen_reports_when_orders_start_again(
    client: TestClient, service_clock: ServiceClock
) -> None:
    service_clock.set(ist(22, 45))
    late = client.get("/api/service-hours").json()["clock"]
    assert (late["phase"], late["orderingOpen"], late["diningOpen"], late["alwaysOpen"]) == (
        "last_orders_passed",
        False,
        True,
        False,
    )
    assert late["nextOpeningText"] == "7:00 AM tomorrow" and late["nextPeriod"] == "morning"
    service_clock.set(ist(0, 30, day=31))  # after midnight
    night = client.get("/api/service-hours").json()["clock"]
    assert (night["phase"], night["nextOpeningText"]) == ("closed", "7:00 AM today")


def test_the_inventory_combines_stock_with_the_hours(client: TestClient) -> None:
    seat(client)
    body = client.get("/api/sessions/current/inventory").json()
    items = {item["foodId"]: item for item in body["items"]}

    assert body["service"]["period"] == "afternoon"
    assert (items["pongal"]["servedNow"], items["pongal"]["orderableNow"]) == (False, False)
    assert items["pongal"]["availability"] == "available"  # the stock itself is unchanged
    assert (items["idli"]["servedNow"], items["idli"]["orderableNow"]) == (True, True)
    assert items["pongal"]["serviceHours"]["nextText"] == "7:00 AM tomorrow"


# --- The assistant reads the clock on every order-related turn ------------------------------


def test_an_off_hours_addition_is_refused_and_the_clock_is_recorded(client: TestClient) -> None:
    seat(client)

    body = say(client, "Add 2 pongal")

    assert body["status"] == "rejected" and body["operations"] == {"draft": "rejected"}
    assert "morning menu (7:00 AM to 11:00 AM)" in body["reply"]["text"]
    assert "7:00 AM tomorrow" in body["reply"]["text"]
    assert draft(client) == {}
    assert tools(body)[0] == "clock"
    clock_step = body["execution"]["steps"][1]
    assert clock_step == {**clock_step, "name": "clock", "kind": "tool", "status": "completed"}
    assert clock_step["detail"] == "server clock 14:30 Asia/Kolkata: afternoon, ordering open"
    assert body["service"]["period"] == "afternoon"
    assert body["execution"]["providerCalls"] == 0
    # The workflow history records the same clock read.
    [run] = client.get("/api/workflow/runs").json()["runs"]
    assert run["metrics"]["tools"] == ["clock", "draft"]
    # A button is no way around it either.
    button = act(client, {"type": "add_to_draft", "items": [{"foodId": "pongal", "quantity": 1}]})
    assert button["status"] == "rejected" and draft(client) == {}
    assert tools(button) == ["clock", "draft"]


def test_each_turn_reads_the_clock_anew_across_a_service_boundary(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(10, 59, 59))
    morning = act(client, {"type": "add_to_draft", "items": [{"foodId": "pongal", "quantity": 1}]})
    assert morning["status"] == "completed" and draft(client) == {"pongal": 1}
    assert morning["service"]["period"] == "morning"

    service_clock.set(ist(11, 0))
    more = act(client, {"type": "update_draft_item", "foodId": "pongal", "quantity": 2})
    assert more["status"] == "rejected" and more["service"]["period"] == "afternoon"
    assert draft(client) == {"pongal": 1}
    # Fewer servings, removal and a repeat of an applied request still work.
    removed = act(client, {"type": "remove_from_draft", "foodId": "pongal"})
    assert removed["status"] == "completed" and draft(client) == {}


def test_the_app_draft_sync_refuses_only_off_hours_additions(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(10, 50))
    assert put_draft(client, {"pongal": 2, "idli": 1}).status_code == 200

    service_clock.set(ist(11, 5))
    kept = put_draft(client, {"idli": 1, "pongal": 2})  # the same order: no addition
    assert kept.status_code == 200
    fewer = put_draft(client, {"idli": 2, "pongal": 1})  # fewer pongal, more idli: allowed
    assert fewer.status_code == 200 and draft(client) == {"idli": 2, "pongal": 1}
    for items, position in (({"idli": 2, "pongal": 2}, 1), ({"idli": 2, "poori-masala": 1}, 1)):
        refused = put_draft(client, items)
        assert refused.status_code == 422, refused.text
        [detail] = refused.json()["error"]["details"]
        assert detail["type"] == "not_served_now"
        assert detail["location"] == ["body", "items", position, "foodId"]
        assert "morning menu" in detail["message"]
    assert draft(client) == {"idli": 2, "pongal": 1}  # nothing changed
    assert put_draft(client, {"idli": 2}).status_code == 200  # removal


def test_a_choice_from_an_earlier_service_is_refused_after_the_boundary(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(10, 55))
    suggested = act(client, {"type": "recommend", "courses": ["breakfast"]})
    recommendation = suggested["recommendation"]
    stale = next(
        choice
        for choice in recommendation["choices"]
        if any(line["foodId"] not in AFTERNOON for line in choice["lines"])
    )

    service_clock.set(ist(11, 5))
    picked = act(
        client,
        {
            "type": "select_choice",
            "recommendationId": recommendation["recommendationId"],
            "choiceId": stale["choiceId"],
        },
    )

    assert picked["status"] == "rejected" and draft(client) == {}
    text = picked["reply"]["text"]
    assert "and it's 11:05 AM now." in text and text.endswith("Your draft was not changed.")


def test_a_retry_of_an_applied_change_is_answered_after_the_boundary(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(10, 58))
    request_key = key("retry")
    action = {"type": "add_to_draft", "items": [{"foodId": "pongal", "quantity": 1}]}
    first = act(client, action, request_key)
    assert first["status"] == "completed"

    service_clock.set(ist(11, 30))
    again = act(client, action, request_key)  # the same request, replayed by its key

    assert again["status"] == "completed" and draft(client) == {"pongal": 1}


# --- Orders: review and confirmation ----------------------------------------------------------


def test_a_review_shows_off_hours_dishes_with_their_hours_and_suitable_replacements(
    client: TestClient,
) -> None:
    seat(client)
    review = open_review(client, {"pongal": 1, "idli": 1})

    pongal = next(line for line in review["lines"] if line["foodId"] == "pongal")
    assert pongal["status"] == "temporarily_unavailable"
    assert pongal["unavailableReason"] == "outside_service_hours"
    assert pongal["serviceHours"]["nextText"] == "7:00 AM tomorrow"
    replacements = next(o for o in pongal["options"] if o["kind"] == "replace")["replacements"]
    assert replacements and {r["foodId"] for r in replacements} <= AFTERNOON
    assert all(r["foodType"] == "veg" for r in replacements)
    assert review["service"]["period"] == "afternoon" and review["status"] == "awaiting_customer"
    response = client.get(f"/api/orders/reviews/{review['reviewId']}").json()
    assert response["state"] == "open"


def test_a_confirmation_after_the_dish_leaves_the_menu_is_refused_and_deducts_nothing(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(10, 58))
    review = settle(client, open_review(client, {"pongal": 1, "idli": 1}))
    before = stock(client)

    service_clock.set(ist(11, 1))
    refused = confirm(client, review, key("confirm"))

    assert refused.status_code == 409, refused.text
    error = refused.json()
    assert error["error"]["code"] == "review_changed"
    assert error["error"]["details"][0]["type"] == "service_hours_changed"
    current = error["review"]
    assert current["version"] == review["version"] + 1
    pongal = next(line for line in current["lines"] if line["foodId"] == "pongal")
    assert pongal["unavailableReason"] == "outside_service_hours"
    assert stock(client) == before  # nothing deducted
    assert client.get(f"/api/orders/reviews/{review['reviewId']}").json()["state"] == "open"

    # Removing the dish is allowed after the boundary; the rest can be confirmed.
    removed = decide(client, current, kind="remove", foodId="pongal")
    assert removed.status_code == 200, removed.text
    ready = settle(client, removed.json()["review"])
    idem = key("confirm")
    placed = confirm(client, ready, idem)
    assert placed.status_code == 201, placed.text
    order_id = placed.json()["order"]["orderId"]

    # After closing time: the idempotent repeat, the order and its status are still read.
    service_clock.set(ist(23, 30))
    replay = confirm(client, ready, idem)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["order"]["orderId"] == order_id
    assert client.get(f"/api/orders/{order_id}").status_code == 200
    status = act(client, {"type": "order_status"})
    assert status["operations"] == {"order_status": "completed"}
    assert status["orderStatus"]["orders"][0]["orderId"] == order_id


@day_only
def test_the_last_order_minute_is_included_and_the_next_one_is_not(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(22, 29))
    first = settle(client, open_review(client, {"idli": 1}))
    service_clock.set(ist(22, 30, 59))
    placed = confirm(client, first, key("confirm"))
    assert placed.status_code == 201, placed.text

    service_clock.set(ist(22, 30, 30))
    second = settle(client, open_review(client, {"masala-dosa": 1}))
    service_clock.set(ist(22, 31))
    late = confirm(client, second, key("confirm"))
    assert late.status_code == 409
    assert late.json()["error"]["details"][0]["type"] == "ordering_closed"
    assert all(
        line["unavailableReason"] == "outside_service_hours"
        for line in late.json()["review"]["lines"]
    )


@day_only
def test_no_review_starts_after_last_orders_but_replays_and_cancellation_work(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(22, 25))
    request_key = key("review")
    review = open_review(client, {"idli": 1}, requestKey=request_key)
    draft_before = draft(client)

    service_clock.set(ist(22, 40))
    refused = client.post(
        "/api/orders/review",
        json={"requestKey": key("review"), "items": [{"foodId": "masala-dosa", "quantity": 1}]},
    )
    assert refused.status_code == 409, refused.text
    body = refused.json()
    assert body["error"]["code"] == "ordering_closed"
    assert "7:00 AM tomorrow" in body["error"]["message"]
    assert body["service"]["phase"] == "last_orders_passed"
    assert draft(client) == draft_before  # the submitted order was not synced

    replayed = client.post(
        "/api/orders/review",
        json={"requestKey": request_key, "items": [{"foodId": "idli", "quantity": 1}]},
    )
    assert replayed.status_code == 200 and replayed.json()["replayed"] is True

    cancelled = client.post(
        "/api/orders/cancel", json={"reviewId": review["reviewId"], "version": review["version"]}
    )
    assert cancelled.status_code == 200 and cancelled.json()["cancelled"] is True


def test_the_order_history_records_the_clock_the_review_used(client: TestClient) -> None:
    seat(client)
    open_review(client, {"idli": 1})

    [run] = client.get("/api/workflow/runs").json()["runs"]
    found = client.get(f"/api/workflow/runs/{run['runId']}").json()["events"]
    evaluate = next(
        event["step"]
        for event in found
        if event["type"] == "step_completed" and event["step"]["node"] == "evaluate"
    )
    assert evaluate["summary"].endswith("server clock 14:30 Asia/Kolkata: afternoon, ordering open")


# --- Questions answered from the clock and the stored facts ---------------------------------


def test_time_and_opening_questions_are_answered_from_the_server_clock(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    now = say(client, "What time is it?")
    assert now["intent"] == "RESTAURANT_POLICY" and tools(now) == ["clock"]
    assert now["reply"]["text"].startswith(
        "It's 2:30 PM on Wednesday 30 December at Baratie (India Standard Time)."
    )
    assert "afternoon menu is being served until 4:00 PM" in now["reply"]["text"]
    assert {c["id"] for c in now["reply"]["citations"]} == {"service_hours#service-times"}
    assert now["execution"]["providerCalls"] == 0

    # Overnight: open, with the demo hours named; no closing claim anywhere.
    service_clock.set(ist(22, 45))
    late = say(client, "Are you still open?")
    text = late["reply"]["text"]
    assert text.startswith(
        "Yes, we're open and taking orders. It's 10:45 PM on Wednesday 30 December at Baratie"
    )
    assert (
        "The overnight menu (demo hours: the night menu, kept open overnight so the demo can be "
        "tried at any time) is being served until 7:00 AM tomorrow, and the kitchen takes "
        "orders around the clock." in text
    )
    assert "not taking orders" not in text and "closed" not in text
    assert (late["service"]["phase"], late["service"]["period"]) == ("ordering", "overnight")
    dosa = say(client, "Is the masala dosa available?")
    assert dosa["reply"]["text"].startswith("Masala Dosa: available")

    # A question that is not about ordering does not read the clock.
    pets = say(client, "Do you allow pets?")
    assert "clock" not in tools(pets) and pets["service"] is None


@day_only
def test_a_closed_kitchen_answers_time_and_opening_questions(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(22, 45))
    late = say(client, "Are you still open?")
    assert late["reply"]["text"].startswith("We're not taking orders right now.")
    assert "Orders start again at 7:00 AM tomorrow" in late["reply"]["text"]
    assert late["service"]["phase"] == "last_orders_passed"

    # An order-related question while closed says so first.
    closed = say(client, "Is the masala dosa available?")
    assert closed["reply"]["text"].startswith("It's 10:45 PM at Baratie.")
    assert "Masala Dosa: not served now" in closed["reply"]["text"]


def test_when_a_dish_is_served_with_alternatives_served_now(client: TestClient) -> None:
    seat(client)

    body = say(client, "When is pongal served?")

    text = body["reply"]["text"]
    assert body["intent"] == "AVAILABILITY_QUERY" and tools(body) == ["clock", "availability"]
    assert "Ven Pongal: not served now. It's on the morning menu (7:00 AM to 11:00 AM)." in text
    assert "Next served from 7:00 AM tomorrow." in text
    assert "Served now instead:" in text
    assert "service_hours#service-times" in {c["id"] for c in body["reply"]["citations"]}

    served = say(client, "When can I get chicken biryani?")
    assert (
        "Chicken Biryani is on the afternoon, night and overnight menus (11:00 AM to 4:00 PM "
        "and 7:00 PM to 7:00 AM)" in served["reply"]["text"]
    )
    assert "being served now (until 4:00 PM)" in served["reply"]["text"]


def test_alternatives_keep_the_guests_diet_and_allergies(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(8, 0))
    say(client, "I'm vegetarian.")
    veg = say(client, "Is the chicken biryani available?")
    text = veg["reply"]["text"]
    assert "Chicken Biryani: not served now" in text and "11:00 AM today" in text
    offered = alternatives(text)
    assert offered and all(FOOD_TYPES[name] == "veg" for name in offered)
    assert not set(offered) & {"Ice Cream", "Payasam", "Gulab Jamun"}  # no dessert for a main

    service_clock.set(ist(14, 30))
    say(client, "I'm allergic to coconut.")
    allergy = say(client, "Is the pongal available?")
    offered = alternatives(allergy["reply"]["text"])
    assert offered and "Idli" not in offered  # its description names coconut chutney
    assert "has not verified allergen information" in allergy["reply"]["text"]


def test_no_alternatives_are_offered_for_an_unverified_diet(client: TestClient) -> None:
    seat(client)
    say(client, "I'm vegan.")

    body = say(client, "Is the pongal available?")

    assert "Ven Pongal: not served now" in body["reply"]["text"]
    assert "Served now instead" not in body["reply"]["text"]


def test_suggestions_come_from_the_current_menu_and_say_what_is_served_later(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(8, 0))
    body = act(client, {"type": "recommend", "foodType": "non-veg"})

    assert body["recommendation"]["choices"] == []
    assert "isn't served now" in body["reply"]["text"]
    assert "11:00 AM today" in body["reply"]["text"]

    service_clock.set(ist(14, 30))
    lunch = act(client, {"type": "recommend", "courses": ["main"]})
    picked = {line["foodId"] for c in lunch["recommendation"]["choices"] for line in c["lines"]}
    assert picked and picked <= AFTERNOON
    assert "It's 2:30 PM, so these are from the afternoon menu." in lunch["reply"]["text"]


def test_menus_of_the_day_are_listed_from_the_schedule(client: TestClient) -> None:
    seat(client)
    morning = say(client, "What's on the morning menu?")
    text = morning["reply"]["text"]
    assert morning["intent"] == "MENU_QUERY" and tools(morning) == ["clock", "menu"]
    assert text.startswith("From the morning menu (7:00 AM to 11:00 AM):")
    assert "Ven Pongal (veg, 1 bowl): ₹60, not served now, next from 7:00 AM tomorrow." in text
    assert "Masala Dosa (veg, 1 dosa): ₹70, available now." in text

    now = act(client, {"type": "browse_menu", "period": "now"})
    listed = [line for line in now["reply"]["text"].split("\n") if ": ₹" in line]
    assert listed and all("not served now" not in line for line in listed)


@pytest.mark.parametrize(
    ("question", "chunk", "phrase"),
    [
        ("What are your special dishes?", "restaurant_history#special-dishes", "signature"),
        ("How did Baratie begin?", "restaurant_history#story", "tiffin stall"),
        ("Are breakfast dishes served all day?", "restaurant_faq#breakfast-all-day",
         "Not all of them."),
        ("What time do you open?", "restaurant_policies#opening-hours", "10:30 PM"),
    ],
)  # fmt: skip
def test_restaurant_facts_come_from_the_stored_knowledge(
    client: TestClient, question: str, chunk: str, phrase: str
) -> None:
    seat(client)

    body = say(client, question)

    assert chunk in {citation["id"] for citation in body["reply"]["citations"]}
    assert phrase in body["reply"]["text"]
    assert body["execution"]["providerCalls"] == 0  # keyword retrieval, quoted sections


# --- Suggestions for a named meal -----------------------------------------------------------


def test_a_suggestion_for_a_later_meal_lists_that_menu_and_offers_nothing_served_now(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(9, 0))

    body = say(client, "Suggest something for dinner")

    text = body["reply"]["text"]
    assert body["intent"] == "FOOD_RECOMMENDATION" and body["recommendation"] is None
    assert body["operations"] == {"menu": "completed"}
    assert text.startswith(
        "I suggest dishes only from the morning menu, and the night menu starts at 7:00 PM today"
    )
    assert "From the night menu (7:00 PM to 10:30 PM):" in text
    listed = {line.split(" (")[0] for line in text.split("\n") if ": ₹" in line}
    night = {FOOD_NAMES[food_id] for food_id in SERVICE_SCHEDULE.served_in("night")}
    morning_only = {FOOD_NAMES[f] for f in ("pongal", "poori-masala")}
    assert listed and listed <= night and not listed & morning_only
    # Nothing from this turn can be selected: there is no remembered suggestion.
    picked = say(client, "I'll take the first one")
    assert draft(client) == {} and picked["status"] != "completed"


def test_a_suggestion_for_the_meal_being_served_suggests_from_it(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(20, 0))

    body = say(client, "Suggest something for dinner")

    assert body["intent"] == "FOOD_RECOMMENDATION"
    picked = {line["foodId"] for c in body["recommendation"]["choices"] for line in c["lines"]}
    assert picked and picked <= set(SERVICE_SCHEDULE.served_in("night"))
    assert "From the night menu" not in body["reply"]["text"]
    assert "menu" not in body["operations"]


# --- Overnight demo hours (10:30 PM to 7:00 AM, the night menu) -----------------------------


def test_an_overnight_order_is_reviewed_and_confirmed_with_night_dishes_only(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(23, 30))
    before = stock(client)
    review = settle(client, open_review(client, {"chicken-biryani": 1, "idli": 1}))
    assert review["service"]["period"] == "overnight" and review["service"]["periodDemo"] is True
    placed = confirm(client, review, key("confirm"))
    assert placed.status_code == 201, placed.text
    assert stock(client) != before  # an ordinary order: the stock is deducted

    # Dishes that are not on the night menu stay refused overnight.
    refused = act(
        client, {"type": "add_to_draft", "items": [{"foodId": "veg-meals", "quantity": 1}]}
    )
    assert refused["status"] == "rejected"
    assert (
        "the afternoon menu (11:00 AM to 4:00 PM), and it's 11:30 PM now"
        in (refused["reply"]["text"])
    )
    assert "11:00 AM tomorrow" in refused["reply"]["text"]
    service_clock.set(ist(1, 0, day=31))
    pongal = open_review(client, {"pongal": 1})
    line = next(item for item in pongal["lines"] if item["foodId"] == "pongal")
    assert line["unavailableReason"] == "outside_service_hours"
    assert line["serviceHours"]["nextText"] == "7:00 AM today"


@pytest.mark.parametrize(
    ("reviewed", "confirmed"),
    [
        (ist(22, 29, 30), ist(22, 30, 10)),  # night -> overnight
        (ist(23, 59, 50), ist(0, 0, 10, day=31)),  # midnight
    ],
    ids=["night_to_overnight", "midnight"],
)
def test_a_dish_served_on_overnight_is_confirmed_across_the_boundary(
    client: TestClient, service_clock: ServiceClock, reviewed: datetime, confirmed: datetime
) -> None:
    seat(client)
    service_clock.set(reviewed)
    review = settle(client, open_review(client, {"chicken-biryani": 1, "parotta": 1}))
    service_clock.set(confirmed)

    placed = confirm(client, review, key("confirm"))

    assert placed.status_code == 201, placed.text  # no false "changed" at the boundary


def test_the_morning_switch_refuses_night_dishes_and_opens_breakfast(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(6, 59, 30, day=31))
    review = settle(client, open_review(client, {"chicken-biryani": 1, "idli": 1}))
    before = stock(client)
    early = act(client, {"type": "add_to_draft", "items": [{"foodId": "pongal", "quantity": 1}]})
    assert early["status"] == "rejected" and "7:00 AM today" in early["reply"]["text"]

    service_clock.set(ist(7, 0, 0, day=31))
    refused = confirm(client, review, key("confirm"))
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["details"][0]["type"] == "service_hours_changed"
    assert stock(client) == before
    morning = act(client, {"type": "add_to_draft", "items": [{"foodId": "pongal", "quantity": 1}]})
    assert morning["status"] == "completed" and morning["service"]["period"] == "morning"


def test_overnight_chat_names_the_demo_hours_and_serves_the_night_menu(
    client: TestClient, service_clock: ServiceClock
) -> None:
    seat(client)
    service_clock.set(ist(23, 0))
    now = say(client, "What time is it?")
    assert now["reply"]["text"].startswith(
        "It's 11:00 PM on Wednesday 30 December at Baratie (India Standard Time). The "
        "overnight menu (demo hours"
    )
    menu = say(client, "What's on the overnight menu?")
    text = menu["reply"]["text"]
    assert text.startswith("From the overnight menu (10:30 PM to 7:00 AM):")
    assert "not served now" not in text.split("…")[0]
    listed = {line.split(" (")[0] for line in text.split("\n") if ": ₹" in line}
    assert listed and listed <= {FOOD_NAMES[f] for f in SERVICE_SCHEDULE.served_in("night")}
    # "For dinner" overnight: the overnight service serves the night menu, so these are
    # suggestions served now, never "the night menu starts later".
    dinner = say(client, "Suggest something for dinner")
    assert dinner["recommendation"] is not None and "starts at" not in dinner["reply"]["text"]
    picked = {line["foodId"] for c in dinner["recommendation"]["choices"] for line in c["lines"]}
    assert picked and picked <= set(SERVICE_SCHEDULE.served_in("overnight"))
    breakfast = say(client, "What's on the morning menu?")
    assert (
        "Ven Pongal (veg, 1 bowl): ₹60, not served now, next from 7:00 AM tomorrow."
        in (breakfast["reply"]["text"])
    )
    facts = say(client, "What time do you open?")
    assert "restaurant_policies#opening-hours" in {c["id"] for c in facts["reply"]["citations"]}
    assert "open around the clock" in facts["reply"]["text"]
    assert "11:00 PM" not in facts["reply"]["text"]
