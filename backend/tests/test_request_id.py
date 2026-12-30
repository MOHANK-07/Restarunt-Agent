"""Request IDs on every response and in logs; logs carry no query strings."""

import logging
import re

import pytest
from fastapi.testclient import TestClient

GENERATED = re.compile(r"[0-9a-f]{32}")


def test_generated_when_missing(client: TestClient) -> None:
    first = client.get("/api/health").headers["x-request-id"]
    second = client.get("/api/health").headers["x-request-id"]

    assert GENERATED.fullmatch(first)
    assert GENERATED.fullmatch(second)
    assert first != second


def test_well_formed_incoming_id_is_kept(client: TestClient) -> None:
    incoming = "web-3f2a9c1e.retry:2"

    ok = client.get("/api/ready", headers={"X-Request-ID": incoming})
    missing = client.get("/api/missing", headers={"X-Request-ID": incoming})

    assert ok.headers["x-request-id"] == incoming
    assert missing.headers["x-request-id"] == incoming
    assert missing.json()["error"]["requestId"] == incoming


@pytest.mark.parametrize(
    "incoming",
    ["short", "has spaces in it", "x" * 129, "semi;colon;value", "-leading-dash", "line\tbreak-1"],
)
def test_malformed_incoming_id_is_replaced(client: TestClient, incoming: str) -> None:
    response = client.get("/api/health", headers={"X-Request-ID": incoming})

    assert GENERATED.fullmatch(response.headers["x-request-id"])


def test_request_log_has_id_but_no_query_string(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.request"):
        response = client.get("/api/missing?token=sk-in-query-string")

    [record] = [r for r in caplog.records if r.name == "app.request"]
    message = record.getMessage()
    assert f"request_id={response.headers['x-request-id']}" in message
    assert "path=/api/missing " in message
    assert "status=404" in message
    assert "sk-in-query-string" not in caplog.text


def test_crafted_path_cannot_forge_log_lines(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.request"):
        client.get("/api/x%0Afake%20line")

    [record] = [r for r in caplog.records if r.name == "app.request"]
    assert "\n" not in record.getMessage()
    assert "path=/api/x%0Afake%20line " in record.getMessage()


def test_successful_probes_are_logged_at_debug_and_failures_at_info(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="app.request"):
        client.get("/api/health")
        client.get("/api/ready")
        client.post("/api/health")

    levels = [r.levelno for r in caplog.records if r.name == "app.request"]
    assert levels == [logging.DEBUG, logging.DEBUG, logging.INFO]
