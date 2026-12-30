"""Serving/piece conversion and POST /api/cart/quote: integer paise, strict input."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.pricing import (
    MAX_SERVINGS_PER_ITEM,
    line_total_paise,
    pieces_to_servings,
    servings_to_pieces,
)
from app.seed import CATALOG_VERSION, MENU_SEED

from .support import SECRET, session_token


def quote(client: TestClient, body: Any) -> Any:
    return client.post("/api/cart/quote", json=body)


def assert_invalid(response: Any, *locations: tuple[str | int, ...]) -> list[dict[str, Any]]:
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    found = {tuple(detail["location"]) for detail in error["details"]}
    for location in locations:
        assert location in found, (location, found)
    return error["details"]


def test_conversions_are_exact_integers() -> None:
    assert servings_to_pieces(3, 2) == 6
    assert servings_to_pieces(0, 2) == 0
    assert pieces_to_servings(6, 2) == (3, 0)
    assert pieces_to_servings(5, 2) == (2, 1)  # 5 idlis: two plates and one idli
    assert pieces_to_servings(7, 3) == (2, 1)
    assert line_total_paise(3000, 3) == 9000


@pytest.mark.parametrize(
    "call",
    [
        lambda: servings_to_pieces(-1, 2),
        lambda: servings_to_pieces(1, 0),
        lambda: pieces_to_servings(-1, 2),
        lambda: line_total_paise(-100, 1),
    ],
    ids=["negative-servings", "zero-pieces-per-serving", "negative-pieces", "negative-price"],
)
def test_conversions_reject_out_of_range_values(call: Any) -> None:
    with pytest.raises(ValueError):
        call()


@pytest.mark.parametrize(
    "call",
    [
        lambda: servings_to_pieces(1.5, 2),
        lambda: servings_to_pieces(True, 2),
        lambda: line_total_paise(30.0, 1),
    ],
    ids=["float-servings", "bool-servings", "float-price"],
)
def test_conversions_reject_non_integers(call: Any) -> None:
    with pytest.raises(TypeError):
        call()


def test_three_plates_of_idli_are_six_idlis_for_9000_paise(client: TestClient) -> None:
    response = quote(client, {"items": [{"foodId": "idli", "quantity": 3}]})

    assert response.status_code == 200
    assert response.json() == {
        "catalogVersion": CATALOG_VERSION,
        "currency": "INR",
        "lines": [
            {
                "foodId": "idli",
                "name": "Idli",
                "thumbnail": "/food/thumb/idli.webp",
                "foodType": "veg",
                "servingUnit": "Plate of 2",
                "piecesPerServing": 2,
                "pieceName": {"one": "idli", "many": "idlis"},
                "quantity": 3,
                "pieces": 6,
                "unitPricePaise": 3000,
                "subtotalPaise": 9000,
            }
        ],
        "totalServings": 3,
        "totalPaise": 9000,
    }


def test_a_mixed_cart_keeps_request_order_and_sums_in_paise(client: TestClient) -> None:
    items = [
        {"foodId": "filter-coffee", "quantity": 4},
        {"foodId": "poori-masala", "quantity": 2},
        {"foodId": "chicken-biryani", "quantity": 1},
    ]

    body = quote(client, {"items": items}).json()

    assert [line["foodId"] for line in body["lines"]] == [item["foodId"] for item in items]
    assert [(line["pieces"], line["subtotalPaise"]) for line in body["lines"]] == [
        (4, 10000),
        (6, 13000),
        (1, 18000),
    ]
    assert body["totalServings"] == 7
    assert body["totalPaise"] == 41000
    assert all(type(line["subtotalPaise"]) is int for line in body["lines"])


def test_every_dish_can_be_quoted_at_the_limit(client: TestClient) -> None:
    items = [{"foodId": item.id, "quantity": MAX_SERVINGS_PER_ITEM} for item in MENU_SEED]

    body = quote(client, {"items": items}).json()

    assert len(body["lines"]) == 36
    assert body["totalPaise"] == MAX_SERVINGS_PER_ITEM * sum(i.price_paise for i in MENU_SEED)


@pytest.mark.parametrize("quantity", [0, -1, 21, 1000, 2.5, 3.0, "3", True, None, [], {}])
def test_invalid_serving_counts_are_rejected(client: TestClient, quantity: Any) -> None:
    response = quote(client, {"items": [{"foodId": "idli", "quantity": quantity}]})

    assert_invalid(response, ("body", "items", 0, "quantity"))


def test_missing_fields_are_rejected(client: TestClient) -> None:
    assert_invalid(quote(client, {"items": [{"foodId": "idli"}]}), ("body", "items", 0, "quantity"))
    assert_invalid(quote(client, {"items": [{"quantity": 1}]}), ("body", "items", 0, "foodId"))
    assert_invalid(quote(client, {}), ("body", "items"))


@pytest.mark.parametrize(
    "field", ["price", "unitPrice", "unitPricePaise", "subtotal", "subtotalPaise", "pieces"]
)
def test_client_prices_on_a_line_are_rejected(client: TestClient, field: str) -> None:
    line = {"foodId": "idli", "quantity": 3, field: 1}

    details = assert_invalid(quote(client, {"items": [line]}), ("body", "items", 0, field))

    assert {detail["type"] for detail in details} == {"extra_forbidden"}


@pytest.mark.parametrize(
    "field", ["total", "totalPaise", "estimatedMinutes", "preparationTime", "catalogVersion"]
)
def test_client_totals_and_times_are_rejected(client: TestClient, field: str) -> None:
    body = {"items": [{"foodId": "idli", "quantity": 3}], field: 1}

    assert_invalid(quote(client, body), ("body", field))


@pytest.mark.parametrize(
    "food_id", ["IDLI", "idli ", "masala--dosa", "-idli", "../idli", "x" * 65, "", 7, None]
)
def test_malformed_dish_ids_are_rejected(client: TestClient, food_id: Any) -> None:
    response = quote(client, {"items": [{"foodId": food_id, "quantity": 1}]})

    assert_invalid(response, ("body", "items", 0, "foodId"))


def test_unknown_dishes_are_rejected_by_position_without_echo(client: TestClient) -> None:
    items = [
        {"foodId": "idli", "quantity": 1},
        {"foodId": "lobster-thermidor", "quantity": 1},
        {"foodId": "sk-test-0123456789abcdef", "quantity": 1},
    ]

    response = quote(client, {"items": items})

    details = assert_invalid(
        response, ("body", "items", 1, "foodId"), ("body", "items", 2, "foodId")
    )
    assert {detail["type"] for detail in details} == {"unknown_menu_item"}
    assert "lobster" not in response.text
    assert SECRET not in response.text


def test_duplicate_dishes_are_rejected(client: TestClient) -> None:
    items = [{"foodId": "idli", "quantity": 1}, {"foodId": "idli", "quantity": 2}]

    details = assert_invalid(quote(client, {"items": items}), ("body", "items"))

    assert details[0]["type"] == "duplicate_item"


def test_cart_size_is_bounded(client: TestClient) -> None:
    assert_invalid(quote(client, {"items": []}), ("body", "items"))
    too_many = [{"foodId": f"dish-{n}", "quantity": 1} for n in range(37)]
    assert_invalid(quote(client, {"items": too_many}), ("body", "items"))


def test_non_json_bodies_are_rejected(client: TestClient) -> None:
    body = json.dumps({"items": [{"foodId": "idli", "quantity": 3}]})

    response = client.post("/api/cart/quote", content=body, headers={"content-type": "text/plain"})

    assert response.status_code == 422


def test_quotes_need_no_session_and_change_no_stock(client: TestClient) -> None:
    assert quote(client, {"items": [{"foodId": "idli", "quantity": 3}]}).status_code == 200
    assert "baratie_session" not in client.cookies

    client.post("/api/sessions")
    token = session_token(client)
    quote(client, {"items": [{"foodId": "idli", "quantity": 20}]})
    stock = client.get("/api/sessions/current/inventory").json()["items"]

    assert session_token(client) == token
    assert next(item for item in stock if item["foodId"] == "idli")["readyPieces"] == 5
