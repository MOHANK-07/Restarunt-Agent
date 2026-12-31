"""The caller's recorded workflow runs and a live feed of their events. Read-only.

Every route resolves the session from the cookie without counting it as activity
(``SessionService.peek``): reading the history or holding a stream open never keeps
an idle session alive. Each route reads only that session's history
(``app.observability.history``); no route takes a session ID, and nothing here
starts, repeats or changes a workflow.

- ``GET /workflow/runs``: the runs held, oldest first, with totals, limits and the
  cursor to follow live from; ``reviewId`` or ``orderId`` selects one order's runs.
- ``GET /workflow/runs/{run_id}``: one run with every event kept for it (replay).
- ``GET /workflow/events``: Server-Sent Events from a cursor (``after`` or
  ``Last-Event-ID``), live as runs record them (see ``LiveStream``).
"""

import asyncio
import contextlib
import logging
import math
import re
from collections.abc import AsyncIterator, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from app.api.deps import SessionServiceDep, SessionTokenDep, SettingsDep, no_store
from app.api.sessions import session_errors
from app.config import Settings
from app.errors import ApiError
from app.observability.history import (
    MAX_EVENTS_PER_RUN,
    STREAMS_PER_SESSION,
    StreamLimitReached,
    Subscription,
    WorkflowHistory,
    totals,
)
from app.redaction import describe_exception
from app.schemas import (
    HEX_ID_PATTERN,
    ORDER_ID_PATTERN,
    WORKFLOW_CURSOR_PATTERN,
    ErrorResponse,
    WorkflowHistoryLimits,
    WorkflowRunResponse,
    WorkflowRunsResponse,
    WorkflowStreamEnd,
    WorkflowStreamReady,
    WorkflowStreamReset,
)
from app.sessions import SessionService, SessionView

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workflow", tags=["workflow"], dependencies=[Depends(no_store)])

SSE_MEDIA_TYPE = "text/event-stream"
# A comment line this often keeps proxies from closing an idle stream; the session is
# checked (read only) at the same time.
HEARTBEAT_SECONDS = 15.0
# How long EventSource waits before reconnecting after the stream ends.
RETRY_MILLISECONDS = 2000
LIMIT_RETRY_SECONDS = 5
_RUN_ID = re.compile(HEX_ID_PATTERN)
_UNAVAILABLE = "The workflow history is starting or temporarily unavailable. Try again shortly."
_RUN_NOT_FOUND = "No recorded run with this ID in this session."
_SESSION_401 = {"model": ErrorResponse, "description": "`session_required` or `session_expired`."}


def _history(request: Request) -> WorkflowHistory:
    history: WorkflowHistory | None = getattr(request.app.state, "workflow_history", None)
    if history is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE)
    return history


HistoryDep = Annotated[WorkflowHistory, Depends(_history)]


async def _session(service: SessionService, settings: Settings, token: str | None) -> SessionView:
    with session_errors(settings):
        return await run_in_threadpool(service.peek, token)


def _limits(history: WorkflowHistory, settings: Settings) -> WorkflowHistoryLimits:
    return WorkflowHistoryLimits(
        runs_per_session=history.runs_per_session,
        events_per_run=MAX_EVENTS_PER_RUN,
        bytes_per_session=history.max_session_bytes,
        retention_minutes=settings.workflow_history_minutes,
        stream_seconds=settings.workflow_stream_seconds,
        streams_per_session=STREAMS_PER_SESSION,
    )


@router.get(
    "/runs",
    summary="The caller's recorded workflow runs, oldest first (read-only)",
    description=(
        "Runs of this session only, as recorded while they ran: node, tool, model and "
        "check steps, provider calls with reported tokens, retrieval, the human approval "
        "state and the outcome. Nothing is synthesised: a step that did not run is "
        "absent and a metric that was not measured is null. `reviewId` keeps one "
        "review's runs (review, decisions, cancellation, confirmation); `orderId` keeps "
        "the runs of the review the order was placed from; `totals` sums what is listed. "
        "`cursor` is where a live stream continues from (`GET /api/workflow/events?after=`). "
        "Reading does not count as session activity."
    ),
    responses={
        401: _SESSION_401,
        422: {"model": ErrorResponse, "description": "`reviewId` or `orderId` is malformed."},
    },
)
async def list_runs(
    history: HistoryDep,
    service: SessionServiceDep,
    settings: SettingsDep,
    token: SessionTokenDep,
    review_id: Annotated[
        str | None,
        Query(alias="reviewId", pattern=HEX_ID_PATTERN, description="One review's runs."),
    ] = None,
    order_id: Annotated[
        str | None,
        Query(
            alias="orderId",
            pattern=ORDER_ID_PATTERN,
            description="The runs of the review this order was placed from.",
        ),
    ] = None,
) -> WorkflowRunsResponse:
    view = await _session(service, settings, token)
    found = history.runs(view.public_id, review_id=review_id, order_id=order_id)
    return WorkflowRunsResponse(
        source="recorded",
        session_id=found.public_id,
        cursor=found.cursor,
        runs=list(found.runs),
        totals=totals(found.runs),
        evicted=found.evicted,
        limits=_limits(history, settings),
    )


@router.get(
    "/runs/{run_id}",
    summary="One recorded run with every event kept for it, in order (replay)",
    description=(
        "Also after the order was confirmed, while the session lasts and the run is "
        "held. Another session's run, a dropped one and a malformed ID look alike: 404."
    ),
    responses={
        401: _SESSION_401,
        404: {"model": ErrorResponse, "description": "`workflow_run_not_found`."},
    },
)
async def get_run(
    run_id: str,
    history: HistoryDep,
    service: SessionServiceDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> WorkflowRunResponse:
    if _RUN_ID.fullmatch(run_id) is None:
        raise ApiError(404, "workflow_run_not_found", _RUN_NOT_FOUND)
    view = await _session(service, settings, token)
    found = history.run(view.public_id, run_id)
    if found is None:
        raise ApiError(404, "workflow_run_not_found", _RUN_NOT_FOUND)
    summary, events = found
    return WorkflowRunResponse.model_validate(
        {"source": "recorded", "run": summary, "events": events}
    )


# The live stream


class EventStreamResponse(StreamingResponse):
    """A stream whose ``on_close`` runs however it ends: finished, cancelled or never
    started (a client that leaves before the first chunk)."""

    media_type = SSE_MEDIA_TYPE

    def __init__(self, content: AsyncIterator[str], *, on_close: Callable[[], None]) -> None:
        super().__init__(content, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._on_close()


def _frame(event: str, data: str, *, event_id: str | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {data}\n\n"


class LiveStream:
    """One client's stream of its session's events.

    ``ready`` comes first (with the cursor it starts after), then a ``reset`` when the
    cursor was unknown, then every history event after the cursor as it is recorded,
    each with ``id`` = its cursor, so a reconnect with ``Last-Event-ID`` misses
    nothing still held and repeats nothing. A ``reset`` mid-stream means events it
    had not sent yet were dropped (limits): the client rebuilds from what follows.
    A comment line every ``heartbeat`` seconds, when the session is also checked
    without extending it. ``end`` comes last: ``timeout`` after ``seconds``,
    ``session_ended`` (expired or reset), ``evicted`` or ``shutdown``. The stream
    holds a cursor, never a queue, and ends at once when the client disconnects.
    """

    def __init__(
        self,
        history: WorkflowHistory,
        service: SessionService,
        sub: Subscription,
        reset: str | None,
        *,
        seconds: float,
        heartbeat: float,
    ) -> None:
        self._history = history
        self._service = service
        self._sub = sub
        self._reset = reset
        self._seconds = seconds
        self._heartbeat = heartbeat
        self.reason = "disconnected"
        self._closed = False

    def close(self) -> None:
        """Release the subscription; safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        self._history.unsubscribe(self._sub)
        self._history.metrics.incr("streams_closed", self.reason)

    async def events(self) -> AsyncIterator[str]:
        sub, history = self._sub, self._history
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._seconds
        check_at = loop.time() + self._heartbeat
        try:
            ready = WorkflowStreamReady(
                type="ready",
                source="live",
                session_id=sub.public_id,
                cursor=history.cursor_of(sub),
                stream_seconds=math.ceil(self._seconds),
                heartbeat_seconds=math.ceil(self._heartbeat),
            )
            first = f"retry: {RETRY_MILLISECONDS}\n" + _frame(
                "ready", ready.model_dump_json(), event_id=ready.cursor
            )
            if self._reset is not None:
                first += self._reset_frame(self._reset)
            yield first
            reason = "timeout"
            while True:
                sub.wake.clear()
                found = history.read(sub)
                chunks = [self._reset_frame(found.reset)] if found.reset is not None else []
                chunks += [
                    _frame(event.type, event.data, event_id=f"{sub.epoch}-{event.seq}")
                    for event in found.events
                ]
                if chunks:
                    yield "".join(chunks)
                if found.closed is not None:
                    reason = found.closed
                    break
                now = loop.time()
                if now >= deadline:
                    break
                if now >= check_at:
                    if not await self._session_active():
                        reason = "session_ended"
                        break
                    yield ": keep-alive\n\n"
                    check_at = loop.time() + self._heartbeat
                wait = min(deadline, check_at) - loop.time()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(sub.wake.wait(), timeout=max(0.0, wait))
            self.reason = reason
            end = WorkflowStreamEnd(type="end", reason=reason)  # type: ignore[arg-type]
            yield _frame("end", end.model_dump_json())
        finally:
            self.close()

    async def _session_active(self) -> bool:
        try:
            return await run_in_threadpool(self._service.is_active, self._sub.public_id)
        except Exception as exc:
            # The history is in memory; check again at the next heartbeat.
            logger.warning("Workflow stream session check failed: %s", describe_exception(exc))
            return True

    @staticmethod
    def _reset_frame(reason: str) -> str:
        reset = WorkflowStreamReset(type="reset", reason=reason)  # type: ignore[arg-type]
        return _frame("reset", reset.model_dump_json())


def _limit_error(exc: StreamLimitReached) -> ApiError:
    headers = {"Retry-After": str(LIMIT_RETRY_SECONDS)}
    if exc.scope == "session":
        return ApiError(
            429,
            "workflow_stream_limit",
            f"This session already has {STREAMS_PER_SESSION} live workflow streams open. "
            "Close one and try again.",
            headers=headers,
        )
    return ApiError(
        503,
        "workflow_stream_busy",
        "Live workflow streams are at capacity. Try again shortly.",
        headers=headers,
    )


_STREAM_DESCRIPTION = (
    "Server-Sent Events of the caller's session, live as runs record them. Each history "
    "event has `id` (its cursor), `event` (its `type`) and one JSON `data` line, the same "
    "objects as `GET /api/workflow/runs/{runId}`. Control events: `ready` first, `reset` "
    "(rebuild from what follows), `end` last (`timeout`: reconnect; `session_ended`, "
    "`evicted`, `shutdown`). Start from `after` (a cursor from `GET /api/workflow/runs`) "
    "or, on reconnect, `Last-Event-ID`, which wins; without either, every event held is "
    "sent first. A cursor from another history (a restart) gives `reset` "
    "`unknown_cursor`. Holding the stream open does not count as session activity."
)


@router.get(
    "/events",
    summary="Live workflow events of the caller's session (SSE)",
    description=_STREAM_DESCRIPTION,
    status_code=200,
    response_class=EventStreamResponse,
    response_model=None,
    responses={
        200: {
            "description": "`text/event-stream`: `ready`, history events, `reset`, `end`.",
            "content": {SSE_MEDIA_TYPE: {"schema": {"type": "string"}}},
        },
        401: _SESSION_401,
        422: {"model": ErrorResponse, "description": "`after` is not a cursor."},
        429: {
            "model": ErrorResponse,
            "description": "`workflow_stream_limit`: this session has 2 streams open; Retry-After.",
        },
        503: {
            "model": ErrorResponse,
            "description": "`workflow_stream_busy`: too many streams open; Retry-After.",
        },
    },
)
async def stream_events(
    history: HistoryDep,
    service: SessionServiceDep,
    settings: SettingsDep,
    token: SessionTokenDep,
    after: Annotated[
        str | None,
        Query(pattern=WORKFLOW_CURSOR_PATTERN, description="Send events after this cursor."),
    ] = None,
    last_event_id: Annotated[
        str | None,
        Header(description="Set by EventSource on reconnect; takes precedence over `after`."),
    ] = None,
) -> EventStreamResponse:
    view = await _session(service, settings, token)
    cursor = last_event_id or after
    try:
        sub, reset = history.subscribe(view.public_id, cursor)
    except StreamLimitReached as exc:
        raise _limit_error(exc) from None
    stream = LiveStream(
        history,
        service,
        sub,
        reset,
        seconds=float(settings.workflow_stream_seconds),
        heartbeat=HEARTBEAT_SECONDS,
    )
    return EventStreamResponse(stream.events(), on_close=stream.close)
