"""Request bodies are bounded, with or without a Content-Length header."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app

from .support import ProbeCalls, SettingsFactory, add_probe_routes

LIMIT = 1024


@pytest.fixture
def limited(make_settings: SettingsFactory) -> Iterator[tuple[TestClient, ProbeCalls]]:
    app = create_app(make_settings(max_body_bytes=LIMIT))
    calls = add_probe_routes(app)
    with TestClient(app) as client:
        yield client, calls


def assert_too_large(response, limit: int = LIMIT) -> None:
    assert response.status_code == 413
    error = response.json()["error"]
    assert error["code"] == "payload_too_large"
    assert error["message"] == f"The request body is too large. The limit is {limit} bytes."
    assert error["requestId"] == response.headers["x-request-id"]


def chunks(total: int, size: int = 256) -> Iterator[bytes]:
    sent = 0
    while sent < total:
        part = min(size, total - sent)
        sent += part
        yield b"x" * part


def test_declared_oversized_body_is_refused_on_any_route(
    limited: tuple[TestClient, ProbeCalls],
) -> None:
    client, _ = limited

    assert_too_large(client.post("/api/health", content=b"x" * (LIMIT + 1)))
    assert_too_large(client.post("/api/missing", content=b"x" * (LIMIT + 1)))


def test_declared_oversized_body_never_reaches_the_route(
    limited: tuple[TestClient, ProbeCalls],
) -> None:
    client, calls = limited

    assert_too_large(client.post("/api/_test/raw", content=b"x" * (LIMIT + 1)))
    assert_too_large(client.post("/api/_test/items", json={"name": "x" * LIMIT, "quantity": 1}))
    assert calls.raw == 0
    assert calls.items == 0


def test_streamed_body_without_length_is_cut_off(limited: tuple[TestClient, ProbeCalls]) -> None:
    client, calls = limited

    response = client.post("/api/_test/raw", content=chunks(LIMIT * 4))

    assert "content-length" not in response.request.headers
    assert_too_large(response)
    assert calls.raw == 0


def test_streamed_json_body_is_cut_off_before_validation(
    limited: tuple[TestClient, ProbeCalls],
) -> None:
    client, calls = limited

    response = client.post(
        "/api/_test/items",
        content=chunks(LIMIT * 4),
        headers={"content-type": "application/json"},
    )

    assert_too_large(response)
    assert calls.items == 0


def test_body_at_the_limit_is_accepted(limited: tuple[TestClient, ProbeCalls]) -> None:
    client, calls = limited

    assert client.post("/api/_test/raw", content=b"x" * LIMIT).json() == LIMIT
    assert client.post("/api/_test/raw", content=chunks(LIMIT)).json() == LIMIT
    assert calls.raw == 2


@pytest.mark.parametrize("value", ["abc", "-1", "1.5", "+5"])
def test_invalid_content_length_is_a_bad_request(
    limited: tuple[TestClient, ProbeCalls], value: str
) -> None:
    client, calls = limited

    response = client.post("/api/_test/raw", headers={"content-length": value})

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "bad_request"
    assert error["requestId"] == response.headers["x-request-id"]
    assert calls.raw == 0


def test_default_limit_is_64_kib(app: FastAPI, probe: ProbeCalls) -> None:
    with TestClient(app) as client:
        assert client.post("/api/_test/raw", content=b"x" * 65536).json() == 65536
        assert_too_large(client.post("/api/_test/raw", content=b"x" * 65537), limit=65536)
