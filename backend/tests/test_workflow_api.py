"""/api/workflow: the caller's recorded runs, replay and the live event stream.

The real app on a temporary database with explicit settings (no ``backend/.env``).
Most tests seed runs through the app's own ``WorkflowHistory``
(``app.state.workflow_history``) for a session's public ID, so the routes are
tested apart from the workflows that record (``test_workflow_recording.py``,
``test_workflow_orders.py``); the replay test uses a real review and confirmation.
Live streams are driven through ASGI directly on one event loop, so each event is
read as it is sent, before the run finishes. No model, no network.
"""

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.workflow as workflow_api
import app.main as main_module
from app.config import Settings
from app.main import create_app
from app.observability.history import RunRecorder, WorkflowHistory
from app.schemas import WorkflowRunResponse, WorkflowRunsResponse
from app.sessions import SESSION_COOKIE_NAME

from .support import FakeClock, visitor
from .workflow_support import TIMEOUT, Stream, Visitor, drive, history_of, join, running

TURN_ID = "a" * 32
CUSTOMER_TEXT = "I'm allergic to peanuts, call me on 555-123-4567"
SECRET = "sk-live-abcdefghijklmnopqrstuvwxyz"

AppFactory = Callable[..., FastAPI]


@pytest.fixture
def make_app(tmp_path: Path, clock: FakeClock) -> AppFactory:
    def factory(**overrides: Any) -> FastAPI:
        settings = Settings(
            _env_file=None,
            database_path=tmp_path / "data" / "baratie.sqlite3",
            **overrides,
        )
        assert settings.database_path.resolve().is_relative_to(tmp_path.resolve())
        return create_app(settings, clock=clock)

    return factory


@pytest.fixture
def client(make_app: AppFactory) -> Iterator[TestClient]:
    with TestClient(make_app()) as test_client:
        yield test_client


def start(client: TestClient) -> str:
    """A new session for ``client``; returns its public ID."""
    response = client.post("/api/sessions", json={"tableId": "T3"})
    assert response.status_code == 201
    return response.json()["sessionId"]


def seed(
    history: WorkflowHistory,
    public_id: str,
    *,
    kind: str = "assistant_turn",
    trigger: str = "message",
    finish: bool = True,
    **correlation: Any,
) -> RunRecorder:
    run = history.begin(public_id, kind, trigger=trigger, **correlation)
    assert isinstance(run, RunRecorder)
    run.step_started("supervisor", "node")
    run.step_completed("supervisor", "node", "completed", 3, "route: rules")
    if finish:
        run.finish("completed", outcome="completed")
    return run


def error_code(response: Any) -> str:
    return response.json()["error"]["code"]


# --- Authentication and errors ---------------------------------------------------------------


def test_every_route_needs_the_callers_session(client: TestClient) -> None:
    run_id = "b" * 32
    for path in ("/api/workflow/runs", f"/api/workflow/runs/{run_id}", "/api/workflow/events"):
        response = client.get(path)
        assert (response.status_code, error_code(response)) == (401, "session_required"), path
        assert response.headers["content-type"].startswith("application/json")

    client.cookies.set(SESSION_COOKIE_NAME, "not-a-token", path="/api")
    malformed = client.get("/api/workflow/runs")
    assert (malformed.status_code, error_code(malformed)) == (401, "session_required")
    assert "baratie_session=" in malformed.headers["set-cookie"]  # cleared


def test_an_expired_session_reads_nothing_and_reading_does_not_extend_it(
    client: TestClient, clock: FakeClock
) -> None:
    start(client)
    clock.advance(minutes=20)
    for _ in range(3):
        assert client.get("/api/workflow/runs").status_code == 200
    clock.advance(minutes=11)  # 31 minutes after the last real activity

    response = client.get("/api/workflow/runs")
    assert (response.status_code, error_code(response)) == (401, "session_expired")


def test_errors_for_unknown_runs_bad_cursors_methods_and_no_history(client: TestClient) -> None:
    start(client)
    for run_id in ("c" * 32, "not-a-run", "C" * 32, "a" * 33):
        response = client.get(f"/api/workflow/runs/{run_id}")
        assert (response.status_code, error_code(response)) == (404, "workflow_run_not_found")
    bad = client.get("/api/workflow/events", params={"after": "nope"})
    assert (bad.status_code, error_code(bad)) == (422, "validation_error")
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)("/api/workflow/runs").status_code == 405

    app = client.app
    history = app.state.workflow_history
    app.state.workflow_history = None
    try:
        unavailable = client.get("/api/workflow/runs")
        assert (unavailable.status_code, error_code(unavailable)) == (503, "service_unavailable")
    finally:
        app.state.workflow_history = history


# --- List and replay ---------------------------------------------------------------------------


def test_runs_and_replay_are_the_callers_only(client: TestClient) -> None:
    app = client.app
    history = history_of(app)
    mine = start(client)
    other = visitor(app)
    theirs = start(other)
    first = seed(history, mine, turn_id=TURN_ID)
    running = seed(history, mine, finish=False)
    foreign = seed(history, theirs)

    listed = client.get("/api/workflow/runs")
    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "no-store"
    body = WorkflowRunsResponse.model_validate(listed.json())
    assert body.source == "recorded"
    assert body.session_id == mine
    assert [r.run_id for r in body.runs] == [first.run_id, running.run_id]
    assert [r.status for r in body.runs] == ["completed", "running"]
    assert body.runs[0].correlation.turn_id == TURN_ID
    assert body.totals.runs == 2
    assert body.totals.tokens.input is None  # no provider call reported tokens
    assert body.evicted is False
    assert body.limits.runs_per_session == 30
    assert body.limits.streams_per_session == 2

    detail = client.get(f"/api/workflow/runs/{first.run_id}")
    assert detail.status_code == 200
    replay = WorkflowRunResponse.model_validate(detail.json())
    assert [event.type for event in replay.events] == [
        "run_started",
        "step_started",
        "step_completed",
        "run_completed",
    ]
    assert [event.seq for event in replay.events] == sorted(e.seq for e in replay.events)

    hidden = client.get(f"/api/workflow/runs/{foreign.run_id}")
    assert (hidden.status_code, error_code(hidden)) == (404, "workflow_run_not_found")
    assert [r["runId"] for r in other.get("/api/workflow/runs").json()["runs"]] == [foreign.run_id]


def test_served_history_holds_no_customer_text_or_secrets(client: TestClient) -> None:
    history = history_of(client.app)
    public_id = start(client)
    run = history.begin(public_id, "assistant_turn", trigger="message")
    run.describe(intent=CUSTOMER_TEXT, intents=[SECRET])
    run.step_completed("knowledge", "tool", "failed", 9, SECRET)
    run.step_completed("supervisor", "node", "completed", 2, CUSTOMER_TEXT)
    run.finish("completed", error=CUSTOMER_TEXT)

    served = (
        client.get("/api/workflow/runs").text + client.get(f"/api/workflow/runs/{run.run_id}").text
    )
    for forbidden in (CUSTOMER_TEXT, "peanuts", "555-123", SECRET, "sk-live"):
        assert forbidden not in served


def test_replay_after_confirmation_changes_nothing(client: TestClient, tmp_path: Path) -> None:
    """The real review, confirmation and retried confirmation, then reads only."""
    start(client)
    reviewed = client.post(
        "/api/orders/review",
        json={"requestKey": "workflow-review-0001", "items": [{"foodId": "veg-meals",
                                                                 "quantity": 1}]},
    )  # fmt: skip
    assert reviewed.status_code == 201, reviewed.text
    review = reviewed.json()["review"]
    confirm = {"reviewId": review["reviewId"], "version": review["version"],
               "idempotencyKey": "workflow-confirm-0001"}  # fmt: skip
    placed = client.post("/api/orders/confirm", json=confirm)
    assert placed.status_code == 201, placed.text
    order_id = placed.json()["order"]["orderId"]
    retried = client.post("/api/orders/confirm", json=confirm)
    assert (retried.status_code, retried.json()["replayed"]) == (200, True)

    database = tmp_path / "data" / "baratie.sqlite3"
    with sqlite3.connect(database) as connection:
        before = list(connection.iterdump())
    connection.close()
    for _ in range(3):
        runs = client.get("/api/workflow/runs").json()["runs"]
        for summary in runs:
            assert client.get(f"/api/workflow/runs/{summary['runId']}").status_code == 200
        selected = client.get("/api/workflow/runs", params={"orderId": order_id}).json()["runs"]
    with sqlite3.connect(database) as connection:
        after = list(connection.iterdump())
    connection.close()

    assert after == before  # reading the history writes nothing, not even session activity
    assert [(r["kind"], r["replayed"]) for r in runs] == [
        ("order_review", False),
        ("order_confirm", False),
        ("order_confirm", True),
    ]
    assert runs[2]["replayOf"] == runs[1]["runId"]
    assert runs[1]["correlation"]["orderId"] == runs[2]["correlation"]["orderId"] == order_id
    assert {r["correlation"]["reviewId"] for r in runs} == {review["reviewId"]}
    assert selected == runs  # the order selects every run of its review
    lookup = client.get(f"/api/orders/reviews/{review['reviewId']}").json()
    assert (lookup["state"], lookup["order"]["orderId"]) == ("confirmed", order_id)


# --- Live stream -------------------------------------------------------------------------------


def test_the_stream_sends_each_event_as_it_is_recorded(make_app: AppFactory) -> None:
    app = make_app()

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            history = history_of(app)
            stream = await Stream(app, guest.token).open()
            assert stream.status == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
            assert stream.headers["cache-control"] == "no-store"
            ready = await stream.next()
            assert ready.event == "ready" and ready.id == ready.data["cursor"]
            assert ready.data["sessionId"] == guest.public_id
            assert b"retry: 2000\n" in stream.raw

            run = history.begin(guest.public_id, "assistant_turn", trigger="message")
            started = await stream.next()
            assert started.event == "run_started"
            assert started.data["run"]["status"] == "running"
            # Workflows record from worker threads.
            await asyncio.to_thread(run.step_started, "knowledge", "tool")
            assert (await stream.next()).event == "step_started"
            listed = (await guest.http.get("/api/workflow/runs")).json()
            assert listed["runs"][0]["status"] == "running"  # still running, already streamed

            await asyncio.to_thread(run.step_completed, "knowledge", "tool", "completed", 8)
            run.finish("completed", outcome="completed")
            step, done = await stream.events(2)
            assert step.data["step"]["node"] == "knowledge"
            assert done.event == "run_completed"
            assert done.data["run"]["status"] == "completed"
            seqs = [int(frame.id.split("-")[1]) for frame in (started, step, done)]
            assert seqs == sorted(seqs)
            await stream.disconnect()
            assert history.stats()["streams"] == 0

    drive(scenario())


def test_reconnecting_with_last_event_id_misses_and_repeats_nothing(
    make_app: AppFactory,
) -> None:
    app = make_app()

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            history = history_of(app)
            first = await Stream(app, guest.token).open()
            await first.next()  # ready
            work = history.begin(guest.public_id, "assistant_turn", trigger="message")
            seen = await first.next()
            await first.disconnect()

            work.step_completed("menu", "tool", "completed", 4)  # while disconnected
            work.finish("completed")
            again = await Stream(app, guest.token, headers={"Last-Event-ID": seen.id}).open()
            ready = await again.next()
            assert ready.data["cursor"] == seen.id
            missed = await again.events(2)
            assert [f.event for f in missed] == ["step_completed", "run_completed"]
            await again.disconnect()

            # `after` from the list continues from there; Last-Event-ID wins over it.
            cursor = (await guest.http.get("/api/workflow/runs")).json()["cursor"]
            later = await Stream(app, guest.token, query=f"after={cursor}").open()
            await later.next()  # ready
            newer = seed(history, guest.public_id)
            frames = await later.events(4)
            assert {f.data["runId"] for f in frames} == {newer.run_id}
            await later.disconnect()
            both = await Stream(
                app, guest.token, query=f"after={cursor}", headers={"Last-Event-ID": seen.id}
            ).open()
            await both.next()  # ready
            assert (await both.next()).data["runId"] == work.run_id
            await both.disconnect()

    drive(scenario())


def test_unknown_or_foreign_cursors_reset_the_view(make_app: AppFactory) -> None:
    app = make_app()

    async def scenario() -> None:
        async with running(app) as visitors:
            mine, theirs = await join(app, visitors), await join(app, visitors)
            history = history_of(app)
            held = seed(history, mine.public_id)
            seed(history, theirs.public_id)
            foreign = (await theirs.http.get("/api/workflow/runs")).json()["cursor"]
            for headers in ({"Last-Event-ID": foreign}, {"Last-Event-ID": "garbage"},
                            {"Last-Event-ID": "0badc0de-1"}):  # fmt: skip
                stream = await Stream(app, mine.token, headers=headers).open()
                ready, reset = await stream.events(2)
                assert ready.data["cursor"].endswith("-0")
                assert (reset.event, reset.data["reason"]) == ("reset", "unknown_cursor")
                assert reset.id is None
                replayed = await stream.events(4)  # everything held, only this session's
                assert {f.data["runId"] for f in replayed} == {held.run_id}
                await stream.disconnect()

            # A session's stream never carries another session's events.
            cursor = (await mine.http.get("/api/workflow/runs")).json()["cursor"]
            stream = await Stream(app, mine.token, query=f"after={cursor}").open()
            await stream.next()  # ready
            seed(history, theirs.public_id)
            own = seed(history, mine.public_id)
            assert (await stream.next()).data["runId"] == own.run_id
            await stream.disconnect()

    drive(scenario())


def test_events_dropped_before_they_were_sent_reset_the_view(make_app: AppFactory) -> None:
    app = make_app(workflow_history_runs=2)

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            history = history_of(app)
            stream = await Stream(app, guest.token).open()
            await stream.next()  # ready
            seed(history, guest.public_id)
            last = (await stream.events(4))[-1]
            # Three runs in a row, before the stream can send any: the first is dropped.
            dropped = seed(history, guest.public_id)
            kept = [seed(history, guest.public_id).run_id for _ in range(2)]

            reset = await stream.next()
            assert (reset.event, reset.data["reason"]) == ("reset", "evicted")
            rebuilt = await stream.events(8)
            assert [f.data["runId"] for f in rebuilt[::4]] == kept
            assert dropped.run_id not in {f.data["runId"] for f in rebuilt}
            await stream.disconnect()

            # A reconnect from before the gap is reset the same way.
            again = await Stream(app, guest.token, headers={"Last-Event-ID": last.id}).open()
            _, reset = await again.events(2)
            assert reset.data["reason"] == "evicted"
            await again.disconnect()
            listed = (await guest.http.get("/api/workflow/runs")).json()
            assert listed["evicted"] is True
            assert [r["runId"] for r in listed["runs"]] == kept

    drive(scenario())


def test_a_disconnect_ends_the_stream_at_once(make_app: AppFactory) -> None:
    app = make_app()

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            history = history_of(app)
            stream = await Stream(app, guest.token).open()
            await stream.next()
            assert history.stats()["streams"] == 1
            # Idle, with the heartbeat 15 s away: the disconnect alone ends it.
            await asyncio.wait_for(stream.disconnect(), 1.0)
            assert history.stats()["streams"] == 0
            counters = history.metrics.snapshot()["counters"]
            assert counters["streams_closed"] == {"disconnected": 1}

            # A client that leaves before reading anything releases its slot too.
            early = Stream(app, guest.token)
            early._gone.set()
            await asyncio.wait_for(app(early._scope, early._receive, early._send), TIMEOUT)
            assert history.stats()["streams"] == 0

    drive(scenario())


def test_stream_limits_per_session_and_overall(make_app: AppFactory) -> None:
    app = make_app(max_workflow_streams=3)

    async def scenario() -> None:
        async with running(app) as visitors:
            mine, theirs = await join(app, visitors), await join(app, visitors)
            open_streams = [await Stream(app, mine.token).open() for _ in range(2)]
            third = await Stream(app, mine.token).open()
            assert third.status == 429
            body = await third.json()
            assert body["error"]["code"] == "workflow_stream_limit"
            assert third.headers["retry-after"] == "5"

            open_streams.append(await Stream(app, theirs.token).open())
            full = await Stream(app, theirs.token).open()
            assert full.status == 503
            assert (await full.json())["error"]["code"] == "workflow_stream_busy"

            await open_streams.pop(0).disconnect()
            again = await Stream(app, theirs.token).open()
            assert again.status == 200
            for stream in [*open_streams, again]:
                await stream.disconnect()
            assert history_of(app).stats()["streams"] == 0

    drive(scenario())


def test_a_stream_ends_after_its_time_and_says_so(make_app: AppFactory) -> None:
    app = make_app()

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            # The setting's minimum is 5 s; a shorter value keeps the test fast.
            app.state.settings = app.state.settings.model_copy(
                update={"workflow_stream_seconds": 1}
            )
            stream = await Stream(app, guest.token).open()
            ready = await stream.next()
            assert ready.data["streamSeconds"] == 1
            end = await stream.next()
            assert (end.event, end.data["reason"]) == ("end", "timeout")
            await stream.ended()
            assert history_of(app).stats()["streams"] == 0

    drive(scenario())


def test_an_open_stream_does_not_keep_an_idle_session_alive(
    make_app: AppFactory, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflow_api, "HEARTBEAT_SECONDS", 0.05)
    app = make_app()

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            stream = await Stream(app, guest.token).open()
            await stream.next()  # ready
            clock.advance(minutes=20)
            await asyncio.sleep(0.3)  # several heartbeats, each checking the session
            assert b": keep-alive" in stream.raw
            clock.advance(minutes=11)
            end = await stream.next()
            assert (end.event, end.data["reason"]) == ("end", "session_ended")
            await stream.ended()
            expired = await guest.http.get("/api/workflow/runs")
            assert (expired.status_code, error_code(expired)) == (401, "session_expired")

    drive(scenario())


def test_reset_and_cleanup_drop_the_history_and_end_its_streams(
    make_app: AppFactory, clock: FakeClock
) -> None:
    app = make_app(workflow_history_minutes=5)

    async def scenario() -> None:
        async with running(app) as visitors:
            guest, other = await join(app, visitors), await join(app, visitors)
            history = history_of(app)
            old = seed(history, guest.public_id)
            stream = await Stream(app, guest.token).open()
            await stream.events(5)  # ready and the run

            reset = await guest.http.post("/api/sessions/reset")
            assert reset.status_code == 200
            end = await stream.next()  # at once, without waiting for a heartbeat
            assert (end.event, end.data["reason"]) == ("end", "session_ended")
            await stream.ended()
            fresh = (await guest.http.get("/api/workflow/runs")).json()
            assert fresh["sessionId"] == reset.json()["sessionId"] != guest.public_id
            assert fresh["runs"] == []
            gone = await guest.http.get(f"/api/workflow/runs/{old.run_id}")
            assert gone.status_code == 404
            # Starting a session over the one the cookie holds drops its history too.
            replaced = seed(history, fresh["sessionId"])
            assert (await guest.http.post("/api/sessions", json={})).status_code == 201
            assert history.run(fresh["sessionId"], replaced.run_id) is None

            # The cleanup loop: finished runs past retention and ended sessions go.
            finished = seed(history, other.public_id)
            still_running = seed(history, other.public_id, finish=False)
            clock.advance(minutes=6)
            assert (await other.http.get("/api/sessions/current")).status_code == 200
            sweep = main_module._after_cleanup(
                app.state.orchestrator, app.state.orders, app.state.sessions, history
            )
            await sweep()
            held = [r["runId"] for r in (await other.http.get("/api/workflow/runs")).json()["runs"]]
            assert held == [still_running.run_id]
            assert finished.run_id not in held

            clock.advance(minutes=31)  # both sessions end
            await sweep()
            assert history.stats()["sessions"] == 0

    drive(scenario())


def test_shutdown_ends_open_streams(make_app: AppFactory) -> None:
    app = make_app()

    async def scenario() -> None:
        visitors: list[Visitor] = []
        async with app.router.lifespan_context(app):
            guest = await join(app, visitors)
            stream = await Stream(app, guest.token).open()
            await stream.next()
            history = history_of(app)
        try:
            end = await stream.next()
            assert (end.event, end.data["reason"]) == ("end", "shutdown")
            await stream.ended()
            assert app.state.workflow_history is None
            assert history.stats() == {"sessions": 0, "runs": 0, "events": 0, "bytes": 0,
                                       "streams": 0}  # fmt: skip
        finally:
            await guest.http.aclose()

    drive(scenario())


def test_streamed_history_holds_no_customer_text_or_secrets(make_app: AppFactory) -> None:
    app = make_app()

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            history = history_of(app)
            stream = await Stream(app, guest.token).open()
            await stream.next()
            run = history.begin(guest.public_id, "assistant_turn", trigger=CUSTOMER_TEXT)
            run.describe(intent=CUSTOMER_TEXT, ai_unavailable=SECRET)
            run.step_completed("knowledge", "tool", "failed", 3, SECRET)
            run.step_completed("supervisor", "node", "completed", 1, CUSTOMER_TEXT)
            run.finish("failed", error=SECRET)
            await stream.events(4)
            await stream.disconnect()
            for forbidden in (CUSTOMER_TEXT, "peanuts", SECRET, "sk-live", guest.token):
                assert forbidden.encode() not in stream.raw

    drive(scenario())
