"""Logs keep request IDs and safe diagnostics but never exception text, SQL values or tokens."""

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.__main__ import build_log_config
from app.database import Database
from app.middleware import RequestContextMiddleware
from app.redaction import (
    REDACTED_TRACEBACK_HEADER,
    SafeFormatter,
    SafeMessageError,
    describe_exception,
    safe_traceback,
)
from app.sessions import hash_token

from .support import SECRET, ProbeCalls, session_token

OTHER_SECRET = "pw-another-synthetic-secret-42"


def raise_chain() -> None:
    try:
        raise KeyError(f"lookup of {OTHER_SECRET} failed")
    except KeyError as exc:
        raise ValueError(f"token={SECRET}") from exc


def make_record(exc: BaseException, message: str = "request_id=abc123 failed") -> logging.LogRecord:
    return logging.LogRecord(
        "app.request", logging.ERROR, __file__, 1, message, None, (type(exc), exc, None)
    )


def production_formatter() -> SafeFormatter:
    options = build_log_config("info")["formatters"]["default"]
    return SafeFormatter(fmt=options["fmt"], use_colors=False)


def test_traceback_keeps_frames_and_types_but_drops_messages() -> None:
    with pytest.raises(ValueError) as raised:
        raise_chain()

    rendered = safe_traceback(raised.value)

    assert SECRET not in rendered
    assert OTHER_SECRET not in rendered
    assert rendered.count(REDACTED_TRACEBACK_HEADER) == 2  # cause, then the raised error
    assert "During handling of the above exception" in rendered
    assert "in raise_chain" in rendered
    assert "test_redaction.py" in rendered
    assert rendered.splitlines()[-1] == "ValueError"
    assert "KeyError" in rendered


def test_safe_attributes_are_described() -> None:
    os_error = FileExistsError(17, f"File exists: /srv/{SECRET}")
    sqlite_error = sqlite3.connect(":memory:")
    try:
        sqlite_error.execute(f"SELECT * FROM {OTHER_SECRET.replace('-', '_')}")
    except sqlite3.OperationalError as exc:
        sqlite_description = describe_exception(exc)
    finally:
        sqlite_error.close()

    assert describe_exception(os_error) == "FileExistsError [errno=EEXIST]"
    assert sqlite_description == "sqlite3.OperationalError [sqlite_error=SQLITE_ERROR]"
    # App errors written with fixed text keep their message.
    assert describe_exception(SafeMessageError("schema version is too new")) == (
        "app.redaction.SafeMessageError: schema version is too new"
    )


def test_sql_parameters_never_reach_exception_text_or_logs(database_path: Path) -> None:
    database = Database(database_path)
    database.initialize()
    try:
        with pytest.raises(OperationalError) as raised, database.write() as db:
            db.execute(text("INSERT INTO no_such_table VALUES (:value)"), {"value": SECRET})
    finally:
        database.dispose()

    # Defence in depth: the engine hides parameters, and the formatter drops messages.
    assert SECRET not in str(raised.value)
    formatted = production_formatter().format(make_record(raised.value))
    assert SECRET not in formatted
    assert "no_such_table" not in formatted  # the SQL text is not logged either
    assert "sqlalchemy.exc.OperationalError [sqlalchemy_code=e3q8]" in formatted
    assert "sqlite3.OperationalError [sqlite_error=SQLITE_ERROR]" in formatted


def test_formatter_ignores_an_unredacted_traceback_cached_by_another_handler() -> None:
    with pytest.raises(ValueError) as raised:
        raise_chain()
    record = make_record(raised.value)
    plain = logging.Formatter().format(record)  # caches record.exc_text with the raw message
    assert SECRET in plain

    formatted = production_formatter().format(record)

    assert SECRET not in formatted
    assert OTHER_SECRET not in formatted
    assert "request_id=abc123 failed" in formatted
    assert REDACTED_TRACEBACK_HEADER in formatted


def test_unhandled_sql_error_is_logged_without_values_tokens_or_sql(
    client: TestClient, probe: ProbeCalls, caplog: pytest.LogCaptureFixture
) -> None:
    client.post("/api/sessions")
    token = session_token(client)

    with caplog.at_level(logging.DEBUG):
        response = client.get("/api/_test/sql-boom", headers={"X-Request-ID": "qa-redaction-01"})
    formatted = "\n".join(production_formatter().format(record) for record in caplog.records)

    assert response.status_code == 500
    assert response.json()["error"] == {
        "code": "internal_error",
        "message": "An unexpected error occurred.",
        "requestId": "qa-redaction-01",
    }
    for text_out in (response.text, caplog.text, formatted):
        assert SECRET not in text_out
        assert token not in text_out
        assert hash_token(token) not in text_out
        assert "no_such_table" not in text_out
    assert "Unhandled error request_id=qa-redaction-01 method=GET path=/api/_test/sql-boom" in (
        caplog.text
    )
    assert "sqlalchemy.exc.OperationalError [sqlalchemy_code=e3q8]" in caplog.text
    assert "in sql_boom" in caplog.text


def test_session_tokens_never_appear_in_logs(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        client.post("/api/sessions", json={"tableId": "T3"})
        first = session_token(client)
        client.get("/api/sessions/current")
        client.patch("/api/sessions/current", json={"guestCount": 3})
        client.get("/api/sessions/current/inventory")
        client.post("/api/sessions/reset")
        second = session_token(client)
        client.cookies.clear()
        client.cookies.set("baratie_session", first, domain="testserver.local", path="/api")
        client.get("/api/sessions/current")  # the old, reset token

    assert caplog.records
    for token in (first, second):
        assert token not in caplog.text
        assert hash_token(token) not in caplog.text


def test_lifespan_failure_messages_are_redacted() -> None:
    sent: list[dict[str, Any]] = []

    async def failing_lifespan(scope: Any, receive: Any, send: Any) -> None:
        await receive()
        try:
            raise RuntimeError(f"could not open {SECRET}")
        except RuntimeError:
            await send({"type": "lifespan.startup.failed", "message": f"Traceback... {SECRET}"})

    async def receive() -> dict[str, str]:
        return {"type": "lifespan.startup"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(RequestContextMiddleware(failing_lifespan)({"type": "lifespan"}, receive, send))

    [message] = sent
    assert message["type"] == "lifespan.startup.failed"
    assert SECRET not in message["message"]
    assert message["message"].startswith("Application lifespan failed.")
    assert "in failing_lifespan" in message["message"]
    assert message["message"].rstrip().endswith("RuntimeError")
