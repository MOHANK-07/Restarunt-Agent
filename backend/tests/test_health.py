"""Liveness, readiness (including failures) and the published API surface."""

import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app

from .support import SettingsFactory

READY = {"status": "ready", "checks": {"database": "ok"}}
UNAVAILABLE = {"status": "unavailable", "checks": {"database": "unavailable"}}


def test_health_is_ok(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_when_database_answers(client: TestClient) -> None:
    response = client.get("/api/ready")

    assert response.status_code == 200
    assert response.json() == READY


def test_not_ready_before_startup_has_run(app: FastAPI) -> None:
    client = TestClient(app)  # no `with`: the lifespan never runs

    assert client.get("/api/ready").status_code == 503
    assert client.get("/api/ready").json() == UNAVAILABLE
    assert client.get("/api/health").status_code == 200


def test_not_ready_when_schema_disappears(
    client: TestClient, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with sqlite3.connect(database_path) as connection:
        connection.execute("DROP TABLE app_metadata")
    connection.close()

    response = client.get("/api/ready")

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert "readiness check failed" in caplog.text
    # Liveness does not depend on the database.
    assert client.get("/api/health").status_code == 200


def test_not_ready_when_file_is_not_a_database(
    client: TestClient, app: FastAPI, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app.state.database.dispose()  # drop pooled connections so the next check reopens the file
    database_path.write_bytes(b"this is not an SQLite database" * 100)

    response = client.get("/api/ready")

    assert response.status_code == 503
    assert response.json() == UNAVAILABLE
    assert str(database_path) not in response.text
    assert "DatabaseError" in caplog.text


def test_openapi_lists_only_real_endpoints(client: TestClient) -> None:
    schema = client.get("/api/openapi.json").json()

    assert set(schema["paths"]) == {
        "/api/health",
        "/api/service-hours",
        "/api/ready",
        "/api/menu",
        "/api/sessions",
        "/api/sessions/current",
        "/api/sessions/reset",
        "/api/sessions/current/inventory",
        "/api/cart/quote",
        "/api/assistant/message",
        "/api/assistant/draft",
        "/api/services/request",
        "/api/orders/review",
        "/api/orders/decision",
        "/api/orders/confirm",
        "/api/orders/cancel",
        "/api/orders/{order_id}",
        "/api/orders/reviews/{review_id}",
        "/api/workflow/runs",
        "/api/workflow/runs/{run_id}",
        "/api/workflow/events",
    }
    methods = {path: set(operations) for path, operations in schema["paths"].items()}
    assert methods["/api/assistant/draft"] == {"get", "put"}
    assert methods["/api/orders/reviews/{review_id}"] == {"get"}
    # The workflow history is read-only.
    for path in ("/api/workflow/runs", "/api/workflow/runs/{run_id}", "/api/workflow/events"):
        assert methods[path] == {"get"}
    assert {"ErrorResponse", "HealthResponse", "ReadinessResponse"} <= set(
        schema["components"]["schemas"]
    )
    ready_responses = schema["paths"]["/api/ready"]["get"]["responses"]
    assert {"200", "500", "503"} <= set(ready_responses)
    assert "requestId" in schema["components"]["schemas"]["ErrorBody"]["properties"]


def test_docs_are_served_under_api_by_default(client: TestClient) -> None:
    assert client.get("/api/docs").status_code == 200
    assert client.get("/docs").status_code == 404


def test_docs_can_be_turned_off(make_settings: SettingsFactory) -> None:
    with TestClient(create_app(make_settings(api_docs=False))) as client:
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/openapi.json").status_code == 404
        assert client.get("/api/health").status_code == 200
