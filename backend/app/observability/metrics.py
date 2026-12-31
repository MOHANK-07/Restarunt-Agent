"""Internal operational metrics, independent of any tracing service (spec section 22).

``OperationalMetrics`` counts what the workflow history records when each run
ends: runs by kind and status, request durations, LLM calls by provider and
outcome, embedding calls, tool calls, retrieval durations, error categories,
reported token usage, provider fallbacks and idempotent replays. It also counts
the history's own housekeeping (dropped events, evictions, live streams).

Bounded: label values come from fixed vocabularies, at most ``MAX_SERIES`` series
exist (later labels are counted as ``other``), and durations go into fixed
buckets. It holds numbers only; nothing about a visitor, a message or a prompt.
It is process-wide and never served to visitors (they see their own runs through
``/api/workflow``); ``snapshot`` is for operators and tests, and the session
cleanup loop logs a summary when it changed (``maybe_log``).
"""

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.schemas import WorkflowRunSummary

logger = logging.getLogger(__name__)

MAX_SERIES = 256
DURATION_BUCKETS_MS = (50, 100, 250, 500, 1000, 2500, 5000, 10_000, 30_000, 60_000)
LOG_INTERVAL_SECONDS = 600.0


class _Histogram:
    __slots__ = ("buckets", "count", "max", "total")

    def __init__(self) -> None:
        self.buckets = [0] * (len(DURATION_BUCKETS_MS) + 1)
        self.count = 0
        self.total = 0
        self.max = 0

    def observe(self, value: int) -> None:
        index = next(
            (i for i, bound in enumerate(DURATION_BUCKETS_MS) if value <= bound),
            len(DURATION_BUCKETS_MS),
        )
        self.buckets[index] += 1
        self.count += 1
        self.total += value
        self.max = max(self.max, value)

    def as_dict(self) -> dict[str, object]:
        bounds = [str(bound) for bound in DURATION_BUCKETS_MS] + ["inf"]
        return {
            "count": self.count,
            "sumMs": self.total,
            "maxMs": self.max,
            "buckets": dict(zip(bounds, self.buckets, strict=True)),
        }


class OperationalMetrics:
    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, str], int] = {}
        self._histograms: dict[tuple[str, str], _Histogram] = {}
        self._monotonic = monotonic
        self._changed = False
        self._logged_at: float | None = None

    def incr(self, name: str, label: str = "", amount: int = 1) -> None:
        with self._lock:
            self._add(name, label, amount)

    def observe(self, name: str, label: str, value_ms: int) -> None:
        with self._lock:
            self._observe(name, label, value_ms)

    def run_finished(self, run: "WorkflowRunSummary") -> None:
        """Count one finished run, from the values the history recorded for it."""
        metrics = run.metrics
        with self._lock:
            self._add("runs", f"{run.kind}:{run.status}")
            if run.replayed:
                self._add("replays", run.kind)
            if metrics.duration_ms is not None:
                self._observe("run_duration_ms", run.kind, metrics.duration_ms)
            self._add("llm_calls", "", metrics.llm_calls)
            self._add("embedding_calls", "", metrics.embedding_calls)
            self._add("provider_calls", "", metrics.provider_calls)
            self._add("tool_calls", "", metrics.tool_calls)
            self._add("fallbacks", "", metrics.fallbacks)
            for tool in metrics.tools:
                self._add("tool_runs", tool)
            for error in metrics.errors:
                self._add("errors", error)
            tokens = metrics.tokens
            for direction, value in (
                ("input", tokens.input),
                ("output", tokens.output),
                ("reasoning", tokens.reasoning),
                ("cached_input", tokens.cached_input),
            ):
                if value:
                    self._add("tokens", direction, value)
            if metrics.retrieval is not None:
                self._add("retrievals", metrics.retrieval.method)
                self._observe("retrieval_duration_ms", "", metrics.retrieval.duration_ms)

    def provider_call(self, provider: str, purpose: str, outcome: str) -> None:
        self.incr("provider_call_outcomes", f"{provider}:{purpose}:{outcome}")

    def snapshot(self) -> dict[str, object]:
        """JSON-safe counters and histograms. Numbers only."""
        with self._lock:
            counters: dict[str, dict[str, int] | int] = {}
            for (name, label), value in sorted(self._counters.items()):
                if label:
                    found = counters.setdefault(name, {})
                    assert isinstance(found, dict)
                    found[label] = value
                else:
                    counters[name] = value
            histograms: dict[str, object] = {}
            for (name, label), histogram in sorted(self._histograms.items()):
                key = f"{name}:{label}" if label else name
                histograms[key] = histogram.as_dict()
            return {"counters": counters, "histograms": histograms}

    def maybe_log(self, *, force: bool = False) -> bool:
        """Log a one-line summary when something changed, at most every 10 minutes."""
        now = self._monotonic()
        with self._lock:
            due = self._logged_at is None or now - self._logged_at >= LOG_INTERVAL_SECONDS
            if not self._changed or not (due or force):
                return False
            self._changed = False
            self._logged_at = now
        snapshot = self.snapshot()
        counters = snapshot["counters"]
        logger.info("Workflow metrics %s", json.dumps(counters, separators=(",", ":")))
        return True

    # Internals, called with the lock held.

    def _key(self, name: str, label: str, table: dict[tuple[str, str], object]) -> tuple[str, str]:
        key = (name, label)
        # Unlabelled series are fixed by the code; only labelled ones can grow.
        if label and key not in table and len(table) >= MAX_SERIES:
            return (name, "other")
        return key

    def _add(self, name: str, label: str, amount: int = 1) -> None:
        if amount <= 0:
            return
        key = self._key(name, label, self._counters)  # type: ignore[arg-type]
        self._counters[key] = self._counters.get(key, 0) + amount
        self._changed = True

    def _observe(self, name: str, label: str, value_ms: int) -> None:
        key = self._key(name, label, self._histograms)  # type: ignore[arg-type]
        histogram = self._histograms.get(key)
        if histogram is None:
            histogram = self._histograms[key] = _Histogram()
        histogram.observe(max(0, value_ms))
        self._changed = True
