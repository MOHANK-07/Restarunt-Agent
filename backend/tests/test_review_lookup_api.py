"""GET /api/orders/reviews/{reviewId}: what became of a review, read-only.

A client settles a confirmation whose answer was lost with this lookup, never by
confirming again. The real app on a temporary database (``conftest``), the real
LangGraph workflow and kitchen engine. No model, no network.
"""

import itertools
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from app.ordering.service import REVIEW_TTL
from app.sessions import SESSION_COOKIE_NAME

from .support import FakeClock, SettingsFactory, session_token, visitor

_keys = itertools.count(1)


def key(prefix: str = "key") -> str:
    return f"lookup-{prefix}-{next(_keys):08d}"


def seat(client: TestClient) -> None:
    response = client.post("/api/sessions", json={"tableId": "T3", "guestCount": 2})
    assert response.status_code == 201


def opened(client: TestClient, food: str = "veg-meals", servings: int = 1) -> dict[str, Any]:
    response = client.post(
        "/api/orders/review",
        json={"requestKey": key("review"), "items": [{"foodId": food, "quantity": servings}]},
    )
    assert response.status_code == 201, response.text
    return response.json()["review"]


def lookup(client: TestClient, review_id: str) -> httpx.Response:
    return client.get(f"/api/orders/reviews/{review_id}")


def confirm(client: TestClient, current: dict[str, Any]) -> httpx.Response:
    return client.post(
        "/api/orders/confirm",
        json={
            "reviewId": current["reviewId"],
            "version": current["version"],
            "idempotencyKey": key("confirm"),
        },
    )


def decide(client: TestClient, current: dict[str, Any], **decision: Any) -> httpx.Response:
    return client.post(
        "/api/orders/decision",
        json={"reviewId": current["reviewId"], "version": current["version"], "decision": decision},
    )


def public_id(client: TestClient) -> str:
    return client.get("/api/sessions/current").json()["sessionId"]


def rows(path: Path, table: str) -> int:
    with sqlite3.connect(path) as connection:
        [(total,)] = connection.execute(f"SELECT count(*) FROM {table}").fetchall()
    connection.close()
    return total


def snapshot(path: Path) -> list[tuple]:
    with sqlite3.connect(path) as connection:
        found = connection.execute(
            "SELECT * FROM session_inventory ORDER BY session_id, menu_item_id"
        ).fetchall()
        found += connection.execute("SELECT session_id, revision FROM order_drafts").fetchall()
    connection.close()
    return found


def test_an_open_review_is_reported_without_changing_anything(
    client: TestClient, database_path: Path
) -> None:
    seat(client)
    current = opened(client)
    before = snapshot(database_path)
    first = lookup(client, current["reviewId"])
    again = lookup(client, current["reviewId"])
    assert first.status_code == 200, first.text
    assert first.headers["cache-control"] == "no-store"
    assert (
        first.json()
        == again.json()
        == {
            "sessionId": public_id(client),
            "reviewId": current["reviewId"],
            "state": "open",
            "review": current,
            "order": None,
        }
    )
    assert snapshot(database_path) == before
    assert rows(database_path, "orders") == 0
    # Still the same open review: it can be confirmed as usual.
    assert confirm(client, current).status_code == 201


def test_a_confirmed_review_has_its_order_also_after_a_restart(
    make_settings: SettingsFactory, clock: FakeClock, database_path: Path
) -> None:
    settings = make_settings()
    with TestClient(create_app(settings, clock=clock)) as client:
        seat(client)
        current = opened(client)
        placed = confirm(client, current).json()
        token = session_token(client)
        found = lookup(client, current["reviewId"]).json()
        assert found["state"] == "confirmed"
        assert found["order"] == placed["order"]
        assert found["review"]["status"] == "confirmed"
        never_placed = opened(client, "chapati")

    with TestClient(create_app(settings, clock=clock)) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token, domain="testserver.local", path="/api")
        after = lookup(client, current["reviewId"]).json()
        lost = lookup(client, never_placed["reviewId"]).json()

    # The order is in SQLite; the open review was lost with the process and never placed.
    assert (after["state"], after["order"], after["review"]) == ("confirmed", placed["order"], None)
    assert (lost["state"], lost["order"], lost["review"]) == ("gone", None, None)
    assert rows(database_path, "orders") == rows(database_path, "kitchen_commits") == 1


def test_closed_and_replaced_reviews_are_final_without_an_order(client: TestClient) -> None:
    seat(client)
    cancelled = opened(client)
    assert (
        client.post(
            "/api/orders/cancel",
            json={"reviewId": cancelled["reviewId"], "version": cancelled["version"]},
        ).status_code
        == 200
    )
    found = lookup(client, cancelled["reviewId"]).json()
    assert (found["state"], found["order"], found["review"]["status"]) == (
        "cancelled",
        None,
        "cancelled",
    )

    edited = opened(client)
    assert decide(client, edited, kind="edit").status_code == 200
    found = lookup(client, edited["reviewId"]).json()
    assert (found["state"], found["order"]) == ("editing", None)

    replaced = opened(client)
    newer = opened(client, "chapati")
    assert lookup(client, replaced["reviewId"]).json()["state"] == "gone"
    assert lookup(client, newer["reviewId"]).json()["state"] == "open"
    assert (
        confirm(client, replaced).status_code,
        lookup(client, replaced["reviewId"]).json()["order"],
    ) == (404, None)


def test_an_expired_review_is_final_and_reading_it_does_not_release_or_revive_it(
    client: TestClient, clock: FakeClock
) -> None:
    seat(client)
    current = opened(client)
    clock.advance(seconds=(REVIEW_TTL + timedelta(minutes=1)).total_seconds())
    found = lookup(client, current["reviewId"]).json()
    assert (found["state"], found["order"], found["review"]["reviewId"]) == (
        "expired",
        None,
        current["reviewId"],
    )
    assert lookup(client, current["reviewId"]).json()["state"] == "expired"
    late = confirm(client, current)
    assert (late.status_code, late.json()["error"]["code"]) == (410, "review_expired")
    assert lookup(client, current["reviewId"]).json() == {**found, "state": "gone", "review": None}


def test_another_sessions_review_and_order_are_never_revealed(
    app: FastAPI, client: TestClient
) -> None:
    seat(client)
    current = opened(client)
    placed = confirm(client, current).json()
    other = visitor(app)
    seat(other)
    found = lookup(other, current["reviewId"])
    assert found.status_code == 200
    assert found.json() == {
        "sessionId": public_id(other),
        "reviewId": current["reviewId"],
        "state": "gone",
        "review": None,
        "order": None,
    }
    assert placed["orderId"] not in found.text
    assert lookup(client, current["reviewId"]).json()["order"]["orderId"] == placed["orderId"]


def test_needs_a_session_and_a_well_formed_id(app: FastAPI, client: TestClient) -> None:
    anonymous = visitor(app)  # ``client`` keeps the app's lifespan running
    response = lookup(anonymous, "0" * 32)
    assert (response.status_code, response.json()["error"]["code"]) == (401, "session_required")
    seat(anonymous)
    for bad in ("not-a-review", "0" * 31, "A" * 32, "0" * 33):
        malformed = lookup(anonymous, bad)
        assert (malformed.status_code, malformed.json()["error"]["code"]) == (
            404,
            "review_not_found",
        )
    # The order status route is unaffected by the new path.
    missing = anonymous.get("/api/orders/BR0000000000")
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "order_not_found")
