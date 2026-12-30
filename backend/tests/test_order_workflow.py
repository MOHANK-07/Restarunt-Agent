"""Order review and confirmation: real LangGraph pauses, explicit decisions, atomic orders.

Real sessions in a temporary database, the real kitchen engine and LangGraph's
in-memory checkpointer. No model, no network and no HTTP (Phase 7B wires routes).
"""

import itertools
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import app.ordering.store as store_module
from app.database import Database
from app.drafts import DraftOp, DraftService
from app.kitchen_service import IdempotencyConflict
from app.ordering import (
    DecisionRejected,
    NothingToReview,
    OrderNotFound,
    OrderWorkflow,
    ReviewBusy,
    ReviewClosed,
    ReviewExpired,
    ReviewNotFound,
    StaleReview,
    WorkflowResult,
)
from app.ordering.service import REVIEW_TTL
from app.sessions import SessionExpired, SessionService, hash_token

from .support import FakeClock

_keys = itertools.count(1)


def key(prefix: str = "key") -> str:
    return f"test-{prefix}-{next(_keys):08d}"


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


def count(path: Path, table: str) -> int:
    [(total,)] = sql(path, f"SELECT count(*) FROM {table}")
    return total


@pytest.fixture
def database(database_path: Path, tmp_path: Path) -> Iterator[Database]:
    assert database_path.resolve().is_relative_to(tmp_path.resolve())
    database = Database(database_path)
    database.initialize()
    yield database
    database.dispose()


@pytest.fixture
def sessions(database: Database, clock: FakeClock) -> SessionService:
    return SessionService(database, idle_timeout=timedelta(minutes=30), max_active=10, clock=clock)


@pytest.fixture
def drafts(sessions: SessionService) -> DraftService:
    return DraftService(sessions)


@pytest.fixture
def workflow(sessions: SessionService, clock: FakeClock) -> OrderWorkflow:
    return OrderWorkflow(sessions, max_sessions=10, clock=clock)


@pytest.fixture
def token(sessions: SessionService) -> str:
    return sessions.create(table_id="T3", guest_count=2).token


@pytest.fixture
def order_draft(drafts: DraftService) -> Callable[..., None]:
    """Replace the session's draft; keyword names use ``_`` for ``-`` in dish IDs."""

    def set_draft(token: str, **servings: int) -> None:
        ops = [DraftOp("clear")]
        ops += [DraftOp("set", food.replace("_", "-"), count) for food, count in servings.items()]
        drafts.apply(token, ops, request_key=key("draft"))

    return set_draft


def line(result: WorkflowResult, food_id: str) -> dict[str, Any]:
    assert result.review is not None
    return next(line for line in result.review["lines"] if line["food_id"] == food_id)


def confirm(workflow: OrderWorkflow, token: str, result: WorkflowResult, idem: str | None = None):
    assert result.review is not None
    return workflow.confirm(
        token,
        result.review["review_id"],
        version=result.review["version"],
        idempotency_key=idem or key("confirm"),
    )


def decide(workflow: OrderWorkflow, token: str, result: WorkflowResult, **decision: Any):
    assert result.review is not None
    return workflow.decide(
        token, result.review["review_id"], decision, version=result.review["version"]
    )


# The pause and the confirmation


def test_a_review_pauses_at_a_real_interrupt_with_the_validated_summary(
    workflow: OrderWorkflow, token: str, order_draft, database_path: Path
) -> None:
    order_draft(token, veg_meals=2)
    stock_before = all_stock(database_path)

    started = workflow.start(token, request_key=key("start"))

    review = started.review
    assert started.outcome == "started" and review is not None
    assert (review["status"], review["version"], review["outcome"]) == (
        "ready_to_confirm",
        1,
        "available",
    )
    assert (review["table_id"], review["guest_count"], review["draft_revision"]) == ("T3", 2, 1)
    meals = line(started, "veg-meals")
    assert (meals["servings"], meals["unit_price_paise"], meals["subtotal_paise"]) == (
        2,
        12000,
        24000,
    )
    assert (meals["serving"], meals["from_ready_pieces"], meals["minutes"]) == ("standard", 2, 3)
    assert (review["total_paise"], review["estimated_minutes"], review["pending"]) == (24000, 3, [])
    assert review["actions"] == ["cancel", "confirm", "edit"]
    # A genuine LangGraph pause: the checkpoint waits at the interrupt with this summary.
    snapshot = workflow.graph.get_state(workflow._config(review["review_id"]))
    assert snapshot.next == ("await_customer",)
    assert [pending.value for pending in snapshot.interrupts] == [review]
    # Reviewing reserves and deducts nothing.
    assert all_stock(database_path) == stock_before
    assert count(database_path, "kitchen_commits") == count(database_path, "orders") == 0


def test_confirmation_resumes_the_checkpoint_and_places_the_order_once(
    workflow: OrderWorkflow, token: str, order_draft, drafts: DraftService, database_path: Path
) -> None:
    order_draft(token, veg_meals=2)
    started = workflow.start(token, request_key=key("start"))
    idem = key("confirm")

    placed = confirm(workflow, token, started, idem)

    assert placed.outcome == "confirmed" and placed.order is not None
    order = placed.order
    assert (order.table_id, order.guest_count, order.total_paise, order.estimated_minutes) == (
        "T3",
        2,
        24000,
        3,
    )
    assert [(item.food_id, item.servings, item.serving) for item in order.lines] == [
        ("veg-meals", 2, "standard")
    ]
    assert not order.replayed and order.simulated
    assert placed.review is not None and placed.review["status"] == "confirmed"
    assert stock(database_path, token, "veg-meals") == (18, 20)
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 1
    assert sql(database_path, "SELECT food_id, servings, serving FROM order_items") == [
        ("veg-meals", 2, "standard")
    ]
    # The placed order empties the draft, as the frontend clears its cart.
    assert drafts.get(token).empty and drafts.get(token).revision == 2

    # A repeated confirmation returns the same order and deducts nothing more.
    again = confirm(workflow, token, started, idem)
    assert again.outcome == "confirmed" and again.order is not None
    assert again.order.order_id == order.order_id and again.order.replayed
    # Another key for the same review cannot place a second order.
    with pytest.raises(ReviewClosed) as closed:
        confirm(workflow, token, started)
    assert closed.value.status == "confirmed" and closed.value.order is not None
    assert closed.value.order.order_id == order.order_id
    with pytest.raises(ReviewClosed):
        decide(workflow, token, started, kind="cancel")
    assert stock(database_path, token, "veg-meals") == (18, 20)
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 1
    assert workflow.orders(token) == (workflow.order(token, order.order_id),)


def test_a_partly_ready_dish_needs_an_explicit_serving_choice(
    workflow: OrderWorkflow, token: str, order_draft, database_path: Path
) -> None:
    order_draft(token, idli=3)  # 6 idlis, 5 ready
    started = workflow.start(token, request_key=key("start"))

    assert started.review is not None
    assert (started.review["status"], started.review["outcome"]) == ("awaiting_customer", "partial")
    assert started.review["pending"] == [{"kind": "serving", "food_id": "idli"}]
    idli = line(started, "idli")
    assert idli["serving"] is None
    assert idli["options"] == [
        {
            "kind": "split",
            "now_pieces": 5,
            "now_minutes": 2,
            "later_pieces": 1,
            "later_minutes": 17,
        },
        {"kind": "together", "minutes": 17},
    ]
    with pytest.raises(DecisionRejected) as refused:
        confirm(workflow, token, started)
    assert refused.value.reason == "not_ready"

    together = decide(workflow, token, started, kind="serve", food_id="idli", mode="together")
    assert together.outcome == "applied" and together.review is not None
    assert (together.review["version"], together.review["status"]) == (2, "ready_to_confirm")
    assert line(together, "idli")["serving"] == "together"
    # The customer may change their mind; every change is a new version.
    split = decide(workflow, token, together, kind="serve", food_id="idli", mode="split")
    assert split.review is not None and split.review["version"] == 3
    assert line(split, "idli")["serving"] == "split"

    placed = confirm(workflow, token, split)

    assert placed.order is not None
    [item] = placed.order.lines
    assert (item.serving, item.from_ready_pieces, item.fresh_pieces) == ("split", 5, 1)
    assert (item.ready_minutes, item.minutes) == (2, 17)
    assert stock(database_path, token, "idli") == (0, 23)
    assert sql(database_path, "SELECT serving, ready_minutes, minutes FROM order_items") == [
        ("split", 2, 17)
    ]


def test_unavailable_dishes_are_replaced_reduced_or_removed_and_recalculated(
    workflow: OrderWorkflow, token: str, order_draft, drafts: DraftService, database_path: Path
) -> None:
    order_draft(token, medu_vada=1, parotta=12, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))

    assert started.review is not None and started.review["outcome"] == "unavailable"
    assert started.review["pending"] == [
        {"kind": "unavailable", "food_id": "medu-vada"},
        {"kind": "unavailable", "food_id": "parotta"},
    ]
    vada, parotta = line(started, "medu-vada"), line(started, "parotta")
    assert (vada["status"], parotta["status"]) == ("sold_out", "insufficient")
    assert [option["kind"] for option in vada["options"]] == ["replace", "remove"]
    assert parotta["options"][0] == {"kind": "reduce", "servings": 10}
    replacement = vada["options"][0]["replacements"][0]

    replaced = decide(
        workflow,
        token,
        started,
        kind="replace",
        food_id="medu-vada",
        replacement_id=replacement["food_id"],
    )
    assert replaced.outcome == "applied" and replaced.review is not None
    assert replaced.review["version"] == 2 and replaced.review["draft_revision"] == 2
    foods = [entry["food_id"] for entry in replaced.review["lines"]]
    assert "medu-vada" not in foods and replacement["food_id"] in foods
    assert line(replaced, replacement["food_id"])["servings"] == 1
    assert {"kind": "unavailable", "food_id": "parotta"} in replaced.review["pending"]

    reduced = decide(workflow, token, replaced, kind="reduce", food_id="parotta")
    assert reduced.review is not None and reduced.review["version"] == 3
    assert (line(reduced, "parotta")["servings"], line(reduced, "parotta")["status"]) == (
        10,
        "available",
    )
    assert not [entry for entry in reduced.review["pending"] if entry["kind"] == "unavailable"]
    # The draft holds every change, so chat and the cart see the same order.
    view = drafts.get(token)
    assert view.revision == 3 and view.quote is not None
    assert {(entry.food_id, entry.servings) for entry in view.quote.lines} == {
        ("parotta", 10),
        ("veg-meals", 1),
        (replacement["food_id"], 1),
    }
    assert count(database_path, "kitchen_commits") == 0


def test_removing_an_unavailable_dish_recalculates_and_an_empty_order_ends_the_review(
    workflow: OrderWorkflow, token: str, order_draft, drafts: DraftService, sessions
) -> None:
    order_draft(token, medu_vada=1, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))

    removed = decide(workflow, token, started, kind="remove", food_id="medu-vada")

    assert removed.review is not None
    assert (removed.review["status"], [entry["food_id"] for entry in removed.review["lines"]]) == (
        "ready_to_confirm",
        ["veg-meals"],
    )

    other = sessions.create(table_id="T1").token
    order_draft(other, medu_vada=2)
    only = workflow.start(other, request_key=key("start"))
    emptied = decide(workflow, other, only, kind="remove", food_id="medu-vada")
    assert (emptied.outcome, emptied.reason) == ("editing", "empty")
    assert emptied.review is not None and emptied.review["status"] == "editing"
    assert drafts.get(other).empty


def test_a_busy_kitchen_needs_the_longer_wait_accepted(
    workflow: OrderWorkflow, token: str, order_draft, database_path: Path
) -> None:
    order_draft(token, plain_dosa=1, masala_dosa=1, ghee_roast=1, gobi_65=1)
    started = workflow.start(token, request_key=key("start"))

    review = started.review
    assert review is not None and (review["outcome"], review["busy"]) == ("busy", True)
    assert review["pending"] == [{"kind": "busy", "food_id": None}]
    assert review["options"] == [
        {
            "kind": "continue",
            "minutes": review["estimated_minutes"],
            "normal_minutes": review["normal_minutes"],
        }
    ]
    assert review["estimated_minutes"] > review["normal_minutes"]

    accepted = decide(workflow, token, started, kind="continue")

    assert accepted.review is not None
    assert (accepted.review["status"], accepted.review["busy_accepted"]) == (
        "ready_to_confirm",
        True,
    )
    with pytest.raises(DecisionRejected):
        decide(workflow, token, accepted, kind="continue")
    placed = confirm(workflow, token, accepted)
    assert placed.order is not None
    assert placed.order.estimated_minutes == review["estimated_minutes"]
    assert stock(database_path, token, "plain-dosa") == (0, 19)


# Stale, invalid and invalidated decisions


def test_decisions_must_name_the_current_version(
    workflow: OrderWorkflow, token: str, order_draft
) -> None:
    order_draft(token, idli=3)
    started = workflow.start(token, request_key=key("start"))
    assert started.review is not None
    review_id = started.review["review_id"]
    serve = {"kind": "serve", "food_id": "idli", "mode": "split"}

    for version in (0, 2):
        with pytest.raises(StaleReview) as stale:
            workflow.decide(token, review_id, serve, version=version)
        assert stale.value.review == started.review
    for wrong in (None, "1", True):
        with pytest.raises(TypeError):
            workflow.decide(token, review_id, serve, version=wrong)  # type: ignore[arg-type]
    chosen = workflow.decide(token, review_id, serve, version=1)
    with pytest.raises(StaleReview) as stale:
        workflow.confirm(token, review_id, version=1, idempotency_key=key("confirm"))
    assert stale.value.review == chosen.review

    assert workflow.review(token, review_id).review == chosen.review


@pytest.mark.parametrize(
    "decision",
    [
        {"kind": "confirm"},
        {"kind": "explode"},
        {"kind": "serve", "food_id": "idli"},
        {"kind": "serve", "food_id": "idli", "mode": "split", "extra": 1},
        {"kind": "serve", "food_id": "Idli; DROP", "mode": "split"},
        {"kind": "reduce", "food_id": 7},
        "cancel",
    ],
)
def test_malformed_decisions_are_refused_before_resuming(
    workflow: OrderWorkflow, token: str, order_draft, decision: object
) -> None:
    order_draft(token, idli=3)
    started = workflow.start(token, request_key=key("start"))
    assert started.review is not None

    with pytest.raises(ValidationError):
        workflow.decide(token, started.review["review_id"], decision, version=1)  # type: ignore[arg-type]

    assert workflow.review(token, started.review["review_id"]).review == started.review


@pytest.mark.parametrize(
    ("decision", "reason"),
    [
        ({"kind": "serve", "food_id": "veg-meals", "mode": "split"}, "not_applicable"),
        ({"kind": "remove", "food_id": "veg-meals"}, "not_applicable"),
        ({"kind": "reduce", "food_id": "medu-vada"}, "not_applicable"),
        ({"kind": "replace", "food_id": "medu-vada", "replacement_id": "tea"}, "not_offered"),
        ({"kind": "remove", "food_id": "chapati"}, "not_in_order"),
        ({"kind": "continue"}, "not_applicable"),
    ],
)
def test_decisions_the_review_does_not_offer_change_nothing(
    workflow: OrderWorkflow,
    token: str,
    order_draft,
    drafts: DraftService,
    decision: dict[str, Any],
    reason: str,
) -> None:
    order_draft(token, medu_vada=1, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    assert started.review is not None

    with pytest.raises(DecisionRejected) as refused:
        workflow.decide(token, started.review["review_id"], decision, version=1)

    assert refused.value.reason == reason
    assert workflow.review(token, started.review["review_id"]).review == started.review
    assert drafts.get(token).revision == 1


def test_a_chat_edit_invalidates_the_review_and_confirmation_recalculates(
    workflow: OrderWorkflow, token: str, drafts: DraftService, order_draft, database_path: Path
) -> None:
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    # The assistant changes the draft while the review waits.
    drafts.apply(token, [DraftOp("add", "idli", 3)], request_key=key("chat"))

    changed = confirm(workflow, token, started)

    assert (changed.outcome, changed.reason, changed.order) == ("changed", "draft_changed", None)
    assert changed.review is not None
    assert (changed.review["version"], changed.review["draft_revision"]) == (2, 2)
    assert changed.review["status"] == "awaiting_customer"
    assert [entry["food_id"] for entry in changed.review["lines"]] == ["veg-meals", "idli"]
    assert count(database_path, "kitchen_commits") == count(database_path, "orders") == 0
    # The old version can no longer be confirmed; the new one can, after the choice.
    with pytest.raises(StaleReview):
        confirm(workflow, token, started)
    split = decide(workflow, token, changed, kind="serve", food_id="idli", mode="split")
    placed = confirm(workflow, token, split)
    assert placed.order is not None and len(placed.order.lines) == 2


def test_seating_or_kitchen_changes_invalidate_the_review(
    workflow: OrderWorkflow, token: str, order_draft, sessions: SessionService, database_path: Path
) -> None:
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    sessions.update_seating(token, table_id="T5", guest_count=4)

    moved = confirm(workflow, token, started)

    assert (moved.outcome, moved.reason) == ("changed", "seating_changed")
    assert moved.review is not None
    assert (moved.review["table_id"], moved.review["guest_count"]) == ("T5", 4)

    set_stock(database_path, token, "veg-meals", ready_pieces=0, makeable_pieces=0)
    gone = confirm(workflow, token, moved)

    assert (gone.outcome, gone.reason) == ("changed", "kitchen_changed")
    assert gone.review is not None and gone.review["outcome"] == "unavailable"
    assert count(database_path, "kitchen_commits") == count(database_path, "orders") == 0


# Cancel, edit and abandoned reviews


def test_cancel_never_deducts_and_clears_only_the_reviewed_draft(
    workflow: OrderWorkflow,
    token: str,
    order_draft,
    drafts: DraftService,
    sessions: SessionService,
    database_path: Path,
) -> None:
    order_draft(token, veg_meals=1, idli=3)
    stock_before = all_stock(database_path)
    started = workflow.start(token, request_key=key("start"))

    cancelled = workflow.decide(token, started.review["review_id"], {"kind": "cancel"}, version=1)  # type: ignore[index]

    assert cancelled.outcome == "cancelled" and cancelled.review is not None
    assert cancelled.review["status"] == "cancelled" and cancelled.review["actions"] == []
    assert drafts.get(token).empty
    with pytest.raises(ReviewClosed) as closed:
        confirm(workflow, token, started)
    assert closed.value.status == "cancelled"

    # A draft changed after the review is a newer order: cancelling the old review keeps it.
    other = sessions.create(table_id="T2").token
    order_draft(other, veg_meals=1)
    review = workflow.start(other, request_key=key("start"))
    drafts.apply(other, [DraftOp("add", "chapati")], request_key=key("chat"))
    workflow.decide(other, review.review["review_id"], {"kind": "cancel"}, version=1)  # type: ignore[index]
    assert drafts.get(other).revision == 2 and not drafts.get(other).empty

    assert all_stock(database_path)[: len(stock_before)] == stock_before
    assert count(database_path, "kitchen_commits") == count(database_path, "orders") == 0


def test_edit_closes_the_review_and_keeps_the_draft(
    workflow: OrderWorkflow, token: str, order_draft, drafts: DraftService
) -> None:
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    assert started.review is not None

    with pytest.raises(StaleReview):  # edit names the version it answers, too
        workflow.decide(token, started.review["review_id"], {"kind": "edit"}, version=99)
    edited = workflow.decide(token, started.review["review_id"], {"kind": "edit"}, version=1)

    assert edited.outcome == "editing" and edited.review is not None
    assert edited.review["status"] == "editing"
    assert drafts.get(token).revision == 1 and not drafts.get(token).empty
    with pytest.raises(ReviewClosed) as closed:
        confirm(workflow, token, started)
    assert closed.value.status == "editing"
    assert workflow.start(token, request_key=key("start")).outcome == "started"


def test_an_abandoned_review_expires_without_deducting_and_is_swept(
    workflow: OrderWorkflow, token: str, order_draft, clock: FakeClock, database_path: Path
) -> None:
    order_draft(token, veg_meals=1)
    stock_before = all_stock(database_path)
    started = workflow.start(token, request_key=key("start"))
    clock.advance(seconds=REVIEW_TTL.total_seconds())

    with pytest.raises(ReviewExpired):
        confirm(workflow, token, started)
    with pytest.raises(ReviewNotFound):
        confirm(workflow, token, started)

    abandoned = workflow.start(token, request_key=key("start"))
    clock.advance(seconds=REVIEW_TTL.total_seconds())
    assert workflow.sweep() == 1
    with pytest.raises(ReviewNotFound):
        workflow.review(token, abandoned.review["review_id"])  # type: ignore[index]
    assert workflow.stats()["threads"] == 0
    assert all_stock(database_path) == stock_before
    assert count(database_path, "kitchen_commits") == 0


def test_a_repeated_start_after_the_timeout_is_expired_and_a_retry_reviews_afresh(
    workflow: OrderWorkflow, token: str, order_draft, clock: FakeClock, database_path: Path
) -> None:
    order_draft(token, veg_meals=1)
    start_key = key("start")
    first = workflow.start(token, request_key=start_key)
    stock_before = all_stock(database_path)
    clock.advance(seconds=REVIEW_TTL.total_seconds() - 1)
    assert workflow.start(token, request_key=start_key).review == first.review  # still valid
    clock.advance(seconds=1)

    with pytest.raises(ReviewExpired):
        workflow.start(token, request_key=start_key)

    assert workflow.stats()["threads"] == 0
    retry = workflow.start(token, request_key=start_key)
    assert retry.outcome == "started" and retry.review is not None and first.review is not None
    assert retry.review["review_id"] != first.review["review_id"]
    assert retry.review["draft_revision"] == first.review["draft_revision"]
    assert all_stock(database_path) == stock_before
    assert count(database_path, "kitchen_commits") == count(database_path, "orders") == 0


def test_unreviewable_drafts_are_refused(
    workflow: OrderWorkflow, sessions: SessionService, order_draft, database_path: Path
) -> None:
    seated = sessions.create(table_id="T4").token
    with pytest.raises(NothingToReview) as empty:
        workflow.start(seated, request_key=key("start"))
    assert empty.value.reason == "empty"

    unseated = sessions.create().token
    order_draft(unseated, veg_meals=1)
    with pytest.raises(NothingToReview) as no_table:
        workflow.start(unseated, request_key=key("start"))
    assert no_table.value.reason == "table_required"

    order_draft(seated, veg_meals=1)
    sql(
        database_path,
        "UPDATE order_drafts SET lines = ? WHERE session_id = ?",
        '[{"food_id": "retired-dish", "servings": 1}]',
        session_id(database_path, seated),
    )
    with pytest.raises(NothingToReview) as unknown:
        workflow.start(seated, request_key=key("start"))
    assert unknown.value.reason == "unknown_dish"
    assert workflow.stats()["threads"] == 0


# Ownership, replacement, reset and restart


def test_reviews_and_orders_belong_to_their_session(
    workflow: OrderWorkflow, token: str, sessions: SessionService, order_draft, database_path: Path
) -> None:
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    assert started.review is not None
    review_id = started.review["review_id"]
    intruder = sessions.create(table_id="T3").token
    order_draft(intruder, veg_meals=1)

    with pytest.raises(ReviewNotFound):
        workflow.review(intruder, review_id)
    with pytest.raises(ReviewNotFound):
        workflow.decide(intruder, review_id, {"kind": "cancel"}, version=1)
    with pytest.raises(ReviewNotFound):
        workflow.confirm(intruder, review_id, version=1, idempotency_key=key("confirm"))
    assert count(database_path, "kitchen_commits") == 0

    placed = confirm(workflow, token, started)
    assert placed.order is not None
    with pytest.raises(OrderNotFound):
        workflow.order_status(intruder, placed.order.order_id)
    with pytest.raises(OrderNotFound):
        workflow.order(intruder, "not-an-order-id-that-exists")
    assert workflow.orders(intruder) == ()


def test_a_new_start_replaces_the_open_review_and_a_repeat_returns_it(
    workflow: OrderWorkflow, token: str, order_draft
) -> None:
    order_draft(token, veg_meals=1)
    start_key = key("start")
    first = workflow.start(token, request_key=start_key)
    repeat = workflow.start(token, request_key=start_key)
    assert repeat.outcome == "replayed" and repeat.review == first.review

    second = workflow.start(token, request_key=key("start"))

    assert second.review is not None and first.review is not None
    assert second.review["review_id"] != first.review["review_id"]
    with pytest.raises(ReviewNotFound):
        confirm(workflow, token, first)
    assert workflow.stats()["threads"] == 1


def test_a_session_reset_or_expiry_ends_its_review(
    workflow: OrderWorkflow,
    token: str,
    sessions: SessionService,
    order_draft,
    clock: FakeClock,
    database_path: Path,
) -> None:
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    fresh = sessions.reset(token).token

    with pytest.raises(SessionExpired):
        confirm(workflow, token, started)
    with pytest.raises(ReviewNotFound):
        confirm(workflow, fresh, started)

    order_draft(fresh, veg_meals=1)
    review = workflow.start(fresh, request_key=key("start"))
    clock.advance(minutes=31)
    with pytest.raises(SessionExpired):
        confirm(workflow, fresh, review)
    # Both sessions ended: the one replaced by the reset and the expired one.
    assert workflow.sweep() == 2 and workflow.stats() == {
        "sessions": 0,
        "threads": 0,
        "checkpoints": 0,
        "blobs": 0,
        "writes": 0,
    }
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 0


def test_a_restart_loses_open_reviews_but_replays_placed_orders(
    database: Database,
    database_path: Path,
    sessions: SessionService,
    workflow: OrderWorkflow,
    token: str,
    order_draft,
    clock: FakeClock,
) -> None:
    order_draft(token, veg_meals=1)
    placed_review = workflow.start(token, request_key=key("start"))
    idem = key("confirm")
    placed = confirm(workflow, token, placed_review, idem)
    other = sessions.create(table_id="T6").token
    order_draft(other, veg_meals=1)
    open_review = workflow.start(other, request_key=key("start"))
    database.dispose()

    restarted = Database(database_path)
    restarted.initialize()
    try:
        new_sessions = SessionService(
            restarted, idle_timeout=timedelta(minutes=30), max_active=10, clock=clock
        )
        after = OrderWorkflow(new_sessions, max_sessions=10, clock=clock)

        replay = confirm(after, token, placed_review, idem)
        assert replay.order is not None and placed.order is not None
        assert replay.order.order_id == placed.order.order_id and replay.order.replayed
        with pytest.raises(ReviewClosed):
            confirm(after, token, placed_review)
        with pytest.raises(ReviewNotFound):
            confirm(after, other, open_review)
        with pytest.raises(IdempotencyConflict):
            confirm(after, token, open_review, idem)
        assert after.order_status(token, placed.order.order_id).stage == "received"
    finally:
        restarted.dispose()

    assert stock(database_path, token, "veg-meals") == (19, 20)
    assert stock(database_path, other, "veg-meals") == (20, 20)
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 1


# Races, failures and replay


def _together(count_: int, target: Callable[[int], object]) -> list[object]:
    """Run ``target(i)`` in ``count_`` threads released at once; results or exceptions."""
    barrier = threading.Barrier(count_)
    results: list[object] = [None] * count_

    def run(index: int) -> None:
        barrier.wait()
        try:
            results[index] = target(index)
        except Exception as exc:
            results[index] = exc

    threads = [threading.Thread(target=run, args=(index,)) for index in range(count_)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_concurrent_confirmations_place_one_order(
    workflow: OrderWorkflow, token: str, sessions: SessionService, order_draft, database_path: Path
) -> None:
    order_draft(token, veg_meals=2)
    started = workflow.start(token, request_key=key("start"))
    idem = key("confirm")

    same_key = _together(6, lambda _: confirm(workflow, token, started, idem))

    assert all(isinstance(result, WorkflowResult) for result in same_key)
    orders = {result.order.order_id for result in same_key}  # type: ignore[union-attr]
    assert len(orders) == 1
    assert sum(not result.order.replayed for result in same_key) == 1  # type: ignore[union-attr]

    other = sessions.create(table_id="T7").token
    order_draft(other, veg_meals=2)
    review = workflow.start(other, request_key=key("start"))
    own_keys = _together(6, lambda _: confirm(workflow, other, review))

    winners = [result for result in own_keys if isinstance(result, WorkflowResult)]
    losers = [result for result in own_keys if isinstance(result, ReviewClosed)]
    assert len(winners) == 1 and len(losers) == 5
    assert {loser.order.order_id for loser in losers} == {winners[0].order.order_id}  # type: ignore[union-attr]
    for session_token in (token, other):
        assert stock(database_path, session_token, "veg-meals") == (18, 20)
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 2


def test_cancel_racing_confirm_leaves_exactly_one_outcome(
    workflow: OrderWorkflow, sessions: SessionService, order_draft, database_path: Path
) -> None:
    for _ in range(4):
        racer = sessions.create(table_id="T1").token
        order_draft(racer, veg_meals=1)
        started = workflow.start(racer, request_key=key("start"))
        assert started.review is not None

        def act(index: int, racer: str = racer, started: WorkflowResult = started) -> object:
            if index == 0:
                return confirm(workflow, racer, started)
            return workflow.decide(
                racer, started.review["review_id"], {"kind": "cancel"}, version=1
            )  # type: ignore[index]

        confirmed, cancelled = _together(2, act)

        if isinstance(confirmed, WorkflowResult):
            assert isinstance(cancelled, ReviewClosed) and cancelled.status == "confirmed"
            assert stock(database_path, racer, "veg-meals") == (19, 20)
        else:
            assert isinstance(confirmed, ReviewClosed) and confirmed.status == "cancelled"
            assert isinstance(cancelled, WorkflowResult) and cancelled.outcome == "cancelled"
            assert stock(database_path, racer, "veg-meals") == (20, 20)
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") <= 4


def test_a_failed_confirmation_rolls_back_and_the_same_key_succeeds_later(
    workflow: OrderWorkflow,
    token: str,
    order_draft,
    drafts: DraftService,
    database_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    stock_before = all_stock(database_path)
    real_apply = store_module.apply_in_session

    def broken(*args: Any, **kwargs: Any) -> Any:
        # After the stock deduction and the order rows: the last write of the transaction.
        raise sqlite3.OperationalError(f"disk I/O error for {token}")

    monkeypatch.setattr(store_module, "apply_in_session", broken)
    idem = key("confirm")
    with caplog.at_level(logging.WARNING):
        failed = confirm(workflow, token, started, idem)

    assert (failed.outcome, failed.reason, failed.order) == ("failed", "unavailable", None)
    assert failed.review == started.review  # same version, still ready to confirm
    assert all_stock(database_path) == stock_before
    assert count(database_path, "orders") == count(database_path, "kitchen_commits") == 0
    assert drafts.get(token).revision == 1
    assert "Order confirmation failed: sqlite3.OperationalError" in caplog.text
    assert token not in caplog.text

    monkeypatch.setattr(store_module, "apply_in_session", real_apply)
    placed = confirm(workflow, token, started, idem)
    assert placed.outcome == "confirmed" and placed.order is not None
    assert not placed.order.replayed
    assert stock(database_path, token, "veg-meals") == (19, 20)


def test_a_run_that_fails_midway_cannot_be_resumed(
    workflow: OrderWorkflow,
    token: str,
    order_draft,
    database_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order_draft(token, idli=3)
    started = workflow.start(token, request_key=key("start"))

    def broken(self: object, token: str, progress: object = None) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr(store_module.OrderStore, "load", broken)
    with pytest.raises(RuntimeError):
        decide(workflow, token, started, kind="serve", food_id="idli", mode="split")
    monkeypatch.undo()

    with pytest.raises(ReviewNotFound):
        workflow.review(token, started.review["review_id"])  # type: ignore[index]
    assert workflow.start(token, request_key=key("start")).outcome == "started"
    assert count(database_path, "kitchen_commits") == 0


def test_a_request_waiting_too_long_for_the_session_lock_is_refused(
    sessions: SessionService, token: str, order_draft, clock: FakeClock
) -> None:
    workflow = OrderWorkflow(sessions, max_sessions=10, clock=clock, lock_timeout=0.05)
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    public_id = sessions.current(token).public_id

    with workflow._hold(public_id), pytest.raises(ReviewBusy):
        confirm(workflow, token, started)


# Status, credentials and memory


def test_order_status_follows_the_clock_without_timers(
    workflow: OrderWorkflow, token: str, order_draft, clock: FakeClock
) -> None:
    order_draft(token, idli=3)
    started = workflow.start(token, request_key=key("start"))
    split = decide(workflow, token, started, kind="serve", food_id="idli", mode="split")
    placed = confirm(workflow, token, split)
    assert placed.order is not None and placed.order.estimated_minutes == 17
    order_id = placed.order.order_id

    stages = []
    for seconds in (0, 60, 12 * 60, 61, 3 * 60):
        clock.advance(seconds=seconds)
        status = workflow.order_status(token, order_id)
        stages.append((status.stage, status.minutes_remaining))

    assert stages == [
        ("received", 17),
        ("preparing", 16),
        ("preparing", 4),
        ("almost_ready", 3),
        ("ready", 0),
    ]
    assert status.simulated and status.order_id == order_id


def test_checkpoints_and_logs_hold_no_credentials(
    workflow: OrderWorkflow, token: str, order_draft, caplog: pytest.LogCaptureFixture
) -> None:
    order_draft(token, idli=3)
    with caplog.at_level(logging.DEBUG):
        started = workflow.start(token, request_key=key("start"))
        split = decide(workflow, token, started, kind="serve", food_id="idli", mode="split")
        values = workflow.graph.get_state(workflow._config(split.review["review_id"])).values  # type: ignore[index]
        confirm(workflow, token, split)

    secrets_ = (token.encode(), hash_token(token).encode())
    saver = workflow.saver
    stored = [
        *(
            blob
            for namespaces in saver.storage.values()
            for chain in namespaces.values()
            for entry in chain.values()
            for blob in (entry[0][1], entry[1][1])
        ),
        *(value[1] for value in saver.blobs.values()),
        *(write[2][1] for writes in saver.writes.values() for write in writes.values()),
    ]
    assert stored and all(isinstance(blob, bytes) for blob in stored)
    assert not [blob for blob in stored for secret in secrets_ if secret in blob]
    assert "token" not in values and token not in repr(values)
    assert token not in caplog.text and hash_token(token) not in caplog.text


def test_review_memory_is_bounded(sessions: SessionService, order_draft, clock: FakeClock) -> None:
    workflow = OrderWorkflow(sessions, max_sessions=2, clock=clock)
    tokens = [sessions.create(table_id="T1").token for _ in range(3)]
    reviews = []
    for session_token in tokens:
        order_draft(session_token, idli=3)
        started = workflow.start(session_token, request_key=key("start"))
        reviews.append(
            decide(workflow, session_token, started, kind="serve", food_id="idli", mode="split")
        )

    stats = workflow.stats()
    assert stats["sessions"] == stats["threads"] == stats["checkpoints"] == 2
    with pytest.raises(ReviewNotFound):  # least recently used, evicted
        confirm(workflow, tokens[0], reviews[0])
    assert confirm(workflow, tokens[2], reviews[2]).outcome == "confirmed"
    assert workflow.stats()["threads"] == 1  # the second session's review made room

    sessions.reset(tokens[2])
    assert workflow.sweep() == 1
    assert workflow.stats()["threads"] == 0


def test_a_cancel_after_a_confirmation_is_refused_by_the_database_itself(
    workflow: OrderWorkflow, token: str, order_draft, drafts: DraftService
) -> None:
    order_draft(token, veg_meals=1)
    started = workflow.start(token, request_key=key("start"))
    placed = confirm(workflow, token, started)
    assert started.review is not None and placed.order is not None
    order_draft(token, chapati=1)  # a new draft after the order
    revision = drafts.get(token).revision

    # As a cancel that read the checkpoint before the confirmation finished would.
    with pytest.raises(ReviewClosed) as closed:
        store_module.OrderStore(workflow._sessions).clear_reviewed_draft(
            token, review_id=started.review["review_id"], expected_revision=revision
        )

    assert closed.value.status == "confirmed" and closed.value.order is not None
    assert closed.value.order.order_id == placed.order.order_id
    assert drafts.get(token).revision == revision and not drafts.get(token).empty
