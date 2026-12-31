"""Versioned schema: fresh start, upgrades from Phases 1 to 9, restart without data loss."""

import logging
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.database as database_module
from app.config import Settings
from app.database import SCHEMA_VERSION, Database, DatabaseInitError
from app.drafts import DraftOp
from app.main import create_app
from app.orchestration.preferences import PreferenceStore
from app.pricing import CartRequestLine
from app.seed import CATALOG_VERSION

from .support import SettingsFactory, session_token

PHASE_2_TABLES = {
    "app_metadata",
    "menu_items",
    "kitchen_seed",
    "demo_sessions",
    "session_inventory",
}
PHASE_3_TABLES = PHASE_2_TABLES | {"kitchen_commits"}
PHASE_4_TABLES = PHASE_3_TABLES | {"ai_requests", "ai_daily_usage"}
PHASE_6B_TABLES = PHASE_4_TABLES | {"session_preferences"}  # schema 5
PHASE_6_TABLES = PHASE_6B_TABLES | {"order_drafts", "service_requests"}  # schema 6
PHASE_7_TABLES = PHASE_6_TABLES | {"orders", "order_items"}  # schemas 7 to 9
PHASE_7_ADDED = ("order_items", "orders")  # children first
PHASE_6_ADDED = (*PHASE_7_ADDED, "service_requests", "order_drafts", "session_preferences")


def tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        names = {name for (name,) in rows}
    connection.close()
    return names


def query(path: Path, sql: str, *params: object) -> list[tuple]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(sql, params).fetchall()
    connection.close()
    return rows


def write(path: Path, sql: str, *params: object) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(sql, params)
    connection.close()


def make_phase_1_database(path: Path) -> None:
    """The exact file Phase 1 left behind, plus a marker row."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE app_metadata (key VARCHAR(64) NOT NULL, value VARCHAR(255) NOT NULL, "
            "PRIMARY KEY (key))"
        )
        connection.execute("INSERT INTO app_metadata VALUES ('schema_version', '1')")
        connection.execute("INSERT INTO app_metadata VALUES ('marker', 'kept')")
    connection.close()


def test_fresh_start_creates_schema_and_seed(database_path: Path) -> None:
    database = Database(database_path)
    try:
        result = database.initialize()
    finally:
        database.dispose()

    assert result.previous_version is None
    assert result.schema_version == SCHEMA_VERSION == "9"
    assert result.catalog_version == CATALOG_VERSION
    assert result.menu_items == 36
    assert tables(database_path) == PHASE_7_TABLES
    assert query(database_path, "SELECT count(*) FROM menu_items") == [(36,)]
    assert query(database_path, "SELECT count(*) FROM kitchen_seed") == [(36,)]
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(0,)]


def test_upgrade_from_phase_1_keeps_existing_rows(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    make_phase_1_database(database_path)

    with caplog.at_level(logging.INFO), TestClient(create_app(make_settings())) as client:
        assert client.get("/api/ready").status_code == 200
        assert len(client.get("/api/menu").json()["items"]) == 36
        assert client.post("/api/sessions").status_code == 201

    assert tables(database_path) == PHASE_7_TABLES
    assert dict(query(database_path, "SELECT key, value FROM app_metadata")) == {
        "schema_version": "9",
        "marker": "kept",
    }
    assert "Database upgraded from schema version 1 to 9; existing rows kept" in caplog.text


def make_phase_2_database(settings: Settings, path: Path) -> str:
    """A Phase 2 file (schema 2, no kitchen commits) with a session whose stock changed.

    Phases 3, 4 and 6 only added tables, so dropping them gives exactly the Phase 2 shape.
    Returns the session's token.
    """
    with TestClient(create_app(settings)) as client:
        client.post("/api/sessions", json={"tableId": "T2", "guestCount": 3})
        token = session_token(client)
    for table in (*PHASE_6_ADDED, "ai_requests", "ai_daily_usage", "kitchen_commits"):
        write(path, f"DROP TABLE {table}")
    write(path, "UPDATE app_metadata SET value = '2' WHERE key = 'schema_version'")
    write(path, "UPDATE session_inventory SET ready_pieces = 3 WHERE menu_item_id = 'idli'")
    assert tables(path) == PHASE_2_TABLES
    return token


def test_upgrade_from_phase_2_keeps_sessions_and_stock(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings()
    token = make_phase_2_database(settings, database_path)

    app = create_app(settings)
    with caplog.at_level(logging.INFO), TestClient(app) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        current = client.get("/api/sessions/current")
        lines = [CartRequestLine("idli", 3)]
        reviewed = app.state.kitchen.review(token, lines)
        committed = app.state.kitchen.commit(
            token,
            idempotency_key="upgrade-check-0001",
            lines=lines,
            expected_fingerprint=reviewed.fingerprint,
        )

    assert current.status_code == 200
    assert (current.json()["tableId"], current.json()["guestCount"]) == ("T2", 3)
    # The stock changed before the upgrade is what the kitchen used afterwards.
    assert committed.lines[0].from_ready_pieces == 3
    assert tables(database_path) == PHASE_7_TABLES
    assert query(database_path, "SELECT value FROM app_metadata WHERE key = 'schema_version'") == [
        ("9",)
    ]
    assert query(database_path, "SELECT count(*) FROM kitchen_commits") == [(1,)]
    assert "Database upgraded from schema version 2 to 9; existing rows kept" in caplog.text


def test_upgrade_from_phase_3_keeps_sessions_stock_and_commits(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings()
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/sessions", json={"tableId": "T4", "guestCount": 2})
        token = session_token(client)
        lines = [CartRequestLine("idli", 1)]
        reviewed = app.state.kitchen.review(token, lines)
        app.state.kitchen.commit(
            token,
            idempotency_key="phase-3-commit-0001",
            lines=lines,
            expected_fingerprint=reviewed.fingerprint,
        )
    # Phases 4 and 6 only added tables: dropping them gives exactly the Phase 3 shape.
    for table in PHASE_6_ADDED:
        write(database_path, f"DROP TABLE {table}")
    write(database_path, "DROP TABLE ai_requests")
    write(database_path, "DROP TABLE ai_daily_usage")
    write(database_path, "UPDATE app_metadata SET value = '3' WHERE key = 'schema_version'")
    assert tables(database_path) == PHASE_3_TABLES
    stock_before = query(database_path, "SELECT * FROM session_inventory ORDER BY menu_item_id")

    with caplog.at_level(logging.INFO), TestClient(create_app(settings)) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        current = client.get("/api/sessions/current")

    assert current.status_code == 200
    assert (current.json()["tableId"], current.json()["guestCount"]) == ("T4", 2)
    assert tables(database_path) == PHASE_7_TABLES
    assert query(database_path, "SELECT count(*) FROM kitchen_commits") == [(1,)]
    assert query(database_path, "SELECT * FROM session_inventory ORDER BY menu_item_id") == (
        stock_before
    )
    assert query(database_path, "SELECT count(*) FROM ai_requests") == [(0,)]
    assert "Database upgraded from schema version 3 to 9; existing rows kept" in caplog.text


def test_upgrade_from_phase_4_keeps_sessions_and_ai_usage(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings()
    with TestClient(create_app(settings)) as client:
        client.post("/api/sessions", json={"tableId": "T5", "guestCount": 2})
        token = session_token(client)
    write(database_path, "INSERT INTO ai_daily_usage VALUES ('2026-12-30', 3, 10, 5)")
    # Phase 6 only added tables: dropping them gives exactly the Phase 4 shape.
    for table in PHASE_6_ADDED:
        write(database_path, f"DROP TABLE {table}")
    write(database_path, "UPDATE app_metadata SET value = '4' WHERE key = 'schema_version'")
    assert tables(database_path) == PHASE_4_TABLES

    with caplog.at_level(logging.INFO), TestClient(create_app(settings)) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        current = client.get("/api/sessions/current")

    assert current.status_code == 200
    assert tables(database_path) == PHASE_7_TABLES
    assert query(database_path, "SELECT provider_calls FROM ai_daily_usage") == [(3,)]
    assert query(database_path, "SELECT count(*) FROM session_preferences") == [(0,)]
    assert "Database upgraded from schema version 4 to 9; existing rows kept" in caplog.text


def test_upgrade_from_schema_5_keeps_sessions_and_stated_constraints(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings()
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/sessions", json={"tableId": "T6"})
        token = session_token(client)
    # Schema 9 added one column to session_preferences: dropping it gives the schema 5 shape.
    write(database_path, "ALTER TABLE session_preferences DROP COLUMN diets")
    write(
        database_path,
        "INSERT INTO session_preferences SELECT id, '[\"peanut\"]', 1, NULL, NULL, created_at "
        "FROM demo_sessions",
    )
    # Schemas 6 and 7 only added tables: dropping them gives exactly the schema 5 shape.
    for table in PHASE_7_ADDED:
        write(database_path, f"DROP TABLE {table}")
    write(database_path, "DROP TABLE service_requests")
    write(database_path, "DROP TABLE order_drafts")
    write(database_path, "UPDATE app_metadata SET value = '5' WHERE key = 'schema_version'")
    assert tables(database_path) == PHASE_6B_TABLES

    with caplog.at_level(logging.INFO), TestClient(create_app(settings)) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        assert client.get("/api/sessions/current").status_code == 200

    assert tables(database_path) == PHASE_7_TABLES
    assert query(database_path, "SELECT allergies, diets FROM session_preferences") == [
        ('["peanut"]', None)
    ]
    assert "Database upgraded from schema version 5 to 9; existing rows kept" in caplog.text


def test_upgrade_from_schema_6_keeps_drafts_service_requests_and_commits(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings()
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/sessions", json={"tableId": "T2", "guestCount": 2})
        token = session_token(client)
        app.state.drafts.apply(token, [DraftOp("add", "idli")], request_key="schema-6-draft-0001")
        lines = [CartRequestLine("veg-meals", 1)]
        reviewed = app.state.kitchen.review(token, lines)
        app.state.kitchen.commit(
            token,
            idempotency_key="schema-6-commit-0001",
            lines=lines,
            expected_fingerprint=reviewed.fingerprint,
        )
    drafts_before = query(database_path, "SELECT session_id, lines, revision FROM order_drafts")
    # Schema 7 only added two tables: dropping them gives exactly the schema 6 shape.
    for table in PHASE_7_ADDED:
        write(database_path, f"DROP TABLE {table}")
    write(database_path, "UPDATE app_metadata SET value = '6' WHERE key = 'schema_version'")
    assert tables(database_path) == PHASE_6_TABLES

    with caplog.at_level(logging.INFO), TestClient(create_app(settings)) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        assert client.get("/api/sessions/current").status_code == 200

    assert tables(database_path) == PHASE_7_TABLES
    assert query(database_path, "SELECT session_id, lines, revision FROM order_drafts") == (
        drafts_before
    )
    assert query(database_path, "SELECT count(*) FROM kitchen_commits") == [(1,)]
    assert query(database_path, "SELECT count(*) FROM orders") == [(0,)]
    assert "Database upgraded from schema version 6 to 9; existing rows kept" in caplog.text


def columns(path: Path, table: str) -> list[str]:
    return [row[1] for row in query(path, f"PRAGMA table_info({table})")]


def test_upgrade_from_schema_7_adds_special_instructions_and_keeps_orders(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings()
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/sessions", json={"tableId": "T2", "guestCount": 2})
        token = session_token(client)
        app.state.drafts.apply(
            token, [DraftOp("add", "veg-meals")], request_key="schema-7-draft-01"
        )
        review = app.state.orders.start(token, request_key="schema-7-review-01").review
        app.state.orders.confirm(
            token, review["review_id"], version=1, idempotency_key="schema-7-confirm-01"
        )
        app.state.drafts.apply(token, [DraftOp("add", "idli")], request_key="schema-7-draft-02")
    orders_before = query(database_path, "SELECT public_id, total_paise FROM orders")
    # Schema 8 only added one column to two tables: dropping them gives the schema 7 shape.
    for table in ("orders", "order_drafts"):
        write(database_path, f"ALTER TABLE {table} DROP COLUMN special_instructions")
    write(database_path, "UPDATE app_metadata SET value = '7' WHERE key = 'schema_version'")
    assert "special_instructions" not in columns(database_path, "orders")

    with caplog.at_level(logging.INFO), TestClient(create_app(settings)) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        draft = client.get("/api/assistant/draft").json()

    assert tables(database_path) == PHASE_7_TABLES
    for table in ("orders", "order_drafts"):
        assert "special_instructions" in columns(database_path, table)
    assert query(database_path, "SELECT public_id, total_paise FROM orders") == orders_before
    assert query(database_path, "SELECT special_instructions FROM orders") == [("",)]
    assert (draft["specialInstructions"], [line["foodId"] for line in draft["lines"]]) == (
        "",
        ["idli"],
    )
    assert "Database upgraded from schema version 7 to 9; existing rows kept" in caplog.text


def test_upgrade_from_schema_8_adds_diets_and_keeps_stated_constraints(
    make_settings: SettingsFactory, database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings()
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/sessions", json={"tableId": "T3"})
        token = session_token(client)
    write(database_path, "ALTER TABLE session_preferences DROP COLUMN diets")
    write(
        database_path,
        "INSERT INTO session_preferences SELECT id, '[\"milk\"]', 1, 'veg', NULL, created_at "
        "FROM demo_sessions",
    )
    write(database_path, "UPDATE app_metadata SET value = '8' WHERE key = 'schema_version'")
    assert "diets" not in columns(database_path, "session_preferences")

    app = create_app(settings)
    with caplog.at_level(logging.INFO), TestClient(app) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        assert client.get("/api/sessions/current").status_code == 200
        _, stored = PreferenceStore(app.state.sessions).load(token)

    assert "diets" in columns(database_path, "session_preferences")
    assert query(database_path, "SELECT allergies, food_type, diets FROM session_preferences") == [
        ('["milk"]', "veg", None)
    ]
    assert stored is not None and stored["allergies"] == ["milk"] and stored["diets"] == []
    assert "Database upgraded from schema version 8 to 9; existing rows kept" in caplog.text


def test_a_failed_phase_2_upgrade_leaves_the_file_unchanged(
    make_settings: SettingsFactory, database_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_phase_2_database(make_settings(), database_path)

    def broken_seed(connection: object) -> int:
        raise RuntimeError("seed failed halfway")

    monkeypatch.setattr(database_module, "_sync_seed", broken_seed)
    with pytest.raises(RuntimeError), TestClient(create_app(make_settings())):
        pass

    assert tables(database_path) == PHASE_2_TABLES
    assert query(database_path, "SELECT value FROM app_metadata WHERE key = 'schema_version'") == [
        ("2",)
    ]
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(1,)]


def test_failed_upgrade_leaves_the_file_unchanged(
    make_settings: SettingsFactory, database_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_phase_1_database(database_path)

    def broken_seed(connection: object) -> int:
        raise RuntimeError("seed failed halfway")

    monkeypatch.setattr(database_module, "_sync_seed", broken_seed)

    with pytest.raises(RuntimeError), TestClient(create_app(make_settings())):
        pass

    # One transaction: no new tables, version still 1.
    assert tables(database_path) == {"app_metadata"}
    assert dict(query(database_path, "SELECT key, value FROM app_metadata")) == {
        "schema_version": "1",
        "marker": "kept",
    }


@pytest.mark.parametrize("version", ["10", "99", "two"])
def test_unknown_or_newer_versions_are_refused_untouched(
    make_settings: SettingsFactory, database_path: Path, version: str
) -> None:
    make_phase_1_database(database_path)
    write(database_path, "UPDATE app_metadata SET value = ? WHERE key = 'schema_version'", version)

    refused = pytest.raises(DatabaseInitError, match="cannot be used or upgraded")
    with refused, TestClient(create_app(make_settings())):
        pass

    assert tables(database_path) == {"app_metadata"}


def test_restart_keeps_sessions_stock_and_seating(
    make_settings: SettingsFactory, database_path: Path
) -> None:
    settings = make_settings()
    with TestClient(create_app(settings)) as client:
        client.post("/api/sessions", json={"tableId": "T5", "guestCount": 3})
        token = session_token(client)
        session_id = client.get("/api/sessions/current").json()["sessionId"]
    # Stock that changed during the session must survive a restart.
    write(database_path, "UPDATE session_inventory SET ready_pieces = 1 WHERE menu_item_id='idli'")

    with TestClient(create_app(settings)) as client:
        client.cookies.set("baratie_session", token, domain="testserver.local", path="/api")
        current = client.get("/api/sessions/current")
        stock = client.get("/api/sessions/current/inventory").json()["items"]

    assert current.status_code == 200
    assert current.json()["sessionId"] == session_id
    assert (current.json()["tableId"], current.json()["guestCount"]) == ("T5", 3)
    assert next(item for item in stock if item["foodId"] == "idli")["readyPieces"] == 1
    assert query(database_path, "SELECT count(*) FROM menu_items") == [(36,)]


def test_restart_restores_a_tampered_catalog(database_path: Path) -> None:
    database = Database(database_path)
    try:
        database.initialize()
        write(database_path, "UPDATE menu_items SET price_paise = 1 WHERE id = 'idli'")
        write(database_path, "UPDATE menu_items SET position = 99 WHERE id = 'tea'")
        write(
            database_path,
            "INSERT INTO menu_items SELECT 'stray', 100, name, description, price_paise, "
            "category, food_type, image, thumbnail, preparation_minutes, serving_unit, "
            "pieces_per_serving, piece_name_one, piece_name_many, is_best_seller, "
            "is_available, tags, spice_level FROM menu_items WHERE id = 'idli'",
        )
        database.initialize()
    finally:
        database.dispose()

    assert query(database_path, "SELECT price_paise FROM menu_items WHERE id = 'idli'") == [(3000,)]
    assert query(database_path, "SELECT count(*) FROM menu_items") == [(36,)]
    positions = [row[0] for row in query(database_path, "SELECT position FROM menu_items")]
    assert sorted(positions) == list(range(36))


def test_restart_gives_existing_sessions_rows_for_missing_dishes(
    make_settings: SettingsFactory, database_path: Path
) -> None:
    settings = make_settings()
    with TestClient(create_app(settings)) as client:
        client.post("/api/sessions")
    write(database_path, "DELETE FROM session_inventory WHERE menu_item_id = 'tea'")

    with TestClient(create_app(settings)):
        pass

    assert query(database_path, "SELECT count(*) FROM session_inventory") == [(36,)]


def test_concurrent_first_starts_create_one_schema(database_path: Path) -> None:
    databases = [Database(database_path) for _ in range(4)]
    errors: list[BaseException] = []
    barrier = threading.Barrier(len(databases))

    def start(database: Database) -> None:
        barrier.wait()
        try:
            database.initialize()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=start, args=(database,)) for database in databases]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for database in databases:
        database.dispose()

    assert errors == []
    assert query(database_path, "SELECT count(*) FROM menu_items") == [(36,)]


def test_negative_stock_is_refused_by_the_database(database_path: Path) -> None:
    database = Database(database_path)
    database.initialize()
    database.dispose()
    write(
        database_path,
        "INSERT INTO demo_sessions (public_id, token_hash, table_id, guest_count, created_at, "
        "last_seen_at) VALUES ('p', 'h', NULL, 1, '2026-01-01', '2026-01-01')",
    )
    write(
        database_path,
        "INSERT INTO session_inventory SELECT 1, menu_item_id, ready_pieces, makeable_pieces, "
        "queue_delay_minutes, availability FROM kitchen_seed",
    )

    for column in ("ready_pieces", "makeable_pieces", "queue_delay_minutes"):
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            write(database_path, f"UPDATE session_inventory SET {column} = -1")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        write(database_path, "UPDATE demo_sessions SET table_id = 'T8'")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        write(database_path, "UPDATE demo_sessions SET guest_count = 5")


def test_readiness_notices_a_deleted_database_file(client: TestClient, database_path: Path) -> None:
    assert client.get("/api/ready").status_code == 200

    for suffix in ("", "-wal", "-shm"):
        database_path.with_name(database_path.name + suffix).unlink(missing_ok=True)

    response = client.get("/api/ready")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "unavailable"}
