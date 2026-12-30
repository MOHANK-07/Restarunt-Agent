"""Every failure uses one JSON shape and never echoes payloads or internals."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.errors import MAX_ERROR_DETAILS

from .support import SECRET, ProbeCalls


def assert_error(response, status: int, code: str) -> dict:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == code
    assert error["requestId"] == response.headers["x-request-id"]
    assert set(error) <= {"code", "message", "requestId", "details"}
    return error


def test_unknown_route(client: TestClient) -> None:
    error = assert_error(client.get("/api/missing"), 404, "not_found")

    assert error["message"] == "Not Found"
    assert "details" not in error


def test_wrong_method_keeps_allow_header(client: TestClient) -> None:
    response = client.post("/api/health")

    assert_error(response, 405, "method_not_allowed")
    assert "GET" in response.headers["allow"]


def test_validation_error_lists_fields_without_echoing_input(
    client: TestClient, probe: ProbeCalls
) -> None:
    response = client.post(
        "/api/_test/items",
        json={"name": "n" * 30, "quantity": SECRET, "apiKey": "value-not-echoed"},
    )

    error = assert_error(response, 422, "validation_error")
    assert error["message"] == "The request is invalid."
    by_location = {tuple(detail["location"]): detail for detail in error["details"]}
    assert set(by_location) == {("body", "name"), ("body", "quantity"), ("body", "apiKey")}
    assert by_location[("body", "quantity")]["type"] == "int_parsing"
    for detail in error["details"]:
        assert set(detail) == {"location", "message", "type"}
    assert SECRET not in response.text
    assert "value-not-echoed" not in response.text
    assert "n" * 30 not in response.text
    assert probe.items == 0


def test_valid_body_is_accepted(client: TestClient, probe: ProbeCalls) -> None:
    response = client.post("/api/_test/items", json={"name": "Masala Dosa", "quantity": 2})

    assert response.status_code == 200
    assert response.json() == {"name": "Masala Dosa", "quantity": 2}
    assert probe.items == 1


def test_malformed_json_is_a_validation_error_without_echo(
    client: TestClient, probe: ProbeCalls
) -> None:
    response = client.post(
        "/api/_test/items",
        content=f'{{"token": "{SECRET}"',
        headers={"content-type": "application/json"},
    )

    error = assert_error(response, 422, "validation_error")
    assert error["details"][0]["type"] == "json_invalid"
    assert SECRET not in response.text


def test_validation_details_are_capped(client: TestClient, probe: ProbeCalls) -> None:
    response = client.post("/api/_test/numbers", json=["not a number"] * 50)

    error = assert_error(response, 422, "validation_error")
    assert len(error["details"]) == MAX_ERROR_DETAILS


def test_unexpected_error_is_generic_and_logged_with_request_id(
    client: TestClient, probe: ProbeCalls, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="app.request"):
        response = client.get("/api/_test/boom")

    error = assert_error(response, 500, "internal_error")
    assert error["message"] == "An unexpected error occurred."
    assert SECRET not in response.text
    assert "RuntimeError" not in response.text
    assert "Traceback" not in response.text

    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    message = record.getMessage()
    assert error["requestId"] in message
    # A redacted traceback stays in the server log: frame locations and the type...
    assert "in boom" in message
    assert message.rstrip().endswith("RuntimeError")
    # ...but never the exception message, and no raw exception for other handlers to print.
    assert record.exc_info is None
    assert SECRET not in caplog.text

    # The server keeps serving after the failure.
    assert client.get("/api/health").status_code == 200
