"""Order review, decisions, confirmation, cancellation and status, on the caller's own session.

Every route resolves the session from the cookie and works only on that session's
review and orders (``app.ordering.OrderWorkflow``). The server is the authority for
every price, total, time and serving choice: requests carry dish IDs, serving
counts, a bounded note, and the review ID and version the guest answered.

- ``POST /orders/review`` makes the session's draft the order the guest sees and
  reviews it. ``Accept: text/event-stream`` streams progress as the work happens
  (see ``_review_stream``); otherwise one JSON response.
- ``POST /orders/decision`` answers one open question of the review.
- ``POST /orders/confirm`` places the reviewed order: the only route that deducts
  stock, once per review, revalidated in the same transaction.
- ``POST /orders/cancel`` closes the review; it never touches stock.
- ``GET /orders/{order_id}`` reads a placed order and its simulated kitchen stage.
- ``GET /orders/reviews/{review_id}`` says what became of a review (open, confirmed
  with its order, closed, expired or gone). Read-only: a client settles a
  confirmation whose answer was lost with it, never by confirming again.

Errors use the shared error shape; order errors add the current ``review`` (and
``order``) next to ``error`` when the request was answered against them.

Each review, decision, cancellation and confirmation is also recorded, while it
runs, as a run of the session's workflow history (``/api/workflow``), linked to the
review and the placed order; see ``app.ordering.service``.
"""

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.api.deps import SessionTokenDep, SettingsDep, no_store
from app.api.sessions import session_errors
from app.errors import VALIDATION_ERROR_MESSAGE, ApiError, error_body
from app.kitchen_service import IdempotencyConflict
from app.ordering import (
    CartChanged,
    DecisionRejected,
    InvalidItems,
    NothingToReview,
    OrderingClosed,
    OrderNotFound,
    OrderWorkflow,
    PlacedOrder,
    ReviewBusy,
    ReviewClosed,
    ReviewExpired,
    ReviewKeyConflict,
    ReviewLookup,
    ReviewNotFound,
    ReviewStep,
    ReviewSummary,
    SeatingMismatch,
    StaleReview,
    WorkflowResult,
)
from app.ordering.store import OrderStatus
from app.redaction import describe_exception
from app.request_id import get_request_id
from app.schemas import (
    ORDER_ID_PATTERN,
    CancelOrderBody,
    CancelOrderResponse,
    ConfirmOrderBody,
    ConfirmOrderResponse,
    ErrorDetail,
    ErrorResponse,
    KitchenResultResponse,
    OrderDecisionRequest,
    OrderErrorResponse,
    OrderReviewEnvelope,
    OrderReviewRequest,
    OrderReviewResponse,
    OrderStatusResponse,
    OrderStatusSummary,
    PlacedOrderResponse,
    ReviewLookupResponse,
    ServiceClockResponse,
)
from app.seed import MENU_SEED

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/orders", tags=["orders"], dependencies=[Depends(no_store)])

_UNAVAILABLE = "Ordering is starting or temporarily unavailable. Try again shortly."
_FOOD_IDS = frozenset(item.id for item in MENU_SEED)
_ORDER_ID = re.compile(ORDER_ID_PATTERN)
_REVIEW_ID = re.compile(r"^[0-9a-f]{32}$")
SSE_MEDIA_TYPE = "text/event-stream"
# The frontend's step labels (src/data/mockResponses.ts REVIEW_STEPS).
STEP_LABELS = {
    "review": "Reviewing your order",
    "availability": "Checking food availability",
    "kitchen": "Checking with the kitchen",
    "timing": "Estimating preparation time",
}
_UNAVAILABLE_RETRY = {"Retry-After": "1"}
_UNSERVABLE = frozenset({"insufficient", "sold_out", "temporarily_unavailable"})

_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "`session_required` or `session_expired`."},
    404: {"model": OrderErrorResponse, "description": "`review_not_found` or `order_not_found`."},
    409: {
        "model": OrderErrorResponse,
        "description": "`review_stale`, `review_changed`, `review_closed`, `review_busy`, "
        "`decision_rejected`, `review_key_conflict`, `order_key_conflict`, "
        "`seating_mismatch`, `cart_changed`, `table_required`, `order_empty`, "
        "`order_needs_edit` or `ordering_closed` (with `service`, the server clock "
        "reading). `review` holds the current review when there is one.",
    },
    410: {"model": OrderErrorResponse, "description": "`review_expired`: review again."},
    422: {"model": ErrorResponse, "description": "Invalid body or dishes (`validation_error`)."},
    503: {
        "model": OrderErrorResponse,
        "description": "`order_unavailable`: nothing was written; retry the same request.",
    },
}


def _workflow(request: Request) -> OrderWorkflow:
    workflow: OrderWorkflow | None = getattr(request.app.state, "orders", None)
    if workflow is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE)
    return workflow


WorkflowDep = Annotated[OrderWorkflow, Depends(_workflow)]


# Responses


def review_response(summary: Mapping[str, Any] | None) -> OrderReviewResponse | None:
    """The API form of a ``ReviewSummary``: camelCase, servings as ``quantity``."""
    if summary is None:
        return None
    lines = []
    for line in summary["lines"]:
        options = []
        for option in line["options"]:
            if option["kind"] == "reduce":
                options.append({"kind": "reduce", "quantity": option["servings"]})
            elif option["kind"] == "replace":
                options.append(
                    {
                        "kind": "replace",
                        "replacements": [
                            {**_without(dish, "servings"), "quantity": dish["servings"]}
                            for dish in option["replacements"]
                        ],
                    }
                )
            else:
                options.append(option)
        lines.append(
            {
                **_without(line, "servings", "max_servings", "ready_servings", "piece_name"),
                "quantity": line["servings"],
                "max_quantity": line["max_servings"],
                "ready_quantity": line["ready_servings"],
                "piece_name": {"one": line["piece_name"][0], "many": line["piece_name"][1]},
                "options": options,
            }
        )
    return OrderReviewResponse.model_validate(
        {
            **_without(summary, "fingerprint", "lines"),
            "lines": lines,
            "currency": "INR",
        }
    )


def _without(mapping: Mapping[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in mapping.items() if key not in keys}


def kitchen_result(summary: Mapping[str, Any] | None) -> KitchenResultResponse | None:
    """The frontend's ``KitchenReviewResult`` for an open review (``unavailable`` -> sold_out)."""
    if summary is None or summary["status"] not in ("awaiting_customer", "ready_to_confirm"):
        return None
    minutes = summary["estimated_minutes"]
    outcome = summary["outcome"]
    if outcome == "unavailable":
        line = next(line for line in summary["lines"] if line["status"] in _UNSERVABLE)
        replace = next((o for o in line["options"] if o["kind"] == "replace"), None)
        return KitchenResultResponse.model_validate(
            {
                "outcome": "sold_out",
                "estimated_minutes": minutes,
                "message": _hours_message(line),
                "sold_out": {
                    "food_id": line["food_id"],
                    "item_name": line["name"],
                    "quantity": line["servings"],
                    "replacements": [
                        {
                            "food_id": dish["food_id"],
                            "name": dish["name"],
                            "price_paise": dish["price_paise"],
                            "thumbnail": dish["thumbnail"],
                            "food_type": dish["food_type"],
                        }
                        for dish in (replace["replacements"] if replace else [])
                    ],
                },
            }
        )
    if outcome == "partial":
        line = next(line for line in summary["lines"] if line["status"] == "partially_ready")
        return KitchenResultResponse.model_validate(
            {
                "outcome": "partial",
                "estimated_minutes": minutes,
                "partial": {
                    "food_id": line["food_id"],
                    "item_name": line["name"],
                    "piece_name": {"one": line["piece_name"][0], "many": line["piece_name"][1]},
                    "ordered_pieces": line["pieces"],
                    "ready_pieces": line["from_ready_pieces"],
                    "fresh_batch_minutes": line["fresh_minutes"],
                },
            }
        )
    if outcome == "busy":
        return KitchenResultResponse(
            outcome="busy", estimated_minutes=minutes, normal_minutes=summary["normal_minutes"]
        )
    return KitchenResultResponse(outcome="available", estimated_minutes=minutes)


def _hours_message(line: Mapping[str, Any]) -> str | None:
    """Why a line is unavailable, when the reason is the time of day."""
    hours = line.get("service_hours")
    if line.get("unavailable_reason") != "outside_service_hours" or not hours:
        return None
    later = f" It's next served from {hours['next_text']}." if hours.get("next_text") else ""
    return f"{line['name']} is on {hours['hours_text']} and isn't served right now.{later}"


def placed_response(order: PlacedOrder) -> PlacedOrderResponse:
    return PlacedOrderResponse(
        order_id=order.order_id,
        review_id=order.review_id,
        review_version=order.review_version,
        table_id=order.table_id,  # type: ignore[arg-type]
        guest_count=order.guest_count,
        lines=[
            {
                "food_id": line.food_id,
                "name": line.name,
                "quantity": line.servings,
                "pieces": line.pieces,
                "unit_price_paise": line.unit_price_paise,
                "subtotal_paise": line.subtotal_paise,
                "from_ready_pieces": line.from_ready_pieces,
                "fresh_pieces": line.fresh_pieces,
                "serving": line.serving,
                "ready_minutes": line.ready_minutes,
                "minutes": line.minutes,
            }
            for line in order.lines
        ],  # type: ignore[misc]
        currency="INR",
        total_servings=order.total_servings,
        total_paise=order.total_paise,
        estimated_minutes=order.estimated_minutes,
        special_instructions=order.special_instructions,
        placed_at=order.placed_at,
        simulated=True,
    )


def status_summary(status_: OrderStatus) -> OrderStatusSummary:
    return OrderStatusSummary(
        order_id=status_.order_id,
        stage=status_.stage,
        minutes_remaining=status_.minutes_remaining,
        estimated_minutes=status_.estimated_minutes,
        placed_at=status_.placed_at,
        total_servings=status_.total_servings,
        total_paise=status_.total_paise,
        simulated=True,
    )


def _envelope(result: WorkflowResult) -> OrderReviewEnvelope:
    return OrderReviewEnvelope(
        outcome=result.outcome,  # type: ignore[arg-type]
        reason=result.reason,
        replayed=result.replayed,
        review=review_response(result.review),
        result=kitchen_result(result.review),
    )


# Errors


def _extra(
    review: ReviewSummary | None = None, order: PlacedOrder | None = None
) -> dict[str, object]:
    extra: dict[str, object] = {}
    if review is not None:
        found = review_response(review)
        assert found is not None
        extra["review"] = found.model_dump(mode="json")
    if order is not None:
        extra["order"] = placed_response(order).model_dump(mode="json")
    return extra


_NOTHING = {
    "empty": ("order_empty", "Your order is empty. Add a dish first."),
    "table_required": ("table_required", "Please choose your table first."),
    "unknown_dish": (
        "order_needs_edit",
        "A dish in your order is no longer on the menu. Please edit your order.",
    ),
}
_ITEM_PROBLEMS = {
    "unknown_dish": "Not on the menu.",
    "not_on_menu": "Not on the menu right now.",
    "too_many_servings": "Too many servings.",
    "too_many_dishes": "Too many dishes.",
}


def order_error(exc: Exception) -> ApiError | None:
    """The HTTP error for a workflow outcome, or None for anything else."""
    match exc:
        case ReviewNotFound() | ReviewExpired() | OrderNotFound():
            code = exc.code
            return ApiError(410 if isinstance(exc, ReviewExpired) else 404, code, exc.message)  # type: ignore[arg-type]
        case ReviewBusy():
            return ApiError(409, "review_busy", exc.message, headers=_UNAVAILABLE_RETRY)
        case StaleReview():
            return ApiError(409, "review_stale", exc.message, extra=_extra(exc.review))
        case ReviewClosed():
            return ApiError(
                409,
                "review_closed",
                f"That order review is already {_STATUS_WORDS.get(exc.status, 'closed')}.",
                extra=_extra(exc.review, exc.order),
            )
        case DecisionRejected():
            return ApiError(
                409,
                "decision_rejected",
                exc.message,
                details=[ErrorDetail(location=["body", "decision"], message=exc.message,
                                     type=exc.reason)],
                extra=_extra(exc.review),
            )  # fmt: skip
        case NothingToReview():
            code, message = _NOTHING.get(exc.reason, ("order_empty", exc.message))
            return ApiError(409, code, message)  # type: ignore[arg-type]
        case OrderingClosed():
            service = ServiceClockResponse.model_validate(exc.service).model_dump(mode="json")
            return ApiError(409, "ordering_closed", exc.message, extra={"service": service})
        case InvalidItems():
            return ApiError(
                422,
                "validation_error",
                VALIDATION_ERROR_MESSAGE,
                details=[
                    ErrorDetail(
                        location=["body", "items", position, "foodId"],
                        message=_ITEM_PROBLEMS.get(reason, "Cannot be ordered."),
                        type=reason,
                    )
                    for position, reason in exc.problems
                ],
            )
        case SeatingMismatch() | CartChanged() | ReviewKeyConflict():
            return ApiError(409, exc.code, exc.message)  # type: ignore[arg-type]
        case IdempotencyConflict():
            return ApiError(
                409,
                "order_key_conflict",
                "This idempotency key was already used for a different order.",
            )
    return None


_STATUS_WORDS = {
    "confirmed": "confirmed",
    "cancelled": "cancelled",
    "editing": "closed for editing",
}


@contextmanager
def order_errors(settings: Any) -> Iterator[None]:
    """Session errors as 401, workflow outcomes as their HTTP errors."""
    with session_errors(settings):
        try:
            yield
        except Exception as exc:
            mapped = order_error(exc)
            if mapped is None:
                raise
            raise mapped from None


def _changed(result: WorkflowResult) -> ApiError:
    return ApiError(
        409,
        "review_changed",
        "Your order changed since you saw it. Please check the updated summary.",
        details=[
            ErrorDetail(
                location=["body", "version"],
                message="Confirm the new version.",
                type=result.reason or "changed",
            )
        ],
        extra=_extra(result.review),
    )


def _failed(result: WorkflowResult) -> ApiError:
    return ApiError(
        503,
        "order_unavailable",
        "We couldn't update your order just now. Nothing was ordered; please try again.",
        headers=_UNAVAILABLE_RETRY,
        extra=_extra(result.review),
    )


def _check_food_ids(body: OrderReviewRequest) -> None:
    """Unknown dishes are refused before anything runs (422), as for cart quotes."""
    unknown = [
        index for index, item in enumerate(body.items or ()) if item.food_id not in _FOOD_IDS
    ]
    if unknown:
        raise ApiError(
            422,
            "validation_error",
            VALIDATION_ERROR_MESSAGE,
            details=[
                ErrorDetail(
                    location=["body", "items", index, "foodId"],
                    message="Not on the menu.",
                    type="unknown_menu_item",
                )
                for index in unknown
            ],
        )


def _start_arguments(body: OrderReviewRequest) -> dict[str, Any]:
    return {
        "request_key": body.request_key,
        "lines": None
        if body.items is None
        else [{"food_id": item.food_id, "servings": item.quantity} for item in body.items],
        "special_instructions": body.special_instructions,
        "table_id": body.table_id,
        "guest_count": body.guest_count,
    }


# Routes


@router.post(
    "/review",
    status_code=status.HTTP_201_CREATED,
    summary="Review the guest's order and wait for their decisions",
    description=(
        "Synchronizes the session's draft with the submitted dishes and note, prices them "
        "from the menu, checks the session's stock, kitchen workload and waiting time, and "
        "pauses for the guest (a LangGraph interrupt). Nothing is reserved or deducted. "
        "201 for a new review, 200 when the same `requestKey` returns the same review. "
        "With `Accept: text/event-stream` the response is a stream of `step_started`, "
        "`step_completed` and one terminal `result` event (see the README)."
    ),
    response_model=OrderReviewEnvelope,
    responses={
        **_ERRORS,
        200: {
            "description": "The review for a repeated `requestKey`, or the SSE stream.",
            "content": {SSE_MEDIA_TYPE: {"schema": {"type": "string"}}},
        },
    },
)
async def review(
    body: OrderReviewRequest,
    request: Request,
    response: Response,
    workflow: WorkflowDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> Any:
    _check_food_ids(body)
    arguments = _start_arguments(body)
    if SSE_MEDIA_TYPE in request.headers.get("accept", ""):
        return await _review_stream(workflow, token, arguments, settings, request)
    with order_errors(settings):
        result = await run_in_threadpool(lambda: workflow.start(token, **arguments))
    if result.replayed:
        response.status_code = status.HTTP_200_OK
    return _envelope(result)


@router.post(
    "/decision",
    summary="Answer one open question of the review",
    description=(
        "Serve a partly ready dish split or together, reduce, replace or remove an "
        "unavailable dish, accept a busy kitchen's wait, or close the review to edit the "
        "order. `version` must be the review version the guest saw. Every change is "
        "recalculated into a new version; nothing is ordered."
    ),
    responses=_ERRORS,
)
def decision(
    body: OrderDecisionRequest,
    workflow: WorkflowDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> OrderReviewEnvelope:
    payload = body.decision.model_dump(by_alias=False)
    with order_errors(settings):
        result = workflow.decide(token, body.review_id, payload, version=body.version)
    if result.outcome == "failed":
        raise _failed(result)
    return _envelope(result)


@router.post(
    "/confirm",
    status_code=status.HTTP_201_CREATED,
    summary="Place the reviewed order (the guest's explicit confirmation)",
    description=(
        "Revalidates the review, deducts the session's stock and stores the order in one "
        "transaction. Prices, totals, times and serving choices come from the review on the "
        "server; any such field in the request is refused (422). 201 for a new order, 200 "
        "when the same `idempotencyKey` placed it already. When the draft, seating or "
        "kitchen changed, nothing is ordered: 409 `review_changed` with the new version."
    ),
    responses=_ERRORS,
)
def confirm(
    body: ConfirmOrderBody,
    response: Response,
    workflow: WorkflowDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> ConfirmOrderResponse:
    with order_errors(settings):
        result = workflow.confirm(
            token, body.review_id, version=body.version, idempotency_key=body.idempotency_key
        )
    if result.outcome == "changed":
        raise _changed(result)
    if result.outcome != "confirmed" or result.order is None:
        raise _failed(result)
    order = result.order
    if result.replayed or order.replayed:
        response.status_code = status.HTTP_200_OK
    return ConfirmOrderResponse(
        order_id=order.order_id,
        placed_at=order.placed_at,
        simulated=True,
        replayed=result.replayed or order.replayed,
        order=placed_response(order),
        review=review_response(result.review),
    )


@router.post(
    "/cancel",
    summary="Cancel the review; never touches stock",
    description=(
        "Closes the review at the version the guest saw and clears the draft only if it is "
        "still the reviewed one. A repeat returns `replayed: true`. A confirmed review "
        "cannot be cancelled (409 `review_closed` with the order)."
    ),
    responses=_ERRORS,
)
def cancel(
    body: CancelOrderBody,
    workflow: WorkflowDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> CancelOrderResponse:
    with order_errors(settings):
        result = workflow.cancel(token, body.review_id, version=body.version)
    if result.outcome == "failed":
        raise _failed(result)
    return CancelOrderResponse(
        cancelled=True, replayed=result.replayed, review=review_response(result.review)
    )


@router.get(
    "/reviews/{review_id}",
    summary="What became of one of the caller's reviews (read-only)",
    description=(
        "Reads only: never confirms, resumes, cancels or releases anything. `confirmed` "
        "has the order placed from the review (stored in SQLite, so also after a "
        "restart); `open` can still be answered; `cancelled`, `editing`, `expired` and "
        "`gone` (lost on restart, replaced by a newer review, or not this session's) "
        "are final and have no order: nothing can be placed from them. `sessionId` "
        "names the session that answered."
    ),
    responses={
        401: _ERRORS[401],
        404: {"model": ErrorResponse, "description": "`review_not_found`: a malformed ID."},
        409: {"model": ErrorResponse, "description": "`review_busy`; honour Retry-After."},
    },
)
def review_lookup(
    review_id: str, workflow: WorkflowDep, settings: SettingsDep, token: SessionTokenDep
) -> ReviewLookupResponse:
    if _REVIEW_ID.fullmatch(review_id) is None:
        raise ApiError(404, "review_not_found", ReviewNotFound.message)
    with order_errors(settings):
        found: ReviewLookup = workflow.lookup(token, review_id)
    return ReviewLookupResponse(
        session_id=found.session_public_id,
        review_id=review_id,
        state=found.state,
        review=review_response(found.review),
        order=placed_response(found.order) if found.order is not None else None,
    )


@router.get(
    "/{order_id}",
    summary="A placed order and its simulated kitchen stage",
    description=(
        "The stage (`received`, `preparing`, `almost_ready`, `ready`) and minutes left are "
        "computed from the clock on each request; no timer runs. Only the session that "
        "placed the order can read it."
    ),
    responses={401: _ERRORS[401], 404: _ERRORS[404]},
)
def order_status(
    order_id: str,
    workflow: WorkflowDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> OrderStatusResponse:
    if _ORDER_ID.fullmatch(order_id) is None:
        raise ApiError(404, "order_not_found", OrderNotFound.message)
    with order_errors(settings):
        found, order = workflow.order_with_status(token, order_id)
    return OrderStatusResponse(
        **status_summary(found).model_dump(by_alias=False), order=placed_response(order)
    )


# The review stream

# Reviews still running, kept referenced so they finish even if their client left.
_RUNNING: set[asyncio.Future[None]] = set()


def _finished(task: asyncio.Future[None]) -> None:
    _RUNNING.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.warning("Order review worker stopped: %s", describe_exception(exc))


def _sse(event_id: int, event: str, data: Mapping[str, object]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event_id}\nevent: {event}\ndata: {payload}\n\n"


def _step_event(step: ReviewStep) -> tuple[str, dict[str, object]]:
    if step["status"] == "started":
        return "step_started", {
            "type": "step_started",
            "step": {"id": step["step"], "label": STEP_LABELS[step["step"]]},
        }
    return "step_completed", {
        "type": "step_completed",
        "stepId": step["step"],
        "detail": step["detail"],
    }


def _result_event(result: WorkflowResult) -> dict[str, object]:
    envelope = _envelope(result).model_dump(mode="json")
    return {"type": "result", **envelope}


def _error_event(error: ApiError, request_id: str) -> dict[str, object]:
    body = error_body(
        error.code, error.message, request_id, details=error.details, extra=error.extra
    )
    return {
        "type": "result",
        "result": {"outcome": "error", "message": error.message},
        "status": error.status_code,
        **body,
    }


async def _review_stream(
    workflow: OrderWorkflow,
    token: str | None,
    arguments: dict[str, Any],
    settings: Any,
    request: Request,
) -> Response:
    """Run ``start`` in a worker thread and stream its steps as they happen.

    Errors before the first step (session, busy, a reused key) are ordinary JSON
    error responses. After that, the stream ends with one ``result`` event, which
    is an error result if the review failed. If the client goes away, the review
    still finishes in the background: it only reads and writes the draft, and a
    retry with the same ``requestKey`` returns it.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def put(item: tuple[str, Any]) -> None:
        # RuntimeError: the event loop has closed, so nobody is listening.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(queue.put_nowait, item)

    def work() -> None:
        try:
            result = workflow.start(token, progress=lambda step: put(("step", step)), **arguments)
        except BaseException as exc:
            put(("error", exc))
            if not isinstance(exc, Exception):
                raise
        else:
            put(("done", result))

    task = asyncio.ensure_future(run_in_threadpool(work))
    _RUNNING.add(task)
    task.add_done_callback(_finished)

    kind, value = await queue.get()
    if kind == "error":
        with order_errors(settings):
            raise value
    request_id = get_request_id(request.scope)

    async def events() -> AsyncIterator[str]:
        event_id = 0
        item: tuple[str, Any] = (kind, value)
        while True:
            event_id += 1
            current, payload = item
            if current == "step":
                name, data = _step_event(payload)
                yield _sse(event_id, name, data)
            elif current == "done":
                yield _sse(event_id, "result", _result_event(payload))
                return
            else:
                yield _sse(event_id, "result", _error_event(_stream_error(payload, settings),
                                                             request_id))  # fmt: skip
                return
            item = await queue.get()

    return StreamingResponse(
        events(),
        status_code=status.HTTP_200_OK,
        media_type=SSE_MEDIA_TYPE,
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _stream_error(exc: Exception, settings: Any) -> ApiError:
    """The API error a failure inside the stream would have been."""
    try:
        with order_errors(settings):
            raise exc
    except ApiError as error:
        return error
    except Exception as other:
        logger.warning("Order review stream failed: %s", describe_exception(other))
        return ApiError(503, "order_unavailable", "We couldn't review your order just now.")
    raise AssertionError("unreachable")
