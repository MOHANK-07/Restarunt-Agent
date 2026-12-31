"""Bounded, session-scoped workflow history with a live event feed.

A workflow records one run with ``WorkflowHistory.begin``, which returns a
``Recorder``: steps as they start and end, each provider call
(``WorkflowBudget.observer``), the knowledge tool's retrieval, the human-in-the-loop
pause and resumption, the run's links (turn, review, order) and its outcome. An
idempotent retry that returns a stored result is a run of its own, marked with
``mark_replay`` and linked to the run it repeats; nothing is re-executed for it.

The app builds one history at startup (``app.state.workflow_history``) and serves
it read-only through ``app.api.workflow``; the session cleanup loop calls
``retain``, and a reset or replaced session is dropped with ``forget``.

Producers: every assistant turn (``app.orchestration.service``, ``assistant_turn``
runs, including replayed messages) and every order call that gets its session's
lock (``app.ordering.service``: ``order_review``, ``order_decision``,
``order_cancel`` and ``order_confirm`` runs, with the order graph's nodes, the
kitchen engine's checks and the pause for the guest). ``runs`` selects one review's
runs, or the runs of the review an order was placed from.

Nothing is synthesised: a node that did not run has no event, and a metric that
was not measured is absent or null.

**What is kept.** Typed, allowlisted events (``app.schemas.WorkflowEvent``):
fixed node names and statuses, durations, counts, error codes, provider and model
IDs, reported token counts, and short summaries the code writes (``sanitize``).
Never a prompt, message, reply, reasoning, exception text, special instruction,
price, credential, request key or another session's data.

**Isolation.** Histories are keyed by the session's public ID, which the routes
resolve from the caller's cookie. No input names a session.

**Bounds.** At most ``max_sessions`` session histories (least recently used out;
ended sessions are dropped by the cleanup loop, reset ones at once),
``runs_per_session`` runs and ``MAX_SESSION_BYTES`` of encoded events per session
(oldest finished run out),
``MAX_EVENTS_PER_RUN`` events and ``MAX_RUN_BYTES`` per run (later events are
dropped and the run is marked ``truncated``; its final event is always kept), and
finished runs are dropped ``retention`` after they ended. Live subscribers hold no
queue: each one reads the session's own events after its cursor, so a slow client
costs nothing; ``max_streams`` streams in all and ``STREAMS_PER_SESSION`` per
session.

**Cursors.** Every event has a ``seq`` (1, 2, ... per session history) and a
``cursor`` ``{epoch}-{seq}``. The epoch is random per session history, so a cursor
from before a restart or from another history is recognised as unknown and the
stream starts again from what is held (a ``reset``).

Recording never raises into a workflow and never waits on a client: failures to
record are counted and dropped.

**Export.** With an exporter (``app.observability.tracing``, off unless configured),
each run is handed to it when it finishes, with the events still held for it. The
exporter only queues them; nothing here waits for it or depends on it.
"""

import asyncio
import contextlib
import functools
import json
import logging
import re
import secrets
import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol, get_args

from pydantic import TypeAdapter, ValidationError

from app.llm.budget import CallRecord
from app.llm.types import ProviderName
from app.observability.metrics import OperationalMetrics
from app.observability.sanitize import (
    failure_code,
    safe_code,
    safe_details,
    safe_hex_id,
    safe_model,
    safe_summary,
)
from app.schemas import (
    ORDER_ID_PATTERN,
    WORKFLOW_CURSOR_PATTERN,
    WORKFLOW_INTENT_PATTERN,
    DecisionKind,
    OrderCheckDetail,
    WorkflowCorrelation,
    WorkflowEvent,
    WorkflowMetrics,
    WorkflowNode,
    WorkflowRetrieval,
    WorkflowRetrievalMetrics,
    WorkflowRunKind,
    WorkflowRunStatus,
    WorkflowRunSummary,
    WorkflowStepKind,
    WorkflowStepStatus,
    WorkflowTokens,
    WorkflowTotals,
)

logger = logging.getLogger(__name__)

MAX_EVENTS_PER_RUN = 200
MAX_RUN_BYTES = 96 * 1024
MAX_SESSION_BYTES = 256 * 1024
STREAMS_PER_SESSION = 2
MAX_INTENTS = 12
MAX_ERRORS = 16

Clock = Callable[[], datetime]
StepKind = WorkflowStepKind
StepStatus = WorkflowStepStatus

_EVENT: TypeAdapter[Any] = TypeAdapter(WorkflowEvent)
_RETRIEVAL = TypeAdapter(WorkflowRetrieval)
_CHECK_DETAILS: frozenset[str] = frozenset(get_args(OrderCheckDetail))
_NODES: frozenset[str] = frozenset(get_args(WorkflowNode))
_PROVIDERS: frozenset[str] = frozenset(get_args(ProviderName))
_RUN_KINDS: frozenset[str] = frozenset(get_args(WorkflowRunKind))
_DECISIONS: frozenset[str] = frozenset(get_args(DecisionKind))
_TOKEN_FIELDS = ("input", "output", "reasoning", "cached_input")
_CURSOR = re.compile(WORKFLOW_CURSOR_PATTERN)
_ORDER_ID = re.compile(ORDER_ID_PATTERN)
_INTENT = re.compile(WORKFLOW_INTENT_PATTERN)


def _intent(value: object) -> str | None:
    return value if isinstance(value, str) and _INTENT.fullmatch(value) else None


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 1_000_000 else None


class StreamLimitReached(Exception):
    """Too many live streams: ``scope`` is ``session`` (this visitor) or ``global``."""

    def __init__(self, scope: Literal["session", "global"]) -> None:
        super().__init__(scope)
        self.scope = scope


def parse_cursor(value: str | None) -> tuple[str, int] | None:
    if value is None or _CURSOR.fullmatch(value) is None:
        return None
    epoch, seq = value.split("-", 1)
    return epoch, int(seq)


class TraceSink(Protocol):
    """Receives each finished run (``app.observability.tracing.LangSmithExporter``).

    ``events`` are the run's held events as served (compact JSON); ``complete`` is
    false when some were not kept. Must return at once and never raise."""

    def submit(
        self, run: WorkflowRunSummary, events: tuple[str, ...], *, complete: bool
    ) -> None: ...


class Recorder(Protocol):
    """What a workflow calls. ``RunRecorder`` records; ``NullRecorder`` does nothing."""

    def step_started(self, name: str, kind: StepKind) -> None: ...

    def step_completed(
        self,
        name: str,
        kind: StepKind,
        status: StepStatus,
        duration_ms: int | None,
        detail: str = "",
        details: Mapping[str, object] | None = None,
        *,
        error: str | None = None,
    ) -> None: ...

    def provider_call(self, record: CallRecord) -> None: ...

    def retrieval(self, data: Mapping[str, Any]) -> None: ...

    def human_input(
        self,
        state: Literal["waiting", "received"],
        *,
        decision: str | None = None,
        version: int | None = None,
        pending: int | None = None,
    ) -> None: ...

    def correlate(
        self,
        *,
        turn_id: object = None,
        review_id: object = None,
        review_version: object = None,
        order_id: object = None,
    ) -> None: ...

    def describe(
        self,
        *,
        intent: str | None = None,
        intents: Iterable[str] = (),
        route: str | None = None,
        ai_unavailable: str | None = None,
    ) -> None: ...

    def mark_replay(self) -> None: ...

    def finish(
        self, status: WorkflowRunStatus, *, outcome: str | None = None, error: str | None = None
    ) -> None: ...

    @property
    def finished(self) -> bool: ...


class NullRecorder:
    """Used when no history is configured (unit tests of the workflows)."""

    finished = True

    def step_started(self, name: str, kind: StepKind) -> None:
        return None

    def step_completed(self, *args: Any, **kwargs: Any) -> None:
        return None

    def provider_call(self, record: CallRecord) -> None:
        return None

    def retrieval(self, data: Mapping[str, Any]) -> None:
        return None

    def human_input(self, *args: Any, **kwargs: Any) -> None:
        return None

    def correlate(self, **kwargs: Any) -> None:
        return None

    def describe(self, **kwargs: Any) -> None:
        return None

    def mark_replay(self) -> None:
        return None

    def finish(self, *args: Any, **kwargs: Any) -> None:
        return None


NULL_RECORDER = NullRecorder()


@dataclass(slots=True)
class _Event:
    seq: int
    run_id: str
    type: str
    data: str  # compact JSON, as served
    size: int


def notify(method: Callable[..., object], *args: object, **kwargs: object) -> None:
    """Call a recorder method from a workflow. Whatever it raises is dropped: recording
    must not change what the workflow does, whichever ``Recorder`` it was given."""
    try:
        method(*args, **kwargs)
    except Exception:
        logger.debug("Workflow recording failed")


def _guarded[**P](method: Callable[P, None]) -> Callable[P, None]:
    """A recorder method that never raises: recording must not change what a workflow
    does. A failure is counted (``events_dropped``, ``error``) and dropped."""

    @functools.wraps(method)
    def call(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            method(*args, **kwargs)
        except Exception:
            recorder = args[0]
            with contextlib.suppress(Exception):
                recorder._history.metrics.incr("events_dropped", "error")  # type: ignore[attr-defined]
            logger.debug("Workflow recording failed")

    return call


class RunRecorder:
    """One run being recorded. Every method is thread-safe and never raises."""

    def __init__(
        self,
        history: "WorkflowHistory",
        log: "_SessionLog",
        public_id: str,
        kind: WorkflowRunKind,
        trigger: str,
        started_at: datetime,
    ) -> None:
        self._history = history
        self._log = log
        self.public_id = public_id
        self.run_id = uuid.uuid4().hex
        self.kind: WorkflowRunKind = kind
        self.trigger = safe_code(trigger) or "unknown"
        self.status: WorkflowRunStatus = "running"
        self.outcome: str | None = None
        self.error: str | None = None
        self.replayed = False
        self.replay_of: str | None = None
        self.correlation: dict[str, Any] = {}
        self.intent: str | None = None
        self.intents: list[str] = []
        self.route: str | None = None
        self.ai_unavailable: str | None = None
        self.human_approval: str | None = None
        self.started_at = started_at
        self.ended_at: datetime | None = None
        self._perf_started = time.perf_counter()
        self.duration_ms: int | None = None
        self.steps = 0
        self.tool_calls = 0
        self.llm_calls = 0
        self.embedding_calls = 0
        self.provider_calls = 0
        self.fallbacks = 0
        self.tokens: dict[str, int | None] = dict.fromkeys(_TOKEN_FIELDS)
        self.providers: list[str] = []
        self.models: list[str] = []
        self.tools: list[str] = []
        self.retrieval_metrics: WorkflowRetrievalMetrics | None = None
        self.errors: list[str] = []
        self.event_count = 0
        self.event_bytes = 0
        self.truncated = False
        self.dropped = False  # evicted or its session ended: nothing more is kept
        self._finished = False

    @property
    def finished(self) -> bool:
        return self._finished

    # --- Steps ---------------------------------------------------------------------------

    @_guarded
    def step_started(self, name: str, kind: StepKind) -> None:
        if name not in _NODES:
            self._history.metrics.incr("events_dropped", "unknown_node")
            return
        self._emit("step_started", {"step": {"node": name, "kind": kind}})

    @_guarded
    def step_completed(
        self,
        name: str,
        kind: StepKind,
        status: StepStatus,
        duration_ms: int | None,
        detail: str = "",
        details: Mapping[str, object] | None = None,
        *,
        error: str | None = None,
    ) -> None:
        """A step ended. ``detail`` is the code-written summary; ``error`` the category
        of a failure when the caller knows it (otherwise it is read from ``detail``)."""
        if name not in _NODES:
            self._history.metrics.incr("events_dropped", "unknown_node")
            return
        summary = safe_summary(detail)
        if summary is None:
            self._history.metrics.incr("summaries_redacted")
            summary = ""
        with self._history.lock:
            if self._finished:
                self._history.metrics.incr("events_dropped", "after_finish")
                return
            if status not in ("skipped", "waiting"):  # only steps that did work count
                self.steps += 1
            if kind == "tool" and status != "skipped":
                self.tool_calls += 1
                self.tools.append(name)
            # A failed node usually reports the failure of its tool or model step; it only
            # adds a category when nothing more specific was seen.
            if status == "failed" and (kind != "node" or not self.errors):
                self._add_error(safe_code(error) or failure_code(detail))
        step = {
            "node": name,
            "kind": kind,
            "status": status,
            "duration_ms": None if duration_ms is None else max(0, int(duration_ms)),
            "summary": summary,
            "details": safe_details(details, _CHECK_DETAILS),
        }
        self._emit("step_completed", {"step": step})

    # --- Provider calls and retrieval ------------------------------------------------------

    @_guarded
    def provider_call(self, record: CallRecord) -> None:
        try:
            if record.provider not in _PROVIDERS:
                raise ValueError("unknown provider")
            outcome = "ok" if record.outcome == "ok" else str(record.outcome.value)
            model = safe_model(record.model)
            usage = record.usage
            tokens = {
                "input": usage.input_tokens,
                "output": usage.output_tokens,
                "reasoning": usage.reasoning_tokens,
                "cached_input": usage.cached_input_tokens,
            }
            # Only counts the provider reported; anything else stays unknown (null).
            tokens = {
                key: value if type(value) is int and value >= 0 else None
                for key, value in tokens.items()
            }
            with self._history.lock:
                if self._finished:
                    self._history.metrics.incr("events_dropped", "after_finish")
                    return
                self.provider_calls += 1
                if record.purpose == "embedding":
                    self.embedding_calls += 1
                else:
                    self.llm_calls += 1
                self.fallbacks += int(record.fallback)
                for name, value in tokens.items():
                    if value is not None:
                        self.tokens[name] = (self.tokens[name] or 0) + value
                if record.provider not in self.providers:
                    self.providers.append(record.provider)
                if model not in self.models:
                    self.models.append(model)
                if outcome != "ok":
                    self._add_error(f"provider:{outcome}")
            self._history.metrics.provider_call(record.provider, record.purpose, outcome)
            call = {
                "provider": record.provider,
                "model": model,
                "purpose": record.purpose,
                "outcome": outcome,
                "fallback": record.fallback,
                "duration_ms": max(0, int(record.duration_ms)),
                "tokens": tokens,
            }
        except Exception:
            self._history.metrics.incr("events_dropped", "provider_call")
            return
        self._emit("provider_call", {"call": call})

    @_guarded
    def retrieval(self, data: Mapping[str, Any]) -> None:
        try:
            steps = []
            for step in list(data.get("steps") or ())[:32]:
                summary = safe_summary(step.get("summary", ""))
                if summary is None:
                    self._history.metrics.incr("summaries_redacted")
                steps.append({**step, "summary": summary or ""})
            payload = {**data, "steps": steps}
            payload["problems"] = [p for p in data.get("problems") or () if safe_code(p)][:16]
            found = _RETRIEVAL.validate_python(payload)
        except (ValidationError, TypeError, AttributeError):
            self._history.metrics.incr("events_dropped", "invalid")
            return
        with self._history.lock:
            if self._finished:
                self._history.metrics.incr("events_dropped", "after_finish")
                return
            if found.method != "none":
                self.retrieval_metrics = WorkflowRetrievalMetrics(
                    method=found.method,
                    semantic=found.semantic,
                    documents=found.documents,
                    duration_ms=found.duration_ms,
                )
        self._emit("retrieval", {"retrieval": found})

    # --- Human in the loop, correlation, outcome --------------------------------------------

    @_guarded
    def human_input(
        self,
        state: Literal["waiting", "received"],
        *,
        decision: str | None = None,
        version: int | None = None,
        pending: int | None = None,
    ) -> None:
        if state not in ("waiting", "received"):
            self._history.metrics.incr("events_dropped", "invalid")
            return
        with self._history.lock:
            if self._finished:
                self._history.metrics.incr("events_dropped", "after_finish")
                return
            self.human_approval = state
        human = {
            "state": state,
            # Only the fixed decision kinds and plain counts; anything else is unknown.
            "decision": decision if decision in _DECISIONS else None,
            "review_version": _count(version),
            "pending": _count(pending),
        }
        self._emit("human_input", {"human": human})

    @_guarded
    def correlate(
        self,
        *,
        turn_id: object = None,
        review_id: object = None,
        review_version: object = None,
        order_id: object = None,
    ) -> None:
        """Link the run to what it belongs to. Invalid values are ignored."""
        with self._history.lock:
            if (found := safe_hex_id(turn_id)) is not None:
                self.correlation["turn_id"] = found
            if (found := safe_hex_id(review_id)) is not None:
                self.correlation["review_id"] = found
            if (version := _count(review_version)) is not None:  # a bool is not a version
                self.correlation["review_version"] = version
            if isinstance(order_id, str) and _ORDER_ID.fullmatch(order_id):
                self.correlation["order_id"] = order_id

    @_guarded
    def describe(
        self,
        *,
        intent: str | None = None,
        intents: Iterable[str] = (),
        route: str | None = None,
        ai_unavailable: str | None = None,
    ) -> None:
        """Classify the run. Values outside the fixed vocabularies are dropped."""
        with self._history.lock:
            self.intent = _intent(intent)
            self.intents = [found for item in intents if (found := _intent(item))][:MAX_INTENTS]
            self.route = route if route in ("action", "rules", "model") else None
            self.ai_unavailable = safe_code(ai_unavailable)

    @_guarded
    def mark_replay(self) -> None:
        """This run returned a stored result. Links it to the recorded run it repeats."""
        with self._history.lock:
            self.replayed = True
            self.replay_of = self._history.original_of(self)
            replay_of = self.replay_of
        self._emit("replay", {"replay_of": replay_of})

    @_guarded
    def finish(
        self, status: WorkflowRunStatus, *, outcome: str | None = None, error: str | None = None
    ) -> None:
        """End the run (once; later calls change nothing)."""
        with self._history.lock:
            if self._finished:
                return
            self._finished = True
            self.status = status
            self.outcome = safe_code(outcome)
            self.error = safe_code(error)
            if self.error is not None:
                self._add_error(self.error, first=True)
            self.ended_at = self._history.now()
            self.duration_ms = max(0, round((time.perf_counter() - self._perf_started) * 1000))
        self._emit("run_completed", {})
        try:
            summary = self.summary()
        except ValidationError:
            return
        self._history.metrics.run_finished(summary)
        self._history.export(self, summary)

    # --- Internals -------------------------------------------------------------------------

    def _add_error(self, code: str, *, first: bool = False) -> None:
        if code in self.errors or len(self.errors) >= MAX_ERRORS:
            return
        if first:
            self.errors.insert(0, code)
        else:
            self.errors.append(code)

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        try:
            self._history.publish(self, kind, payload)
        except Exception:
            # Recording must never change what a workflow does.
            self._history.metrics.incr("events_dropped", "error")
            logger.debug("Workflow event dropped")

    def summary(self) -> WorkflowRunSummary:
        """The run as it stands. Call with or without the history lock."""
        with self._history.lock:
            known_tokens = {name: value for name, value in self.tokens.items()}
            return WorkflowRunSummary(
                run_id=self.run_id,
                kind=self.kind,
                status=self.status,
                outcome=self.outcome,
                error=self.error,
                trigger=self.trigger,
                replayed=self.replayed,
                replay_of=self.replay_of,
                correlation=WorkflowCorrelation(**self.correlation),
                intent=self.intent,
                intents=list(self.intents),
                route=self.route,  # type: ignore[arg-type]
                ai_unavailable=self.ai_unavailable,
                human_approval=self.human_approval,  # type: ignore[arg-type]
                started_at=self.started_at,
                ended_at=self.ended_at,
                metrics=WorkflowMetrics(
                    duration_ms=self.duration_ms,
                    steps=self.steps,
                    tool_calls=self.tool_calls,
                    llm_calls=self.llm_calls,
                    embedding_calls=self.embedding_calls,
                    provider_calls=self.provider_calls,
                    fallbacks=self.fallbacks,
                    tokens=WorkflowTokens(**known_tokens),
                    providers=list(self.providers),  # type: ignore[arg-type]
                    models=list(self.models),
                    tools=list(self.tools),  # type: ignore[arg-type]
                    retrieval=self.retrieval_metrics,
                    errors=list(self.errors),
                ),
                event_count=self.event_count,
                truncated=self.truncated,
            )


@dataclass(eq=False)
class Subscription:
    """One live stream of a session's events. Holds a cursor, never a queue."""

    public_id: str
    epoch: str
    loop: asyncio.AbstractEventLoop
    cursor: int = 0
    baseline: int = 0  # evictions up to this seq happened before this stream's view began
    closed: str | None = None  # why the stream must end: session_ended, evicted, shutdown
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    active: bool = True

    def notify(self) -> None:
        """Wake the stream; safe from any thread."""
        # A closed loop means nobody is listening.
        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.wake.set)


@dataclass(frozen=True, slots=True)
class ReadResult:
    events: tuple[_Event, ...]
    reset: str | None = None  # the client must rebuild its view from the events that follow
    closed: str | None = None


@dataclass(frozen=True, slots=True)
class RunsView:
    public_id: str
    cursor: str
    runs: tuple[WorkflowRunSummary, ...]
    evicted: bool


class _SessionLog:
    __slots__ = ("bytes", "epoch", "events", "evicted", "evicted_through", "runs", "seq",
                 "subscribers")  # fmt: skip

    def __init__(self) -> None:
        self.epoch = secrets.token_hex(4)
        self.seq = 0
        self.runs: OrderedDict[str, RunRecorder] = OrderedDict()
        self.events: deque[_Event] = deque()
        self.bytes = 0
        self.evicted = False
        self.evicted_through = 0
        self.subscribers: set[Subscription] = set()


class WorkflowHistory:
    def __init__(
        self,
        *,
        clock: Clock,
        metrics: OperationalMetrics | None = None,
        max_sessions: int,
        runs_per_session: int,
        retention: timedelta,
        max_streams: int,
        max_session_bytes: int = MAX_SESSION_BYTES,
        exporter: TraceSink | None = None,
    ) -> None:
        if min(max_sessions, runs_per_session, max_streams) < 1 or retention <= timedelta(0):
            raise ValueError("history limits must be positive")
        self.now = clock
        self.metrics = metrics or OperationalMetrics()
        self.exporter = exporter
        self.max_sessions = max_sessions
        self.runs_per_session = runs_per_session
        self.retention = retention
        self.max_streams = max_streams
        self.max_session_bytes = max_session_bytes
        self.lock = threading.RLock()
        self._logs: OrderedDict[str, _SessionLog] = OrderedDict()  # least recently used first
        self._streams = 0
        self._closed = False  # after ``close``: nothing is recorded and no stream opens

    # --- Recording -------------------------------------------------------------------------

    def begin(
        self,
        public_id: str,
        kind: WorkflowRunKind,
        *,
        trigger: str,
        turn_id: str | None = None,
        review_id: str | None = None,
    ) -> Recorder:
        """Start recording a run for the session. Never raises."""
        if kind not in _RUN_KINDS or not isinstance(public_id, str) or not public_id:
            self.metrics.incr("events_dropped", "invalid")
            return NULL_RECORDER
        if self._closed:
            return NULL_RECORDER
        try:
            with self.lock:
                log, closed = self._log(public_id)
                run = RunRecorder(self, log, public_id, kind, trigger, self.now())
                log.runs[run.run_id] = run
            self._close(closed)
            run.correlate(turn_id=turn_id, review_id=review_id)
            run._emit("run_started", {})
            return run
        except Exception:
            self.metrics.incr("events_dropped", "error")
            return NULL_RECORDER

    def publish(self, run: RunRecorder, kind: str, payload: dict[str, Any]) -> None:
        with self.lock:
            log = self._logs.get(run.public_id)
            if run.dropped or log is not run._log:
                return
            terminal = kind == "run_completed"
            if not terminal and run.finished:
                self.metrics.incr("events_dropped", "after_finish")
                return
            if not terminal and run.event_count >= MAX_EVENTS_PER_RUN - 1:
                # The last slot is kept for the final event.
                run.truncated = True
                self.metrics.incr("events_dropped", "run_limit")
                return
            seq = log.seq + 1
            event: dict[str, Any] = {
                "seq": seq,
                "cursor": f"{log.epoch}-{seq}",
                "run_id": run.run_id,
                "type": kind,
                "at": self.now(),
                **payload,
            }
            if kind in ("run_started", "run_completed"):
                run.event_count += 1  # counted in the summary it carries
                try:
                    event["run"] = run.summary()
                finally:
                    run.event_count -= 1
            try:
                model = _EVENT.validate_python(event)
            except ValidationError:
                self.metrics.incr("events_dropped", "invalid")
                return
            encoded = _EVENT.dump_json(model, by_alias=True)
            if not terminal and run.event_bytes + len(encoded) > MAX_RUN_BYTES:
                run.truncated = True
                self.metrics.incr("events_dropped", "run_limit")
                return
            data = encoded.decode("utf-8")
            log.seq = seq
            stored = _Event(seq, run.run_id, kind, data, len(encoded))
            log.events.append(stored)
            log.bytes += stored.size
            run.event_count += 1
            run.event_bytes += stored.size
            self._logs.move_to_end(run.public_id)
            self._enforce(log, keep=run)
            subscribers = [sub for sub in log.subscribers if sub.active]
        for sub in subscribers:
            sub.notify()

    def export(self, run: RunRecorder, summary: WorkflowRunSummary) -> None:
        """Hand a finished run and its held events to the exporter, if there is one.
        Never raises and never waits: the exporter only queues them."""
        exporter = self.exporter
        if exporter is None:
            return
        try:
            with self.lock:
                log = self._logs.get(run.public_id)
                held = log is not None and log is run._log and not run.dropped
                events = (
                    tuple(event.data for event in log.events if event.run_id == run.run_id)
                    if held and log is not None
                    else ()
                )
            exporter.submit(summary, events, complete=held and not run.truncated)
        except Exception:
            self.metrics.incr("trace_exports", "dropped_error")
            logger.debug("Workflow run not exported")

    def original_of(self, run: RunRecorder) -> str | None:
        """The latest recorded run that ``run`` repeats: same kind and correlation, not a
        replay itself. Called with the lock held."""
        log = self._logs.get(run.public_id)
        if log is None:
            return None
        keys = [key for key in ("order_id", "review_id", "turn_id") if key in run.correlation]
        if not keys:
            return None
        for other in reversed(log.runs.values()):
            if other is run or other.replayed or other.kind != run.kind:
                continue
            if all(other.correlation.get(key) == run.correlation[key] for key in keys[:1]):
                return other.run_id
        return None

    # --- Reading ---------------------------------------------------------------------------

    def runs(
        self,
        public_id: str,
        *,
        turn_id: str | None = None,
        review_id: str | None = None,
        order_id: str | None = None,
    ) -> RunsView:
        """The session's runs held, oldest first. ``review_id`` keeps the runs of one
        review (its review, decisions, cancellation and confirmation); ``order_id``
        keeps the runs of the review the order was placed from, found through the
        runs that placed or replayed it. The filters combine."""
        with self.lock:
            log, closed = self._log(public_id)
            held = list(log.runs.values())
            reviews: set[str] | None = None
            if order_id is not None:
                reviews = {
                    run.correlation["review_id"]
                    for run in held
                    if run.correlation.get("order_id") == order_id
                    and "review_id" in run.correlation
                }
            found = [
                run.summary()
                for run in held
                if (turn_id is None or run.correlation.get("turn_id") == turn_id)
                and (review_id is None or run.correlation.get("review_id") == review_id)
                and (reviews is None or run.correlation.get("review_id") in reviews)
            ]
            view = RunsView(public_id, f"{log.epoch}-{log.seq}", tuple(found), log.evicted)
        self._close(closed)
        return view

    def run(
        self, public_id: str, run_id: str
    ) -> tuple[WorkflowRunSummary, list[dict[str, Any]]] | None:
        """One of the session's runs with its kept events, in order; None if not held."""
        with self.lock:
            log = self._logs.get(public_id)
            run = log.runs.get(run_id) if log is not None else None
            if log is None or run is None:
                return None
            events = [event.data for event in log.events if event.run_id == run_id]
            summary = run.summary()
        return summary, [json.loads(data) for data in events]

    # --- Live streams ----------------------------------------------------------------------

    def subscribe(self, public_id: str, after: str | None) -> tuple[Subscription, str | None]:
        """A live stream of the session's events after ``after`` (a cursor), on this loop.

        Returns the subscription and a reset reason when ``after`` is not a cursor of
        this history (the stream then starts from the first event held). Raises
        ``StreamLimitReached``.
        """
        loop = asyncio.get_running_loop()
        with self.lock:
            if self._closed or self._streams >= self.max_streams:
                raise StreamLimitReached("global")
            existing = self._logs.get(public_id)
            if existing is not None and len(existing.subscribers) >= STREAMS_PER_SESSION:
                raise StreamLimitReached("session")
            log, closed = self._log(public_id)
            sub = Subscription(public_id, log.epoch, loop, baseline=log.evicted_through)
            reset = None
            if after is not None:
                cursor = parse_cursor(after)
                if cursor is not None and cursor[0] == log.epoch and cursor[1] <= log.seq:
                    # A client at ``N`` has seen events up to N; one at 0 has seen none, so
                    # runs dropped before it connected are no gap in its view.
                    sub.cursor = cursor[1]
                    sub.baseline = log.evicted_through if cursor[1] == 0 else 0
                else:
                    reset = "unknown_cursor"
            log.subscribers.add(sub)
            self._streams += 1
        self._close(closed)
        self.metrics.incr("streams_opened")
        return sub, reset

    def unsubscribe(self, sub: Subscription) -> None:
        with self.lock:
            if not sub.active:
                return
            sub.active = False
            self._streams -= 1
            log = self._logs.get(sub.public_id)
            if log is not None:
                log.subscribers.discard(sub)

    def read(self, sub: Subscription) -> ReadResult:
        """The session's events after the stream's cursor, which moves past them."""
        with self.lock:
            if sub.closed is not None:
                return ReadResult((), closed=sub.closed)
            log = self._logs.get(sub.public_id)
            if log is None or sub not in log.subscribers or log.epoch != sub.epoch:
                sub.closed = sub.closed or "session_ended"
                return ReadResult((), closed=sub.closed)
            reset = None
            if log.evicted_through > max(sub.cursor, sub.baseline):
                # Events this stream had not read yet were dropped: start its view again.
                reset = "evicted"
                sub.cursor, sub.baseline = 0, log.evicted_through
            found: list[_Event] = []
            for event in reversed(log.events):
                if event.seq <= sub.cursor:
                    break
                found.append(event)
            found.reverse()
            if found:
                sub.cursor = found[-1].seq
            return ReadResult(tuple(found), reset=reset)

    def cursor_of(self, sub: Subscription) -> str:
        return f"{sub.epoch}-{sub.cursor}"

    # --- Housekeeping ----------------------------------------------------------------------

    def retain(self, active_public_ids: Collection[str]) -> int:
        """Drop the histories of ended sessions and runs past the retention. Returns runs
        dropped. Streams of ended sessions are told to end."""
        active = set(active_public_ids)
        cutoff = self.now() - self.retention
        dropped = 0
        closed: list[Subscription] = []
        with self.lock:
            for public_id, log in list(self._logs.items()):
                if public_id not in active:
                    dropped += len(log.runs)
                    closed += self._forget(public_id, "session_ended")
                    continue
                for run in list(log.runs.values()):
                    if run.finished and run.ended_at is not None and run.ended_at <= cutoff:
                        self._drop(log, run, "expired")
                        dropped += 1
                if not log.runs and not log.subscribers:
                    del self._logs[public_id]
        self._close(closed)
        return dropped

    def forget(self, public_id: str) -> int:
        """Drop a session's history now (it was reset or replaced). Returns runs dropped;
        its streams are told to end."""
        with self.lock:
            log = self._logs.get(public_id)
            if log is None:
                return 0
            dropped = len(log.runs)
            closed = self._forget(public_id, "session_ended")
        self._close(closed)
        return dropped

    def close(self) -> None:
        """Shutdown: every stream ends and nothing more is kept."""
        with self.lock:
            self._closed = True
            closed = [sub for public_id in list(self._logs) for sub in
                      self._forget(public_id, "shutdown")]  # fmt: skip
        self._close(closed)

    def stats(self) -> dict[str, int]:
        """Sizes for operations and tests; no content."""
        with self.lock:
            return {
                "sessions": len(self._logs),
                "runs": sum(len(log.runs) for log in self._logs.values()),
                "events": sum(len(log.events) for log in self._logs.values()),
                "bytes": sum(log.bytes for log in self._logs.values()),
                "streams": self._streams,
            }

    # --- Internals (lock held) -------------------------------------------------------------

    def _log(self, public_id: str) -> tuple[_SessionLog, list[Subscription]]:
        """The session's history, created if needed; the least recently used beyond the
        limit is forgotten. Returns it and the streams to close (outside the lock)."""
        log = self._logs.get(public_id)
        closed: list[Subscription] = []
        if log is None:
            log = self._logs[public_id] = _SessionLog()
            while len(self._logs) > self.max_sessions:
                oldest = next(iter(self._logs))
                closed += self._forget(oldest, "evicted")
                self.metrics.incr("history_evictions", "session")
        self._logs.move_to_end(public_id)
        return log, closed

    def _forget(self, public_id: str, reason: str) -> list[Subscription]:
        log = self._logs.pop(public_id)
        for run in log.runs.values():
            run.dropped = True
        subscribers = list(log.subscribers)
        for sub in subscribers:
            sub.closed = reason
        return subscribers

    def _enforce(self, log: _SessionLog, *, keep: RunRecorder) -> None:
        while log.bytes > self.max_session_bytes or len(log.runs) > self.runs_per_session:
            candidates = [run for run in log.runs.values() if run is not keep]
            victim = next((run for run in candidates if run.finished), None)
            victim = victim or next(iter(candidates), None)
            if victim is None:
                return
            self._drop(log, victim, "limit")
            log.evicted = True

    def _drop(self, log: _SessionLog, run: RunRecorder, reason: str) -> None:
        del log.runs[run.run_id]
        run.dropped = True
        kept: deque[_Event] = deque()
        for event in log.events:
            if event.run_id == run.run_id:
                log.bytes -= event.size
                log.evicted_through = max(log.evicted_through, event.seq)
            else:
                kept.append(event)
        log.events = kept
        self.metrics.incr("history_evictions", reason)

    @staticmethod
    def _close(subscribers: list[Subscription]) -> None:
        for sub in subscribers:
            sub.notify()


def totals(runs: Iterable[WorkflowRunSummary]) -> WorkflowTotals:
    """Sums over ``runs``; a token count stays null if no run reported it."""
    count = tool_calls = llm_calls = embedding_calls = provider_calls = fallbacks = 0
    tokens: dict[str, int | None] = dict.fromkeys(_TOKEN_FIELDS)
    errors: dict[str, int] = {}
    for run in runs:
        count += 1
        metrics = run.metrics
        tool_calls += metrics.tool_calls
        llm_calls += metrics.llm_calls
        embedding_calls += metrics.embedding_calls
        provider_calls += metrics.provider_calls
        fallbacks += metrics.fallbacks
        for name in _TOKEN_FIELDS:
            value = getattr(metrics.tokens, name)
            if value is not None:
                tokens[name] = (tokens[name] or 0) + value
        for error in metrics.errors:
            errors[error] = errors.get(error, 0) + 1
    return WorkflowTotals(
        runs=count,
        tool_calls=tool_calls,
        llm_calls=llm_calls,
        embedding_calls=embedding_calls,
        provider_calls=provider_calls,
        fallbacks=fallbacks,
        tokens=WorkflowTokens(**tokens),
        errors=errors,
    )


def run_status_of_turn(status: str) -> WorkflowRunStatus:
    """The run status for an assistant turn status (``TurnResult.status``)."""
    return {
        "completed": "completed",
        "partial": "completed",
        "not_supported": "completed",
        "needs_clarification": "waiting_for_customer",
        "rejected": "rejected",
    }.get(status, "failed")  # type: ignore[return-value]
