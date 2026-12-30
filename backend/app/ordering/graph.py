"""The order review workflow: a bounded LangGraph state graph with one human-in-the-loop pause.

::

    START -> evaluate -+-> await_customer --(interrupt: the validated summary)--+
                       |        ^                                              |
                       +-> END  |   serve / continue --> record ---> evaluate  |
                                |   reduce / replace / remove --> change -> evaluate
                                |   confirm --> execute -> END (confirmed)     |
                                |                     \\-> evaluate (changed)   |
                                |   cancel --> cancel -> END                   |
                                |   edit   --> edit   -> END                   |
                                +------------- (stale, rejected, failed) ------+

- ``evaluate`` reads the session's seating and draft, prices it from the catalog,
  reviews it against the session's stock and builds the summary
  (``app.ordering.review``). Every evaluation is a new review version. A draft that
  is empty, has no table or names a dish no longer on the menu ends the review
  with status ``editing``. It reports what it did through LangGraph's custom
  stream (``{"step": ..., "status": ..., "detail": ...}``) as the work happens;
  ``OrderWorkflow`` forwards those events to a review stream.
- ``await_customer`` pauses with ``interrupt(summary)``. The run ends there and the
  checkpoint holds the pause; ``Command(resume=decision)`` continues it. The node
  runs again from its start on resume, so it does nothing before the interrupt.
  It checks the decision again against the paused summary and version (the
  service checked them first) and pauses again for one that does not apply.
  Every decision, edit and cancel included, must name the current version.
- ``record`` keeps a serving choice or a busy acceptance; ``change`` writes a
  reduce, replace or remove to the draft (only at the reviewed revision). Both
  are followed by a new evaluation, so every change is recalculated.
- ``execute`` confirms atomically (``OrderStore.place``). When the draft, the
  seating or the kitchen changed since the summary, nothing is written and the
  review is evaluated again, so the customer has to confirm the new version. A
  failure rolls back and pauses again with the same version, so the same
  confirmation can be retried.
- ``cancel`` and ``edit`` close the review. Neither touches stock.

Nothing here calls a language model or an external service. Only explicit
customer decisions resume the graph; the graph never confirms by itself. The
session token travels in ``OrderContext`` (run context, never checkpointed); the
state holds the session's public ID, the review's bindings and plain data only.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app.kitchen_service import IdempotencyConflict
from app.ordering.errors import DecisionRejected, ReviewClosed
from app.ordering.review import (
    OPEN_STATUSES,
    LineRef,
    Option,
    ReviewStatus,
    ReviewSummary,
    build_summary,
    check_decision,
    draft_ops,
)
from app.ordering.store import OrderStore, ReviewMoved, SessionMismatch, kitchen_key
from app.redaction import describe_exception
from app.sessions import SessionError

logger = logging.getLogger(__name__)

_ROUTES = {
    "serve": "record",
    "continue": "record",
    "reduce": "change",
    "replace": "change",
    "remove": "change",
    "confirm": "execute",
    "cancel": "cancel",
    "edit": "edit",
}
# Exceptions a node never turns into an outcome: the service handles them.
_PASS_THROUGH = (SessionError, SessionMismatch)


@dataclass(frozen=True, slots=True)
class OrderContext:
    """Run-scoped and never checkpointed. ``token`` is the caller's session cookie value."""

    token: str = field(repr=False)


class OrderState(TypedDict, total=False):
    review_id: str
    session_public_id: str  # the session the review belongs to (not a credential)
    version: int  # one per evaluation; a decision must name the current one
    status: ReviewStatus
    draft_revision: int  # the draft revision the summary was built from
    table_id: str | None
    guest_count: int
    lines: list[LineRef]
    special_instructions: str
    fingerprint: str  # app.kitchen fingerprint of the plan shown
    serving: dict[str, Option]  # food_id -> the split or together option chosen
    busy_accepted: Option | None
    summary: ReviewSummary | None
    presented_at: str  # ISO time of the latest evaluation, for the review timeout
    problem: str | None  # why an evaluation ended the review (status "editing")
    decision: dict[str, Any] | None  # the decision being handled
    outcome: dict[str, Any]  # what the latest run did: {"kind": ..., "reason": ...}
    order_id: str | None


def _closed(summary: ReviewSummary | None, status: ReviewStatus) -> ReviewSummary | None:
    if summary is None:
        return None
    return {**summary, "status": status, "pending": [], "actions": []}


def build_order_graph(
    store: OrderStore, *, checkpointer: BaseCheckpointSaver | None
) -> CompiledStateGraph:
    def evaluate(state: OrderState, runtime: Runtime[OrderContext]) -> dict[str, Any]:
        write = runtime.stream_writer

        def progress(step: str, status: str, detail: Mapping[str, object]) -> None:
            write({"step": step, "status": status, "detail": dict(detail)})

        inputs = store.load(runtime.context.token, progress)
        if inputs.public_id != state["session_public_id"]:
            raise SessionMismatch()
        if inputs.kitchen is None or inputs.table_id is None:
            return {
                "status": "editing",
                "problem": inputs.problem,
                "summary": _closed(state.get("summary"), "editing"),
                "presented_at": inputs.now.isoformat(),
            }
        version = state.get("version", 0) + 1
        summary, serving, accepted = build_summary(
            review_id=state["review_id"],
            version=version,
            table_id=inputs.table_id,
            guest_count=inputs.guest_count,
            draft_revision=inputs.draft_revision,
            special_instructions=inputs.special_instructions,
            kitchen=inputs.kitchen,
            serving=state.get("serving") or {},
            busy_accepted=state.get("busy_accepted"),
        )
        return {
            "version": version,
            "status": summary["status"],
            "draft_revision": inputs.draft_revision,
            "table_id": inputs.table_id,
            "guest_count": inputs.guest_count,
            "lines": inputs.lines,
            "special_instructions": inputs.special_instructions,
            "fingerprint": summary["fingerprint"],
            "serving": serving,
            "busy_accepted": accepted,
            "summary": summary,
            "presented_at": inputs.now.isoformat(),
            "problem": None,
        }

    def after_evaluate(state: OrderState) -> str:
        return "await_customer" if state["status"] in OPEN_STATUSES else END

    def await_customer(state: OrderState) -> dict[str, Any]:
        summary = state["summary"]
        assert summary is not None
        # The pause. Everything above runs again on resume, so it must not write.
        decision = interrupt(summary)
        if not isinstance(decision, dict) or decision.get("kind") not in _ROUTES:
            return {"decision": None, "outcome": {"kind": "rejected", "reason": "unknown"}}
        if decision.get("version") != state["version"]:
            return {"decision": None, "outcome": {"kind": "stale"}}
        try:
            check_decision(summary, decision)
        except DecisionRejected as exc:
            return {"decision": None, "outcome": {"kind": "rejected", "reason": exc.reason}}
        return {"decision": decision}

    def route_decision(state: OrderState) -> str:
        decision = state.get("decision")
        return "await_customer" if decision is None else _ROUTES[decision["kind"]]

    def record(state: OrderState) -> dict[str, Any]:
        decision, summary = state["decision"], state["summary"]
        assert decision is not None and summary is not None
        option = check_decision(summary, decision)
        if decision["kind"] == "serve":
            serving = {**(state.get("serving") or {}), decision["food_id"]: option}
            return {"serving": serving, "outcome": {"kind": "applied"}}
        return {"busy_accepted": option, "outcome": {"kind": "applied"}}

    def change(state: OrderState, runtime: Runtime[OrderContext]) -> dict[str, Any]:
        decision, summary = state["decision"], state["summary"]
        assert decision is not None and summary is not None
        option = check_decision(summary, decision)
        assert option is not None
        try:
            store.change_draft(
                runtime.context.token,
                ops=draft_ops(decision, option),
                expected_revision=state["draft_revision"],
                request_key=f"{kitchen_key(state['review_id'])}:v{state['version']}",
            )
        except ReviewMoved as exc:
            return {"outcome": {"kind": "changed", "reason": exc.reason}}
        except _PASS_THROUGH:
            raise
        except Exception as exc:
            logger.warning("Order review change failed: %s", describe_exception(exc))
            return {"outcome": {"kind": "failed", "reason": "unavailable"}}
        return {"outcome": {"kind": "applied"}}

    def execute(state: OrderState, runtime: Runtime[OrderContext]) -> dict[str, Any]:
        decision = state["decision"]
        assert decision is not None
        try:
            order = store.place(
                runtime.context.token, review=state, idempotency_key=decision["idempotency_key"]
            )
        except ReviewMoved as exc:
            return {"outcome": {"kind": "changed", "reason": exc.reason}}
        except ReviewClosed as exc:  # confirmed under another key, e.g. by a racing request
            assert exc.order is not None
            order = exc.order
        except IdempotencyConflict:
            return {"outcome": {"kind": "conflict"}}
        except _PASS_THROUGH:
            raise
        except Exception as exc:
            logger.warning("Order confirmation failed: %s", describe_exception(exc))
            return {"outcome": {"kind": "failed", "reason": "unavailable"}}
        return {
            "status": "confirmed",
            "summary": _closed(state["summary"], "confirmed"),
            "order_id": order.order_id,
            "outcome": {"kind": "confirmed"},
        }

    def after_step(state: OrderState) -> str:
        kind = state["outcome"]["kind"]
        if state["status"] not in OPEN_STATUSES:
            return END
        return "await_customer" if kind in ("failed", "conflict") else "evaluate"

    def cancel(state: OrderState, runtime: Runtime[OrderContext]) -> dict[str, Any]:
        try:
            cleared = store.clear_reviewed_draft(
                runtime.context.token,
                review_id=state["review_id"],
                expected_revision=state["draft_revision"],
            )
        except ReviewClosed as exc:  # a confirmation got there first
            assert exc.order is not None
            return {
                "status": "confirmed",
                "summary": _closed(state["summary"], "confirmed"),
                "order_id": exc.order.order_id,
                "outcome": {"kind": "confirmed"},
            }
        except _PASS_THROUGH:
            raise
        except Exception as exc:
            logger.warning("Order cancellation failed: %s", describe_exception(exc))
            return {"outcome": {"kind": "failed", "reason": "unavailable"}}
        return {
            "status": "cancelled",
            "summary": _closed(state["summary"], "cancelled"),
            "outcome": {"kind": "cancelled", "draft_cleared": cleared},
        }

    def edit(state: OrderState) -> dict[str, Any]:
        return {
            "status": "editing",
            "summary": _closed(state["summary"], "editing"),
            "outcome": {"kind": "editing"},
        }

    builder = StateGraph(OrderState, context_schema=OrderContext)
    builder.add_node("evaluate", evaluate)
    builder.add_node("await_customer", await_customer)
    builder.add_node("record", record)
    builder.add_node("change", change)
    builder.add_node("execute", execute)
    builder.add_node("cancel", cancel)
    builder.add_node("edit", edit)
    builder.add_edge(START, "evaluate")
    builder.add_conditional_edges("evaluate", after_evaluate, ["await_customer", END])
    builder.add_conditional_edges(
        "await_customer", route_decision, ["await_customer", *sorted(set(_ROUTES.values()))]
    )
    builder.add_edge("record", "evaluate")
    builder.add_conditional_edges("change", after_step, ["await_customer", "evaluate", END])
    builder.add_conditional_edges("execute", after_step, ["await_customer", "evaluate", END])
    builder.add_conditional_edges("cancel", after_step, ["await_customer", END])
    builder.add_edge("edit", END)
    return builder.compile(checkpointer=checkpointer, name="baratie_order")
