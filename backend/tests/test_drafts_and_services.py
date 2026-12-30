"""Draft orders and simulated table service requests: rules, replay safety and isolation.

Real sessions in a temporary database; no model and no network.
"""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from app.database import Database
from app.drafts import DraftOp, DraftRejected, DraftService
from app.sessions import SessionService
from app.table_service import (
    ServiceRequestConflict,
    ServiceRequestLimit,
    TableRequired,
    TableService,
)

from .support import FakeClock

KEY = "request-key-000001"


@pytest.fixture
def database(database_path: Path) -> Iterator[Database]:
    database = Database(database_path)
    database.initialize()
    yield database
    database.dispose()


@pytest.fixture
def sessions(database: Database, clock: FakeClock) -> SessionService:
    return SessionService(database, idle_timeout=timedelta(minutes=30), max_active=5, clock=clock)


@pytest.fixture
def drafts(sessions: SessionService) -> DraftService:
    return DraftService(sessions)


@pytest.fixture
def table(sessions: SessionService) -> TableService:
    return TableService(sessions, max_per_session=3, repeat_seconds=60)


def key(n: int) -> str:
    return f"request-key-{n:06d}"


def count(database: Database, table_name: str) -> int:
    with database.read() as db:
        return db.execute(text(f"SELECT count(*) FROM {table_name}")).scalar_one()


# --- Drafts -------------------------------------------------------------------------------


def test_a_draft_is_priced_from_the_catalog_and_changed_explicitly(
    drafts: DraftService, sessions: SessionService
) -> None:
    token = sessions.create().token
    assert drafts.get(token).empty

    added = drafts.apply(
        token, [DraftOp("add", "idli", 2), DraftOp("add", "filter-coffee")], request_key=key(1)
    )
    more = drafts.apply(token, [DraftOp("add", "idli", 1)], request_key=key(2))
    changed = drafts.apply(token, [DraftOp("set", "filter-coffee", 3)], request_key=key(3))
    removed = drafts.apply(token, [DraftOp("remove", "idli")], request_key=key(4))

    assert added.draft.quote is not None and added.draft.quote.total_paise == 2 * 3000 + 2500
    assert more.draft.quote is not None
    assert [(line.food_id, line.servings) for line in more.draft.quote.lines] == [
        ("idli", 3),
        ("filter-coffee", 1),
    ]
    assert changed.draft.quote is not None and changed.draft.quote.total_paise == 3000 * 3 + 7500
    assert removed.draft.quote is not None
    assert [line.food_id for line in removed.draft.quote.lines] == ["filter-coffee"]
    assert removed.draft.revision == 4
    cleared = drafts.apply(token, [DraftOp("clear")], request_key=key(5))
    assert cleared.draft.empty and cleared.changed


def test_a_repeated_request_key_changes_nothing(
    drafts: DraftService, sessions: SessionService
) -> None:
    token = sessions.create().token
    first = drafts.apply(token, [DraftOp("add", "idli", 2)], request_key=key(1))
    again = drafts.apply(token, [DraftOp("add", "idli", 2)], request_key=key(1))

    assert (first.replayed, again.replayed) == (False, True)
    assert again.draft.quote is not None and again.draft.quote.lines[0].servings == 2
    assert again.draft.revision == first.draft.revision


@pytest.mark.parametrize(
    ("ops", "reason"),
    [
        ([DraftOp("add", "pizza")], "unknown_dish"),
        ([DraftOp("remove", "idli")], "not_in_draft"),
        ([DraftOp("add", "idli", 15), DraftOp("add", "idli", 6)], "too_many_servings"),
    ],
)
def test_a_rule_breaking_change_is_refused_and_changes_nothing(
    drafts: DraftService, sessions: SessionService, ops: list[DraftOp], reason: str
) -> None:
    token = sessions.create().token
    drafts.apply(token, [DraftOp("add", "tea")], request_key=key(9))

    with pytest.raises(DraftRejected) as refused:
        drafts.apply(token, [DraftOp("add", "filter-coffee"), *ops], request_key=key(10))

    assert refused.value.reason == reason
    view = drafts.get(token)
    assert view.quote is not None and [line.food_id for line in view.quote.lines] == ["tea"]


def test_operations_are_validated_when_built() -> None:
    with pytest.raises(ValueError, match="servings"):
        DraftOp("add", "idli", 0)
    with pytest.raises(TypeError):
        DraftOp("set", "idli", True)
    with pytest.raises(ValueError, match="dish"):
        DraftOp("remove")
    with pytest.raises(ValueError, match="no dish"):
        DraftOp("clear", "idli")


def test_drafts_belong_to_their_session_and_end_with_it(
    drafts: DraftService, sessions: SessionService, database: Database
) -> None:
    mine, theirs = sessions.create().token, sessions.create().token
    drafts.apply(mine, [DraftOp("add", "idli")], request_key=key(1))

    assert drafts.get(theirs).empty
    renewed = sessions.reset(mine).token
    assert drafts.get(renewed).empty and count(database, "order_drafts") == 0


def test_a_draft_never_touches_stock(
    drafts: DraftService, sessions: SessionService, database: Database
) -> None:
    token = sessions.create().token
    before = sessions.inventory(token)

    drafts.apply(token, [DraftOp("add", "chicken-biryani", 20)], request_key=key(1))

    assert sessions.inventory(token) == before
    assert count(database, "kitchen_commits") == 0


# --- Table service ------------------------------------------------------------------------


def test_requests_go_to_the_sessions_table_and_replay_by_key(
    table: TableService, sessions: SessionService
) -> None:
    token = sessions.create(table_id="T4").token

    first = table.request(token, "water", request_key=key(1), source="button")
    again = table.request(token, "water", request_key=key(1), source="button")

    assert (first.table_id, first.kind, first.status, first.simulated) == (
        "T4",
        "water",
        "requested",
        True,
    )
    assert again.replayed and again.request_id == first.request_id
    with pytest.raises(ServiceRequestConflict):
        table.request(token, "bill", request_key=key(1), source="button")


def test_a_repeat_within_the_window_returns_the_open_request(
    table: TableService, sessions: SessionService, clock: FakeClock, database: Database
) -> None:
    token = sessions.create(table_id="T1").token
    first = table.request(token, "tissues", request_key=key(1), source="button")
    clock.advance(seconds=30)
    repeat = table.request(token, "tissues", request_key=key(2), source="assistant")
    clock.advance(seconds=31)
    later = table.request(token, "tissues", request_key=key(3), source="button")

    assert repeat.already_requested and repeat.request_id == first.request_id
    assert not later.already_requested and later.request_id != first.request_id
    assert count(database, "service_requests") == 2


def test_no_table_and_too_many_requests_are_refused(
    table: TableService, sessions: SessionService
) -> None:
    seatless = sessions.create().token
    with pytest.raises(TableRequired):
        table.request(seatless, "water", request_key=key(1), source="button")

    token = sessions.create(table_id="T2").token
    for n, kind in enumerate(("water", "bill", "cutlery")):
        table.request(token, kind, request_key=key(10 + n), source="button")
    with pytest.raises(ServiceRequestLimit):
        table.request(token, "cleaning", request_key=key(20), source="button")
    with pytest.raises(ValueError):
        table.request(token, "massage", request_key=key(21), source="button")
    with pytest.raises(ValueError):
        table.request(token, "water", request_key="short", source="button")


def test_service_records_are_isolated_and_end_with_the_session(
    table: TableService, sessions: SessionService, database: Database
) -> None:
    mine = sessions.create(table_id="T3").token
    theirs = sessions.create(table_id="T3").token
    table.request(mine, "water", request_key=key(1), source="button")

    # The same key in another session is another request, not a replay.
    other = table.request(theirs, "water", request_key=key(1), source="button")
    assert not other.replayed and count(database, "service_requests") == 2

    sessions.reset(mine)
    assert count(database, "service_requests") == 1
