"""Order reviews, decisions, cancellations and confirmations recorded in the workflow history.

The real app on a temporary database with explicit settings (no ``backend/.env``),
the real LangGraph order workflow and kitchen engine. Live streams are read over
ASGI on the test's own event loop, so events are seen while a request still runs.
No model, no network.
"""

import asyncio
import itertools
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.ordering.store as store_module
from app.config import Settings
from app.main import create_app
from app.observability.history import WorkflowHistory
from app.ordering import OrderWorkflow
from app.sessions import hash_token

from .support import FakeClock, session_token, visitor
from .workflow_support import Frame, Stream, drive, history_of, join, running

AppFactory = Callable[..., FastAPI]
SSE = {"Accept": "text/event-stream"}
NOTE = "I'm allergic to peanuts, call me on 555-123-4567 or guest@example.com"
# Partly ready idli and a busy kitchen: a serving and a busy decision.
BUSY_ORDER = {"idli": 3, "plain-dosa": 1, "masala-dosa": 1, "ghee-roast": 1, "gobi-65": 1}
# Medu vada sold out, too many parotta.
SOLD_OUT_ORDER = {"medu-vada": 1, "parotta": 12, "veg-meals": 1}
_keys = itertools.count(1)


def key(prefix: str) -> str:
    return f"orders-{prefix}-{next(_keys):08d}"


@pytest.fixture
def make_app(tmp_path: Path, clock: FakeClock) -> AppFactory:
    def factory(*, folder: str = "data", **overrides: Any) -> FastAPI:
        settings = Settings(
            _env_file=None, database_path=tmp_path / folder / "baratie.sqlite3", **overrides
        )
        assert settings.database_path.resolve().is_relative_to(tmp_path.resolve())
        return create_app(settings, clock=clock)

    return factory


@pytest.fixture
def app(make_app: AppFactory) -> FastAPI:
    return make_app()


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def database(app: FastAPI) -> Path:
    return app.state.settings.database_path


def sql(path: Path, statement: str, *params: object) -> list[tuple[Any, ...]]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(statement, params).fetchall()
    connection.close()
    return rows


def stock(path: Path, token: str, dish: str) -> tuple[int, int]:
    [row] = sql(
        path,
        "SELECT i.ready_pieces, i.makeable_pieces FROM session_inventory i JOIN demo_sessions s "
        "ON s.id = i.session_id WHERE s.token_hash = ? AND menu_item_id = ?",
        hash_token(token),
        dish,
    )
    return row


def seat(client: TestClient, guests: int = 2) -> str:
    assert client.post("/api/sessions", json={"tableId": "T3", "guestCount": guests}).status_code
    return session_token(client)


def items(order: dict[str, int]) -> list[dict[str, Any]]:
    return [{"foodId": food, "quantity": servings} for food, servings in order.items()]


def review(client: Any, order: dict[str, int], **extra: Any) -> Any:
    body = {"requestKey": extra.pop("requestKey", key("review")), "items": items(order), **extra}
    return client.post("/api/orders/review", json=body)


def decide(client: Any, current: dict[str, Any], **decision: Any) -> Any:
    return client.post(
        "/api/orders/decision",
        json={"reviewId": current["reviewId"], "version": decision.pop("version",
              current["version"]), "decision": decision},
    )  # fmt: skip


def confirm(client: Any, current: dict[str, Any], idem: str) -> Any:
    body = {"reviewId": current["reviewId"], "version": current["version"],
            "idempotencyKey": idem}  # fmt: skip
    return client.post("/api/orders/confirm", json=body)


def runs(client: Any, **params: str) -> list[dict[str, Any]]:
    response = client.get("/api/workflow/runs", params=params)
    assert response.status_code == 200, response.text
    return response.json()["runs"]


def events(client: Any, run_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/workflow/runs/{run_id}")
    assert response.status_code == 200
    return response.json()["events"]


def steps(found: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [(e["step"]["node"], e["step"]["kind"], e["step"]["status"]) for e in found
            if e["type"] == "step_completed"]  # fmt: skip


def step(found: list[dict[str, Any]], node: str, kind: str = "node") -> dict[str, Any]:
    [only] = [e["step"] for e in found if e["type"] == "step_completed"
              and (e["step"]["node"], e["step"]["kind"]) == (node, kind)]  # fmt: skip
    return only


def humans(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e["human"] for e in found if e["type"] == "human_input"]


def sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    parsed = []
    for block in text.split("\n\n"):
        if block.strip():
            fields = dict(line.split(": ", 1) for line in block.splitlines())
            parsed.append((fields["event"], json.loads(fields["data"])))
    return parsed


REVIEW_RUN = [
    ("review", "check", "completed"),
    ("availability", "check", "completed"),
    ("kitchen", "check", "completed"),
    ("timing", "check", "completed"),
    ("evaluate", "node", "completed"),
    ("await_customer", "node", "waiting"),
]


# --- The whole order, recorded ---------------------------------------------------------------


def test_review_decisions_and_confirmation_are_recorded_and_replayable_after_confirmation(
    client: TestClient, app: FastAPI
) -> None:
    token = seat(client)
    before = stock(database(app), token, "idli")
    started = review(client, BUSY_ORDER)
    assert started.status_code == 201
    first = started.json()["review"]
    assert (first["outcome"], first["busy"]) == ("partial", True)
    served = decide(client, first, kind="serve", foodId="idli", mode="split").json()["review"]
    ready = decide(client, served, kind="continue").json()["review"]
    assert ready["status"] == "ready_to_confirm"
    idem = key("confirm")
    placed = confirm(client, ready, idem)
    assert placed.status_code == 201
    order_id = placed.json()["orderId"]
    retried = confirm(client, ready, idem)
    assert (retried.status_code, retried.json()["replayed"]) == (200, True)
    after = stock(database(app), token, "idli")

    recorded = runs(client)
    summary = [(r["kind"], r["trigger"], r["status"], r["outcome"], r["replayed"])
               for r in recorded]  # fmt: skip
    assert summary == [
        ("order_review", "review", "waiting_for_customer", "started", False),
        ("order_decision", "decision:serve", "waiting_for_customer", "applied", False),
        ("order_decision", "decision:continue", "waiting_for_customer", "applied", False),
        ("order_confirm", "confirm", "completed", "confirmed", False),
        ("order_confirm", "confirm", "completed", "confirmed", True),
    ]  # fmt: skip
    assert {r["correlation"]["reviewId"] for r in recorded} == {first["reviewId"]}
    assert [r["correlation"]["reviewVersion"] for r in recorded] == [1, 2, 3, 3, 3]
    assert [r["correlation"]["orderId"] for r in recorded] == [None, None, None, order_id, order_id]
    assert [r["humanApproval"] for r in recorded] == ["waiting", "waiting", "waiting", "received",
                                                     None]  # fmt: skip
    assert recorded[4]["replayOf"] == recorded[3]["runId"]
    for run in recorded:  # no model, no provider, no tokens
        metrics = run["metrics"]
        assert (metrics["llmCalls"], metrics["providerCalls"], metrics["toolCalls"]) == (0, 0, 0)
        assert metrics["errors"] == [] and metrics["durationMs"] is not None

    # The review: the request check, one kitchen engine run, the pause for the guest.
    first_events = events(client, recorded[0]["runId"])
    assert steps(first_events) == REVIEW_RUN
    assert step(first_events, "review", "check")["details"] == {
        "dishes": 5, "draftRevision": 1, "draftChanged": True}  # fmt: skip
    assert step(first_events, "availability", "check")["details"] == {
        "dishes": 5, "partlyReady": 1, "unavailable": 0}  # fmt: skip
    assert step(first_events, "kitchen", "check")["details"]["busy"] is True
    timing = step(first_events, "timing", "check")["details"]
    assert timing == {"estimatedMinutes": first["estimatedMinutes"],
                      "normalMinutes": first["normalMinutes"]}  # fmt: skip
    assert step(first_events, "evaluate")["summary"] == (
        "version 1: partial, awaiting_customer, 2 open decision(s); "
        "server clock 14:30 Asia/Kolkata: all_day, ordering open"  # the fake clock, all day
    )
    assert humans(first_events) == [
        {"state": "waiting", "decision": None, "reviewVersion": 1, "pending": 2}
    ]
    # A decision resumes the pause, records the choice and evaluates again.
    serve_events = events(client, recorded[1]["runId"])
    assert steps(serve_events) == [
        ("await_customer", "node", "completed"),
        ("record", "node", "completed"),
        *REVIEW_RUN[1:],
    ]
    assert [h["state"] for h in humans(serve_events)] == ["received", "waiting"]
    assert humans(serve_events)[0]["decision"] == "serve"
    # The confirmation runs the one stock deduction; its retry runs nothing.
    confirm_events = events(client, recorded[3]["runId"])
    assert steps(confirm_events) == [("await_customer", "node", "completed"),
                                     ("execute", "node", "completed")]  # fmt: skip
    assert step(confirm_events, "execute")["summary"] == "order placed"
    replay_events = events(client, recorded[4]["runId"])
    assert [e["type"] for e in replay_events] == ["run_started", "replay", "run_completed"]
    assert recorded[4]["metrics"]["steps"] == 0
    assert after != before and sql(database(app), "SELECT count(*) FROM kitchen_commits") == [(1,)]

    # Selecting the order or its review gives every run of it, also after confirmation.
    assert runs(client, orderId=order_id) == runs(client, reviewId=first["reviewId"]) == recorded
    assert runs(client, orderId="BR0000000000") == []
    for bad in ({"orderId": "nope"}, {"reviewId": "x" * 32}):
        assert client.get("/api/workflow/runs", params=bad).status_code == 422
    assert stock(database(app), token, "idli") == after  # reading changed nothing


def test_a_streamed_review_and_a_confirmation_are_seen_live_before_they_finish(
    app: FastAPI,
) -> None:
    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            orders: OrderWorkflow = app.state.orders
            gate = threading.Event()
            real_load, real_place = orders._store.load, orders._store.place

            def slow_load(*args: Any, **kwargs: Any) -> Any:
                assert gate.wait(5), "the test never released the review"
                return real_load(*args, **kwargs)

            stream = await Stream(app, guest.token).open()
            await stream.next()  # ready
            orders._store.load = slow_load  # type: ignore[method-assign]
            body = {"requestKey": key("review"), "items": items({"veg-meals": 2})}
            post = asyncio.create_task(
                guest.http.post("/api/orders/review", json=body, headers=SSE)
            )
            early = await stream.events(4)
            assert [(f.event, f.data.get("step", {}).get("node"), f.data.get("step", {}).get(
                "status")) for f in early] == [
                ("run_started", None, None),
                ("step_started", "review", None),
                ("step_completed", "review", "completed"),
                ("step_started", "evaluate", None),
            ]  # fmt: skip
            await asyncio.sleep(0.05)
            assert not post.done()  # the kitchen check is still waiting
            [held] = (await guest.http.get("/api/workflow/runs")).json()["runs"]
            assert (held["status"], held["metrics"]["durationMs"]) == ("running", None)
            gate.set()
            rest = await until_done(stream)
            response = await post
            orders._store.load = real_load  # type: ignore[method-assign]

            # The review stream itself is unchanged, and its details are the recorded ones.
            streamed = sse(response.text)
            assert [name for name, _ in streamed][-1] == "result"
            assert [name for name, _ in streamed].count("result") == 1
            current = streamed[-1][1]["review"]
            recorded = {
                f.data["step"]["node"]: f.data["step"]["details"]
                for f in [*early, *rest]
                if f.event == "step_completed" and f.data["step"]["kind"] == "check"
            }
            sent = {data["stepId"]: data["detail"] for name, data in streamed
                    if name == "step_completed"}  # fmt: skip
            assert recorded == sent
            assert rest[-1].data["run"]["status"] == "waiting_for_customer"

            # The confirmation, live: the execute step starts before the order is placed.
            confirmed = threading.Event()

            def slow_place(*args: Any, **kwargs: Any) -> Any:
                assert confirmed.wait(5), "the test never released the confirmation"
                return real_place(*args, **kwargs)

            orders._store.place = slow_place  # type: ignore[method-assign]
            post = asyncio.create_task(confirm(guest.http, current, key("confirm")))
            live = await stream.events(5)
            assert [(f.event, f.data.get("step", {}).get("node")) for f in live] == [
                ("run_started", None),
                ("step_started", "await_customer"),
                ("human_input", None),
                ("step_completed", "await_customer"),
                ("step_started", "execute"),
            ]
            await asyncio.sleep(0.05)
            assert not post.done()
            confirmed.set()
            done = await until_done(stream)
            assert (await post).status_code == 201
            orders._store.place = real_place  # type: ignore[method-assign]
            assert done[-1].data["run"]["correlation"]["orderId"] is not None
            await stream.disconnect()

    drive(scenario())


async def until_done(stream: Stream) -> list[Frame]:
    frames = [await stream.next()]
    while frames[-1].event != "run_completed":
        frames.append(await stream.next())
    return frames


def test_sold_out_dishes_are_replaced_and_reduced_through_recorded_decisions(
    client: TestClient, app: FastAPI
) -> None:
    seat(client)
    current = review(client, SOLD_OUT_ORDER).json()["review"]
    assert current["outcome"] == "unavailable"
    replacement = current["lines"][0]["options"][0]["replacements"][0]["foodId"]
    replaced = decide(client, current, kind="replace", foodId="medu-vada",
                      replacementId=replacement).json()["review"]  # fmt: skip
    reduced = decide(client, replaced, kind="reduce", foodId="parotta").json()["review"]
    refused = decide(client, reduced, kind="remove", foodId="parotta")
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "decision_rejected")

    first, replace_run, reduce_run, refused_run = runs(client)
    found = events(client, first["runId"])
    assert step(found, "availability", "check")["details"]["unavailable"] == 2
    assert "unavailable" in step(found, "evaluate")["summary"]
    for run, kind in ((replace_run, "replace"), (reduce_run, "reduce")):
        found = events(client, run["runId"])
        assert steps(found)[:2] == [("await_customer", "node", "completed"),
                                    ("change", "node", "completed")]  # fmt: skip
        assert step(found, "change")["summary"] == f"draft changed ({kind})"
        assert step(found, "evaluate")["status"] == "completed"
    assert reduce_run["status"] == "waiting_for_customer"
    # Refused by the service before the graph resumed: a rejected run without steps.
    assert (refused_run["kind"], refused_run["trigger"]) == ("order_decision", "decision:remove")
    assert (refused_run["status"], refused_run["error"]) == ("rejected", "decision_rejected")
    assert refused_run["correlation"]["reviewId"] == current["reviewId"]
    assert (
        refused_run["metrics"]["steps"] == 0 and steps(events(client, refused_run["runId"])) == []
    )


def test_cancellation_editing_and_their_repeats_are_recorded(client: TestClient) -> None:
    seat(client)
    current = review(client, {"veg-meals": 1}).json()["review"]
    body = {"reviewId": current["reviewId"], "version": current["version"]}
    assert client.post("/api/orders/cancel", json=body).status_code == 200
    again = client.post("/api/orders/cancel", json=body)
    assert again.json()["replayed"] is True
    late = confirm(client, current, key("confirm"))
    assert (late.status_code, late.json()["error"]["code"]) == (409, "review_closed")
    other = review(client, {"veg-meals": 1}).json()["review"]
    # The service's cancel decision (the HTTP route takes cancel on /orders/cancel).
    workflow: OrderWorkflow = client.app.state.orders  # type: ignore[attr-defined]
    cancelled_by_decision = workflow.decide(
        session_token(client), other["reviewId"], {"kind": "cancel"}, version=other["version"]
    )
    assert cancelled_by_decision.outcome == "cancelled"
    third = review(client, {"veg-meals": 1}).json()["review"]
    assert decide(client, third, kind="edit").json()["outcome"] == "editing"

    recorded = runs(client)
    summary = [(r["kind"], r["trigger"], r["status"], r["outcome"], r["error"], r["replayed"])
               for r in recorded]  # fmt: skip
    assert summary == [
        ("order_review", "review", "waiting_for_customer", "started", None, False),
        ("order_cancel", "cancel", "completed", "cancelled", None, False),
        ("order_cancel", "cancel", "completed", "cancelled", None, True),
        ("order_confirm", "confirm", "rejected", None, "review_closed", False),
        ("order_review", "review", "waiting_for_customer", "started", None, False),
        ("order_cancel", "decision:cancel", "completed", "cancelled", None, False),
        ("order_review", "review", "waiting_for_customer", "started", None, False),
        ("order_decision", "decision:edit", "completed", "editing", None, False),
    ]
    assert recorded[2]["replayOf"] == recorded[1]["runId"]
    cancelled = events(client, recorded[1]["runId"])
    assert step(cancelled, "cancel")["summary"] == "review cancelled, draft cleared"
    assert humans(cancelled)[0]["decision"] == "cancel"
    assert recorded[3]["correlation"]["reviewId"] == current["reviewId"]
    assert step(events(client, recorded[7]["runId"]), "edit")["summary"] == "closed for editing"
    assert runs(client, reviewId=current["reviewId"]) == recorded[:4]


def test_expired_stale_foreign_and_refused_requests(
    client: TestClient, app: FastAPI, clock: FakeClock
) -> None:
    seat(client)
    current = review(client, {"idli": 3}).json()["review"]
    newer = decide(client, current, kind="serve", foodId="idli", mode="together").json()["review"]
    stale = decide(client, current, kind="serve", foodId="idli", mode="split")
    assert stale.json()["error"]["code"] == "review_stale"
    assert decide(client, newer, kind="dance").status_code == 422  # refused before the lock
    stranger = visitor(app)
    seat(stranger)
    foreign = decide(stranger, newer, kind="edit")
    assert foreign.json()["error"]["code"] == "review_not_found"
    clock.advance(minutes=16)
    expired = confirm(client, newer, key("confirm"))
    assert (expired.status_code, expired.json()["error"]["code"]) == (410, "review_expired")
    key_ = key("review")
    assert review(client, {"idli": 1}, requestKey=key_).status_code == 201
    conflict = review(client, {"idli": 2}, requestKey=key_)
    assert conflict.json()["error"]["code"] == "review_key_conflict"

    recorded = runs(client)
    assert [(r["kind"], r["status"], r["error"]) for r in recorded] == [
        ("order_review", "waiting_for_customer", None),
        ("order_decision", "waiting_for_customer", None),
        ("order_decision", "rejected", "review_stale"),
        ("order_confirm", "rejected", "review_expired"),
        ("order_review", "waiting_for_customer", None),
        ("order_review", "rejected", "review_key_conflict"),
    ]
    assert recorded[2]["correlation"]["reviewVersion"] == newer["version"]
    assert recorded[3]["correlation"]["reviewId"] == current["reviewId"]
    assert recorded[5]["correlation"]["reviewId"] is None  # nothing was validated
    # The stranger's own history has its refused attempt, linked to nothing of ours.
    [attempt] = runs(stranger)
    assert (attempt["status"], attempt["error"]) == ("rejected", "review_not_found")
    assert attempt["correlation"] == {**attempt["correlation"], "reviewId": None, "orderId": None}


def test_a_failed_confirmation_and_its_retry_deduct_stock_once(
    client: TestClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = seat(client)
    start_key = key("review")
    current = review(client, {"veg-meals": 1}, requestKey=start_key).json()["review"]
    repeated = review(client, {"veg-meals": 1}, requestKey=start_key)
    assert (repeated.status_code, repeated.json()["replayed"]) == (200, True)
    idem = key("confirm")
    real = store_module.apply_in_session

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError(f"disk I/O error near {NOTE}")

    monkeypatch.setattr(store_module, "apply_in_session", broken)
    failed = confirm(client, current, idem)
    monkeypatch.setattr(store_module, "apply_in_session", real)
    assert (failed.status_code, failed.json()["error"]["code"]) == (503, "order_unavailable")
    assert stock(database(app), token, "veg-meals") == (20, 20)
    retried = confirm(client, current, idem)
    assert retried.status_code == 201 and retried.json()["replayed"] is False
    assert stock(database(app), token, "veg-meals") == (19, 20)

    started, replayed, failed_run, retry_run = runs(client)
    assert (replayed["kind"], replayed["replayed"], replayed["replayOf"]) == (
        "order_review",
        True,
        started["runId"],
    )
    assert replayed["metrics"]["steps"] == 0 and replayed["status"] == "waiting_for_customer"
    assert (failed_run["status"], failed_run["outcome"], failed_run["error"]) == (
        "failed",
        "failed",
        "order_unavailable",
    )
    found = events(client, failed_run["runId"])
    assert step(found, "execute")["status"] == "failed"
    assert step(found, "execute")["summary"] == "not placed: unavailable"
    assert humans(found)[-1] == {"state": "waiting", "decision": None, "reviewVersion": 1,
                                 "pending": 0}  # fmt: skip
    # The retry did the work, so it is a run of its own, not a replay.
    assert (retry_run["status"], retry_run["replayed"]) == ("completed", False)
    assert step(events(client, retry_run["runId"]), "execute")["summary"] == "order placed"
    assert "disk" not in json.dumps(found) and "peanuts" not in json.dumps(found)


def test_concurrent_confirmations_record_one_placement_and_replays(
    client: TestClient, app: FastAPI
) -> None:
    workflow: OrderWorkflow = app.state.orders
    token = seat(client)
    other = visitor(app)
    other_token = seat(other)
    mine = review(client, {"veg-meals": 2}).json()["review"]
    theirs = review(other, {"veg-meals": 2}).json()["review"]
    idem = key("confirm")
    barrier = threading.Barrier(5)
    results: list[Any] = [None] * 5

    def run(index: int) -> None:
        barrier.wait()
        try:
            if index == 4:  # another session confirms at the same moment
                results[index] = workflow.confirm(other_token, theirs["reviewId"],
                                                  version=theirs["version"],
                                                  idempotency_key=key("confirm"))  # fmt: skip
            else:
                results[index] = workflow.confirm(
                    token, mine["reviewId"], version=mine["version"], idempotency_key=idem
                )
        except Exception as exc:
            results[index] = exc

    threads = [threading.Thread(target=run, args=(index,)) for index in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(not result.replayed for result in results[:4]) == 1
    confirms = [r for r in runs(client) if r["kind"] == "order_confirm"]
    placed = [r for r in confirms if not r["replayed"]]
    assert len(confirms) == 4 and len(placed) == 1
    assert {r["replayOf"] for r in confirms if r["replayed"]} == {placed[0]["runId"]}
    assert sum(1 for r in confirms if steps(events(client, r["runId"]))) == 1
    assert stock(database(app), token, "veg-meals") == (18, 20)
    their_runs = runs(other)
    assert [r["kind"] for r in their_runs] == ["order_review", "order_confirm"]
    assert {r["correlation"]["reviewId"] for r in their_runs} == {theirs["reviewId"]}
    assert not {r["runId"] for r in their_runs} & {r["runId"] for r in runs(client)}
    assert stock(database(app), other_token, "veg-meals") == (18, 20)


def test_history_and_stream_hold_no_note_keys_prices_or_token(app: FastAPI) -> None:
    review_key, confirm_key = key("review-secret"), key("confirm-secret")

    async def scenario() -> tuple[str, bytes, str]:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            stream = await Stream(app, guest.token).open()
            await stream.next()
            started = await review(guest.http, {"veg-meals": 1}, requestKey=review_key,
                                   specialInstructions=NOTE)  # fmt: skip
            current = started.json()["review"]
            assert current["specialInstructions"]  # the note is part of the order
            assert (await confirm(guest.http, current, confirm_key)).status_code == 201
            await until_done(stream)
            await until_done(stream)
            served = (await guest.http.get("/api/workflow/runs")).text
            for run in json.loads(served)["runs"]:
                served += (await guest.http.get(f"/api/workflow/runs/{run['runId']}")).text
            await stream.disconnect()
            return served, stream.raw, guest.token

    served, raw, token = asyncio.run(scenario())
    everything = served + raw.decode()
    forbidden = ["peanuts", "555-123", "guest@example.com", "allergic", review_key,
                 confirm_key, token, "Paise", "specialInstructions", "fingerprint"]  # fmt: skip
    for text in forbidden:
        assert text not in everything, text


# --- Recording never changes an order -----------------------------------------------------


class BrokenRecorder:
    def __getattr__(self, name: str) -> Any:
        def fail(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("recorder failed")

        return fail


_VOLATILE = frozenset({"reviewId", "orderId", "requestId", "fingerprint", "placedAt"})


def _stable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if k not in _VOLATILE}
    if isinstance(value, list | tuple):
        return [_stable(item) for item in value]
    return value


def _order_flow(client: TestClient) -> list[Any]:
    token = seat(client)
    seen: list[Any] = []
    body = {"requestKey": key("review"), "items": items(BUSY_ORDER)}
    streamed = client.post("/api/orders/review", headers=SSE, json=body)
    seen.append(_stable(sse(streamed.text)))
    current = sse(streamed.text)[-1][1]["review"]
    for decision in ({"kind": "serve", "foodId": "idli", "mode": "split"}, {"kind": "continue"}):
        response = decide(client, current, **decision)
        seen.append((response.status_code, _stable(response.json())))
        current = response.json()["review"]
    stale = decide(client, {**current, "version": 1}, kind="continue")
    seen.append((stale.status_code, _stable(stale.json())))
    idem = key("confirm")
    for _ in range(2):
        response = confirm(client, current, idem)
        seen.append((response.status_code, _stable(response.json())))
    seen.append(stock(client.app.state.settings.database_path, token, "idli"))  # type: ignore[attr-defined]
    return seen


def test_a_failing_recorder_changes_no_response_stream_or_stock(
    make_app: AppFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(make_app(folder="normal")) as client:
        expected = _order_flow(client)
        assert len(runs(client)) == 6

    with monkeypatch.context() as patch:
        patch.setattr(WorkflowHistory, "begin", lambda *_a, **_k: BrokenRecorder())
        with TestClient(make_app(folder="broken")) as client:
            assert _order_flow(client) == expected
            assert runs(client) == []

    def publish_fails(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("history failed")

    with monkeypatch.context() as patch:
        patch.setattr(WorkflowHistory, "publish", publish_fails)
        app = make_app(folder="failing")
        with TestClient(app) as client:
            assert _order_flow(client) == expected
            counters = history_of(app).metrics.snapshot()["counters"]
            assert counters["events_dropped"]["error"] > 0  # type: ignore[index]
