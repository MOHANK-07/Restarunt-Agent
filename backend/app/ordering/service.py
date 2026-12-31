"""``OrderWorkflow``: order review, customer decisions and confirmation on the caller's session.

Every method takes the caller's session token, resolves the session from it
(``SessionService.current``, which counts as activity) and works only on that
session. Methods are synchronous: HTTP routes call them in a worker thread.

- ``start`` makes the session's draft the order the client shows (dishes, special
  instructions; the table and guest count must be the session's), reviews it and
  pauses for the customer. A repeat with the same ``request_key`` and order returns
  the review while it can still be answered (a closed one in its final state); an
  open review past ``review_ttl`` raises ``ReviewExpired`` and is released, so a
  retry reviews afresh. The same key with another order is ``ReviewKeyConflict``; a
  new key replaces the open review, so the older one can no longer be answered.
  ``progress`` receives each step as the work happens (see ``ReviewStep``).
- ``review`` returns a review as it stands. It changes nothing.
- ``lookup`` says what became of a review (open, confirmed with its stored order,
  closed, expired or gone), also after a restart. It only reads: a client settles a
  confirmation whose answer was lost with it, never by confirming again.
- ``decide`` resumes the paused review with one explicit decision (serve split or
  together, reduce, replace, remove, continue, edit, cancel). Every decision must
  name the review version it answers.
- ``cancel`` closes a review without touching stock; a repeat is ``replayed``.
- ``confirm`` places the order. It needs the current version and the caller's
  idempotency key.
- ``order``, ``order_status`` and ``orders`` read the session's placed orders;
  ``overview`` reads recent orders and the open review for the assistant, without
  waiting for the session's lock and without changing anything.

Before resuming, the service checks, under the session's lock:

1. **Ownership.** Reviews are found through the session's own slot, and the
   checkpoint must name the same review and session. Another session's review,
   one replaced by a newer review, and one whose checkpoint was lost (restart,
   eviction, a failed run) all raise ``ReviewNotFound``.
2. **Expiry.** A review not recalculated for ``review_ttl`` raises ``ReviewExpired``.
3. **State.** A confirmed, cancelled or edited review raises ``ReviewClosed``; a
   decision for an older version raises ``StaleReview`` with the current summary;
   one the summary does not offer raises ``DecisionRejected``. Nothing changed.
4. **Duplicates.** ``confirm`` first looks for a stored order with the key or for
   the review, so a repeat returns the placed order (``replayed=True``) even after
   a restart, and never deducts again. Confirmation then revalidates inside the
   transaction that deducts the stock (``OrderStore.place``).

Concurrent requests of one session wait for the session's lock (up to
``lock_timeout``, then ``ReviewBusy``), so a double click finds the first click's
order and a cancel racing a confirm finds the review closed. The database checks
keep stock and orders safe even without the lock: one deduction and one order per
review, a cancel never touches stock, and a cancel inside the transaction refuses
a review that already has an order.

With a workflow history (``app.observability``), each call of ``start``, ``decide``,
``cancel`` and ``confirm`` that gets the session's lock is one run of the session:
``order_review``, ``order_decision``, ``order_cancel`` or ``order_confirm``. The graph
reports its nodes and the kitchen engine's checks as they run (``OrderContext``),
``start`` its own request check (``review``), and each run ends with the call's
outcome, linked to the review (ID and latest version) and, once placed, the order.
A repeat that returns a stored result (the same start key, a cancelled review, a
confirmation already placed) is a run of its own marked as a replay: nothing ran
and nothing is deducted again. A call refused after the lock (stale, closed,
expired, not found, a rejected decision, a reused key) is a ``rejected`` run with
the route's error code; one refused before it (invalid input, no session,
``ReviewBusy``) has no run. Recording never changes a call: its failures are
swallowed, and the run gets no customer text, note, price, key or exception text.

Checkpoints are LangGraph's in-memory saver, as for chat memory: one thread per
review, pruned to its latest checkpoint after each run, at most one review per
session and ``max_sessions`` sessions. ``retain`` drops the reviews of sessions
that ended and those past the timeout. Losing them (restart) loses only open
reviews, which were never deducted; confirmed orders are in SQLite. LangSmith's
automatic tracing is off for every run, whatever the environment says (it would send
the graph state: notes, lines, keys); only the history's sanitized record of a run can
be exported, when ``app.observability.tracing`` is on.
"""

import hashlib
import json
import logging
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from langgraph.types import Command
from langsmith.run_helpers import tracing_context

from app.drafts import normalize_instructions
from app.kitchen_service import IdempotencyConflict, check_idempotency_key
from app.observability.history import NULL_RECORDER, Recorder, WorkflowHistory, notify
from app.orchestration.memory import BoundedInMemorySaver
from app.ordering.errors import (
    CartChanged,
    DecisionRejected,
    NothingToReview,
    OrderError,
    OrderingClosed,
    ReviewBusy,
    ReviewClosed,
    ReviewExpired,
    ReviewKeyConflict,
    ReviewNotFound,
    StaleReview,
)
from app.ordering.graph import OrderContext, build_order_graph
from app.ordering.review import (
    DECISIONS,
    OPEN_STATUSES,
    CustomerDecision,
    LineRef,
    ReviewSummary,
    check_decision,
)
from app.ordering.store import OrderStatus, OrderStore, PlacedOrder, SessionMismatch
from app.pricing import CartRequestLine, validate_cart_lines
from app.redaction import describe_exception
from app.schemas import WorkflowRunKind
from app.service_hours import ServiceHours
from app.sessions import Clock, SessionError, SessionService, utc_now

logger = logging.getLogger(__name__)

THREAD_PREFIX = "order-"
REVIEW_TTL = timedelta(minutes=15)
LOCK_TIMEOUT_SECONDS = 5.0
# Supersteps per run. The longest path is resume -> change -> evaluate -> pause.
RECURSION_LIMIT = 8
# Orders the assistant reports on.
OVERVIEW_ORDERS = 3


class ReviewStep(dict[str, Any]):
    """One progress event of ``start``: ``{"step", "status", "detail"}``.

    ``step`` is ``review`` (the order checked and the draft synchronized),
    ``availability``, ``kitchen`` or ``timing`` (one kitchen engine run reports all
    three); ``status`` is ``started`` or ``completed``; ``detail`` holds counts
    and minutes the step found, never customer text.
    """


Progress = Callable[[ReviewStep], None]


class _LockedSaver(BoundedInMemorySaver):
    """The bounded saver, safe for runs of different sessions in different worker threads."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.RLock()

    # Defined before ``list`` below, which hides the builtin in the class body.
    def thread_ids(self) -> list[str]:
        with self._lock:
            return [thread_id for thread_id, namespaces in self.storage.items() if namespaces]

    def get_tuple(self, config: Any) -> Any:
        with self._lock:
            return super().get_tuple(config)

    def list(self, *args: Any, **kwargs: Any) -> Iterator[Any]:
        with self._lock:
            items = list(super().list(*args, **kwargs))
        yield from items

    def put(self, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return super().put(*args, **kwargs)

    def put_writes(self, *args: Any, **kwargs: Any) -> None:
        with self._lock:
            super().put_writes(*args, **kwargs)

    def delete_thread(self, thread_id: str) -> None:
        with self._lock:
            super().delete_thread(thread_id)

    def prune(self, thread_ids: Any, *, strategy: str = "keep_latest") -> None:
        with self._lock:
            super().prune(thread_ids, strategy=strategy)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return super().stats()


@dataclass(frozen=True, slots=True)
class WorkflowResult:
    """What one call did, and the review as it stands afterwards.

    ``outcome``: ``started``, ``replayed`` (same start key), ``current`` (a read),
    ``applied`` (decision recorded and recalculated), ``changed`` (the draft,
    seating or kitchen changed: recalculated, confirm the new version),
    ``failed`` (nothing written; retry the same version), ``confirmed``,
    ``cancelled`` or ``editing``. ``reason`` says why for ``changed``, ``failed``
    and for an ``editing`` review that ended because the draft became empty.
    """

    outcome: str
    review: ReviewSummary | None
    order: PlacedOrder | None = None
    reason: str | None = None
    replayed: bool = False  # a repeat: nothing was done now


@dataclass(frozen=True, slots=True)
class PendingReview:
    review_id: str
    version: int
    status: str  # awaiting_customer or ready_to_confirm
    total_paise: int


LookupState = Literal["open", "confirmed", "cancelled", "editing", "expired", "gone"]


@dataclass(frozen=True, slots=True)
class ReviewLookup:
    """``OrderWorkflow.lookup``: what became of a review, from the caller's session.

    ``confirmed`` has the stored ``order``. ``open`` can still be answered. Every other
    state is final and has no order: ``cancelled`` and ``editing`` were closed,
    ``expired`` timed out, and ``gone`` is no longer held (lost on restart, replaced by
    a newer review, a run that failed midway, or never this session's). None of them
    can be confirmed any more.
    """

    state: LookupState
    review: ReviewSummary | None
    order: PlacedOrder | None
    session_public_id: str


@dataclass(frozen=True, slots=True)
class OrderOverview:
    """For the assistant: the newest orders and the open review, if any. Read-only."""

    orders: tuple[OrderStatus, ...]
    review: PendingReview | None


@dataclass
class _Slot:
    """One session's current review and the lock its requests take."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    review_id: str | None = None
    request_key: str | None = None
    request_hash: str | None = None


def _request_hash(
    lines: Sequence[LineRef] | None,
    note: str | None,
    table_id: str | None,
    guest_count: int | None,
) -> str:
    payload = {
        "lines": sorted([line["food_id"], line["servings"]] for line in lines)
        if lines is not None
        else None,
        "note": note,
        "table": table_id,
        "guests": guest_count,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _same_lines(left: Sequence[LineRef], right: Sequence[LineRef]) -> bool:
    def pairs(lines: Sequence[LineRef]) -> list[tuple[str, int]]:
        return sorted((line["food_id"], line["servings"]) for line in lines)

    return pairs(left) == pairs(right)


# The order routes' error codes (app.api.orders), for the runs they end.
_NOTHING_CODES = {"empty": "order_empty", "table_required": "table_required",
                  "unknown_dish": "order_needs_edit"}  # fmt: skip
_FAILED_CODES = {"unavailable": "order_unavailable", "stale": "review_stale",
                 "rejected": "decision_rejected"}  # fmt: skip


def _refusal(exc: BaseException) -> tuple[Literal["rejected", "failed"], str]:
    """How a call that raised ends its run: the status and the route's error code."""
    if isinstance(exc, NothingToReview):
        return "rejected", _NOTHING_CODES.get(exc.reason, "order_empty")
    if isinstance(exc, IdempotencyConflict):
        return "rejected", "order_key_conflict"
    if isinstance(exc, OrderError):
        return "rejected", exc.code
    if isinstance(exc, SessionError):
        return "failed", "session_ended"
    if isinstance(exc, Exception):
        return "failed", "internal_error"
    return "failed", "cancelled"


def _correlate(run: Recorder, review: Mapping[str, Any] | None, order: Any = None) -> None:
    """Link the run to the caller's own review (ID, version) and placed order."""
    if review is not None:
        notify(run.correlate, review_id=review.get("review_id"),
               review_version=review.get("version"))  # fmt: skip
    if order is not None:
        notify(run.correlate, order_id=order.order_id, review_id=order.review_id)


def _safe(progress: Progress | None) -> Progress:
    """``progress`` that never raises into the workflow (a client may have gone away)."""

    def report(event: ReviewStep) -> None:
        if progress is None:
            return
        try:
            progress(event)
        except Exception as exc:
            logger.debug("Review progress dropped: %s", describe_exception(exc))

    return report


class OrderWorkflow:
    def __init__(
        self,
        sessions: SessionService,
        *,
        max_sessions: int,
        review_ttl: timedelta = REVIEW_TTL,
        lock_timeout: float = LOCK_TIMEOUT_SECONDS,
        clock: Clock = utc_now,
        history: WorkflowHistory | None = None,
        hours: ServiceHours | None = None,
    ) -> None:
        if max_sessions < 1 or review_ttl <= timedelta(0) or lock_timeout <= 0:
            raise ValueError("session limit, review timeout and lock timeout must be positive")
        self._sessions = sessions
        self._history = history
        self._store = OrderStore(sessions, hours=hours)
        self._max_sessions = max_sessions
        self._ttl = review_ttl
        self._lock_timeout = lock_timeout
        self._clock = clock
        self.saver = _LockedSaver()
        self.graph = build_order_graph(self._store, checkpointer=self.saver)
        self._slots: OrderedDict[str, _Slot] = OrderedDict()  # least recently used first
        self._guard = threading.Lock()

    # Reviews and decisions

    def start(
        self,
        token: str | None,
        *,
        request_key: str,
        lines: Sequence[LineRef] | None = None,
        special_instructions: str | None = None,
        table_id: str | None = None,
        guest_count: int | None = None,
        progress: Progress | None = None,
    ) -> WorkflowResult:
        """Review the order and pause for the customer's decisions.

        ``lines`` and ``special_instructions`` replace the draft's (``None`` reviews
        the draft as it is); ``table_id`` and ``guest_count``, when given, must be
        the session's. Raises ``SeatingMismatch``, ``InvalidItems``, ``CartChanged``
        (the draft changed during the review), ``ReviewKeyConflict``, ``ReviewExpired``
        (a repeat of a review that timed out), ``OrderingClosed`` when the kitchen is not
        taking orders (a repeat of an existing review is still answered), and
        ``NothingToReview`` for an empty draft, a session without a table or a dish no
        longer on the menu.
        """
        check_idempotency_key(request_key)
        if lines is not None:
            validate_cart_lines(
                [CartRequestLine(line["food_id"], line["servings"]) for line in lines]
            )
            lines = [LineRef(food_id=line["food_id"], servings=line["servings"]) for line in lines]
        note = (
            normalize_instructions(special_instructions)
            if special_instructions is not None
            else None
        )
        request_hash = _request_hash(lines, note, table_id, guest_count)
        report = _safe(progress)
        public_id = self._sessions.current(token).public_id
        assert token is not None  # current() accepted it
        with self._hold(public_id) as slot, self._recording(public_id, "order_review",
                                                           "review") as run:  # fmt: skip
            if slot.review_id is not None and slot.request_key == request_key:
                if slot.request_hash != request_hash:
                    raise ReviewKeyConflict()
                try:
                    # Only a review that can still be answered is replayed: the same checks
                    # as every other use. An open review past the timeout raises
                    # ``ReviewExpired`` and is released, so a retry reviews afresh. Closed
                    # reviews replay their final state.
                    values = self._open(public_id, slot, slot.review_id, run)
                except ReviewNotFound:
                    pass  # the checkpoint is gone or broken (and now released): review afresh
                else:
                    placed = self._placed(token, values)
                    return self._ended(
                        run,
                        WorkflowResult("replayed", values["summary"], placed, replayed=True),
                    )
            # The server's clock, read for this review: no new review while the kitchen is
            # not taking orders, and nothing in the draft is changed. The run ends rejected
            # with ``ordering_closed``; the reading the review used is its ``clock`` check.
            clock = self._store.clock()
            if not clock["ordering_open"]:
                raise OrderingClosed(dict(clock))
            report(ReviewStep(step="review", status="started", detail={}))
            checked = time.perf_counter()
            notify(run.step_started, "review", "check")
            try:
                prepared = self._store.prepare(
                    token,
                    lines=lines,
                    special_instructions=note,
                    table_id=table_id,
                    guest_count=guest_count,
                )
                if prepared.public_id != public_id:
                    raise ReviewNotFound()  # the session was replaced in between
            except BaseException as exc:
                status, code = _refusal(exc)
                summary = "request refused" if status == "rejected" else "stopped"
                notify(run.step_completed, "review", "check", "failed", _ms(checked), summary,
                       error=code)  # fmt: skip
                raise
            detail = {
                "dishes": len(prepared.lines),
                "draftRevision": prepared.draft_revision,
                "draftChanged": prepared.changed,
            }
            report(ReviewStep(step="review", status="completed", detail=detail))
            synced = "draft updated" if prepared.changed else "draft unchanged"
            notify(run.step_completed, "review", "check", "completed", _ms(checked),
                   f"{len(prepared.lines)} dish(es), revision {prepared.draft_revision}, "
                   f"{synced}", detail)  # fmt: skip
            self._release(slot)
            slot.review_id, slot.request_key = uuid.uuid4().hex, request_key
            slot.request_hash = request_hash
            notify(run.correlate, review_id=slot.review_id)
            values = self._run(
                slot,
                token,
                {
                    "review_id": slot.review_id,
                    "session_public_id": public_id,
                    "serving": {},
                    "busy_accepted": None,
                    "decision": None,
                    "order_id": None,
                    "outcome": {"kind": "started"},
                },
                report,
                run,
            )
            if values["status"] not in OPEN_STATUSES:
                self._release(slot)
                raise NothingToReview(values.get("problem") or "empty")
            submitted = lines is not None or note is not None
            if submitted and (
                values["draft_revision"] != prepared.draft_revision
                or not _same_lines(values["lines"], prepared.lines)
                or values["special_instructions"] != prepared.special_instructions
            ):
                self._release(slot)
                raise CartChanged()
            return self._ended(run, WorkflowResult("started", values["summary"]))

    def review(self, token: str | None, review_id: str) -> WorkflowResult:
        """The review as it stands. Changes nothing."""
        public_id = self._sessions.current(token).public_id
        assert token is not None
        with self._hold(public_id) as slot:
            values = self._open(public_id, slot, review_id)
            return WorkflowResult("current", values["summary"], self._placed(token, values))

    def lookup(self, token: str | None, review_id: str) -> ReviewLookup:
        """What became of one of the caller's reviews. Reads only.

        Never confirms, resumes, cancels or releases anything, and never takes an
        idempotency key. Under the session's lock, so a confirmation in flight has
        finished first. The stored order is the authority (it is written in the
        transaction that deducts stock, before the checkpoint says ``confirmed``, and
        survives restarts). Without one, the review is ``open`` while it can still be
        answered; every other state is final and no order can be placed from it.
        """
        public_id = self._sessions.current(token).public_id
        assert token is not None
        with self._hold(public_id) as slot:
            values: dict[str, Any] | None = None
            resumable = False
            if slot.review_id == review_id:
                snapshot = self.graph.get_state(self._config(review_id))
                found = dict(snapshot.values)
                if (
                    found.get("review_id") == review_id
                    and found.get("session_public_id") == public_id
                    and found.get("summary") is not None
                ):
                    values = found
                    resumable = bool(snapshot.interrupts) and snapshot.next == ("await_customer",)
            order = self._store.order_for_review(token, review_id)
            summary = values["summary"] if values is not None else None
            if order is not None:
                return ReviewLookup("confirmed", summary, order, public_id)
            if values is None:
                return ReviewLookup("gone", None, None, public_id)
            status = values["status"]
            if status == "confirmed":
                # The order is written before the checkpoint says so: this cannot happen.
                raise RuntimeError("confirmed review without a stored order")
            if status not in OPEN_STATUSES:
                return ReviewLookup(status, summary, None, public_id)
            if not resumable:
                return ReviewLookup("gone", None, None, public_id)  # a run failed midway
            if not self._fresh(values, self._clock()):
                return ReviewLookup("expired", summary, None, public_id)
            return ReviewLookup("open", summary, None, public_id)

    def decide(
        self,
        token: str | None,
        review_id: str,
        decision: CustomerDecision | Mapping[str, Any],
        *,
        version: int,
    ) -> WorkflowResult:
        """Resume the paused review with one explicit customer decision on ``version``.

        Raises ``pydantic.ValidationError`` for a malformed decision.
        """
        parsed = DECISIONS.validate_python(decision)
        payload: dict[str, Any] = parsed.model_dump()
        _check_version(version)
        if payload["kind"] == "cancel":
            return self.cancel(token, review_id, version=version, trigger="decision:cancel")
        public_id = self._sessions.current(token).public_id
        assert token is not None
        trigger = f"decision:{payload['kind']}"
        with self._hold(public_id) as slot, self._recording(public_id, "order_decision",
                                                           trigger) as run:  # fmt: skip
            values = self._open(public_id, slot, review_id, run)
            self._check_open(token, values)
            if version != values["version"]:
                raise StaleReview(values["summary"])
            self._check_decision(values, payload)
            payload["version"] = values["version"]
            after = self._run(slot, token, Command(resume=payload), recorder=run)
            return self._ended(run, self._result(token, after))

    def cancel(
        self, token: str | None, review_id: str, *, version: int, trigger: str = "cancel"
    ) -> WorkflowResult:
        """Cancel the review the customer saw at ``version``. Never touches stock.

        The draft is cleared only if it is still the reviewed one. A repeat returns
        the cancelled review with ``replayed=True``. ``trigger`` names the request in
        the workflow history (``decision:cancel`` from ``decide``).
        """
        _check_version(version)
        public_id = self._sessions.current(token).public_id
        assert token is not None
        with self._hold(public_id) as slot, self._recording(public_id, "order_cancel",
                                                           trigger) as run:  # fmt: skip
            values = self._open(public_id, slot, review_id, run)
            if version != values["version"]:
                raise StaleReview(values["summary"])
            if values["status"] == "cancelled":
                return self._ended(
                    run, WorkflowResult("cancelled", values["summary"], replayed=True)
                )
            self._check_open(token, values)
            after = self._run(
                slot, token, Command(resume={"kind": "cancel", "version": version}), recorder=run
            )
            if after["status"] == "confirmed":  # the database saw a confirmation first
                raise ReviewClosed("confirmed", self._placed(token, after), after["summary"])
            return self._ended(run, self._result(token, after))

    def confirm(
        self, token: str | None, review_id: str, *, version: int, idempotency_key: str
    ) -> WorkflowResult:
        """Place the reviewed order: the customer's explicit confirmation of ``version``.

        A repeat with the same key returns the placed order without deducting again.
        Raises ``IdempotencyConflict`` when the key confirmed something else.
        """
        check_idempotency_key(idempotency_key)
        _check_version(version)
        public_id = self._sessions.current(token).public_id
        assert token is not None
        with self._hold(public_id) as slot, self._recording(public_id, "order_confirm",
                                                           "confirm") as run:  # fmt: skip
            placed = self._store.find_confirmed(
                token, review_id=review_id, version=version, idempotency_key=idempotency_key
            )
            if placed is not None:
                summary = None
                if slot.review_id == review_id:
                    summary = self.graph.get_state(self._config(review_id)).values.get("summary")
                return self._ended(run, WorkflowResult("confirmed", summary, placed, replayed=True))
            values = self._open(public_id, slot, review_id, run)
            self._check_open(token, values)
            if version != values["version"]:
                raise StaleReview(values["summary"])
            self._check_decision(values, {"kind": "confirm"})
            after = self._run(
                slot,
                token,
                Command(
                    resume={
                        "kind": "confirm",
                        "version": version,
                        "idempotency_key": idempotency_key,
                    }
                ),
                recorder=run,
            )
            if after["outcome"]["kind"] == "conflict":
                raise IdempotencyConflict()
            return self._ended(run, self._result(token, after))

    # Placed orders

    def order(self, token: str | None, order_id: str) -> PlacedOrder:
        return self._store.order(token, order_id)

    def order_status(self, token: str | None, order_id: str) -> OrderStatus:
        """The order's kitchen stage, computed from the clock now. Raises ``OrderNotFound``."""
        return self._store.status(token, order_id)[0]

    def order_with_status(
        self, token: str | None, order_id: str
    ) -> tuple[OrderStatus, PlacedOrder]:
        """The order's status and the order as placed, in one read."""
        return self._store.status(token, order_id)

    def orders(self, token: str | None) -> tuple[PlacedOrder, ...]:
        """The session's placed orders, newest first."""
        return self._store.orders(token)

    def overview(self, token: str | None, *, order_id: str | None = None) -> OrderOverview:
        """The newest orders (or ``order_id`` only) and the open review, for the assistant.

        Never waits for the session's lock and changes nothing: it cannot confirm,
        resume or change a review.
        """
        public_id, statuses = self._store.recent(token, OVERVIEW_ORDERS, order_id)
        values = self._open_values(public_id)
        pending = None
        if values is not None:
            pending = PendingReview(
                review_id=values["review_id"],
                version=values["version"],
                status=values["status"],
                total_paise=values["summary"]["total_paise"],
            )
        return OrderOverview(orders=tuple(statuses), review=pending)

    def open_review_revision(self, token: str | None) -> int | None:
        """The draft revision the session's open review shows, or None. Reads only."""
        values = self._open_values(self._sessions.current(token).public_id)
        return values["draft_revision"] if values is not None else None

    def _open_values(self, public_id: str) -> dict[str, Any] | None:
        """The session's open, unexpired review without taking its lock, or None."""
        with self._guard:
            slot = self._slots.get(public_id)
            review_id = slot.review_id if slot is not None else None
        if review_id is None:
            return None
        values = dict(self.graph.get_state(self._config(review_id)).values)
        if (
            values.get("review_id") != review_id
            or values.get("session_public_id") != public_id
            or values.get("summary") is None
            or values.get("status") not in OPEN_STATUSES
            or not self._fresh(values, self._clock())
        ):
            return None
        return values

    # Memory

    def retain(self, active_public_ids: Collection[str]) -> int:
        """Drop the reviews of ended sessions and of reviews past the timeout. Returns how many.

        Nothing is released, because a review never reserves stock.
        """
        active = set(active_public_ids)
        now = self._clock()
        dropped = 0
        with self._guard:
            slots = list(self._slots.items())
        for public_id, slot in slots:
            if not slot.lock.acquire(blocking=False):
                continue  # a request is using it; the next pass looks again
            try:
                if public_id not in active:
                    dropped += slot.review_id is not None
                    self._release(slot)
                    with self._guard:
                        if self._slots.get(public_id) is slot:
                            del self._slots[public_id]
                elif slot.review_id is not None and not self._fresh(self._values(slot), now):
                    self._release(slot)
                    dropped += 1
            finally:
                slot.lock.release()
        # Threads without a slot (none in normal operation).
        with self._guard:
            known = {THREAD_PREFIX + s.review_id for s in self._slots.values() if s.review_id}
        for thread_id in self.saver.thread_ids():
            if thread_id not in known:
                self.saver.delete_thread(thread_id)
        return dropped

    def sweep(self) -> int:
        """``retain`` for the sessions active now; for the session cleanup loop."""
        return self.retain(self._sessions.active_public_ids())

    def stats(self) -> dict[str, int]:
        """Sizes for operations and tests; no content."""
        with self._guard:
            sessions = len(self._slots)
        return {"sessions": sessions, **self.saver.stats()}

    # Internals

    @staticmethod
    def _config(review_id: str) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": THREAD_PREFIX + review_id},
            "recursion_limit": RECURSION_LIMIT,
        }

    @contextmanager
    def _hold(self, public_id: str) -> Iterator[_Slot]:
        """The session's slot, holding its lock. Waits up to ``lock_timeout``."""
        while True:
            with self._guard:
                slot = self._slots.get(public_id)
                if slot is None:
                    slot = self._slots[public_id] = _Slot()
                self._slots.move_to_end(public_id)
                self._evict(keep=public_id)
            if not slot.lock.acquire(timeout=self._lock_timeout):
                raise ReviewBusy()
            with self._guard:
                current = self._slots.get(public_id) is slot
            if current:
                break
            slot.lock.release()  # evicted while waiting: take the new slot
        try:
            yield slot
        finally:
            slot.lock.release()

    def _evict(self, *, keep: str) -> None:
        """Forget least recently used sessions beyond the limit. Called under ``_guard``."""
        while len(self._slots) > self._max_sessions:
            for public_id, slot in self._slots.items():
                if public_id != keep and not slot.lock.locked():
                    if slot.review_id is not None:
                        self.saver.delete_thread(THREAD_PREFIX + slot.review_id)
                    del self._slots[public_id]
                    break
            else:
                return  # every other session is mid-request; the next call evicts again

    def _release(self, slot: _Slot) -> None:
        """Forget the slot's review. Called with the slot's lock held."""
        if slot.review_id is not None:
            self.saver.delete_thread(THREAD_PREFIX + slot.review_id)
        slot.review_id = slot.request_key = slot.request_hash = None

    def _values(self, slot: _Slot) -> dict[str, Any]:
        assert slot.review_id is not None
        return dict(self.graph.get_state(self._config(slot.review_id)).values)

    def _fresh(self, values: Mapping[str, Any], now: datetime) -> bool:
        presented = values.get("presented_at")
        if presented is None:
            return False
        if values.get("status") not in OPEN_STATUSES:
            return True  # closed reviews are kept for precise answers to late repeats
        return now - datetime.fromisoformat(presented) < self._ttl

    def _open(
        self, public_id: str, slot: _Slot, review_id: object, run: Recorder = NULL_RECORDER
    ) -> dict[str, Any]:
        """The checkpointed state of the caller's review, validated. See the module docstring.

        Once the review is known to be the caller's, ``run`` is linked to it, also when
        it then turns out closed, broken or expired."""
        if not isinstance(review_id, str) or slot.review_id != review_id:
            raise ReviewNotFound()
        snapshot = self.graph.get_state(self._config(review_id))
        values: dict[str, Any] = snapshot.values
        if (
            not values
            or values.get("review_id") != review_id
            or values.get("session_public_id") != public_id
            or values.get("summary") is None
        ):
            self._release(slot)
            raise ReviewNotFound()
        _correlate(run, values)
        if values["status"] not in OPEN_STATUSES:
            return values
        if not snapshot.interrupts or snapshot.next != ("await_customer",):
            self._release(slot)  # a run failed midway: the review cannot be resumed
            raise ReviewNotFound()
        if not self._fresh(values, self._clock()):
            self._release(slot)
            raise ReviewExpired()
        return values

    def _check_open(self, token: str, values: Mapping[str, Any]) -> None:
        if values["status"] not in OPEN_STATUSES:
            raise ReviewClosed(values["status"], self._placed(token, values), values["summary"])

    @staticmethod
    def _check_decision(values: Mapping[str, Any], decision: Mapping[str, Any]) -> None:
        try:
            check_decision(values["summary"], decision)
        except DecisionRejected as exc:
            exc.review = values["summary"]
            raise

    def _placed(self, token: str, values: Mapping[str, Any]) -> PlacedOrder | None:
        if values.get("status") != "confirmed":
            return None
        return self._store.order_for_review(token, values["review_id"])

    def _run(
        self,
        slot: _Slot,
        token: str,
        payload: Any,
        progress: Progress | None = None,
        recorder: Recorder = NULL_RECORDER,
    ) -> dict[str, Any]:
        """One graph run on the slot's review, up to its next pause or its end.

        The graph's custom stream (``evaluate``'s steps) goes to ``progress``; its
        nodes report to ``recorder``.
        """
        assert slot.review_id is not None
        config = self._config(slot.review_id)
        thread_id = THREAD_PREFIX + slot.review_id
        try:
            # Never traced automatically, whatever LANGSMITH_TRACING says (see above).
            with tracing_context(enabled=False):
                for event in self.graph.stream(
                    payload,
                    config,
                    context=OrderContext(token=token, recorder=recorder),
                    durability="exit",
                    stream_mode="custom",
                ):
                    if progress is not None:
                        progress(ReviewStep(event))
        except SessionMismatch:
            self._release(slot)
            raise ReviewNotFound() from None
        except SessionError:
            self._release(slot)
            raise
        except Exception as exc:
            logger.warning("Order workflow run failed: %s", describe_exception(exc))
            self._release(slot)
            raise
        finally:
            self.saver.prune([thread_id])
        return dict(self.graph.get_state(config).values)

    @contextmanager
    def _recording(self, public_id: str, kind: WorkflowRunKind, trigger: str) -> Iterator[Recorder]:
        """The call's run in the workflow history. A call that raises ends it as
        ``rejected`` (an order error) or ``failed``; ``_ended`` ends the others."""
        run: Recorder = NULL_RECORDER
        if self._history is not None:
            try:
                run = self._history.begin(public_id, kind, trigger=trigger)
            except Exception:  # never stops the call
                run = NULL_RECORDER
        try:
            yield run
        except BaseException as exc:
            if isinstance(exc, (ReviewClosed, StaleReview, DecisionRejected)):
                _correlate(run, exc.review, getattr(exc, "order", None))
            status, code = _refusal(exc)
            notify(run.finish, status, error=code)
            raise

    @staticmethod
    def _ended(run: Recorder, result: WorkflowResult) -> WorkflowResult:
        """End the call's run with its result, linked to the review and the order."""
        _correlate(run, result.review, result.order)
        if result.replayed:
            notify(run.mark_replay)
        if result.outcome == "failed":
            code = _FAILED_CODES.get(result.reason or "", "order_failed")
            notify(run.finish, "failed", outcome="failed", error=code)
        elif result.review is not None and result.review["status"] in OPEN_STATUSES:
            notify(run.finish, "waiting_for_customer", outcome=result.outcome)
        else:
            notify(run.finish, "completed", outcome=result.outcome)
        return result

    def _result(self, token: str, values: Mapping[str, Any]) -> WorkflowResult:
        """The outcome of the run that just ended."""
        outcome = values["outcome"]
        kind = outcome["kind"]
        if values["status"] == "editing" and values.get("problem"):
            return WorkflowResult("editing", values["summary"], reason=values["problem"])
        if kind in ("stale", "rejected"):  # only if the graph saw something the service did not
            kind, outcome = "failed", {"reason": kind}
        return WorkflowResult(
            kind, values["summary"], self._placed(token, values), reason=outcome.get("reason")
        )


def _ms(started: float) -> int:
    return max(0, round((time.perf_counter() - started) * 1000))


def _check_version(version: object) -> None:
    if isinstance(version, bool) or not isinstance(version, int):
        raise TypeError("version must be an int")
