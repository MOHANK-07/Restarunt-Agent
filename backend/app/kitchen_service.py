"""Kitchen reviews of the caller's own session, and the atomic, idempotent stock deduction.

``KitchenService.review`` prices an order from the catalog (``app.pricing.quote_cart``)
and reviews it against the session's stock (``app.kitchen.review``). Reviews only
read: previews, abandoned reviews and cancelled drafts never change stock. Nothing
is reserved, so nothing has to expire or be released.

``commit_stock`` is the only code that deducts stock. No route calls it directly:
the order workflow (``app.ordering``, behind ``POST /api/orders/confirm``) calls it
once the customer has confirmed, in the transaction that stores the order. In one
write transaction it:

1. Looks up the idempotency key within the session. A repeat of the same request
   returns the stored result without deducting again; the same key with a
   different request raises ``IdempotencyConflict``.
2. Reviews the order again from current stock and the service hours at the
   transaction's own time. It raises ``StockUnavailable`` if a dish cannot be served
   as ordered (sold out, paused, or no longer served at this service), and
   ``ReviewChanged`` if the plan differs from the reviewed one (the fingerprint the
   caller presents).
3. Deducts ready pieces first, then makeable pieces, with conditional updates
   that cannot take stock below zero, and stores the result under the key.

Any failure rolls the whole transaction back, so stock is never partly deducted
and a failed attempt leaves no record (the same key may be retried). Callers may
add their own writes, such as storing the order, to the same transaction through
``SessionService.active``: the order and its deduction then commit or fail together.

Write transactions take SQLite's write lock before their first statement, so
concurrent confirmations in a session run one after another: a duplicate finds
the first one's record and a competing order sees the reduced stock. Records are
in the database, so a repeat after a restart is recognised too. They are deleted
with their session, and keys are never shared between sessions.
"""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.kitchen import DishStock, KitchenReview, review
from app.models import KitchenCommit, KitchenSeed, MenuItem, SessionInventory
from app.pricing import CartRequestLine, quote_cart, validate_cart_lines
from app.service_hours import ServiceHours, ServiceMoment, resolve
from app.sessions import ActiveSession, SessionService

IDEMPOTENCY_KEY_PATTERN = re.compile(r"[A-Za-z0-9._:-]{16,128}")
_FINGERPRINT_PATTERN = re.compile(r"[0-9a-f]{64}")


class KitchenError(Exception):
    """Base for outcomes a confirmation workflow reports to the customer."""


class StockUnavailable(KitchenError):
    """A dish can no longer be served as ordered. ``review`` is the current review."""

    def __init__(self, current: KitchenReview) -> None:
        super().__init__("stock unavailable")
        self.review = current


class ReviewChanged(KitchenError):
    """The order can be served, but not as reviewed. ``review`` is the current review."""

    def __init__(self, current: KitchenReview) -> None:
        super().__init__("review changed")
        self.review = current


class IdempotencyConflict(KitchenError):
    """The idempotency key was already used in this session for a different request."""

    def __init__(self) -> None:
        super().__init__("idempotency key reused for a different request")


@dataclass(frozen=True, slots=True)
class CommittedLine:
    food_id: str
    servings: int
    pieces: int
    from_ready_pieces: int
    fresh_pieces: int


@dataclass(frozen=True, slots=True)
class StockCommit:
    commit_id: int
    idempotency_key: str
    review_fingerprint: str
    lines: tuple[CommittedLine, ...]
    estimated_minutes: int
    created_at: datetime
    # True when this is the stored result of an earlier identical request.
    replayed: bool


def check_idempotency_key(key: object) -> None:
    if not isinstance(key, str) or IDEMPOTENCY_KEY_PATTERN.fullmatch(key) is None:
        raise ValueError("an idempotency key is 16 to 128 letters, digits, '.', '_', ':' or '-'")


def check_fingerprint(value: object) -> None:
    if not isinstance(value, str) or _FINGERPRINT_PATTERN.fullmatch(value) is None:
        raise ValueError("a review fingerprint is 64 lowercase hexadecimal digits")


def load_kitchen(db: Session, session_id: int, *, moment: ServiceMoment) -> dict[str, DishStock]:
    """Every dish of the menu with the session's stock, as it is in this transaction, and
    whether the service running at ``moment`` (a time the server read) serves it."""
    # Stock is read as plain columns, not ORM objects, so a later read in the same
    # transaction never sees an object cached from before a deduction.
    rows = db.execute(
        select(
            MenuItem,
            KitchenSeed,
            SessionInventory.availability,
            SessionInventory.ready_pieces,
            SessionInventory.makeable_pieces,
            SessionInventory.queue_delay_minutes,
        )
        .join(KitchenSeed, KitchenSeed.menu_item_id == MenuItem.id)
        .join(SessionInventory, SessionInventory.menu_item_id == MenuItem.id)
        .where(SessionInventory.session_id == session_id)
    )
    kitchen = {}
    for item, seed, availability, ready, makeable, queue in rows:
        kitchen[item.id] = DishStock(
            food_id=item.id,
            name=item.name,
            thumbnail=item.thumbnail,
            category=item.category,
            food_type=item.food_type,
            tags=tuple(item.tags),
            spice_level=item.spice_level,
            price_paise=item.price_paise,
            position=item.position,
            pieces_per_serving=item.pieces_per_serving,
            on_menu=item.is_available,
            availability=availability,
            ready_pieces=ready,
            makeable_pieces=makeable,
            batch_pieces=seed.batch_pieces,
            batch_minutes=seed.batch_minutes,
            min_prep_minutes=seed.min_prep_minutes,
            queue_delay_minutes=queue,
            in_service=moment.served(item.id),
        )
    return kitchen


def review_order(
    db: Session, session_id: int, lines: Sequence[CartRequestLine], *, moment: ServiceMoment
) -> KitchenReview:
    """Price ``lines`` from the catalog and review them against the session's stock and
    the service hours at ``moment``."""
    return review(quote_cart(db, lines), load_kitchen(db, session_id, moment=moment))


def commit_stock(
    active: ActiveSession,
    *,
    idempotency_key: str,
    lines: Sequence[CartRequestLine],
    expected_fingerprint: str,
    moment: ServiceMoment,
) -> StockCommit:
    """Deduct the stock for a confirmed order exactly once. See the module docstring.

    Runs in the caller's transaction (``SessionService.active``) and only flushes;
    the transaction commits when the caller's block ends without an error. ``moment``
    is the service hours read inside the transaction (``ServiceHours.now()``);
    a repeat of a stored request is answered before it is looked at.
    """
    check_idempotency_key(idempotency_key)
    check_fingerprint(expected_fingerprint)
    validate_cart_lines(lines)
    db = active.db
    request_hash = _request_hash(lines, expected_fingerprint)

    existing = db.scalar(
        select(KitchenCommit).where(
            KitchenCommit.session_id == active.session_id,
            KitchenCommit.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise IdempotencyConflict()
        return _from_row(existing, replayed=True)

    current = review_order(db, active.session_id, lines, moment=moment)
    if not current.can_commit:
        raise StockUnavailable(current)
    if current.fingerprint != expected_fingerprint:
        raise ReviewChanged(current)
    assert current.estimated_minutes is not None  # every line is servable

    committed = tuple(
        CommittedLine(
            food_id=line.food_id,
            servings=line.servings,
            pieces=line.pieces,
            from_ready_pieces=line.from_ready_pieces,
            fresh_pieces=line.fresh_pieces,
        )
        for line in current.lines
    )
    for line in committed:
        _deduct(db, active.session_id, line)

    row = KitchenCommit(
        session_id=active.session_id,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        review_fingerprint=current.fingerprint,
        result={
            "lines": [asdict(line) for line in committed],
            "estimated_minutes": current.estimated_minutes,
        },
        created_at=active.now,
    )
    db.add(row)
    db.flush()
    return _from_row(row, replayed=False)


def _deduct(db: Session, session_id: int, line: CommittedLine) -> None:
    # The review above ran in this transaction, so this always matches. The
    # conditions make sure stock can never go negative even if it did not.
    result = db.execute(
        update(SessionInventory)
        .where(
            SessionInventory.session_id == session_id,
            SessionInventory.menu_item_id == line.food_id,
            SessionInventory.availability == "available",
            SessionInventory.ready_pieces >= line.from_ready_pieces,
            SessionInventory.makeable_pieces >= line.fresh_pieces,
        )
        .values(
            ready_pieces=SessionInventory.ready_pieces - line.from_ready_pieces,
            makeable_pieces=SessionInventory.makeable_pieces - line.fresh_pieces,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise RuntimeError("session stock does not cover the reviewed plan; nothing was deducted")


def _request_hash(lines: Sequence[CartRequestLine], expected_fingerprint: str) -> str:
    payload = {
        "lines": sorted([line.food_id, line.servings] for line in lines),
        "fingerprint": expected_fingerprint,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _from_row(row: KitchenCommit, *, replayed: bool) -> StockCommit:
    result: dict[str, Any] = row.result
    return StockCommit(
        commit_id=row.id,
        idempotency_key=row.idempotency_key,
        review_fingerprint=row.review_fingerprint,
        lines=tuple(CommittedLine(**line) for line in result["lines"]),
        estimated_minutes=result["estimated_minutes"],
        created_at=row.created_at,
        replayed=replayed,
    )


class KitchenService:
    """Kitchen reviews and stock deductions, always on the caller's own session."""

    def __init__(self, sessions: SessionService, *, hours: ServiceHours | None = None) -> None:
        self._sessions = sessions
        self._hours = resolve(hours)

    def review(self, token: str | None, lines: Sequence[CartRequestLine]) -> KitchenReview:
        """Review ``lines`` against the caller's current stock and service hours. Changes
        no stock."""
        validate_cart_lines(lines)
        with self._sessions.active(token) as active:
            moment = self._hours.now()
            return review_order(active.db, active.session_id, lines, moment=moment)

    def commit(
        self,
        token: str | None,
        *,
        idempotency_key: str,
        lines: Sequence[CartRequestLine],
        expected_fingerprint: str,
    ) -> StockCommit:
        """Internal: deduct stock directly. Orders deduct through ``app.ordering.store.place``,
        which calls ``commit_stock`` in the same transaction as the order."""
        check_idempotency_key(idempotency_key)
        check_fingerprint(expected_fingerprint)
        validate_cart_lines(lines)
        with self._sessions.active(token) as active:
            return commit_stock(
                active,
                idempotency_key=idempotency_key,
                lines=lines,
                expected_fingerprint=expected_fingerprint,
                moment=self._hours.now(),
            )
