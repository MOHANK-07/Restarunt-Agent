"""Database steps of the order workflow, each one write transaction on the caller's session.

Sessions are only ever resolved from the presented token (``SessionService.active``),
so a step can only see and change the caller's own draft, stock and orders.

- ``prepare``: before a review, checks the seating the client shows against the
  session's and replaces the draft with the submitted dishes and special
  instructions (a no-op when they are the same, so retries do not bump the revision).
- ``load``: the session's seating and draft, priced from the catalog and reviewed
  against the session's stock (``app.kitchen.review``). Reads only.
- ``change_draft``: a reduce, replace or remove decision, applied only if the
  draft is still at the reviewed revision.
- ``place``: the confirmation. In one transaction it checks that no order exists
  for the key or the review (a repeat is answered at any hour), that the kitchen is
  still taking orders (``app.service_hours``, read inside the transaction), that the
  seating and the draft are still the ones reviewed, deducts the stock with
  ``commit_stock`` (which reviews the order again and refuses a plan other than
  the reviewed fingerprint), stores the order and its items with their serving
  choices, and clears the draft. Any failure rolls
  all of it back: stock is never deducted without an order, nor twice for one.
- ``clear_reviewed_draft``: a cancellation clears the draft only if nobody changed
  it since the review, and refuses a review that already has an order. Stock is
  never touched.

Order status is worked out from the clock when asked (``order_stage``); no timer runs.
"""

import secrets
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.drafts import (
    DraftOp,
    DraftRejected,
    DraftRevisionChanged,
    apply_in_session,
    apply_ops,
)
from app.kitchen import KitchenReview, review
from app.kitchen_service import (
    IdempotencyConflict,
    ReviewChanged,
    StockUnavailable,
    commit_stock,
    load_kitchen,
)
from app.models import DemoSession, MenuItem, Order, OrderDraft, OrderItem
from app.ordering.errors import InvalidItems, OrderNotFound, ReviewClosed, SeatingMismatch
from app.ordering.review import LineRef
from app.pricing import CartRequestLine, UnknownMenuItems, quote_cart
from app.service_hours import ClockData, ServiceHours, clock_data, dish_hours, resolve
from app.sessions import SessionService

# Called as each part of an evaluation starts and finishes: (step, status, detail).
Progress = Callable[[str, str, Mapping[str, object]], None]
KITCHEN_STEPS = ("availability", "kitchen", "timing")

MAX_LISTED_ORDERS = 20
# The frontend's stages (src/types/order.ts KitchenOrderStage), as its mock computes them.
RECEIVED_SECONDS = 30
ALMOST_READY_MINUTES = 3

Stage = Literal["received", "preparing", "almost_ready", "ready"]


class ReviewMoved(Exception):
    """What a review was based on changed. ``reason``: draft_changed, seating_changed,
    kitchen_changed, service_hours_changed (a dish is no longer served at this
    service), ordering_closed (the kitchen stopped taking orders) or draft_rejected.
    Nothing was written."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SessionMismatch(Exception):
    """The token resolved to a session other than the one the review belongs to."""


@dataclass(frozen=True, slots=True)
class ReviewInputs:
    public_id: str
    table_id: str | None
    guest_count: int
    draft_revision: int
    lines: list[LineRef]
    special_instructions: str
    # None when ``problem`` is set: "table_required", "empty" or "unknown_dish".
    kitchen: KitchenReview | None
    problem: str | None
    now: datetime
    # The service hours the kitchen review used, and each dish's hours at that time.
    service: ClockData | None = None
    dish_hours: dict[str, dict[str, object]] | None = None


@dataclass(frozen=True, slots=True)
class Prepared:
    public_id: str
    draft_revision: int
    lines: list[LineRef]
    special_instructions: str
    changed: bool  # the draft was changed to match the submitted order


@dataclass(frozen=True, slots=True)
class PlacedLine:
    food_id: str
    name: str
    servings: int
    pieces: int
    unit_price_paise: int
    subtotal_paise: int
    from_ready_pieces: int
    fresh_pieces: int
    serving: str  # standard, split or together
    ready_minutes: int | None  # split: when the ready pieces are served
    minutes: int  # when every piece of the dish is served


@dataclass(frozen=True, slots=True)
class PlacedOrder:
    order_id: str
    review_id: str
    review_version: int
    table_id: str
    guest_count: int
    lines: tuple[PlacedLine, ...]
    total_servings: int
    total_paise: int
    estimated_minutes: int
    placed_at: datetime
    special_instructions: str = ""
    replayed: bool = False  # the stored result of an earlier identical confirmation
    simulated: bool = True


@dataclass(frozen=True, slots=True)
class OrderStatus:
    order_id: str
    stage: Stage
    minutes_remaining: int
    estimated_minutes: int
    placed_at: datetime
    total_paise: int
    total_servings: int
    simulated: bool = True


def order_stage(placed_at: datetime, estimated_minutes: int, now: datetime) -> tuple[Stage, int]:
    """The stage and whole minutes left, as the frontend's mock computes them."""
    elapsed = max(0, int((now - placed_at).total_seconds()))
    left_seconds = estimated_minutes * 60 - elapsed
    remaining = max(0, -(-left_seconds // 60))
    if remaining == 0:
        return "ready", 0
    if elapsed < RECEIVED_SECONDS:
        return "received", remaining
    if remaining <= ALMOST_READY_MINUTES:
        return "almost_ready", remaining
    return "preparing", remaining


def _sync_ops(db: Session, session_id: int, lines: Sequence[LineRef]) -> list[DraftOp]:
    """Draft operations that make the draft exactly ``lines``.

    Raises ``InvalidItems`` when the draft rules refuse them: an unknown dish, or one
    the menu hides that is not already in the draft. Dishes are removed rather than
    the draft cleared, so a hidden dish already in it may stay (the review offers to
    replace it).
    """
    ids = [line["food_id"] for line in lines]
    current = _refs(db.get(OrderDraft, session_id))
    wanted = set(ids) | {line["food_id"] for line in current}
    menu = {item.id: item for item in db.scalars(select(MenuItem).where(MenuItem.id.in_(wanted)))}
    problems = [(position, "unknown_dish") for position, food in enumerate(ids) if food not in menu]
    ops = [DraftOp("remove", line["food_id"]) for line in current if line["food_id"] not in ids]
    ops += [DraftOp("set", line["food_id"], line["servings"]) for line in lines]
    if not problems:
        try:
            apply_ops(_cart(current), ops, menu)
        except DraftRejected as exc:
            position = ids.index(exc.food_id) if exc.food_id in ids else 0
            problems = [(position, exc.reason)]
    if problems:
        raise InvalidItems(problems)
    return ops


def _report(progress: Progress, kitchen: KitchenReview) -> None:
    """What one kitchen engine run found, as the review's progress steps."""
    progress(
        "availability",
        "completed",
        {
            "dishes": len(kitchen.lines),
            "partlyReady": sum(line.status == "partially_ready" for line in kitchen.lines),
            "unavailable": sum(not line.servable for line in kitchen.lines),
        },
    )
    progress(
        "kitchen",
        "completed",
        {
            "freshDishes": kitchen.workload.fresh_dishes,
            "stations": kitchen.workload.stations,
            "busy": kitchen.workload.busy,
        },
    )
    progress(
        "timing",
        "completed",
        {
            "estimatedMinutes": kitchen.estimated_minutes,
            "normalMinutes": kitchen.normal_minutes,
        },
    )


def kitchen_key(review_id: str) -> str:
    """The stock deduction's idempotency key: one deduction per review, whatever the caller."""
    return f"order-review:{review_id}"


def _refs(row: OrderDraft | None) -> list[LineRef]:
    if row is None:
        return []
    return [LineRef(food_id=line["food_id"], servings=line["servings"]) for line in row.lines]


def _cart(lines: Sequence[LineRef]) -> list[CartRequestLine]:
    return [CartRequestLine(food_id=line["food_id"], servings=line["servings"]) for line in lines]


def _new_order_id() -> str:
    return f"BR{secrets.token_hex(5).upper()}"


def _view(db: Session, order: Order, *, replayed: bool = False) -> PlacedOrder:
    items = db.scalars(
        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.position)
    )
    return PlacedOrder(
        order_id=order.public_id,
        review_id=order.review_id,
        review_version=order.review_version,
        table_id=order.table_id,
        guest_count=order.guest_count,
        lines=tuple(
            PlacedLine(
                food_id=item.food_id,
                name=item.name,
                servings=item.servings,
                pieces=item.pieces,
                unit_price_paise=item.unit_price_paise,
                subtotal_paise=item.subtotal_paise,
                from_ready_pieces=item.from_ready_pieces,
                fresh_pieces=item.fresh_pieces,
                serving=item.serving,
                ready_minutes=item.ready_minutes,
                minutes=item.minutes,
            )
            for item in items
        ),
        total_servings=order.total_servings,
        total_paise=order.total_paise,
        estimated_minutes=order.estimated_minutes,
        placed_at=order.placed_at,
        special_instructions=order.special_instructions,
        replayed=replayed,
    )


def _existing(
    db: Session, session_id: int, *, review_id: str, version: int, idempotency_key: str
) -> PlacedOrder | None:
    """The stored order for a repeat of this confirmation, or None when there is none.

    Raises ``IdempotencyConflict`` when the key confirmed something else, and
    ``ReviewClosed`` when the review was confirmed under another key.
    """
    by_key = db.scalar(
        select(Order).where(
            Order.session_id == session_id, Order.idempotency_key == idempotency_key
        )
    )
    if by_key is not None:
        if by_key.review_id != review_id or by_key.review_version != version:
            raise IdempotencyConflict()
        return _view(db, by_key, replayed=True)
    by_review = db.scalar(
        select(Order).where(Order.session_id == session_id, Order.review_id == review_id)
    )
    if by_review is not None:
        raise ReviewClosed("confirmed", _view(db, by_review, replayed=True))
    return None


class OrderStore:
    def __init__(self, sessions: SessionService, *, hours: ServiceHours | None = None) -> None:
        self._sessions = sessions
        self._hours = resolve(hours)

    def clock(self) -> ClockData:
        """The service hours now (the server's clock), as plain data."""
        return clock_data(self._hours.now())

    def prepare(
        self,
        token: str,
        *,
        lines: Sequence[LineRef] | None,
        special_instructions: str | None,
        table_id: str | None,
        guest_count: int | None,
    ) -> Prepared:
        """Make the draft the order the client shows, in one transaction.

        ``None`` keeps what the session has. Raises ``SeatingMismatch`` when the
        client's table or guest count is not the session's, and ``InvalidItems``
        for dishes that cannot be ordered. The change is idempotent by content.
        """
        with self._sessions.active(token) as active:
            db = active.db
            session = db.get(DemoSession, active.session_id)
            assert session is not None
            if (table_id is not None and table_id != session.table_id) or (
                guest_count is not None and guest_count != session.guest_count
            ):
                raise SeatingMismatch()
            changed = False
            if lines is not None or special_instructions is not None:
                ops: list[DraftOp] = []
                if lines is not None:
                    ops = _sync_ops(db, active.session_id, lines)
                # A fresh key: setting the same order again is a no-op by content.
                result = apply_in_session(
                    active,
                    ops,
                    request_key=f"order-review:{uuid.uuid4().hex}",
                    special_instructions=special_instructions,
                )
                changed = result.changed
            draft = db.get(OrderDraft, active.session_id)
            return Prepared(
                public_id=session.public_id,
                draft_revision=draft.revision if draft is not None else 0,
                lines=_refs(draft),
                special_instructions=draft.special_instructions if draft is not None else "",
                changed=changed,
            )

    def load(self, token: str, progress: Progress | None = None) -> ReviewInputs:
        """The session's seating and draft, priced and reviewed against its stock now."""
        with self._sessions.active(token) as active:
            db = active.db
            session = db.get(DemoSession, active.session_id)
            assert session is not None  # resolved in this transaction
            draft = db.get(OrderDraft, active.session_id)
            lines = _refs(draft)
            kitchen: KitchenReview | None = None
            problem: str | None = None
            moment = self._hours.now()
            hours: dict[str, dict[str, object]] = {
                line["food_id"]: dict(dish_hours(moment, line["food_id"])) for line in lines
            }
            if session.table_id is None:
                problem = "table_required"
            elif not lines:
                problem = "empty"
            else:
                # One kitchen engine run finds availability, workload and timing.
                for step in KITCHEN_STEPS:
                    if progress is not None:
                        progress(step, "started", {})
                try:
                    quote = quote_cart(db, _cart(lines))
                except UnknownMenuItems:
                    problem = "unknown_dish"
                else:
                    kitchen = review(quote, load_kitchen(db, active.session_id, moment=moment))
                    if progress is not None:
                        _report(progress, kitchen)
            return ReviewInputs(
                public_id=session.public_id,
                table_id=session.table_id,
                guest_count=session.guest_count,
                draft_revision=draft.revision if draft is not None else 0,
                lines=lines,
                special_instructions=draft.special_instructions if draft is not None else "",
                kitchen=kitchen,
                problem=problem,
                now=active.now,
                service=clock_data(moment),
                dish_hours=hours,
            )

    def change_draft(
        self, token: str, *, ops: Sequence[DraftOp], expected_revision: int, request_key: str
    ) -> None:
        """Apply a decision's draft change, or raise ``ReviewMoved`` having changed nothing."""
        try:
            with self._sessions.active(token) as active:
                apply_in_session(
                    active, ops, request_key=request_key, expected_revision=expected_revision
                )
        except DraftRevisionChanged:
            raise ReviewMoved("draft_changed") from None
        except DraftRejected:
            raise ReviewMoved("draft_rejected") from None

    def place(self, token: str, *, review: Mapping[str, Any], idempotency_key: str) -> PlacedOrder:
        """Confirm the reviewed order atomically. See the module docstring.

        ``review`` is the workflow state at the confirmed version. Raises
        ``ReviewMoved`` (nothing written), ``IdempotencyConflict`` or ``ReviewClosed``.
        """
        review_id: str = review["review_id"]
        version: int = review["version"]
        summary = review["summary"]
        try:
            with self._sessions.active(token) as active:
                db = active.db
                session = db.get(DemoSession, active.session_id)
                assert session is not None
                if session.public_id != review["session_public_id"]:
                    raise SessionMismatch()
                existing = _existing(
                    db,
                    active.session_id,
                    review_id=review_id,
                    version=version,
                    idempotency_key=idempotency_key,
                )
                if existing is not None:
                    return existing
                moment = self._hours.now()
                if not moment.ordering_open:
                    raise ReviewMoved("ordering_closed")
                if (session.table_id, session.guest_count) != (
                    review["table_id"],
                    review["guest_count"],
                ):
                    raise ReviewMoved("seating_changed")
                draft = db.get(OrderDraft, active.session_id)
                revision = draft.revision if draft is not None else 0
                note = draft.special_instructions if draft is not None else ""
                if (
                    revision != review["draft_revision"]
                    or _refs(draft) != review["lines"]
                    or note != review["special_instructions"]
                ):
                    raise ReviewMoved("draft_changed")
                commit = commit_stock(
                    active,
                    idempotency_key=kitchen_key(review_id),
                    lines=_cart(review["lines"]),
                    expected_fingerprint=review["fingerprint"],
                    moment=moment,
                )
                if commit.replayed:
                    # Stock and order are written together, so this cannot happen
                    # unless something else used the review's key.
                    raise RuntimeError("stock was already deducted for this review")
                order = Order(
                    public_id=_new_order_id(),
                    session_id=active.session_id,
                    review_id=review_id,
                    review_version=version,
                    idempotency_key=idempotency_key,
                    kitchen_commit_id=commit.commit_id,
                    table_id=review["table_id"],
                    guest_count=review["guest_count"],
                    total_servings=summary["total_servings"],
                    total_paise=summary["total_paise"],
                    estimated_minutes=commit.estimated_minutes,
                    review_fingerprint=commit.review_fingerprint,
                    placed_at=active.now,
                    special_instructions=note,
                )
                db.add(order)
                db.flush()
                planned = {line.food_id: line for line in commit.lines}
                for position, line in enumerate(summary["lines"]):
                    plan = planned[line["food_id"]]
                    serving = line["serving"]
                    split = review["serving"].get(line["food_id"]) if serving == "split" else None
                    db.add(
                        OrderItem(
                            order_id=order.id,
                            position=position,
                            food_id=line["food_id"],
                            name=line["name"],
                            servings=line["servings"],
                            pieces=plan.pieces,
                            unit_price_paise=line["unit_price_paise"],
                            subtotal_paise=line["subtotal_paise"],
                            from_ready_pieces=plan.from_ready_pieces,
                            fresh_pieces=plan.fresh_pieces,
                            serving=serving,
                            ready_minutes=split["now_minutes"] if split else None,
                            minutes=line["minutes"],
                        )
                    )
                db.flush()
                apply_in_session(
                    active,
                    [DraftOp("clear")],
                    request_key=f"{kitchen_key(review_id)}:placed",
                    expected_revision=revision,
                )
                return _view(db, order)
        except (StockUnavailable, ReviewChanged) as exc:
            hours = any(line.out_of_service for line in exc.review.lines)
            raise ReviewMoved("service_hours_changed" if hours else "kitchen_changed") from None

    def clear_reviewed_draft(self, token: str, *, review_id: str, expected_revision: int) -> bool:
        """Clear the draft of a cancelled review, unless it changed since. Never touches stock.

        Raises ``ReviewClosed`` when the review was already confirmed, so a cancel
        that loses a race with a confirmation never reports the order as cancelled.
        """
        with self._sessions.active(token) as active:
            order = active.db.scalar(
                select(Order).where(
                    Order.session_id == active.session_id, Order.review_id == review_id
                )
            )
            if order is not None:
                raise ReviewClosed("confirmed", _view(active.db, order))
            try:
                apply_in_session(
                    active,
                    [DraftOp("clear")],
                    request_key=f"{kitchen_key(review_id)}:cancelled",
                    expected_revision=expected_revision,
                )
            except DraftRevisionChanged:
                return False
            return True

    def find_confirmed(
        self, token: str, *, review_id: str, version: int, idempotency_key: str
    ) -> PlacedOrder | None:
        """A stored order this confirmation repeats. Works after a restart (see ``_existing``)."""
        with self._sessions.active(token) as active:
            return _existing(
                active.db,
                active.session_id,
                review_id=review_id,
                version=version,
                idempotency_key=idempotency_key,
            )

    def order_for_review(self, token: str, review_id: str) -> PlacedOrder | None:
        with self._sessions.active(token) as active:
            order = active.db.scalar(
                select(Order).where(
                    Order.session_id == active.session_id, Order.review_id == review_id
                )
            )
            return _view(active.db, order) if order is not None else None

    def order(self, token: str | None, order_id: str) -> PlacedOrder:
        with self._sessions.active(token) as active:
            return _view(active.db, self._own(active.db, active.session_id, order_id))

    def status(self, token: str | None, order_id: str) -> tuple["OrderStatus", PlacedOrder]:
        """The order's status now, and the order as placed. Raises ``OrderNotFound``."""
        with self._sessions.active(token) as active:
            order = self._own(active.db, active.session_id, order_id)
            return self._status(order, active.now), _view(active.db, order)

    @staticmethod
    def _status(order: Order, now: datetime) -> "OrderStatus":
        stage, remaining = order_stage(order.placed_at, order.estimated_minutes, now)
        return OrderStatus(
            order_id=order.public_id,
            stage=stage,
            minutes_remaining=remaining,
            estimated_minutes=order.estimated_minutes,
            placed_at=order.placed_at,
            total_paise=order.total_paise,
            total_servings=order.total_servings,
        )

    def recent(
        self, token: str | None, limit: int, order_id: str | None = None
    ) -> tuple[str, list["OrderStatus"]]:
        """The session's public ID and the status of its newest ``limit`` orders (or of
        ``order_id`` only, when it is one of the session's), in one read."""
        with self._sessions.active(token) as active:
            session = active.db.get(DemoSession, active.session_id)
            assert session is not None
            query = select(Order).where(Order.session_id == active.session_id)
            if order_id is not None:
                query = query.where(Order.public_id == order_id)
            rows = active.db.scalars(query.order_by(Order.id.desc()).limit(limit)).all()
            return session.public_id, [self._status(row, active.now) for row in rows]

    def orders(self, token: str | None) -> tuple[PlacedOrder, ...]:
        """The session's orders, newest first."""
        with self._sessions.active(token) as active:
            rows = active.db.scalars(
                select(Order)
                .where(Order.session_id == active.session_id)
                .order_by(Order.id.desc())
                .limit(MAX_LISTED_ORDERS)
            ).all()
            return tuple(_view(active.db, row) for row in rows)

    @staticmethod
    def _own(db: Session, session_id: int, order_id: object) -> Order:
        if not isinstance(order_id, str) or not 1 <= len(order_id) <= 32:
            raise OrderNotFound()
        order = db.scalar(
            select(Order).where(Order.session_id == session_id, Order.public_id == order_id)
        )
        if order is None:
            raise OrderNotFound()
        return order
