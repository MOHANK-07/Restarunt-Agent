"""Kitchen service on real session data: read-only reviews, atomic idempotent stock deductions."""

import dataclasses
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import app.kitchen_service as kitchen_service_module
from app.database import Database
from app.kitchen import DishStock, LineStatus, Outcome, ReplaceDish, review
from app.kitchen_service import (
    IdempotencyConflict,
    KitchenService,
    ReviewChanged,
    StockCommit,
    StockUnavailable,
    commit_stock,
)
from app.pricing import CartRequestLine, UnknownMenuItems
from app.service_hours import ALL_DAY_SCHEDULE, ServiceHours, ServiceMoment
from app.sessions import SessionExpired, SessionRequired, SessionService, hash_token

from .support import FakeClock, quote_for, seed_kitchen, session_token

KEY = "order-0001-confirm"
OTHER_KEY = "order-0002-confirm"


def order(**servings: int) -> list[CartRequestLine]:
    """Cart lines; keyword names use ``_`` for ``-`` in dish ids."""
    return [CartRequestLine(food.replace("_", "-"), count) for food, count in servings.items()]


@pytest.fixture
def database(database_path: Path) -> Iterator[Database]:
    database = Database(database_path)
    database.initialize()
    yield database
    database.dispose()


@pytest.fixture
def sessions(database: Database, clock: FakeClock) -> SessionService:
    return SessionService(database, idle_timeout=timedelta(minutes=30), max_active=10, clock=clock)


@pytest.fixture
def kitchen(sessions: SessionService) -> KitchenService:
    return KitchenService(sessions)


@pytest.fixture
def token(sessions: SessionService) -> str:
    return sessions.create(table_id="T3", guest_count=2).token


def sql(path: Path, statement: str, *params: object) -> list[tuple]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(statement, params).fetchall()
    connection.close()
    return rows


def session_id(path: Path, token: str) -> int:
    [(row_id,)] = sql(path, "SELECT id FROM demo_sessions WHERE token_hash = ?", hash_token(token))
    return row_id


def stock(path: Path, token: str, dish: str) -> tuple[int, int]:
    [row] = sql(
        path,
        "SELECT ready_pieces, makeable_pieces FROM session_inventory "
        "WHERE session_id = ? AND menu_item_id = ?",
        session_id(path, token),
        dish,
    )
    return row


def all_stock(path: Path) -> list[tuple]:
    return sql(path, "SELECT * FROM session_inventory ORDER BY session_id, menu_item_id")


def set_stock(path: Path, token: str, dish: str, **values: object) -> None:
    assignments = ", ".join(f"{column} = ?" for column in values)
    sql(
        path,
        f"UPDATE session_inventory SET {assignments} WHERE session_id = ? AND menu_item_id = ?",
        *values.values(),
        session_id(path, token),
        dish,
    )


def commit_count(path: Path) -> int:
    [(count,)] = sql(path, "SELECT count(*) FROM kitchen_commits")
    return count


def confirm(kitchen: KitchenService, token: str, lines: list[CartRequestLine], key: str = KEY):
    reviewed = kitchen.review(token, lines)
    return kitchen.commit(
        token, idempotency_key=key, lines=lines, expected_fingerprint=reviewed.fingerprint
    )


# Reviews


def test_reviews_use_the_sessions_own_stock_and_catalog(
    kitchen: KitchenService, token: str
) -> None:
    started = time.monotonic()
    result = kitchen.review(token, order(idli=3))
    elapsed = time.monotonic() - started

    idli = result.line("idli")
    assert (idli.pieces, idli.ready_pieces, idli.shortage_pieces, idli.minutes) == (6, 5, 1, 17)
    assert result.quote.total_paise == 9000
    # Same answer as the pure engine on the seed data: the server computes it once.
    seed = seed_kitchen()
    assert result.fingerprint == review(quote_for(seed, {"idli": 3}), seed).fingerprint
    # The 17 minutes are an estimate; nothing waits for them.
    assert elapsed < 2


def test_reviews_never_change_stock(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    before = all_stock(database_path)

    for lines in (
        order(idli=3),
        order(idli=15),
        order(medu_vada=2, parotta=11, prawn_pepper_fry=1),
        order(plain_dosa=4, masala_dosa=4, gobi_65=3, tea=6),
    ):
        kitchen.review(token, lines)  # reviewed, then abandoned

    assert all_stock(database_path) == before
    assert commit_count(database_path) == 0


def test_every_review_reads_current_stock(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    assert kitchen.review(token, order(idli=3)).outcome is Outcome.PARTIAL

    set_stock(database_path, token, "idli", ready_pieces=6)
    assert kitchen.review(token, order(idli=3)).estimated_minutes == 2

    set_stock(database_path, token, "idli", ready_pieces=0, queue_delay_minutes=9)
    assert kitchen.review(token, order(idli=3)).estimated_minutes == 21

    set_stock(database_path, token, "idli", makeable_pieces=0)
    assert kitchen.review(token, order(idli=3)).line("idli").status is LineStatus.SOLD_OUT

    set_stock(database_path, token, "veg-meals", availability="temporarily_unavailable")
    meals = kitchen.review(token, order(veg_meals=1)).line("veg-meals")
    assert meals.status is LineStatus.TEMPORARILY_UNAVAILABLE


def test_a_replacement_is_reviewed_again(kitchen: KitchenService, token: str) -> None:
    first = kitchen.review(token, order(medu_vada=2, idli=3))
    assert first.outcome is Outcome.UNAVAILABLE
    [replace] = [c for c in first.line("medu-vada").choices if isinstance(c, ReplaceDish)]
    choice = replace.replacements[0]

    replaced = kitchen.review(token, [CartRequestLine(choice.food_id, 2), *order(idli=3)])
    removed = kitchen.review(token, order(idli=3))

    assert choice.food_id == "plain-dosa"
    assert replaced.outcome is Outcome.PARTIAL
    assert replaced.line("plain-dosa").minutes == choice.minutes == 8
    assert replaced.estimated_minutes == 17
    assert removed.outcome is Outcome.PARTIAL
    assert replaced.fingerprint != removed.fingerprint


# Commits


def test_a_commit_takes_ready_pieces_first_then_cooking_capacity(
    kitchen: KitchenService, token: str, database_path: Path, clock: FakeClock
) -> None:
    result = confirm(kitchen, token, order(idli=3, plain_dosa=5, veg_meals=2))

    assert not result.replayed
    assert result.idempotency_key == KEY
    assert result.estimated_minutes == 17
    assert result.created_at == clock()
    assert [(line.food_id, line.from_ready_pieces, line.fresh_pieces) for line in result.lines] == [
        ("idli", 5, 1),
        ("plain-dosa", 0, 5),
        ("veg-meals", 2, 0),
    ]
    assert stock(database_path, token, "idli") == (0, 23)
    assert stock(database_path, token, "plain-dosa") == (0, 15)
    assert stock(database_path, token, "veg-meals") == (18, 20)
    assert commit_count(database_path) == 1


def test_a_repeated_confirmation_deducts_once(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    lines = order(idli=3)
    reviewed = kitchen.review(token, lines)
    first = kitchen.commit(
        token, idempotency_key=KEY, lines=lines, expected_fingerprint=reviewed.fingerprint
    )
    again = kitchen.commit(
        token, idempotency_key=KEY, lines=lines, expected_fingerprint=reviewed.fingerprint
    )

    assert again.replayed
    assert again == StockCommit(**{**_fields(first), "replayed": True})
    assert stock(database_path, token, "idli") == (0, 23)
    assert commit_count(database_path) == 1


def _fields(commit: StockCommit) -> dict[str, object]:
    return {name: getattr(commit, name) for name in StockCommit.__slots__}


def test_later_orders_see_earlier_deductions(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    confirm(kitchen, token, order(idli=3))

    second = kitchen.review(token, order(idli=2))
    idli = second.line("idli")
    assert (idli.status, idli.ready_pieces, idli.fresh_pieces, idli.minutes) == (
        LineStatus.AVAILABLE,
        0,
        4,
        17,
    )
    confirm(kitchen, token, order(idli=2), key=OTHER_KEY)
    assert stock(database_path, token, "idli") == (0, 19)

    # 19 idlis are left: 9 plates fit, 10 do not.
    assert kitchen.review(token, order(idli=9)).can_commit
    assert kitchen.review(token, order(idli=10)).line("idli").status is LineStatus.INSUFFICIENT


@pytest.mark.parametrize(
    "change",
    [
        {"lines": order(idli=4)},
        {"lines": order(idli=3, tea=1)},
        {"lines": order(plain_dosa=3)},
        {"fingerprint": "0" * 64},
    ],
)
def test_a_key_reused_for_a_different_request_is_refused(
    kitchen: KitchenService, token: str, database_path: Path, change: dict
) -> None:
    first = confirm(kitchen, token, order(idli=3))
    before = all_stock(database_path)

    with pytest.raises(IdempotencyConflict):
        kitchen.commit(
            token,
            idempotency_key=KEY,
            lines=change.get("lines", order(idli=3)),
            expected_fingerprint=change.get("fingerprint", first.review_fingerprint),
        )

    assert all_stock(database_path) == before
    assert commit_count(database_path) == 1


def test_lines_in_another_order_are_the_same_request(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    first = confirm(kitchen, token, order(idli=3, tea=2))

    again = kitchen.commit(
        token,
        idempotency_key=KEY,
        lines=order(tea=2, idli=3),
        expected_fingerprint=first.review_fingerprint,
    )

    assert again.replayed
    assert again.commit_id == first.commit_id


def test_a_stale_review_is_refused_with_the_current_one(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    lines = order(idli=3)
    stale = kitchen.review(token, lines)
    set_stock(database_path, token, "idli", ready_pieces=3)
    before = all_stock(database_path)

    with pytest.raises(ReviewChanged) as refused:
        kitchen.commit(
            token, idempotency_key=KEY, lines=lines, expected_fingerprint=stale.fingerprint
        )

    current = refused.value.review
    assert current.line("idli").from_ready_pieces == 3
    assert current.fingerprint != stale.fingerprint
    assert all_stock(database_path) == before
    assert commit_count(database_path) == 0
    # Nothing was recorded, so the key works once the customer accepts the new plan.
    accepted = kitchen.commit(
        token, idempotency_key=KEY, lines=lines, expected_fingerprint=current.fingerprint
    )
    assert not accepted.replayed
    assert stock(database_path, token, "idli") == (0, 21)


def test_orders_that_cannot_be_served_are_refused(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    unavailable = order(medu_vada=1, idli=1)
    reviewed = kitchen.review(token, unavailable)
    with pytest.raises(StockUnavailable) as refused:
        kitchen.commit(
            token, idempotency_key=KEY, lines=unavailable, expected_fingerprint=reviewed.fingerprint
        )
    assert refused.value.review.line("medu-vada").status is LineStatus.SOLD_OUT

    # Paused between the review and the confirmation.
    meals = order(veg_meals=2)
    reviewed = kitchen.review(token, meals)
    set_stock(database_path, token, "veg-meals", availability="temporarily_unavailable")
    before = all_stock(database_path)
    with pytest.raises(StockUnavailable):
        kitchen.commit(
            token, idempotency_key=KEY, lines=meals, expected_fingerprint=reviewed.fingerprint
        )

    assert all_stock(database_path) == before
    assert commit_count(database_path) == 0


def test_a_failure_later_in_the_transaction_rolls_the_deduction_back(
    kitchen: KitchenService, sessions: SessionService, token: str, database_path: Path
) -> None:
    lines = order(idli=3, plain_dosa=2)
    reviewed = kitchen.review(token, lines)
    before = all_stock(database_path)

    # The order workflow will store the order in the same transaction; here that step fails.
    failed = pytest.raises(RuntimeError, match="storing the order failed")
    with failed, sessions.active(token) as active:
        commit_stock(
            active,
            idempotency_key=KEY,
            lines=lines,
            expected_fingerprint=reviewed.fingerprint,
            moment=ServiceHours(ALL_DAY_SCHEDULE).now(),
        )
        raise RuntimeError("storing the order failed")

    assert all_stock(database_path) == before
    assert commit_count(database_path) == 0
    assert not confirm(kitchen, token, lines).replayed


def test_stock_never_goes_negative_or_partly_deducted(
    kitchen: KitchenService, token: str, database_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate a wrong plan: the engine believes 99 idlis can still be cooked.
    real_load = kitchen_service_module.load_kitchen

    def inflated(
        db: Session, session_row_id: int, *, moment: ServiceMoment
    ) -> dict[str, DishStock]:
        loaded = real_load(db, session_row_id, moment=moment)
        loaded["idli"] = dataclasses.replace(loaded["idli"], makeable_pieces=99)
        return loaded

    monkeypatch.setattr(kitchen_service_module, "load_kitchen", inflated)
    lines = order(plain_dosa=2, idli=15)  # dosas first: their update succeeds, then idli fails
    reviewed = kitchen.review(token, lines)
    assert reviewed.can_commit
    before = all_stock(database_path)

    with pytest.raises(RuntimeError, match="nothing was deducted"):
        kitchen.commit(
            token, idempotency_key=KEY, lines=lines, expected_fingerprint=reviewed.fingerprint
        )

    assert all_stock(database_path) == before
    assert commit_count(database_path) == 0
    assert min(min(row[2], row[3]) for row in all_stock(database_path)) >= 0


INVALID_KEYS = ["", "short", "x" * 129, "has spaces in key!", "ключ-ключ-ключ-ключ", None, 12345]


@pytest.mark.parametrize("key", INVALID_KEYS)
def test_invalid_idempotency_keys_are_rejected(
    kitchen: KitchenService, token: str, database_path: Path, key: object
) -> None:
    reviewed = kitchen.review(token, order(idli=1))

    with pytest.raises(ValueError, match="idempotency key"):
        kitchen.commit(
            token,
            idempotency_key=key,  # deliberately not always a str
            lines=order(idli=1),
            expected_fingerprint=reviewed.fingerprint,
        )
    assert commit_count(database_path) == 0


@pytest.mark.parametrize("fingerprint", ["", "abc", "A" * 64, "g" * 64, "0" * 63, None])
def test_invalid_fingerprints_are_rejected(
    kitchen: KitchenService, token: str, database_path: Path, fingerprint: object
) -> None:
    with pytest.raises(ValueError, match="fingerprint"):
        kitchen.commit(
            token,
            idempotency_key=KEY,
            lines=order(idli=1),
            expected_fingerprint=fingerprint,
        )
    assert commit_count(database_path) == 0


@pytest.mark.parametrize(
    ("lines", "error"),
    [
        ([], ValueError),
        (order(idli=0), ValueError),
        (order(idli=21), ValueError),
        ([CartRequestLine("idli", 1), CartRequestLine("idli", 2)], ValueError),
        ([CartRequestLine("idli", True)], TypeError),
        ([CartRequestLine("idli", "3")], TypeError),
        ([CartRequestLine(7, 1)], TypeError),
        (order(pizza=1), UnknownMenuItems),
    ],
)
def test_invalid_orders_are_rejected_without_writes(
    kitchen: KitchenService,
    token: str,
    database_path: Path,
    lines: list[CartRequestLine],
    error: type[Exception],
) -> None:
    before = all_stock(database_path)

    with pytest.raises(error):
        kitchen.review(token, lines)
    with pytest.raises(error):
        kitchen.commit(token, idempotency_key=KEY, lines=lines, expected_fingerprint="0" * 64)

    assert all_stock(database_path) == before
    assert commit_count(database_path) == 0


# Sessions


def test_kitchen_calls_need_an_active_session(
    kitchen: KitchenService, token: str, clock: FakeClock, database_path: Path
) -> None:
    confirmed = confirm(kitchen, token, order(idli=3))
    for missing in (None, ""):
        with pytest.raises(SessionRequired):
            kitchen.review(missing, order(idli=1))
    with pytest.raises(SessionRequired):
        kitchen.review("not-a-token", order(idli=1))

    clock.advance(minutes=30)

    with pytest.raises(SessionExpired):
        kitchen.review(token, order(idli=1))
    with pytest.raises(SessionExpired):
        kitchen.commit(
            token,
            idempotency_key=KEY,
            lines=order(idli=3),
            expected_fingerprint=confirmed.review_fingerprint,
        )
    # The expired session is gone, and its stock and commit records with it.
    assert sql(database_path, "SELECT count(*) FROM demo_sessions") == [(0,)]
    assert commit_count(database_path) == 0
    assert all_stock(database_path) == []


def test_a_reset_session_starts_with_fresh_stock_and_no_records(
    kitchen: KitchenService, sessions: SessionService, token: str, database_path: Path
) -> None:
    confirm(kitchen, token, order(idli=3))

    fresh = sessions.reset(token).token

    with pytest.raises(SessionExpired):
        kitchen.review(token, order(idli=1))
    assert stock(database_path, fresh, "idli") == (5, 24)
    assert commit_count(database_path) == 0
    assert not confirm(kitchen, fresh, order(idli=3)).replayed


def test_sessions_never_share_stock_or_keys(
    kitchen: KitchenService, sessions: SessionService, token: str, database_path: Path
) -> None:
    other = sessions.create(table_id="T3").token  # same table, separate visitor
    set_stock(database_path, token, "parotta", ready_pieces=1)

    mine = confirm(kitchen, token, order(idli=3))
    theirs = confirm(kitchen, other, order(idli=1))

    assert not theirs.replayed
    assert theirs.commit_id != mine.commit_id
    assert stock(database_path, token, "idli") == (0, 23)
    assert stock(database_path, other, "idli") == (3, 24)
    assert kitchen.review(other, order(parotta=10)).can_commit
    assert not kitchen.review(token, order(parotta=10)).can_commit
    assert commit_count(database_path) == 2


# Concurrency and durability


def run_together(count: int, work: Callable[[int], object]) -> list[object]:
    barrier = threading.Barrier(count)
    results: list[object] = [None] * count

    def run(index: int) -> None:
        barrier.wait()
        try:
            results[index] = work(index)
        except Exception as exc:
            results[index] = exc

    threads = [threading.Thread(target=run, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_concurrent_duplicate_confirmations_deduct_once(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    lines = order(idli=3, plain_dosa=2)
    fingerprint = kitchen.review(token, lines).fingerprint

    results = run_together(
        8,
        lambda _: kitchen.commit(
            token, idempotency_key=KEY, lines=lines, expected_fingerprint=fingerprint
        ),
    )

    assert all(isinstance(result, StockCommit) for result in results), results
    assert len({result.commit_id for result in results}) == 1
    assert sorted(result.replayed for result in results) == [False] + [True] * 7
    assert stock(database_path, token, "idli") == (0, 23)
    assert stock(database_path, token, "plain-dosa") == (0, 18)
    assert commit_count(database_path) == 1


def test_concurrent_distinct_confirmations_never_oversell(
    kitchen: KitchenService, token: str, database_path: Path
) -> None:
    lines = order(parotta=4)  # 10 ready, none makeable: two orders fit, not three
    fingerprint = kitchen.review(token, lines).fingerprint

    results = run_together(
        5,
        lambda index: kitchen.commit(
            token,
            idempotency_key=f"order-{index:04d}-confirm",
            lines=lines,
            expected_fingerprint=fingerprint,
        ),
    )

    committed = [result for result in results if isinstance(result, StockCommit)]
    refused = [result for result in results if isinstance(result, StockUnavailable)]
    assert (len(committed), len(refused)) == (2, 3), results
    assert not any(result.replayed for result in committed)
    assert stock(database_path, token, "parotta") == (2, 0)
    assert commit_count(database_path) == 2


def test_a_duplicate_after_a_restart_is_recognised(
    database: Database, sessions: SessionService, clock: FakeClock, token: str, database_path: Path
) -> None:
    first = confirm(KitchenService(sessions), token, order(idli=3))
    database.dispose()

    restarted = Database(database_path)
    try:
        restarted.initialize()
        service = KitchenService(
            SessionService(
                restarted, idle_timeout=timedelta(minutes=30), max_active=10, clock=clock
            )
        )
        again = service.commit(
            token,
            idempotency_key=KEY,
            lines=order(idli=3),
            expected_fingerprint=first.review_fingerprint,
        )
    finally:
        restarted.dispose()

    assert again.replayed
    assert (again.commit_id, again.lines, again.created_at) == (
        first.commit_id,
        first.lines,
        first.created_at,
    )
    assert stock(database_path, token, "idli") == (0, 23)


# The running app


def test_the_app_runs_the_kitchen_on_cookie_sessions_without_a_route(
    client: TestClient, app: FastAPI
) -> None:
    client.post("/api/sessions", json={"tableId": "T1"})
    service: KitchenService = app.state.kitchen

    confirm(service, session_token(client), order(idli=3))

    items = client.get("/api/sessions/current/inventory").json()["items"]
    idli = next(item for item in items if item["foodId"] == "idli")
    assert (idli["readyPieces"], idli["makeablePieces"]) == (0, 23)
    paths = {getattr(route, "path", "") for route in app.routes}
    assert not [path for path in paths if "kitchen" in path or "commit" in path or "order" in path]
