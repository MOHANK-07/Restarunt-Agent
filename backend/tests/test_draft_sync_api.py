"""PUT /api/assistant/draft: the app makes the session's draft the order the guest sees.

The real app on a temporary database (``conftest``), the real draft store, chat
actions and order workflow. No model, no network.
"""

import itertools
from typing import Any

from fastapi.testclient import TestClient

from .support import visitor

_keys = itertools.count(1)


def key(prefix: str = "sync") -> str:
    return f"draft-{prefix}-{next(_keys):08d}"


def seat(client: TestClient, table: str = "T3", guests: int = 2) -> None:
    assert (
        client.post("/api/sessions", json={"tableId": table, "guestCount": guests}).status_code
        == 201
    )


def put(client: TestClient, items: list[dict[str, Any]], note: str = "", **extra: Any) -> Any:
    body = {"requestKey": key(), "items": items, "specialInstructions": note, **extra}
    return client.put("/api/assistant/draft", json=body)


def act(client: TestClient, action: dict[str, Any]) -> dict[str, Any]:
    response = client.post(
        "/api/assistant/message", json={"requestKey": key("turn"), "action": action}
    )
    assert response.status_code == 200, response.text
    return response.json()


def dishes(draft: dict[str, Any]) -> dict[str, int]:
    return {line["foodId"]: line["quantity"] for line in draft["lines"]}


IDLI_2 = [{"foodId": "idli", "quantity": 2}]
DOSA_IDLI = [{"foodId": "masala-dosa", "quantity": 1}, {"foodId": "idli", "quantity": 2}]


def test_put_makes_the_draft_the_guests_order_priced_by_the_server(client: TestClient) -> None:
    seat(client)
    response = put(client, DOSA_IDLI, "Less   spicy\nplease")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert dishes(body) == {"masala-dosa": 1, "idli": 2}
    assert body["specialInstructions"] == "Less spicy please"
    assert body["totalPaise"] == 7000 + 2 * 3000
    assert body["revision"] == 1
    assert body["reviewed"] is False
    assert client.get("/api/assistant/draft").json() == body


def test_the_same_order_in_any_order_changes_nothing(client: TestClient) -> None:
    seat(client)
    first = put(client, DOSA_IDLI, "no onions").json()
    again = put(client, list(reversed(DOSA_IDLI)), "no  onions").json()
    assert again["revision"] == first["revision"] == 1
    changed = put(client, IDLI_2, "no onions").json()
    assert changed["revision"] == 2
    assert dishes(changed) == {"idli": 2}
    emptied = put(client, [], "").json()
    assert (emptied["revision"], emptied["lines"], emptied["specialInstructions"]) == (3, [], "")


def test_chat_actions_then_work_on_the_synced_order(client: TestClient) -> None:
    seat(client)
    put(client, DOSA_IDLI)
    added = act(client, {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 1}]})
    assert dishes(added["draft"]) == {"masala-dosa": 1, "idli": 3}
    removed = act(client, {"type": "remove_from_draft", "foodId": "masala-dosa"})
    assert dishes(removed["draft"]) == {"idli": 3}
    assert removed["draft"]["revision"] == 3


def test_requests_carry_dishes_servings_and_the_note_only(client: TestClient) -> None:
    seat(client)
    cases: list[tuple[dict[str, Any], str]] = [
        ({"items": IDLI_2}, "missing"),
        (
            {
                "items": [{"foodId": "idli", "quantity": 2, "pricePaise": 1}],
                "specialInstructions": "",
            },
            "extra_forbidden",
        ),
        ({"items": IDLI_2, "specialInstructions": "", "totalPaise": 1}, "extra_forbidden"),
        (
            {"items": [{"foodId": "idli", "quantity": 0}], "specialInstructions": ""},
            "greater_than_equal",
        ),
        (
            {"items": [{"foodId": "idli", "quantity": 21}], "specialInstructions": ""},
            "less_than_equal",
        ),
        ({"items": [{"foodId": "idli", "quantity": "2"}], "specialInstructions": ""}, "int_type"),
        ({"items": [*IDLI_2, *IDLI_2], "specialInstructions": ""}, "duplicate_item"),
        ({"items": IDLI_2, "specialInstructions": "x" * 301}, "string_too_long"),
        ({"items": IDLI_2, "specialInstructions": "no\u0000nuts"}, "special_instructions"),
    ]
    for body, kind in cases:
        response = client.put("/api/assistant/draft", json={"requestKey": key(), **body})
        assert response.status_code == 422, (body, response.text)
        assert kind in {detail["type"] for detail in response.json()["error"]["details"]}, (
            body,
            response.text,
        )
    unknown = put(client, [{"foodId": "idli", "quantity": 1}, {"foodId": "lobster", "quantity": 1}])
    assert unknown.status_code == 422
    assert unknown.json()["error"]["details"] == [
        {
            "location": ["body", "items", 1, "foodId"],
            "message": "Not on the menu.",
            "type": "unknown_menu_item",
        }
    ]
    hidden = put(client, [{"foodId": "prawn-pepper-fry", "quantity": 1}])
    assert hidden.status_code == 200  # paused in the kitchen, still on the menu
    assert client.get("/api/assistant/draft").json()["revision"] == 1


def test_needs_the_callers_own_session(app: Any, client: TestClient) -> None:
    assert put(client, IDLI_2).status_code == 401
    seat(client)
    put(client, IDLI_2)
    other = visitor(app)
    seat(other)
    assert other.get("/api/assistant/draft").json()["lines"] == []
    put(other, [{"foodId": "masala-dosa", "quantity": 3}])
    assert dishes(client.get("/api/assistant/draft").json()) == {"idli": 2}


def _review(client: TestClient, items: list[dict[str, Any]]) -> dict[str, Any]:
    response = client.post(
        "/api/orders/review",
        json={"requestKey": key("review"), "items": items, "specialInstructions": ""},
    )
    assert response.status_code == 201, response.text
    return response.json()["review"]


def test_an_unchanged_order_keeps_the_open_review_and_a_changed_one_invalidates_it(
    client: TestClient,
) -> None:
    seat(client)
    current = _review(client, [{"foodId": "masala-dosa", "quantity": 1}])
    assert current["status"] == "ready_to_confirm"
    same = put(client, [{"foodId": "masala-dosa", "quantity": 1}]).json()
    assert same["reviewed"] is True
    changed = put(client, [{"foodId": "masala-dosa", "quantity": 2}]).json()
    assert changed["reviewed"] is False
    response = client.post(
        "/api/orders/confirm",
        json={
            "reviewId": current["reviewId"],
            "version": current["version"],
            "idempotencyKey": key("confirm"),
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "review_changed"
    assert response.json()["error"]["details"][0]["type"] == "draft_changed"
