"""Optional LangSmith export of finished workflow runs, sanitized (spec section 22).

**Off by default.** Nothing is exported and no LangSmith client exists unless
``BARATIE_LANGSMITH_TRACING=true`` and ``LANGSMITH_API_KEY`` is set; a key alone does
nothing. LangGraph's automatic tracing stays off either way: the assistant and order
workflows run inside ``tracing_context(enabled=False)`` whatever ``LANGSMITH_TRACING``
or ``LANGCHAIN_TRACING_V2`` say, because it would send the graph state (customer
messages, notes, model output).

**What is sent.** When a run of the workflow history (``app.observability.history``)
ends, its summary and recorded events are rebuilt into one LangSmith trace: the run
(the root), its nodes, tools, model steps and order checks with their recorded times
and statuses, each provider call (an ``llm`` or ``embedding`` run with the provider,
the model, the outcome, the fallback flag and the reported token counts), the knowledge
retrieval (method, grade, counts, stage durations) and the human-in-the-loop pause or
resumption. Every field is built from explicit allowlists: fixed vocabularies, counts,
durations and booleans. A code or model ID outside them is sent as ``other``. Never
sent: customer text, prompts, replies, reasoning, the history's step summaries, notes,
prices, exception text, credentials, the session token or public ID, turn, review,
order or run IDs, or graph state. Trace and run IDs are new random UUIDs, so a trace
cannot be joined to a session; the pause and the resumption of a review are separate,
unlinked traces.

**Bounds and failure.** ``submit`` appends to a queue of at most ``MAX_QUEUED_RUNS``
runs (beyond it a run is dropped and counted) and never waits on the network. One
daemon thread builds the traces and sends up to ``MAX_RUNS_PER_BATCH`` of them per
request through the SDK (``Client.batch_ingest_runs``, without the SDK's own queue or
thread), with short timeouts and no redirects. A failed batch is dropped, not resent,
and the next one waits (``BACKOFF_SECONDS``). At shutdown ``close`` sends what is queued
for up to ``SHUTDOWN_SECONDS`` and drops the rest. Outcomes are counted in the
operational metrics (``trace_exports``); the history and the metrics never depend on
the export. While the exporter runs, the SDK's own log messages (which can hold URLs
and part of the key) are withheld; the exporter logs error class names and counts.

The SDK client is built from these settings only. Its endpoint, key, workspace,
project, sampling, tracing mode, hiding options and runtime metadata are explicit, so
ambient ``LANGSMITH_*`` variables and the SDK's CLI profile file cannot redirect or
change the export.
"""

import logging
import os
import re
import threading
import time
import weakref
from collections import deque
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, get_args
from urllib.parse import urlsplit

import requests
from langsmith import Client
from langsmith import schemas as ls_schemas
from langsmith.uuid import uuid7_from_datetime
from pydantic import SecretStr, TypeAdapter, ValidationError
from urllib3.util.retry import Retry

from app.config import DEFAULT_LANGSMITH_ENDPOINT, DEFAULT_LANGSMITH_PROJECT, Settings
from app.llm.errors import ErrorKind, UnavailableReason, UsageLimit
from app.observability.metrics import OperationalMetrics
from app.orchestration.state import Action, Intent, TurnStatus
from app.ordering.errors import OrderError
from app.redaction import describe_exception
from app.schemas import DecisionKind, WorkflowEvent, WorkflowRunSummary

logger = logging.getLogger(__name__)

MAX_QUEUED_RUNS = 32
MAX_RUNS_PER_BATCH = 8
MAX_RUNS_PER_TRACE = 96  # the root and 95 child runs; a run cut there is marked incomplete
MAX_EVENTS_PER_TRACE = 256  # the history keeps at most 200 per run
CONNECT_TIMEOUT_MS = 3_000
READ_TIMEOUT_MS = 5_000
# Seconds before the next batch after 1, 2, 3 and 4 or more failures in a row.
BACKOFF_SECONDS = (5.0, 30.0, 120.0, 300.0)
SHUTDOWN_SECONDS = 2.0
OTHER = "other"
SDK_LOGGER = "langsmith.client"

_EVENT: TypeAdapter[Any] = TypeAdapter(WorkflowEvent)
_STAMP = "%Y%m%dT%H%M%S%fZ"
_CLASS_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

# --- Vocabularies --------------------------------------------------------------------------


def _action_types() -> frozenset[str]:
    union = get_args(Action)[0]
    return frozenset(
        value
        for model in get_args(union)
        for value in get_args(model.model_fields["type"].annotation)
    )


def _order_codes() -> frozenset[str]:
    found: set[str] = set()
    pending: list[type] = [OrderError]
    while pending:
        cls = pending.pop()
        code = getattr(cls, "code", None)
        if isinstance(code, str):
            found.add(code)
        pending.extend(cls.__subclasses__())
    return frozenset(found)


_DECISIONS = frozenset(get_args(DecisionKind))
_LIMITS = frozenset(get_args(UsageLimit))
_ERROR_KINDS = frozenset(kind.value for kind in ErrorKind)
_TRIGGERS = frozenset(
    {"message", "review", "confirm", "cancel"}
    | {f"decision:{kind}" for kind in _DECISIONS}
    | {f"action:{kind}" for kind in _action_types()}
)
# app.ordering.service.WorkflowResult.outcome
_ORDER_OUTCOMES = {
    "started", "replayed", "current", "applied", "changed", "failed", "confirmed", "cancelled",
    "editing",
}  # fmt: skip
# Assistant turns (app.orchestration.service), their steps (graph, sanitize) and order
# calls (app.ordering.service and graph).
_FIXED_CODES = {
    "timeout", "recursion_limit", "no_reply", "cancelled", "session_ended", "internal_error",
    "tool_error", "invalid_input", "invalid_output", "step_failed", "kitchen_unavailable",
    "order_empty", "table_required", "order_needs_edit", "order_key_conflict", "order_failed",
    "order_unavailable", "review_changed",
}  # fmt: skip
# How semantic search went (app.rag.retrieval); other reasons are sent as ``other``.
_SEMANTIC = frozenset({
    "used", "cache", "not_needed", "not_used", "off", "disabled", "not_configured",
    "index_stale", "unavailable", "timeout", "failed", "cooling_down",
})  # fmt: skip
_OUTCOMES = frozenset(_ORDER_OUTCOMES | set(get_args(TurnStatus)))
_CODES = frozenset(
    _FIXED_CODES
    | _order_codes()
    | {f"budget_{limit}" for limit in _LIMITS}
    | {f"limit:{limit}" for limit in _LIMITS}
    | {f"provider:{kind}" for kind in _ERROR_KINDS}
    | {f"ai_unavailable:{reason}" for reason in (*get_args(UnavailableReason), "not_ready")}
)
_INTENTS = frozenset(intent.value for intent in Intent)
_RUN_TYPES = {"node": "chain", "tool": "tool", "model": "chain", "check": "chain"}


def _pick(value: str | None, allowed: Collection[str]) -> str | None:
    if value is None:
        return None
    return value if value in allowed else OTHER


def _model(value: str, families: frozenset[str]) -> str:
    """A configured model ID, or a dated or versioned release of one; otherwise ``other``.
    The history has already checked the ID's shape (``sanitize.safe_model``)."""
    if value == "unknown" or value in families:
        return value
    if any(value.startswith((f"{family}-", f"{family}.", f"{family}@")) for family in families):
        return value
    return OTHER


def _compact(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# --- One trace -----------------------------------------------------------------------------


class _Trace:
    """The run dictionaries of one trace, root first, for ``Client.batch_ingest_runs``."""

    def __init__(self, project: str, max_runs: int) -> None:
        self.project = project
        self.max_runs = max_runs
        self.runs: list[dict[str, Any]] = []
        self.capped = False

    def add(
        self,
        parent: dict[str, Any] | None,
        name: str,
        run_type: str,
        start: datetime,
        end: datetime,
        *,
        inputs: Mapping[str, Any] | None = None,
        outputs: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        if parent is not None and len(self.runs) >= self.max_runs:
            self.capped = True
            return None
        start = _utc(start)
        if parent is not None:
            start = max(start, parent["start_time"])
        run_id = uuid7_from_datetime(start)
        stamp = f"{start.strftime(_STAMP)}{run_id}"
        run: dict[str, Any] = {
            "id": str(run_id),
            "trace_id": str(run_id) if parent is None else parent["trace_id"],
            "dotted_order": stamp if parent is None else f"{parent['dotted_order']}.{stamp}",
            "name": name,
            "run_type": run_type,
            "session_name": self.project,
            "start_time": start,
            "end_time": max(_utc(end), start),
            "inputs": dict(inputs or {}),
            "outputs": dict(outputs or {}),
            "extra": {"metadata": dict(metadata or {})},
        }
        if parent is not None:
            run["parent_run_id"] = parent["id"]
        if error is not None:
            run["error"] = error
        self.runs.append(run)
        return run


def _tokens(tokens: Any) -> dict[str, int]:
    return _compact(
        {
            "input": tokens.input,
            "output": tokens.output,
            "reasoning": tokens.reasoning,
            "cached_input": tokens.cached_input,
        }
    )


def _usage(tokens: Any) -> dict[str, Any] | None:
    """Reported counts in LangSmith's ``usage_metadata`` form; None if none was reported."""
    usage: dict[str, Any] = _compact({"input_tokens": tokens.input, "output_tokens": tokens.output})
    if tokens.input is not None and tokens.output is not None:
        usage["total_tokens"] = tokens.input + tokens.output
    if tokens.cached_input is not None:
        usage["input_token_details"] = {"cache_read": tokens.cached_input}
    if tokens.reasoning is not None:
        usage["output_token_details"] = {"reasoning": tokens.reasoning}
    return usage or None


def _root_metadata(run: WorkflowRunSummary, families: frozenset[str]) -> dict[str, Any]:
    metrics = run.metrics
    retrieval = metrics.retrieval
    return _compact(
        {
            "app": "baratie",
            "workflow": run.kind,
            "status": run.status,
            "trigger": _pick(run.trigger, _TRIGGERS),
            "outcome": _pick(run.outcome, _OUTCOMES),
            "error": _pick(run.error, _CODES),
            "replayed": run.replayed,
            "route": run.route,
            "intent": _pick(run.intent, _INTENTS),
            "intents": [_pick(item, _INTENTS) for item in run.intents[:12]],
            "ai_unavailable": _pick(run.ai_unavailable, _LIMITS),
            "human_approval": run.human_approval,
            "duration_ms": metrics.duration_ms,
            "steps": metrics.steps,
            "tool_calls": metrics.tool_calls,
            "llm_calls": metrics.llm_calls,
            "embedding_calls": metrics.embedding_calls,
            "provider_calls": metrics.provider_calls,
            "fallbacks": metrics.fallbacks,
            "tokens": _tokens(metrics.tokens),
            "providers": list(metrics.providers[:4]),
            "models": [_model(model, families) for model in metrics.models[:8]],
            "tools": list(metrics.tools[:32]),
            "errors": [_pick(code, _CODES) for code in metrics.errors[:16]],
            "retrieval": None
            if retrieval is None
            else {
                "method": retrieval.method,
                "semantic": _pick(retrieval.semantic, _SEMANTIC),
                "documents": retrieval.documents,
                "duration_ms": retrieval.duration_ms,
            },
        }
    )


def build_trace(
    run: WorkflowRunSummary,
    events: Iterable[str],
    *,
    project: str,
    models: Collection[str],
    complete: bool = True,
    max_runs: int = MAX_RUNS_PER_TRACE,
) -> list[dict[str, Any]]:
    """The LangSmith runs for one finished workflow run, from its summary and held events.

    Pure: no I/O. Only allowlisted fields are copied (see the module docstring)."""
    families = frozenset(models)
    trace = _Trace(project, max_runs)
    started = _utc(run.started_at)
    ended = _utc(run.ended_at or run.started_at)
    status = run.status
    error = _pick(run.error, _CODES)
    root = trace.add(
        None,
        run.kind,
        "chain",
        started,
        ended,
        inputs=_compact({"workflow": run.kind, "trigger": _pick(run.trigger, _TRIGGERS)}),
        outputs=_compact(
            {"status": status, "outcome": _pick(run.outcome, _OUTCOMES), "error": error}
        ),
        metadata=_root_metadata(run, families),
        error=(error or "failed") if status == "failed" else None,
    )
    assert root is not None
    root["tags"] = ["baratie", run.kind]
    # Steps begun and not ended yet, by (node, kind), oldest first.
    open_steps: dict[tuple[str, str], deque[dict[str, Any]]] = {}
    invalid = 0

    def opened(kinds: Collection[str]) -> list[tuple[str, dict[str, Any]]]:
        return [
            (node, step)
            for (node, kind), steps in open_steps.items()
            if kind in kinds
            for step in steps
        ]

    def parent_of_step(node: str, kind: str) -> dict[str, Any]:
        if kind == "node":
            return root
        nodes = opened(("node",))
        same = [step for name, step in nodes if name == node]
        if same:
            return same[-1]
        return nodes[0][1] if len(nodes) == 1 else root

    def parent_of_call() -> dict[str, Any]:
        work = opened(("tool", "model"))
        if len(work) == 1:
            return work[0][1]
        nodes = opened(("node",))
        return nodes[0][1] if not work and len(nodes) == 1 else root

    for data in list(events)[:MAX_EVENTS_PER_TRACE]:
        try:
            event = _EVENT.validate_json(data)
        except ValidationError:
            invalid += 1
            continue
        at = _utc(event.at)
        if event.type == "step_started":
            node, kind = event.step.node, event.step.kind
            parent = parent_of_step(node, kind)
            begun = trace.add(parent, node, _RUN_TYPES[kind], at, at, metadata={"kind": kind})
            if begun is not None:
                open_steps.setdefault((node, kind), deque()).append(begun)
        elif event.type == "step_completed":
            step = event.step
            waiting = open_steps.get((step.node, step.kind))
            done = waiting.popleft() if waiting else None
            if done is None:  # its start was not kept: it began ``duration_ms`` earlier
                begun_at = at - timedelta(milliseconds=step.duration_ms or 0)
                done = trace.add(
                    parent_of_step(step.node, step.kind),
                    step.node,
                    _RUN_TYPES[step.kind],
                    begun_at,
                    at,
                    metadata={"kind": step.kind},
                )
            if done is None:
                continue
            done["end_time"] = max(at, done["start_time"])
            done["outputs"] = _compact({"status": step.status, "details": step.details})
            done["extra"]["metadata"] = _compact(
                {"kind": step.kind, "status": step.status, "duration_ms": step.duration_ms}
            )
            if step.status == "failed":
                done["error"] = "step_failed"
        elif event.type == "provider_call":
            call = event.call
            kind = call.outcome if call.outcome in _ERROR_KINDS else OTHER
            outcome = "ok" if call.outcome == "ok" else kind
            usage = _usage(call.tokens)
            trace.add(
                parent_of_call(),
                call.provider,
                "llm" if call.purpose == "generation" else "embedding",
                at - timedelta(milliseconds=call.duration_ms),
                at,
                outputs={"usage_metadata": usage} if usage else None,
                metadata=_compact(
                    {
                        "ls_provider": call.provider,
                        "ls_model_name": _model(call.model, families),
                        "purpose": call.purpose,
                        "outcome": outcome,
                        "fallback": call.fallback,
                        "duration_ms": call.duration_ms,
                        "tokens": _tokens(call.tokens),
                    }
                ),
                error=None if outcome == "ok" else f"provider:{outcome}",
            )
        elif event.type == "retrieval":
            found = event.retrieval
            knowledge = open_steps.get(("knowledge", "tool")) or open_steps.get(
                ("knowledge", "node")
            )
            trace.add(
                knowledge[-1] if knowledge else root,
                "retrieval",
                "retriever",
                at - timedelta(milliseconds=found.duration_ms),
                at,
                inputs={"decision": found.decision},
                outputs={
                    "method": found.method,
                    "semantic": _pick(found.semantic, _SEMANTIC),
                    "grade": found.grade,
                    "answer": found.answer,
                    "generation": found.generation,
                    "document_count": found.documents,
                    "citation_count": found.citations,
                    "cycles": found.cycles,
                    "corrected": found.corrected,
                    "problem_count": len(found.problems),
                },
                metadata={
                    "duration_ms": found.duration_ms,
                    "stages": [
                        {
                            "name": stage.name,
                            "status": stage.status,
                            "duration_ms": stage.duration_ms,
                            "cycle": stage.cycle,
                        }
                        for stage in found.steps
                    ],
                },
            )
        elif event.type == "human_input":
            human = event.human
            trace.add(
                root,
                "human_approval",
                "chain",
                at,
                at,
                outputs=_compact(
                    {
                        "state": human.state,
                        "decision": human.decision,
                        "review_version": human.review_version,
                        "pending": human.pending,
                    }
                ),
            )
    # Steps whose end was not kept end with the run.
    for steps in open_steps.values():
        for step in steps:
            step["end_time"] = max(ended, step["start_time"])
            step["outputs"] = {"status": "not_recorded"}
    root["extra"]["metadata"]["complete"] = complete and not trace.capped and invalid == 0
    return trace.runs


# --- The exporter --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Pending:
    run: WorkflowRunSummary
    events: tuple[str, ...]
    complete: bool


class _WithheldSdkLog(logging.Filter):
    """The SDK logs failed requests with their URL and part of the API key: while the
    exporter runs, its warnings are dropped and anything worse loses its text."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.ERROR:
            return False
        record.msg = "LangSmith SDK error (details withheld)"
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True


def new_session() -> requests.Session:
    """The HTTP session for the SDK client. No redirects: the SDK's ``x-api-key`` header
    would follow one to another host."""
    session = requests.Session()
    session.max_redirects = 0
    return session


class LangSmithExporter:
    """Queues finished runs and sends them, sanitized, from one daemon thread."""

    def __init__(
        self,
        *,
        api_key: SecretStr,
        endpoint: str,
        project: str,
        models: Collection[str],
        metrics: OperationalMetrics,
        session: requests.Session | None = None,
        max_queued: int = MAX_QUEUED_RUNS,
        batch_size: int = MAX_RUNS_PER_BATCH,
        max_runs_per_trace: int = MAX_RUNS_PER_TRACE,
        backoff: Sequence[float] | None = None,  # BACKOFF_SECONDS
    ) -> None:
        backoff = BACKOFF_SECONDS if backoff is None else tuple(backoff)
        if min(max_queued, batch_size, max_runs_per_trace) < 1 or not backoff:
            raise ValueError("export limits must be positive")
        self.endpoint = endpoint.rstrip("/")
        self.project = project
        self.metrics = metrics
        self._models = frozenset(models)
        self._max_queued = max_queued
        self._batch_size = batch_size
        self._max_runs = max_runs_per_trace
        self._backoff = tuple(backoff)
        self._pending: deque[_Pending] = deque()
        self._cond = threading.Condition()
        self._closing = False
        self._deadline = 0.0
        self._failures = 0
        self._sdk_error: str | None = None
        self._client = self._new_client(api_key.get_secret_value(), session or new_session())
        self._log_filter = _WithheldSdkLog()
        logging.getLogger(SDK_LOGGER).addFilter(self._log_filter)
        self._thread = threading.Thread(target=self._work, name="langsmith-export", daemon=True)
        try:
            self._thread.start()
        except BaseException:
            self._stop_client()  # no worker: close the client and take the filter off here
            raise

    def _new_client(self, api_key: str, session: requests.Session) -> Client:
        return Client(
            # This endpoint and key only: no environment fallback and no extra replicas.
            api_urls={self.endpoint: api_key},
            api_key=api_key,
            workspace_id="",  # not LANGSMITH_WORKSPACE_ID
            profile_config_path=os.devnull,  # never the CLI profile file
            session=session,
            # No SDK queue or thread: this exporter's worker sends, synchronously.
            auto_batch_tracing=False,
            info=ls_schemas.LangSmithInfo(),  # no /info request
            timeout_ms=(CONNECT_TIMEOUT_MS, READ_TIMEOUT_MS),
            retry_config=Retry(total=0, redirect=0, raise_on_redirect=False, raise_on_status=False),
            tracing_mode="langsmith",
            tracing_sampling_rate=1.0,
            # The payload is built here; no runtime or LANGSMITH_* / LANGCHAIN_* metadata is
            # added, and LANGSMITH_HIDE_* cannot change it.
            omit_traced_runtime_info=True,
            hide_inputs=False,
            hide_outputs=False,
            hide_metadata=False,
            disable_prompt_cache=True,
            tracing_error_callback=self._sdk_failed,
        )

    # --- Called by the workflow history (any thread) -------------------------------------

    def submit(self, run: WorkflowRunSummary, events: tuple[str, ...], *, complete: bool) -> None:
        """Queue one finished run. Returns at once; never raises."""
        try:
            with self._cond:
                if self._closing:
                    dropped: str | None = "dropped_closed"
                elif len(self._pending) >= self._max_queued:
                    dropped = "dropped_queue_full"
                else:
                    self._pending.append(_Pending(run, tuple(events), complete))
                    self._cond.notify()
                    dropped = None
            if dropped is not None:
                self.metrics.incr("trace_exports", dropped)
        except Exception:
            logger.debug("Workflow run not queued for export")

    def close(self, timeout: float = SHUTDOWN_SECONDS) -> bool:
        """Send what is queued for up to ``timeout`` seconds, then drop the rest. Returns
        whether the worker stopped in time (it is a daemon thread either way)."""
        with self._cond:
            if not self._closing:
                self._closing = True
                self._deadline = time.monotonic() + timeout
            self._cond.notify_all()
        self._thread.join(timeout)
        with self._cond:
            left = len(self._pending)
            self._pending.clear()
        if left:
            self.metrics.incr("trace_exports", "dropped_shutdown", left)
        stopped = not self._thread.is_alive()
        if not stopped:
            logger.warning("LangSmith export still sending at shutdown; stopped waiting for it")
        return stopped

    @property
    def queued(self) -> int:
        with self._cond:
            return len(self._pending)

    # --- The worker ----------------------------------------------------------------------

    def _work(self) -> None:
        try:
            while (batch := self._next_batch()) is not None:
                try:
                    self._send(batch)
                except Exception as exc:  # never ends the worker
                    logger.debug("LangSmith export batch failed: %s", describe_exception(exc))
                if self._failures:
                    self._pause()
        finally:
            self._stop_client()

    def _next_batch(self) -> list[_Pending] | None:
        with self._cond:
            while not self._pending and not self._closing:
                self._cond.wait()
            if not self._pending:
                return None
            if self._closing and (self._failures or time.monotonic() >= self._deadline):
                left = len(self._pending)
                self._pending.clear()
                self.metrics.incr("trace_exports", "dropped_shutdown", left)
                return None
            count = min(self._batch_size, len(self._pending))
            return [self._pending.popleft() for _ in range(count)]

    def _pause(self) -> None:
        delay = self._backoff[min(self._failures, len(self._backoff)) - 1]
        with self._cond:
            self._cond.wait_for(lambda: self._closing, timeout=delay)

    def _send(self, batch: list[_Pending]) -> None:
        runs: list[dict[str, Any]] = []
        traces = 0
        for item in batch:
            try:
                runs += build_trace(
                    item.run,
                    item.events,
                    project=self.project,
                    models=self._models,
                    complete=item.complete,
                    max_runs=self._max_runs,
                )
                traces += 1
            except Exception:
                self.metrics.incr("trace_exports", "dropped_invalid")
        if not runs:
            return
        self._sdk_error = None
        try:
            self._client.batch_ingest_runs(create=runs)
            error = self._sdk_error
        except Exception as exc:
            error = _class_name(exc)
        if error is None:
            self.metrics.incr("trace_exports", "sent", traces)
            if self._failures:
                logger.info("LangSmith export recovered after %d failed batch(es)", self._failures)
            self._failures = 0
            return
        self._failures += 1
        self.metrics.incr("trace_exports", "failed", traces)
        if self._failures == 1:  # once per outage
            logger.warning(
                "LangSmith export failed (%s): %d trace(s) dropped; later batches back off",
                error,
                traces,
            )

    def _sdk_failed(self, exc: Exception) -> None:
        """The SDK's error callback: it logs and swallows failed requests."""
        self._sdk_error = _class_name(exc)

    def _stop_client(self) -> None:
        """Close the SDK client and run its pending finalizers while the log filter is
        still on, then take the filter off.

        ``Client`` registers ``weakref.finalize(client, close_session, session)`` and
        ``Client.close`` closes the session without running or detaching it. The client
        sits in reference cycles (its own cached methods, this exporter's error callback),
        so only a later garbage collection would run that finalizer, at no particular
        time, after the filter is gone: it would log through ``langsmith.client`` then
        (and again at interpreter exit). Run here, it closes the closed session again,
        which changes nothing, and the SDK's record is withheld like any other."""
        client = self._client
        try:
            client.close(timeout=0)
        except Exception:
            logger.debug("LangSmith client not closed cleanly")
        for finalizer in _pending_finalizers(client):
            try:
                finalizer()
            except Exception:
                logger.debug("LangSmith client finalizer failed")
        logging.getLogger(SDK_LOGGER).removeFilter(self._log_filter)


def _pending_finalizers(obj: object) -> list[weakref.finalize]:
    """The ``weakref.finalize`` objects still pending for ``obj``. Each is the callback
    of a weak reference to ``obj`` (how ``weakref.finalize`` registers itself)."""
    found: list[weakref.finalize] = []
    for ref in weakref.getweakrefs(obj):
        callback = ref.__callback__
        if isinstance(callback, weakref.finalize) and callback.alive:
            found.append(callback)
    return found


def _class_name(exc: BaseException) -> str:
    name = type(exc).__name__
    return name if _CLASS_NAME.fullmatch(name) else "Exception"


def build_trace_exporter(
    settings: Settings, metrics: OperationalMetrics
) -> LangSmithExporter | None:
    """The exporter, when ``BARATIE_LANGSMITH_TRACING`` is on and a key is set; else None.
    Never raises: without an exporter the app works as before."""
    if not settings.langsmith_tracing:
        logger.info("LangSmith export off")
        return None
    if settings.langsmith_api_key is None:
        logger.warning(
            "BARATIE_LANGSMITH_TRACING is true but LANGSMITH_API_KEY is not set: "
            "LangSmith export stays off"
        )
        return None
    endpoint = (settings.langsmith_endpoint or DEFAULT_LANGSMITH_ENDPOINT).rstrip("/")
    project = settings.langsmith_project or DEFAULT_LANGSMITH_PROJECT
    try:
        exporter = LangSmithExporter(
            api_key=settings.langsmith_api_key,
            endpoint=endpoint,
            project=project,
            models=(
                settings.cerebras_model,
                settings.gemini_model,
                settings.gemini_embedding_model,
            ),
            metrics=metrics,
        )
    except Exception as exc:
        logger.warning("LangSmith export stays off: %s", describe_exception(exc))
        return None
    logger.info(
        "LangSmith export on: sanitized workflow traces to %s, project %s",
        urlsplit(endpoint).netloc,
        project,
    )
    return exporter
