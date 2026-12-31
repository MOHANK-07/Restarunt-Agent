"""Outcomes of the order workflow that callers turn into customer messages or HTTP errors.

Every message is fixed text: no customer input, token or database value.
"""

from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from app.ordering.review import ReviewSummary
    from app.ordering.store import PlacedOrder


class OrderError(Exception):
    """Base for order workflow outcomes. ``code`` is stable; ``message`` is for the guest."""

    code = "order_error"
    message = "Something went wrong with your order."

    def __init__(self) -> None:
        super().__init__(self.code)


class ReviewNotFound(OrderError):
    """No review with that ID belongs to the caller's session.

    Covers another session's review, a review replaced by a newer one, and a
    checkpoint lost on restart. They are reported alike, so a guest cannot tell
    whether a review ID exists in another session.
    """

    code = "review_not_found"
    message = "That order review is no longer available. Please review your order again."


class ReviewExpired(OrderError):
    code = "review_expired"
    message = "That order review timed out. Please review your order again."


class ReviewBusy(OrderError):
    """Another request of the same session is still changing its order review."""

    code = "review_busy"
    message = "Your order is still being updated. Please try again in a moment."


class ReviewClosed(OrderError):
    """The review was already confirmed, cancelled or left for editing."""

    code = "review_closed"
    message = "That order review is already closed."

    def __init__(
        self,
        status: str,
        order: "PlacedOrder | None" = None,
        review: "ReviewSummary | None" = None,
    ) -> None:
        super().__init__()
        self.status = status
        self.order = order
        self.review = review


class StaleReview(OrderError):
    """The customer answered an older version of the review. ``review`` is the current one."""

    code = "review_stale"
    message = "Your order review changed. Please check the latest summary."

    def __init__(self, review: "ReviewSummary") -> None:
        super().__init__()
        self.review = review


class DecisionRejected(OrderError):
    """The decision does not apply to the review as it stands. Nothing changed."""

    code = "decision_rejected"

    def __init__(self, reason: str, message: str) -> None:
        super().__init__()
        self.reason = reason
        self.message = message
        self.review: ReviewSummary | None = None  # the summary it was checked against


class NothingToReview(OrderError):
    """The session has nothing that can be reviewed: ``reason`` says why."""

    code = "nothing_to_review"
    _MESSAGES: ClassVar[dict[str, str]] = {
        "empty": "Your order is empty. Add a dish first.",
        "table_required": "Please choose your table first.",
        "unknown_dish": "A dish in your order is no longer on the menu. Please edit your order.",
    }

    def __init__(self, reason: str) -> None:
        super().__init__()
        self.reason = reason
        self.message = self._MESSAGES.get(reason, "Your order cannot be reviewed right now.")


class OrderingClosed(OrderError):
    """The kitchen is not taking orders at this time (``app.service_hours``). Nothing
    was reviewed or changed. ``service`` is the clock reading it was refused at."""

    code = "ordering_closed"

    def __init__(self, service: dict[str, object]) -> None:
        super().__init__()
        self.service = service
        opening = service.get("next_opening_text")
        again = f" Orders start again at {opening}." if opening else ""
        self.message = (
            f"The kitchen has stopped taking orders for now (last orders "
            f"{service.get('last_orders')}).{again}"
        )


class OrderNotFound(OrderError):
    code = "order_not_found"
    message = "No such order in this visit."


class SeatingMismatch(OrderError):
    """The order names a table or guest count other than the session's."""

    code = "seating_mismatch"
    message = "Your table or guest count changed. Please check them and review again."


class CartChanged(OrderError):
    """The draft changed while the submitted order was being reviewed. Nothing was kept."""

    code = "cart_changed"
    message = "Your order changed while it was being reviewed. Please review it again."


class ReviewKeyConflict(OrderError):
    """The review request key was already used for a different order."""

    code = "review_key_conflict"
    message = "This review request key was already used for a different order."


class InvalidItems(OrderError):
    """Submitted items the draft rules refuse. ``problems`` holds (position, reason)."""

    code = "invalid_items"
    message = "Some dishes in your order cannot be ordered."

    def __init__(self, problems: list[tuple[int, str]]) -> None:
        super().__init__()
        self.problems = problems
