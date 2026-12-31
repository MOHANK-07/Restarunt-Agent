"""Demo sessions: cookie safety, seating, isolation, expiry, reset, limits, cleanup, recovery."""

import hashlib
import sqlite3
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as main_module
from app.database import Database
from app.main import create_app
from app.sessions import SESSION_COOKIE_NAME, SessionLimitReached, SessionService

from .support import FakeClock, SettingsFactory, session_token, visitor

SESSION_FIELDS = {
    "sessionId",
    "tableId",
    "guestCount",
    "createdAt",
    "lastActiveAt",
    "expiresAt",
    "idleTimeoutMinutes",
}


def cookie_attributes(response: Any) -> dict[str, str]:
    [header] = response.headers.get_list("set-cookie")
    name_value, *attributes = (part.strip() for part in header.split(";"))
    name, value = name_value.split("=", 1)
    parsed = {"name": name, "value": value}
    for attribute in attributes:
        key, _, setting = attribute.partition("=")
        parsed[key.lower()] = setting
    return parsed


def query(path: Path, sql: str, *params: object) -> list[tuple]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(sql, params).fetchall()
    connection.close()
    return rows


def write(path: Path, sql: str, *params: object) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(sql, params)
    connection.close()


def ready_idlis(client: TestClient) -> int:
    items = client.get("/api/sessions/current/inventory").json()["items"]
    return next(item["readyPieces"] for item in items if item["foodId"] == "idli")


def use_token(client: TestClient, token: str) -> None:
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, token, domain="testserver.local", path="/api")


def assert_session_error(response: Any, code: str, *, clears_cookie: bool) -> None:
    assert response.status_code == 401
    assert response.json()["error"]["code"] == code
    if clears_cookie:
        cookie = cookie_attributes(response)
        assert cookie["name"] == SESSION_COOKIE_NAME
        assert cookie["max-age"] == "0"
        assert cookie["path"] == "/api"
    else:
        assert "set-cookie" not in response.headers


@pytest.fixture
def limited(make_settings: SettingsFactory, clock: FakeClock) -> Iterator[FastAPI]:
    app = create_app(make_settings(max_active_demo_sessions=3), clock=clock)
    with TestClient(app):
        yield app


# Starting a session and the cookie


def test_start_sets_an_httponly_cookie_and_never_returns_the_token(
    client: TestClient, database_path: Path
) -> None:
    response = client.post("/api/sessions")

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    cookie = cookie_attributes(response)
    token = cookie["value"]
    assert cookie["name"] == SESSION_COOKIE_NAME
    assert len(token) == 43  # 256 random bits, URL-safe base64
    assert {"httponly", "path", "samesite"} <= set(cookie)
    assert cookie["path"] == "/api"
    assert cookie["samesite"].lower() == "lax"
    # Not Secure outside production; a browser-session cookie; host-only.
    assert not {"secure", "max-age", "expires", "domain"} & set(cookie)

    body = response.json()
    assert set(body) == SESSION_FIELDS
    assert token not in response.text
    assert (body["tableId"], body["guestCount"], body["idleTimeoutMinutes"]) == (None, 1, 30)
    assert body["createdAt"] == body["lastActiveAt"] == "2026-12-30T09:00:00Z"
    assert body["expiresAt"] == "2026-12-30T09:30:00Z"

    # Only the SHA-256 hash is stored; the token itself is nowhere in the database files.
    stored = query(database_path, "SELECT token_hash, public_id FROM demo_sessions")
    assert stored == [(hashlib.sha256(token.encode()).hexdigest(), body["sessionId"])]
    for suffix in ("", "-wal"):
        file = database_path.with_name(database_path.name + suffix)
        if file.exists():
            assert token.encode() not in file.read_bytes()


def test_tokens_are_unique_per_session(client: TestClient, app: FastAPI) -> None:
    tokens = set()
    for _ in range(5):
        browser = visitor(app)
        browser.post("/api/sessions")
        tokens.add(session_token(browser))

    assert len(tokens) == 5


def test_production_cookie_is_secure(make_settings: SettingsFactory) -> None:
    app = create_app(make_settings(environment="production"))
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/sessions")
        assert "secure" in cookie_attributes(response)
        assert client.get("/api/sessions/current").status_code == 200


def test_the_token_is_only_accepted_from_the_cookie(client: TestClient, app: FastAPI) -> None:
    owner = visitor(app)
    owner.post("/api/sessions")
    token = session_token(owner)

    assert_session_error(
        client.get("/api/sessions/current", params={SESSION_COOKIE_NAME: token}),
        "session_required",
        clears_cookie=False,
    )
    assert_session_error(
        client.get("/api/sessions/current", headers={"Authorization": f"Bearer {token}"}),
        "session_required",
        clears_cookie=False,
    )


@pytest.mark.parametrize("value", ["short", "x" * 44, "a" * 42 + "!", "%00" * 20, "x" * 3000])
def test_malformed_cookies_are_cleared_not_crashing(client: TestClient, value: str) -> None:
    use_token(client, value)

    response = client.get("/api/sessions/current")

    assert_session_error(response, "session_required", clears_cookie=True)


# Seating


def test_seating_can_be_set_and_changed(client: TestClient) -> None:
    created = client.post("/api/sessions", json={"tableId": "T3", "guestCount": 4}).json()
    assert (created["tableId"], created["guestCount"]) == ("T3", 4)

    for table in ["T1", "T2", "T4", "T5", "T6", "T7"]:
        body = client.patch("/api/sessions/current", json={"tableId": table}).json()
        assert (body["tableId"], body["guestCount"]) == (table, 4)
    for guests in [1, 2, 3, 4]:
        body = client.patch("/api/sessions/current", json={"guestCount": guests}).json()
        assert (body["tableId"], body["guestCount"]) == ("T7", guests)
    body = client.patch("/api/sessions/current", json={"tableId": "T2", "guestCount": 2}).json()
    assert (body["tableId"], body["guestCount"]) == ("T2", 2)
    cleared = client.patch("/api/sessions/current", json={"tableId": None})
    assert cleared.json()["tableId"] is None
    assert cleared.headers["cache-control"] == "no-store"
    assert client.get("/api/sessions/current").json()["sessionId"] == created["sessionId"]


INVALID_SEATING = [
    {"tableId": "T0"},
    {"tableId": "T8"},
    {"tableId": "t3"},
    {"tableId": "3"},
    {"tableId": 3},
    {"tableId": "Table 3"},
    {"guestCount": 0},
    {"guestCount": 5},
    {"guestCount": "2"},
    {"guestCount": 2.0},
    {"guestCount": True},
    {"guestCount": -1},
    {"tableId": "T3", "sessionId": "x"},
    {"tableId": "T3", "token": "x"},
]


@pytest.mark.parametrize("body", INVALID_SEATING)
def test_invalid_seating_is_rejected_on_start(client: TestClient, body: dict[str, Any]) -> None:
    response = client.post("/api/sessions", json=body)

    assert response.status_code == 422
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("body", [*INVALID_SEATING, {}, {"guestCount": None}])
def test_invalid_seating_changes_are_rejected(client: TestClient, body: dict[str, Any]) -> None:
    client.post("/api/sessions", json={"tableId": "T3", "guestCount": 2})

    response = client.patch("/api/sessions/current", json=body)

    assert response.status_code == 422
    current = client.get("/api/sessions/current").json()
    assert (current["tableId"], current["guestCount"]) == ("T3", 2)


# Isolation


def test_two_visitors_at_table_3_are_independent(client: TestClient, app: FastAPI) -> None:
    first, second = visitor(app), visitor(app)
    a = first.post("/api/sessions", json={"tableId": "T3", "guestCount": 2}).json()
    b = second.post("/api/sessions", json={"tableId": "T3", "guestCount": 4}).json()

    assert a["sessionId"] != b["sessionId"]
    assert session_token(first) != session_token(second)

    first.patch("/api/sessions/current", json={"guestCount": 1})
    assert second.get("/api/sessions/current").json()["guestCount"] == 4

    second_token = session_token(second)
    first.post("/api/sessions/reset")
    current = second.get("/api/sessions/current").json()
    assert (current["sessionId"], current["tableId"], current["guestCount"]) == (
        b["sessionId"],
        "T3",
        4,
    )
    assert session_token(second) == second_token


def test_each_session_has_its_own_stock(
    app: FastAPI, client: TestClient, database_path: Path
) -> None:
    first, second = visitor(app), visitor(app)
    first.post("/api/sessions", json={"tableId": "T3"})
    second.post("/api/sessions", json={"tableId": "T3"})
    [(first_id,)] = query(
        database_path,
        "SELECT id FROM demo_sessions WHERE public_id = ?",
        first.get("/api/sessions/current").json()["sessionId"],
    )

    # The kitchen engine will change stock in later phases; simulate that for one session.
    write(
        database_path,
        "UPDATE session_inventory SET ready_pieces = 0 WHERE session_id = ? AND menu_item_id = ?",
        first_id,
        "idli",
    )

    assert ready_idlis(first) == 0
    assert ready_idlis(second) == 5
    first.post("/api/sessions/reset")
    assert ready_idlis(first) == 5


def test_stock_lists_every_dish_for_the_caller(client: TestClient) -> None:
    client.post("/api/sessions")

    response = client.get("/api/sessions/current/inventory")

    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["simulated"] is True
    assert len(body["items"]) == 36
    by_id = {item["foodId"]: item for item in body["items"]}
    # The server clock reading the stock was combined with (this suite serves all day).
    assert body["service"]["timezone"] == "Asia/Kolkata"
    hours = {key: by_id["idli"].pop(key) for key in ("servedNow", "orderableNow", "serviceHours")}
    assert hours["servedNow"] is True and hours["orderableNow"] is True
    assert by_id["idli"] == {
        "foodId": "idli",
        "piecesPerServing": 2,
        "pieceName": {"one": "idli", "many": "idlis"},
        "readyPieces": 5,
        "makeablePieces": 24,
        "batchPieces": 12,
        "batchMinutes": 12,
        "minPrepMinutes": 2,
        "queueDelayMinutes": 5,
        "availability": "available",
    }
    assert by_id["prawn-pepper-fry"]["availability"] == "temporarily_unavailable"
    assert (by_id["medu-vada"]["readyPieces"], by_id["medu-vada"]["makeablePieces"]) == (0, 0)


def test_no_route_takes_a_session_id(client: TestClient, app: FastAPI) -> None:
    owner = visitor(app)
    other = owner.post("/api/sessions").json()["sessionId"]
    client.post("/api/sessions")

    assert client.get(f"/api/sessions/{other}").status_code in {404, 405}
    assert client.get(f"/api/sessions/{other}/inventory").status_code == 404
    assert client.get("/api/sessions/current").json()["sessionId"] != other


# Expiry


def test_sessions_expire_after_the_idle_timeout(
    client: TestClient, clock: FakeClock, database_path: Path
) -> None:
    client.post("/api/sessions")
    clock.advance(minutes=29, seconds=59)
    assert client.get("/api/sessions/current").status_code == 200  # activity extends it
    clock.advance(minutes=29, seconds=59)
    assert client.get("/api/sessions/current").json()["expiresAt"] == "2026-12-30T10:29:58Z"

    clock.advance(minutes=30)
    response = client.get("/api/sessions/current")

    assert_session_error(response, "session_expired", clears_cookie=True)
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(0,)]
    assert query(database_path, "SELECT count(*) FROM session_inventory") == [(0,)]
    after = client.get("/api/sessions/current")
    assert_session_error(after, "session_required", clears_cookie=False)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "/api/sessions/current", {"guestCount": 2}),
        ("POST", "/api/sessions/reset", None),
        ("GET", "/api/sessions/current/inventory", None),
    ],
)
def test_expired_sessions_cannot_be_used_or_reset(
    client: TestClient, clock: FakeClock, method: str, path: str, body: Any
) -> None:
    client.post("/api/sessions")
    clock.advance(minutes=30)

    response = client.request(method, path, json=body)

    assert_session_error(response, "session_expired", clears_cookie=True)


def test_session_routes_require_a_session(client: TestClient) -> None:
    for method, path in [
        ("GET", "/api/sessions/current"),
        ("PATCH", "/api/sessions/current"),
        ("POST", "/api/sessions/reset"),
        ("GET", "/api/sessions/current/inventory"),
    ]:
        body = {"guestCount": 2} if method == "PATCH" else None
        response = client.request(method, path, json=body)
        assert_session_error(response, "session_required", clears_cookie=False)


def test_the_idle_timeout_is_configurable(make_settings: SettingsFactory, clock: FakeClock) -> None:
    app = create_app(make_settings(session_idle_timeout_minutes=5), clock=clock)
    with TestClient(app) as client:
        body = client.post("/api/sessions").json()
        assert (body["idleTimeoutMinutes"], body["expiresAt"]) == (5, "2026-12-30T09:05:00Z")
        clock.advance(minutes=5)
        assert client.get("/api/sessions/current").status_code == 401


# Reset and replacement


def test_reset_issues_a_new_session_with_fresh_stock_and_same_seating(
    client: TestClient, database_path: Path
) -> None:
    before = client.post("/api/sessions", json={"tableId": "T3", "guestCount": 4}).json()
    old_token = session_token(client)
    write(database_path, "UPDATE session_inventory SET ready_pieces = 0")
    assert ready_idlis(client) == 0

    response = client.post("/api/sessions/reset")

    assert response.status_code == 200
    after = response.json()
    new_token = cookie_attributes(response)["value"]
    assert new_token != old_token
    assert after["sessionId"] != before["sessionId"]
    assert (after["tableId"], after["guestCount"]) == ("T3", 4)
    assert ready_idlis(client) == 5
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(1,)]

    use_token(client, old_token)
    assert_session_error(client.get("/api/sessions/current"), "session_expired", clears_cookie=True)


def test_starting_again_ends_the_previous_session(client: TestClient, database_path: Path) -> None:
    client.post("/api/sessions", json={"tableId": "T1"})
    old_token = session_token(client)

    started = client.post("/api/sessions", json={"tableId": "T2"})

    assert started.status_code == 201
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(1,)]
    assert client.get("/api/sessions/current").json()["tableId"] == "T2"
    use_token(client, old_token)
    assert client.get("/api/sessions/current").status_code == 401


# Limits


def test_new_sessions_are_refused_at_the_limit(limited: FastAPI, clock: FakeClock) -> None:
    visitors = [visitor(limited) for _ in range(4)]
    for browser in visitors[:3]:
        assert browser.post("/api/sessions").status_code == 201

    refused = visitors[3].post("/api/sessions")

    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "session_limit_reached"
    assert refused.headers["retry-after"] == "1800"
    assert "set-cookie" not in refused.headers
    clock.advance(minutes=10)
    assert visitors[3].post("/api/sessions").headers["retry-after"] == "1200"


def test_visitors_at_the_limit_can_still_restart_or_reset(limited: FastAPI) -> None:
    visitors = [visitor(limited) for _ in range(3)]
    for browser in visitors:
        browser.post("/api/sessions")

    assert visitors[0].post("/api/sessions").status_code == 201
    assert visitors[1].post("/api/sessions/reset").status_code == 200
    assert visitor(limited).post("/api/sessions").status_code == 503


def test_expired_sessions_free_their_places(
    limited: FastAPI, clock: FakeClock, database_path: Path
) -> None:
    for _ in range(3):
        visitor(limited).post("/api/sessions")
    clock.advance(minutes=30)

    assert visitor(limited).post("/api/sessions").status_code == 201
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(1,)]


def test_the_limit_holds_under_concurrent_requests(
    make_settings: SettingsFactory, clock: FakeClock, database_path: Path
) -> None:
    app = create_app(make_settings(max_active_demo_sessions=5), clock=clock)
    statuses: list[int] = []
    browsers = 20
    barrier = threading.Barrier(browsers)

    def start() -> None:
        browser = visitor(app)
        barrier.wait()
        statuses.append(browser.post("/api/sessions").status_code)

    with TestClient(app):
        threads = [threading.Thread(target=start) for _ in range(browsers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert sorted(statuses) == [201] * 5 + [503] * 15
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(5,)]
    assert query(database_path, "SELECT count(*) FROM session_inventory") == [(5 * 36,)]


def test_the_service_limit_holds_under_concurrent_threads(database_path: Path) -> None:
    database = Database(database_path)
    database.initialize()
    service = SessionService(database, idle_timeout=timedelta(minutes=30), max_active=7)
    outcomes: list[str] = []
    barrier = threading.Barrier(30)

    def start() -> None:
        barrier.wait()
        try:
            service.create(table_id="T3")
            outcomes.append("created")
        except SessionLimitReached:
            outcomes.append("refused")

    threads = [threading.Thread(target=start) for _ in range(30)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    try:
        assert outcomes.count("created") == 7
        assert outcomes.count("refused") == 23
        assert service.active_count() == 7
    finally:
        database.dispose()


# Cleanup and recovery


def test_cleanup_removes_only_expired_sessions_and_their_stock(
    app: FastAPI, client: TestClient, clock: FakeClock, database_path: Path
) -> None:
    old, recent = visitor(app), visitor(app)
    old.post("/api/sessions")
    clock.advance(minutes=20)
    recent.post("/api/sessions")
    clock.advance(minutes=10)

    removed = app.state.sessions.cleanup_expired()

    assert removed == 1
    assert query(database_path, "SELECT count(*) FROM demo_sessions") == [(1,)]
    assert query(database_path, "SELECT count(*) FROM session_inventory") == [(36,)]
    assert recent.get("/api/sessions/current").status_code == 200
    assert app.state.sessions.cleanup_expired() == 0


def test_background_cleanup_runs_without_requests(
    make_settings: SettingsFactory,
    clock: FakeClock,
    database_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "CLEANUP_INTERVAL_SECONDS", 0.05)
    app = create_app(make_settings(), clock=clock)
    with TestClient(app) as client:
        client.post("/api/sessions")
        clock.advance(minutes=31)
        deadline = time.monotonic() + 5
        while query(database_path, "SELECT count(*) FROM demo_sessions") != [(0,)]:
            assert time.monotonic() < deadline, "cleanup did not run"
            time.sleep(0.05)

    assert query(database_path, "SELECT count(*) FROM session_inventory") == [(0,)]


def test_old_cookies_recover_after_the_database_is_lost(
    make_settings: SettingsFactory, database_path: Path
) -> None:
    settings = make_settings()
    with TestClient(create_app(settings)) as client:
        client.post("/api/sessions", json={"tableId": "T3"})
        token = session_token(client)
    for suffix in ("", "-wal", "-shm"):
        database_path.with_name(database_path.name + suffix).unlink(missing_ok=True)

    with TestClient(create_app(settings)) as client:  # e.g. a restart on a fresh disk
        use_token(client, token)
        assert_session_error(
            client.get("/api/sessions/current"), "session_expired", clears_cookie=True
        )
        assert client.post("/api/sessions").status_code == 201
        assert ready_idlis(client) == 5


def test_sessions_are_unavailable_before_startup(make_settings: SettingsFactory) -> None:
    client = TestClient(create_app(make_settings()))  # no `with`: the lifespan never runs

    response = client.post("/api/sessions")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
