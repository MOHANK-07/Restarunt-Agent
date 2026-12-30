"""Order HTTP routes and the review stream: server authority, decisions, ownership,
stale and competing requests, cancellation, disconnects, chat status, startup and cleanup.

The real app on a temporary database (``conftest``), the real LangGraph workflow and
kitchen engine. No model, no network.
"""

import itertools
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as main_module
import app.ordering.store as store_module
from app.config import Settings
from app.drafts import DraftOp
from app.main import create_app
from app.ordering import OrderWorkflow
from app.ordering.service import REVIEW_TTL
from app.sessions import SESSION_COOKIE_NAME, hash_token

from .support import FakeClock, SettingsFactory, session_token, visitor

_keys = itertools.count(1)
SSE = {"Accept": "text/event-stream"}


def key(prefix: str = "key") -> str:
    return f"api-{prefix}-{next(_keys):08d}"


def sql(path: Path, statement: str, *params: object) -> list[tuple]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(statement, params).fetchall()
    connection.close()
    return rows


def stock(path: Path, token: str, dish: str) -> tuple[int, int]:
    [row] = sql(
        path,
        "SELECT i.ready_pieces, i.makeable_pieces FROM session_inventory i "
        "JOIN demo_sessions s ON s.id = i.session_id WHERE s.token_hash = ? AND menu_item_id = ?",
        hash_token(token),
        dish,
    )
    return row


def all_stock(path: Path) -> list[tuple]:
    return sql(path, "SELECT * FROM session_inventory ORDER BY session_id, menu_item_id")


def count(path: Path, table: str) -> int:
    [(total,)] = sql(path, f"SELECT count(*) FROM {table}")
    return total


def seat(client: TestClient, table: str = "T3", guests: int = 2) -> str:
    assert client.post("/api/sessions", json={"tableId": table, "guestCount": guests}).status_code
    return session_token(client)


def items(**servings: int) -> list[dict[str, Any]]:
    """Cart items; keyword names use ``_`` for ``-`` in dish IDs."""
    return [
        {"foodId": food.replace("_", "-"), "quantity": count} for food, count in servings.items()
    ]


def review(client: TestClient, cart: list[dict[str, Any]] | None, **extra: Any) -> httpx.Response:
    body: dict[str, Any] = {"requestKey": extra.pop("requestKey", key("review")), **extra}
    if cart is not None:
        body["items"] = cart
    return client.post("/api/orders/review", json=body)


def opened(client: TestClient, cart: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    response = review(client, cart, **extra)
    assert response.status_code == 201, response.text
    return response.json()["review"]


def decide(client: TestClient, current: dict[str, Any], **decision: Any) -> httpx.Response:
    return client.post(
        "/api/orders/decision",
        json={
            "reviewId": current["reviewId"],
            "version": decision.pop("version", current["version"]),
            "decision": decision,
        },
    )


def confirm(
    client: TestClient, current: dict[str, Any], idem: str | None = None, **extra: Any
) -> httpx.Response:
    return client.post(
        "/api/orders/confirm",
        json={
            "reviewId": current["reviewId"],
            "version": extra.pop("version", current["version"]),
            "idempotencyKey": idem or key("confirm"),
            **extra,
        },
    )


def cancel(client: TestClient, current: dict[str, Any], **extra: Any) -> httpx.Response:
    return client.post(
        "/api/orders/cancel",
        json={"reviewId": current["reviewId"], "version": current["version"], **extra},
    )


def events(response: httpx.Response) -> list[tuple[int, str, dict[str, Any]]]:
    """(id, event, data) of every server-sent event of a finished stream."""
    parsed = []
    for block in response.text.split("\n\n"):
        if not block.strip():
            continue
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        parsed.append((int(fields["id"]), fields["event"], json.loads(fields["data"])))
    return parsed


def error(response: httpx.Response) -> str:
    return response.json()["error"]["code"]


@pytest.fixture
def workflow(app: FastAPI, client: TestClient) -> OrderWorkflow:
    return app.state.orders


# Review, server authority and the draft


def test_a_review_syncs_the_order_into_the_draft_and_pauses_without_touching_stock(
    client: TestClient, database_path: Path
) -> None:
    token = seat(client)
    before = all_stock(database_path)
    body = {
        "requestKey": key("review"),
        "items": items(idli=3, veg_meals=1),
        "specialInstructions": "  Less spicy,\n no onion  ",
        "tableId": "T3",
        "guestCount": 2,
    }

    response = client.post("/api/orders/review", json=body)

    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert (payload["outcome"], payload["replayed"], payload["reason"]) == ("started", False, None)
    current = payload["review"]
    assert (current["status"], current["version"], current["outcome"]) == (
        "awaiting_customer",
        1,
        "partial",
    )
    assert (current["tableId"], current["guestCount"]) == ("T3", 2)
    assert current["specialInstructions"] == "Less spicy, no onion"
    assert (current["totalPaise"], current["totalServings"], current["currency"]) == (
        21000,
        4,
        "INR",
    )
    assert current["pending"] == [{"kind": "serving", "foodId": "idli"}]
    assert current["actions"] == ["cancel", "edit", "serve"]
    idli = current["lines"][0]
    assert (idli["quantity"], idli["pieces"], idli["fromReadyPieces"], idli["freshPieces"]) == (
        3,
        6,
        5,
        1,
    )
    assert [option["kind"] for option in idli["options"]] == ["split", "together"]
    # The frontend's KitchenReviewResult shape, with prices in paise.
    assert payload["result"] == {
        "outcome": "partial",
        "estimatedMinutes": 17,
        "normalMinutes": None,
        "partial": {
            "foodId": "idli",
            "itemName": "Idli",
            "pieceName": {"one": "idli", "many": "idlis"},
            "orderedPieces": 6,
            "readyPieces": 5,
            "freshBatchMinutes": 17,
        },
        "soldOut": None,
        "message": None,
    }
    draft = client.get("/api/assistant/draft").json()
    assert [(line["foodId"], line["quantity"]) for line in draft["lines"]] == [
        ("idli", 3),
        ("veg-meals", 1),
    ]
    assert (draft["specialInstructions"], draft["reviewed"]) == ("Less spicy, no onion", True)
    assert all_stock(database_path) == before
    assert count(database_path, "kitchen_commits") == count(database_path, "orders") == 0
    assert token not in response.text

    # The same key and order returns the same review; the same key with another order is refused.
    again = client.post("/api/orders/review", json=body)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["review"] == current
    other = client.post("/api/orders/review", json={**body, "items": items(idli=2)})
    assert (other.status_code, error(other)) == (409, "review_key_conflict")


@pytest.mark.parametrize(
    ("body", "location"),
    [
        ({"items": items(idli=2), "totalPaise": 100}, ["body", "totalPaise"]),
        ({"items": items(idli=2), "estimatedMinutes": 1}, ["body", "estimatedMinutes"]),
        ({"items": items(idli=2), "servingNote": "now"}, ["body", "servingNote"]),
        ({"items": [{"foodId": "idli", "quantity": 2, "unitPrice": 1}]}, None),
        ({"items": [{"foodId": "idli", "quantity": 0}]}, None),
        ({"items": [{"foodId": "idli", "quantity": 21}]}, None),
        ({"items": [{"foodId": "idli", "quantity": "2"}]}, None),
        ({"items": [{"foodId": "idli", "quantity": 1.5}]}, None),
        ({"items": [{"foodId": "idli", "quantity": True}]}, None),
        ({"items": [{"foodId": "idli", "quantity": 1}] * 2}, None),
        ({"items": []}, None),
        ({"items": items(idli=1), "specialInstructions": "x" * 301}, None),
        ({"items": items(idli=1), "specialInstructions": "ok\u0000bad"}, None),
        ({"items": items(idli=1), "specialInstructions": "ok\u202ebad"}, None),
        ({"items": items(idli=1), "tableId": "T9"}, None),
        ({"items": items(idli=1), "guestCount": 5}, None),
        ({"items": [{"foodId": "unicorn-stew", "quantity": 1}]}, ["body", "items", 0, "foodId"]),
    ],
)
def test_forged_totals_times_notes_and_malformed_orders_are_refused(
    client: TestClient,
    workflow: OrderWorkflow,
    database_path: Path,
    body: dict[str, Any],
    location: list[str | int] | None,
) -> None:
    seat(client)
    before = all_stock(database_path)

    response = client.post("/api/orders/review", json={"requestKey": key("review"), **body})

    assert (response.status_code, error(response)) == (422, "validation_error")
    if location is not None:
        assert location in [detail["location"] for detail in response.json()["error"]["details"]]
    assert workflow.stats()["threads"] == 0
    assert client.get("/api/assistant/draft").json()["revision"] == 0
    assert all_stock(database_path) == before


def test_confirmations_and_decisions_accept_only_ids_versions_and_keys(
    client: TestClient, database_path: Path
) -> None:
    seat(client)
    current = opened(client, items(veg_meals=1))
    forged = [
        {"estimatedMinutes": 1},
        {"servingNote": "everything now"},
        {"totalPaise": 1},
        {"items": items(veg_meals=5)},
        {"version": 0},
        {"version": "1"},
        {"version": True},
    ]
    for extra in forged:
        response = confirm(client, current, **extra)
        assert (response.status_code, error(response)) == (422, "validation_error"), extra
    for decision in (
        {"kind": "serve", "foodId": "veg-meals", "mode": "split", "minutes": 1},
        {"kind": "confirm"},
        {"kind": "cancel"},
        {"kind": "replace", "foodId": "veg-meals"},
    ):
        response = decide(client, current, **decision)
        assert (response.status_code, error(response)) == (422, "validation_error"), decision
    bad_id = client.post(
        "/api/orders/confirm",
        json={"reviewId": "../../etc", "version": 1, "idempotencyKey": key("confirm")},
    )
    assert bad_id.status_code == 422
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 0
    assert confirm(client, current).status_code == 201


def test_seating_must_be_the_sessions_and_the_table_is_required(client: TestClient) -> None:
    seat(client, "T3", 2)
    mismatch = review(client, items(idli=1), tableId="T4")
    guests = review(client, items(idli=1), guestCount=3)
    assert (mismatch.status_code, error(mismatch)) == (409, "seating_mismatch")
    assert (guests.status_code, error(guests)) == (409, "seating_mismatch")
    assert client.get("/api/assistant/draft").json()["revision"] == 0  # nothing synchronized

    client.post("/api/sessions")  # a new session, no table yet and an empty draft
    assert error(review(client, None)) == "table_required"
    client.patch("/api/sessions/current", json={"tableId": "T1"})
    empty = review(client, None)
    assert (empty.status_code, error(empty)) == (409, "order_empty")
    client.patch("/api/sessions/current", json={"tableId": None})
    unseated = review(client, items(idli=1))
    assert (unseated.status_code, error(unseated)) == (409, "table_required")


# Decisions and confirmation


def test_partial_and_busy_decisions_then_confirmation_place_the_reviewed_order(
    client: TestClient, database_path: Path
) -> None:
    token = seat(client)
    cart = items(idli=3, plain_dosa=1, masala_dosa=1, ghee_roast=1, gobi_65=1)
    current = opened(client, cart, specialInstructions="Birthday table")
    assert current["outcome"] == "partial" and current["busy"] is True
    assert {item["kind"] for item in current["pending"]} == {"serving", "busy"}
    assert confirm(client, current).status_code == 409  # not ready: decisions are open

    served = decide(client, current, kind="serve", foodId="idli", mode="split")
    assert served.status_code == 200 and served.json()["outcome"] == "applied"
    after_serve = served.json()["review"]
    assert after_serve["version"] == 2 and after_serve["lines"][0]["serving"] == "split"
    accepted = decide(client, after_serve, kind="continue")
    ready = accepted.json()["review"]
    assert (ready["status"], ready["busyAccepted"], ready["version"]) == (
        "ready_to_confirm",
        True,
        3,
    )
    assert accepted.json()["result"]["outcome"] == "partial"

    placed = confirm(client, ready)

    assert placed.status_code == 201, placed.text
    order = placed.json()
    assert order["orderId"].startswith("BR") and order["simulated"] is True
    assert order["replayed"] is False and order["review"]["status"] == "confirmed"
    detail = order["order"]
    assert (detail["totalPaise"], detail["estimatedMinutes"]) == (
        ready["totalPaise"],
        ready["estimatedMinutes"],
    )
    assert detail["specialInstructions"] == "Birthday table"
    assert detail["lines"][0] == {
        "foodId": "idli",
        "name": "Idli",
        "quantity": 3,
        "pieces": 6,
        "unitPricePaise": 3000,
        "subtotalPaise": 9000,
        "fromReadyPieces": 5,
        "freshPieces": 1,
        "serving": "split",
        "readyMinutes": 2,
        "minutes": ready["lines"][0]["minutes"],
    }
    assert stock(database_path, token, "idli") == (0, 23)
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 1
    assert sql(database_path, "SELECT special_instructions FROM orders") == [("Birthday table",)]
    draft = client.get("/api/assistant/draft").json()
    assert draft["lines"] == [] and draft["specialInstructions"] == ""

    status = client.get(f"/api/orders/{order['orderId']}")
    assert status.status_code == 200 and status.headers["cache-control"] == "no-store"
    assert {key_: status.json()[key_] for key_ in ("orderId", "stage", "simulated")} == {
        "orderId": order["orderId"],
        "stage": "received",
        "simulated": True,
    }
    assert status.json()["minutesRemaining"] == ready["estimatedMinutes"]
    assert status.json()["order"] == detail


def test_unavailable_dishes_are_replaced_reduced_and_removed_through_the_api(
    client: TestClient, database_path: Path
) -> None:
    seat(client)
    result = review(client, items(medu_vada=1, parotta=12, veg_meals=1)).json()
    assert result["result"]["outcome"] == "sold_out"
    assert result["result"]["soldOut"]["foodId"] == "medu-vada"
    current = result["review"]
    vada = current["lines"][0]
    replacement = vada["options"][0]["replacements"][0]
    assert vada["options"][0]["kind"] == "replace" and replacement["quantity"] == 1
    assert current["lines"][1]["options"][0] == {"kind": "reduce", "quantity": 10}

    replaced = decide(
        client, current, kind="replace", foodId="medu-vada", replacementId=replacement["foodId"]
    ).json()["review"]
    reduced = decide(client, replaced, kind="reduce", foodId="parotta").json()["review"]

    assert reduced["status"] == "ready_to_confirm" and reduced["version"] == 3
    assert {(line["foodId"], line["quantity"]) for line in reduced["lines"]} == {
        (replacement["foodId"], 1),
        ("parotta", 10),
        ("veg-meals", 1),
    }
    removed = decide(client, reduced, kind="remove", foodId="parotta")
    assert (removed.status_code, error(removed)) == (409, "decision_rejected")
    assert removed.json()["review"] == reduced  # the review it was checked against
    assert count(database_path, "kitchen_commits") == 0


def test_stale_versions_are_refused_for_every_decision_including_edit_and_cancel(
    client: TestClient, database_path: Path
) -> None:
    seat(client)
    first = opened(client, items(idli=3))
    second = decide(client, first, kind="serve", foodId="idli", mode="together").json()["review"]

    for response in (
        decide(client, first, kind="serve", foodId="idli", mode="split"),
        decide(client, first, kind="edit"),
        cancel(client, first),
        confirm(client, first),
    ):
        assert (response.status_code, error(response)) == (409, "review_stale")
        assert response.json()["review"] == second

    edited = decide(client, second, kind="edit")
    assert edited.status_code == 200 and edited.json()["outcome"] == "editing"
    assert edited.json()["review"]["status"] == "editing" and edited.json()["result"] is None
    closed = confirm(client, second)
    assert (closed.status_code, error(closed)) == (409, "review_closed")
    assert "closed for editing" in closed.json()["error"]["message"]
    # Editing keeps the draft for the guest to change.
    assert client.get("/api/assistant/draft").json()["lines"][0]["quantity"] == 3
    assert count(database_path, "kitchen_commits") == 0


def test_a_chat_edit_invalidates_the_review_and_a_different_cart_is_never_placed(
    client: TestClient, database_path: Path
) -> None:
    token = seat(client)
    current = opened(client, items(veg_meals=1))
    chat = client.post(
        "/api/assistant/message",
        json={
            "requestKey": key("chat"),
            "action": {"type": "add_to_draft", "items": [{"foodId": "chapati", "quantity": 2}]},
        },
    )
    assert chat.json()["draft"]["reviewed"] is False

    changed = confirm(client, current)

    assert (changed.status_code, error(changed)) == (409, "review_changed")
    assert changed.json()["error"]["details"][0]["type"] == "draft_changed"
    fresh = changed.json()["review"]
    assert fresh["version"] == 2 and {line["foodId"] for line in fresh["lines"]} == {
        "veg-meals",
        "chapati",
    }
    assert count(database_path, "orders") == 0 and stock(database_path, token, "chapati") == (
        12,
        30,
    )
    assert (confirm(client, current).status_code, error(confirm(client, current))) == (
        409,
        "review_stale",
    )
    placed = confirm(client, fresh)
    assert placed.status_code == 201
    assert len(placed.json()["order"]["lines"]) == 2
    assert stock(database_path, token, "chapati") == (8, 30)  # 2 plates of 2


def test_a_new_review_replaces_the_old_one_and_binds_the_new_note(client: TestClient) -> None:
    seat(client)
    old = opened(client, items(veg_meals=1), specialInstructions="No onion")
    new = opened(client, items(veg_meals=1), specialInstructions="Extra chutney")

    gone = confirm(client, old)
    assert (gone.status_code, error(gone)) == (404, "review_not_found")
    placed = confirm(client, new)
    assert placed.json()["order"]["specialInstructions"] == "Extra chutney"
    assert new["draftRevision"] == old["draftRevision"] + 1


def test_a_draft_change_during_the_review_is_refused_instead_of_shown(
    app: FastAPI, client: TestClient, workflow: OrderWorkflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = seat(client)
    real_load = workflow._store.load
    calls = []

    def load_after_a_chat_edit(*args: Any, **kwargs: Any) -> Any:
        if not calls:  # the assistant changes the draft between sync and evaluation
            app.state.drafts.apply(token, [DraftOp("add", "tea")], request_key=key("chat"))
        calls.append(1)
        return real_load(*args, **kwargs)

    monkeypatch.setattr(workflow._store, "load", load_after_a_chat_edit)
    raced = review(client, items(veg_meals=1))

    assert (raced.status_code, error(raced)) == (409, "cart_changed")
    assert workflow.stats()["threads"] == 0  # the review of a cart the guest never saw is gone
    lines = client.get("/api/assistant/draft").json()["lines"]
    assert [line["foodId"] for line in lines] == ["veg-meals", "tea"]
    assert review(client, items(veg_meals=1)).status_code == 201  # a retry shows what was sent


# Duplicates, races, cancellation, failures


def test_repeated_and_competing_confirmations_place_one_order(
    app: FastAPI, client: TestClient, database_path: Path
) -> None:
    token = seat(client)
    current = opened(client, items(veg_meals=2))
    idem = key("confirm")
    browsers = [visitor(app) for _ in range(5)]
    for browser in browsers:
        browser.cookies.set(SESSION_COOKIE_NAME, token, domain="testserver.local", path="/api")
    barrier = threading.Barrier(len(browsers))
    responses: list[httpx.Response | None] = [None] * len(browsers)

    def run(index: int, idem_for: Callable[[int], str]) -> None:
        barrier.wait()
        responses[index] = confirm(browsers[index], current, idem_for(index))

    threads = [threading.Thread(target=run, args=(i, lambda _i: idem)) for i in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    same_key = [response for response in responses if response is not None]
    assert sorted(response.status_code for response in same_key) == [200, 200, 200, 200, 201]
    assert len({response.json()["orderId"] for response in same_key}) == 1

    other = seat(visitor(app), "T5")
    second = visitor(app)
    second.cookies.set(SESSION_COOKIE_NAME, other, domain="testserver.local", path="/api")
    review_two = opened(second, items(veg_meals=2))
    racers = [visitor(app) for _ in range(5)]
    for racer in racers:
        racer.cookies.set(SESSION_COOKIE_NAME, other, domain="testserver.local", path="/api")
    barrier = threading.Barrier(len(racers))
    results: list[httpx.Response | None] = [None] * len(racers)

    def race(index: int) -> None:
        barrier.wait()
        results[index] = confirm(racers[index], review_two)

    threads = [threading.Thread(target=race, args=(i,)) for i in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    outcomes = sorted((r.status_code, r.json().get("orderId") or r.json()["order"]["orderId"])
                      for r in results if r is not None)  # fmt: skip
    assert [code for code, _ in outcomes] == [201, 409, 409, 409, 409]
    assert len({order_id for _, order_id in outcomes}) == 1
    for session in (token, other):
        assert stock(database_path, session, "veg-meals") == (18, 20)
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 2


def test_cancel_is_idempotent_never_deducts_and_loses_to_an_earlier_confirmation(
    client: TestClient, database_path: Path
) -> None:
    seat(client)
    before = all_stock(database_path)
    current = opened(client, items(veg_meals=1, idli=3))

    cancelled = cancel(client, current)
    repeat = cancel(client, current)

    assert cancelled.status_code == 200 and cancelled.json() == {
        "cancelled": True,
        "replayed": False,
        "review": {**current, "status": "cancelled", "pending": [], "actions": []},
    }
    assert repeat.status_code == 200 and repeat.json()["replayed"] is True
    closed = confirm(client, current)
    assert (closed.status_code, error(closed)) == (409, "review_closed")
    assert client.get("/api/assistant/draft").json()["lines"] == []
    assert all_stock(database_path) == before

    placed_review = opened(client, items(veg_meals=1))
    placed = confirm(client, placed_review)
    late = cancel(client, placed_review)
    assert (late.status_code, error(late)) == (409, "review_closed")
    assert late.json()["order"]["orderId"] == placed.json()["orderId"]
    assert count(database_path, "orders") == 1


def test_a_failed_confirmation_is_503_with_nothing_written_and_the_same_key_retries(
    client: TestClient, database_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = seat(client)
    current = opened(client, items(veg_meals=1))
    idem = key("confirm")
    real = store_module.apply_in_session

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store_module, "apply_in_session", broken)
    failed = confirm(client, current, idem)
    monkeypatch.setattr(store_module, "apply_in_session", real)

    assert (failed.status_code, error(failed)) == (503, "order_unavailable")
    assert failed.headers["retry-after"] == "1" and failed.json()["review"] == current
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 0
    assert stock(database_path, token, "veg-meals") == (20, 20)
    retried = confirm(client, current, idem)
    assert retried.status_code == 201 and retried.json()["replayed"] is False


def test_a_confirmation_replays_after_a_restart(
    make_settings: SettingsFactory, clock: FakeClock, database_path: Path
) -> None:
    settings = make_settings()
    with TestClient(create_app(settings, clock=clock)) as client:
        seat(client)
        current = opened(client, items(veg_meals=1))
        idem = key("confirm")
        placed = confirm(client, current, idem).json()
        token = session_token(client)
        open_review = opened(client, items(chapati=1))

    with TestClient(create_app(settings, clock=clock)) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token, domain="testserver.local", path="/api")
        replay = confirm(client, current, idem)
        lost = confirm(client, open_review)
        status = client.get(f"/api/orders/{placed['orderId']}")

    assert replay.status_code == 200 and replay.json()["orderId"] == placed["orderId"]
    assert replay.json()["replayed"] is True
    assert (lost.status_code, error(lost)) == (404, "review_not_found")
    assert status.status_code == 200
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 1


# Ownership


def test_reviews_and_orders_belong_to_their_session(
    app: FastAPI, client: TestClient, database_path: Path
) -> None:
    seat(client)
    victim_review = opened(client, items(veg_meals=1))
    intruder = visitor(app)
    seat(intruder, "T3")

    for response in (
        decide(intruder, victim_review, kind="edit"),
        cancel(intruder, victim_review),
        confirm(intruder, victim_review),
    ):
        assert (response.status_code, error(response)) == (404, "review_not_found")
        assert "review" not in response.json()

    order_id = confirm(client, victim_review).json()["orderId"]
    stolen = intruder.get(f"/api/orders/{order_id}")
    assert (stolen.status_code, error(stolen)) == (404, "order_not_found")
    for bad in ("BR123", "br0123456789", "BR0123456789Z", "BR012345678%27"):
        assert intruder.get(f"/api/orders/{bad}").status_code == 404
    anonymous = visitor(app)
    assert anonymous.get(f"/api/orders/{order_id}").status_code == 401
    assert anonymous.post("/api/orders/review", json={"requestKey": key()}).status_code == 401
    assert count(database_path, "orders") == 1


# The review stream


def test_the_stream_reports_the_work_as_it_happens_and_ends_with_one_result(
    client: TestClient, database_path: Path
) -> None:
    token = seat(client)
    before = all_stock(database_path)
    body = {"requestKey": key("stream"), "items": items(idli=3, veg_meals=1)}

    response = client.post("/api/orders/review", json=body, headers=SSE)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]
    stream = events(response)
    assert [event_id for event_id, _, _ in stream] == list(range(1, len(stream) + 1))
    assert [(name, data.get("step", {}).get("id") or data.get("stepId"))
            for _, name, data in stream[:-1]] == [
        ("step_started", "review"),
        ("step_completed", "review"),
        ("step_started", "availability"),
        ("step_started", "kitchen"),
        ("step_started", "timing"),
        ("step_completed", "availability"),
        ("step_completed", "kitchen"),
        ("step_completed", "timing"),
    ]  # fmt: skip
    steps = {data["stepId"]: data["detail"] for _, name, data in stream if name == "step_completed"}
    assert steps["review"] == {"dishes": 2, "draftRevision": 1, "draftChanged": True}
    assert steps["availability"] == {"dishes": 2, "partlyReady": 1, "unavailable": 0}
    assert steps["kitchen"] == {"freshDishes": 1, "stations": 3, "busy": False}
    assert steps["timing"] == {"estimatedMinutes": 17, "normalMinutes": 17}
    assert stream[2][2]["step"] == {"id": "availability", "label": "Checking food availability"}
    *_, (_, last, result) = stream
    assert last == "result" and [name for _, name, _ in stream].count("result") == 1
    assert (result["type"], result["outcome"], result["replayed"]) == ("result", "started", False)
    assert result["result"]["outcome"] == "partial"
    assert result["review"]["estimatedMinutes"] == steps["timing"]["estimatedMinutes"]
    assert token not in response.text and hash_token(token) not in response.text
    assert all_stock(database_path) == before

    # JSON stays available: the same key returns the same review, without new work.
    again = client.post("/api/orders/review", json=body)
    assert again.status_code == 200 and again.json()["review"] == result["review"]
    replay_stream = events(client.post("/api/orders/review", json=body, headers=SSE))
    assert [name for _, name, _ in replay_stream] == ["result"]
    assert replay_stream[0][2]["replayed"] is True


def test_stream_errors_are_json_before_the_first_event_and_one_error_result_after(
    app: FastAPI, client: TestClient
) -> None:
    anonymous = visitor(app)
    refused = anonymous.post(
        "/api/orders/review", json={"requestKey": key(), "items": items(idli=1)}, headers=SSE
    )
    assert (refused.status_code, error(refused)) == (401, "session_required")
    assert refused.headers["content-type"].startswith("application/json")
    invalid = client.post(
        "/api/orders/review", json={"requestKey": key(), "items": [{"foodId": "x"}]}, headers=SSE
    )
    assert invalid.status_code == 422

    seat(client)
    empty = client.post("/api/orders/review", json={"requestKey": key("empty")}, headers=SSE)

    assert empty.status_code == 200
    stream = events(empty)
    assert [name for _, name, _ in stream] == ["step_started", "step_completed", "result"]
    final = stream[-1][2]
    assert final["result"] == {"outcome": "error", "message": final["error"]["message"]}
    assert (final["status"], final["error"]["code"]) == (409, "order_empty")
    assert final["error"]["requestId"] == empty.headers["x-request-id"]


def test_a_dropped_stream_finishes_in_the_background_and_a_retry_returns_the_same_review(
    app: FastAPI,
    client: TestClient,
    workflow: OrderWorkflow,
    database_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seat(client)
    before = all_stock(database_path)
    gate = threading.Event()
    real_load = workflow._store.load

    def slow_load(*args: Any, **kwargs: Any) -> Any:
        assert gate.wait(5), "the test never released the review"
        return real_load(*args, **kwargs)

    monkeypatch.setattr(workflow._store, "load", slow_load)
    body = {"requestKey": key("dropped"), "items": items(veg_meals=2)}
    with client.stream("POST", "/api/orders/review", json=body, headers=SSE) as response:
        lines = response.iter_lines()
        first = [next(lines) for _ in range(4)]  # id, event, data, blank
    # The client left after the first event, while the kitchen was still being checked.
    assert first[1] == "event: step_started"
    gate.set()

    retried = client.post("/api/orders/review", json=body)

    assert retried.status_code == 200 and retried.json()["replayed"] is True
    assert retried.json()["review"]["status"] == "ready_to_confirm"
    assert workflow.stats()["threads"] == 1
    assert all_stock(database_path) == before
    assert count(database_path, "kitchen_commits") == 0
    assert confirm(client, retried.json()["review"]).status_code == 201


# Replays and the review timeout


def post_review(
    client: TestClient, body: dict[str, Any], *, stream: bool
) -> tuple[httpx.Response, dict[str, Any]]:
    """The response and its payload: the JSON body, or the stream's final ``result``."""
    response = client.post("/api/orders/review", json=body, headers=SSE if stream else {})
    if not stream or not response.headers["content-type"].startswith("text/event-stream"):
        return response, response.json()
    stream_events = events(response)
    assert [name for _, name, _ in stream_events].count("result") == 1
    return response, stream_events[-1][2]


def unchanged(client: TestClient, database_path: Path) -> tuple[object, ...]:
    """Stock, orders, deductions and the draft (without the `reviewed` flag)."""
    draft = client.get("/api/assistant/draft").json()
    return (
        all_stock(database_path),
        count(database_path, "orders"),
        count(database_path, "kitchen_commits"),
        (draft["revision"], draft["lines"], draft["specialInstructions"]),
    )


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
@pytest.mark.parametrize(
    ("elapsed", "expired"),
    [
        (REVIEW_TTL - timedelta(seconds=1), False),
        (REVIEW_TTL, True),
        (REVIEW_TTL + timedelta(minutes=1), True),
    ],
    ids=["before", "at", "after"],
)
def test_a_repeated_review_request_replays_only_a_review_that_has_not_timed_out(
    client: TestClient,
    workflow: OrderWorkflow,
    clock: FakeClock,
    database_path: Path,
    stream: bool,
    elapsed: timedelta,
    expired: bool,
) -> None:
    seat(client)
    body = {
        "requestKey": key("replay"),
        "items": items(veg_meals=1),
        "specialInstructions": "No onion",
    }
    first = client.post("/api/orders/review", json=body)
    assert first.status_code == 201
    current = first.json()["review"]
    assert current["status"] == "ready_to_confirm"
    before = unchanged(client, database_path)
    clock.advance(seconds=elapsed.total_seconds())  # no sweep runs: only the request decides

    response, payload = post_review(client, body, stream=stream)

    assert unchanged(client, database_path) == before
    if not expired:
        assert response.status_code == 200
        assert (payload["replayed"], payload["review"]) == (True, current)
        assert confirm(client, current).status_code == 201
        return
    # Refused before any stream event: a plain JSON error, nothing changed.
    assert (response.status_code, error(response)) == (410, "review_expired")
    assert response.headers["content-type"].startswith("application/json")
    assert "review" not in payload
    assert workflow.stats()["threads"] == 0  # released, as a sweep would have
    gone = confirm(client, current)
    assert (gone.status_code, error(gone)) == (404, "review_not_found")
    assert unchanged(client, database_path) == before

    # A retry, even with the same key, reviews afresh from current stock and can be placed.
    retry, fresh = post_review(client, body, stream=stream)
    assert retry.status_code == (200 if stream else 201)
    assert (fresh["outcome"], fresh["replayed"]) == ("started", False)
    review_ = fresh["review"]
    assert review_["reviewId"] != current["reviewId"] and review_["version"] == 1
    # The same order: the draft is not changed again.
    assert (review_["draftRevision"], review_["specialInstructions"]) == (
        current["draftRevision"],
        "No onion",
    )
    assert unchanged(client, database_path) == before
    placed = confirm(client, review_)
    assert placed.status_code == 201
    assert placed.json()["order"]["specialInstructions"] == "No onion"
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 1


def test_a_new_key_after_the_timeout_reviews_afresh(
    client: TestClient, clock: FakeClock, database_path: Path
) -> None:
    seat(client)
    old = opened(client, items(idli=3))
    clock.advance(seconds=(REVIEW_TTL + timedelta(minutes=1)).total_seconds())

    fresh = opened(client, items(idli=3))

    assert fresh["reviewId"] != old["reviewId"] and fresh["status"] == "awaiting_customer"
    assert (confirm(client, old).status_code, error(confirm(client, old))) == (
        404,
        "review_not_found",
    )
    chosen = decide(client, fresh, kind="serve", foodId="idli", mode="together").json()["review"]
    assert confirm(client, chosen).status_code == 201


@pytest.mark.parametrize("close", ["confirm", "cancel"])
def test_closed_reviews_still_replay_and_key_conflicts_still_refuse_after_the_timeout(
    client: TestClient, clock: FakeClock, database_path: Path, close: str
) -> None:
    seat(client)
    body = {"requestKey": key("closed"), "items": items(veg_meals=1)}
    current = client.post("/api/orders/review", json=body).json()["review"]
    closed = confirm(client, current) if close == "confirm" else cancel(client, current)
    assert closed.status_code in (200, 201)
    before = unchanged(client, database_path)
    clock.advance(seconds=(REVIEW_TTL + timedelta(minutes=1)).total_seconds())

    for stream in (False, True):
        response, payload = post_review(client, body, stream=stream)
        assert response.status_code == 200
        assert payload["replayed"] is True and payload["result"] is None
        assert payload["review"]["status"] == ("confirmed" if close == "confirm" else "cancelled")
        assert payload["review"]["reviewId"] == current["reviewId"]
    conflict = client.post("/api/orders/review", json={**body, "items": items(chapati=1)})
    assert (conflict.status_code, error(conflict)) == (409, "review_key_conflict")
    assert unchanged(client, database_path) == before


# The assistant


def test_the_assistant_reports_status_and_never_confirms(
    app: FastAPI, client: TestClient, database_path: Path, clock: FakeClock
) -> None:
    token = seat(client)
    current = opened(client, items(veg_meals=1))

    def chat(**body: Any) -> dict[str, Any]:
        response = client.post("/api/assistant/message", json={"requestKey": key("chat"), **body})
        assert response.status_code == 200, response.text
        return response.json()

    for text in ("Place my order", "Please confirm my order now", "yes, confirm it"):
        reply = chat(message=text)
        assert reply["operations"].get("order") in (None, "not_supported")
        assert reply["orderStatus"] is None
    pending = chat(message="Where is my order?")
    assert pending["operations"] == {"order_status": "completed"}
    assert pending["orderStatus"]["orders"] == []
    assert pending["orderStatus"]["pendingReview"] == {
        "reviewId": current["reviewId"],
        "version": 1,
        "status": "ready_to_confirm",
        "totalPaise": 12000,
    }
    assert "nothing is ordered until you press Confirm" in pending["reply"]["text"]
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 0
    assert stock(database_path, token, "veg-meals") == (20, 20)
    # Talking did not resume the paused review: it is still at version 1.
    placed = confirm(client, current).json()

    clock.advance(minutes=1)
    status = chat(action={"type": "order_status"})
    assert status["route"] == "action" and status["execution"]["modelCalls"] == 0
    [order] = status["orderStatus"]["orders"]
    assert (order["orderId"], order["stage"], order["minutesRemaining"]) == (
        placed["orderId"],
        "almost_ready",  # veg meals take 3 minutes; 1 has passed
        2,
    )
    assert status["orderStatus"]["pendingReview"] is None
    assert placed["orderId"] in status["reply"]["text"]
    one = chat(action={"type": "order_status", "orderId": placed["orderId"]})
    assert [o["orderId"] for o in one["orderStatus"]["orders"]] == [placed["orderId"]]

    stranger = visitor(app)
    seat(stranger, "T6")
    ask = {"type": "order_status", "orderId": placed["orderId"]}
    foreign = stranger.post(
        "/api/assistant/message", json={"requestKey": key("chat"), "action": ask}
    ).json()
    assert foreign["orderStatus"]["orders"] == [] and foreign["orderStatus"]["unknownOrder"] is True
    assert placed["orderId"] not in foreign["reply"]["text"]
    malformed = client.post(
        "/api/assistant/message",
        json={"requestKey": key("chat"), "action": {"type": "order_status", "orderId": "x"}},
    )
    assert malformed.status_code == 422
    assert count(database_path, "orders") == 1


# Startup and cleanup


def test_startup_wires_the_workflow_and_cleanup_drops_reviews_of_ended_sessions(
    make_settings: SettingsFactory, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main_module, "CLEANUP_INTERVAL_SECONDS", 0.05)
    app = create_app(make_settings(), clock=clock)
    assert app.state.orders is None
    with TestClient(app) as client:
        workflow = app.state.orders
        assert isinstance(workflow, OrderWorkflow)
        seat(client)
        opened(client, items(veg_meals=1))
        assert workflow.stats()["threads"] == 1
        clock.advance(minutes=31)  # the session expires
        deadline = time.monotonic() + 5
        while workflow.stats()["threads"] != 0:
            assert time.monotonic() < deadline, "cleanup did not drop the review"
            time.sleep(0.05)
        assert workflow.stats()["sessions"] == 0
    assert app.state.orders is None


def test_settings_for_this_module_use_a_temporary_database(
    settings: Settings, tmp_path: Path
) -> None:
    assert Path(settings.database_path).resolve().is_relative_to(tmp_path.resolve())


@pytest.fixture(autouse=True)
def _isolated(database_path: Path, tmp_path: Path) -> Iterator[None]:
    assert database_path.resolve().is_relative_to(tmp_path.resolve())
    yield
