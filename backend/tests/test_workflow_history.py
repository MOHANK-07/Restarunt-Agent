"""Workflow history core: session isolation, bounds, redaction and measured metrics.

Only in-memory fixtures: no app, database, network or provider.
"""

import asyncio
import json
from datetime import timedelta
from typing import Any

import pytest

from app.llm import ErrorKind, WorkflowBudget, WorkflowLimits
from app.llm.budget import CallRecord
from app.llm.types import Usage
from app.observability import history as history_module
from app.observability.history import (
    MAX_EVENTS_PER_RUN,
    NULL_RECORDER,
    RunRecorder,
    StreamLimitReached,
    WorkflowHistory,
    totals,
)
from app.observability.metrics import MAX_SERIES, OperationalMetrics
from app.observability.sanitize import safe_code, safe_details, safe_model, safe_summary

from .support import FakeClock

CUSTOMER_TEXT = "I'm allergic to peanuts, call me on 555-123-4567"
SECRETS = ("sk-live-abcdefghijklmnop", "AIzaSyA1234567890abcdefghij", "Bearer abc.def")
TURN_ID = "a" * 32
REVIEW_ID = "b" * 32


def make_history(clock: FakeClock | None = None, **limits: Any) -> WorkflowHistory:
    settings: dict[str, Any] = {
        "max_sessions": 4,
        "runs_per_session": 5,
        "retention": timedelta(minutes=30),
        "max_streams": 4,
    }
    settings.update(limits)
    return WorkflowHistory(clock=clock or FakeClock(), **settings)


def begin(history: WorkflowHistory, public_id: str, **kwargs: Any) -> RunRecorder:
    kwargs.setdefault("trigger", "message")
    run = history.begin(public_id, "assistant_turn", **kwargs)
    assert isinstance(run, RunRecorder)
    return run


def call(
    *,
    provider: str = "cerebras",
    model: str = "gpt-oss-120b",
    outcome: Any = "ok",
    usage: Usage | None = None,
    fallback: bool = False,
    purpose: str = "generation",
) -> CallRecord:
    return CallRecord(
        provider,  # type: ignore[arg-type]
        model,
        outcome,
        usage or Usage(),
        120,
        fallback=fallback,
        purpose=purpose,  # type: ignore[arg-type]
    )


def retrieval(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "decision": "retrieve",
        "method": "hybrid",
        "semantic": "used",
        "grade": "sufficient",
        "cycles": 1,
        "corrected": False,
        "documents": 3,
        "duration_ms": 42,
        "answer": "answered",
        "generation": "llm",
        "citations": 2,
        "problems": [],
        "steps": [
            {"name": "bm25", "status": "completed", "duration_ms": 5, "cycle": 1,
             "summary": "8 candidates"},
        ],
    }  # fmt: skip
    data.update(overrides)
    return data


def everything_kept(history: WorkflowHistory, public_id: str) -> str:
    """Every summary and event the history serves for the session, as one string."""
    view = history.runs(public_id)
    parts = [summary.model_dump_json() for summary in view.runs]
    for summary in view.runs:
        found = history.run(public_id, summary.run_id)
        assert found is not None
        parts.append(json.dumps(found[1]))
    return "\n".join(parts)


# --- Isolation ----------------------------------------------------------------------------


def test_a_session_sees_only_its_own_runs() -> None:
    history = make_history()
    mine = begin(history, "session-a", turn_id=TURN_ID)
    mine.step_completed("knowledge", "tool", "completed", 12, "3 sections")
    mine.finish("completed", outcome="completed")
    theirs = begin(history, "session-b")
    theirs.finish("completed")

    assert [run.run_id for run in history.runs("session-a").runs] == [mine.run_id]
    assert [run.run_id for run in history.runs("session-b").runs] == [theirs.run_id]
    # A run ID from another session is not found, even when it is known.
    assert history.run("session-b", mine.run_id) is None
    assert history.run("session-a", mine.run_id) is not None
    assert history.runs("session-c").runs == ()


def test_streams_only_read_their_own_session_and_reject_foreign_cursors() -> None:
    async def scenario() -> None:
        history = make_history()
        mine, _ = history.subscribe("session-a", None)
        theirs = begin(history, "session-b")
        theirs.finish("completed")
        assert history.read(mine).events == ()

        cursor_b = history.runs("session-b").cursor
        sub, reset = history.subscribe("session-a", cursor_b)
        assert reset == "unknown_cursor"
        assert history.read(sub).events == ()

        run = begin(history, "session-a")
        run.finish("completed")
        kinds = [event.type for event in history.read(mine).events]
        assert kinds == ["run_started", "run_completed"]
        # The cursor moved past what was read; a resumed stream reads nothing twice.
        assert history.read(mine).events == ()
        history.unsubscribe(mine)
        history.unsubscribe(sub)

    asyncio.run(scenario())


def test_stream_limits_per_session_and_overall() -> None:
    async def scenario() -> None:
        history = make_history(max_streams=3)
        first = [history.subscribe("session-a", None)[0] for _ in range(2)]
        with pytest.raises(StreamLimitReached) as caught:
            history.subscribe("session-a", None)
        assert caught.value.scope == "session"
        other, _ = history.subscribe("session-b", None)
        with pytest.raises(StreamLimitReached) as caught:
            history.subscribe("session-c", None)
        assert caught.value.scope == "global"
        for sub in [*first, other]:
            history.unsubscribe(sub)
        assert history.stats()["streams"] == 0

    asyncio.run(scenario())


# --- Bounds -------------------------------------------------------------------------------


def test_runs_per_session_drop_the_oldest_finished_run() -> None:
    history = make_history(runs_per_session=3)
    running = begin(history, "session-a")
    finished = []
    for _ in range(3):
        run = begin(history, "session-a")
        run.finish("completed")
        finished.append(run.run_id)

    view = history.runs("session-a")
    held = [run.run_id for run in view.runs]
    assert len(held) == 3
    assert view.evicted is True
    assert finished[0] not in held
    assert running.run_id in held  # a running run outlives finished ones


def test_least_recently_used_session_is_forgotten_and_its_run_writes_nothing() -> None:
    history = make_history(max_sessions=2)
    old = begin(history, "session-a")
    begin(history, "session-b")
    begin(history, "session-c")

    assert history.stats()["sessions"] == 2
    assert history.run("session-a", old.run_id) is None
    old.step_completed("menu", "tool", "completed", 3)
    old.finish("completed")
    assert history.runs("session-a").runs == ()


def test_events_per_run_are_capped_and_the_final_event_is_kept() -> None:
    history = make_history()
    run = begin(history, "session-a")
    for _ in range(MAX_EVENTS_PER_RUN + 50):
        run.step_started("menu", "tool")
    run.finish("completed")

    found = history.run("session-a", run.run_id)
    assert found is not None
    summary, events = found
    assert len(events) == MAX_EVENTS_PER_RUN
    assert events[-1]["type"] == "run_completed"
    assert summary.truncated is True
    assert summary.event_count == MAX_EVENTS_PER_RUN


def test_session_bytes_are_capped() -> None:
    limit = 6_000
    history = make_history(runs_per_session=50, max_session_bytes=limit)
    for _ in range(20):
        run = begin(history, "session-a")
        run.step_completed("menu", "tool", "completed", 4, "12 dishes")
        run.finish("completed")
        assert history.stats()["bytes"] <= limit

    view = history.runs("session-a")
    assert view.evicted is True
    assert 0 < len(view.runs) < 20


def test_retention_drops_finished_runs_and_ended_sessions() -> None:
    clock = FakeClock()
    history = make_history(clock, retention=timedelta(minutes=30))
    done = begin(history, "session-a")
    done.finish("completed")
    still_running = begin(history, "session-a")
    ended = begin(history, "session-b")
    ended.finish("completed")

    clock.advance(minutes=31)
    assert history.retain(active_public_ids={"session-a"}) == 2

    assert [run.run_id for run in history.runs("session-a").runs] == [still_running.run_id]
    assert history.stats()["sessions"] == 1  # session-b is gone, not recreated by reads
    assert history.run("session-b", ended.run_id) is None


def test_a_finished_run_is_final() -> None:
    history = make_history()
    run = begin(history, "session-a")
    run.finish("completed")
    run.step_completed("menu", "tool", "completed", 4)
    run.provider_call(call(usage=Usage(input_tokens=10)))
    run.retrieval(retrieval())
    run.finish("failed", error="late")

    found = history.run("session-a", run.run_id)
    assert found is not None
    summary, events = found
    assert [event["type"] for event in events] == ["run_started", "run_completed"]
    assert summary.status == "completed"
    assert summary.metrics.steps == 0
    assert summary.metrics.provider_calls == 0
    assert summary.metrics.retrieval is None


def test_invalid_limits_and_inputs_never_raise() -> None:
    with pytest.raises(ValueError):
        make_history(max_sessions=0)
    history = make_history()
    assert history.begin("session-a", "made_up", trigger="message") is NULL_RECORDER  # type: ignore[arg-type]
    assert history.begin("", "assistant_turn", trigger="message") is NULL_RECORDER


# --- Redaction ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        CUSTOMER_TEXT,
        "Can I have the soup?",
        'said "no onions"',
        "mail me at guest@example.com",
        "see https://example.com/x",
        "see www.example.com",
        "+44 20 7946 0958",
        "card 4111111111111111",
        *SECRETS,
        "x" * 200,
        42,
        None,
    ],
)
def test_summaries_that_could_hold_customer_text_or_secrets_are_dropped(value: object) -> None:
    assert safe_summary(value) is None


@pytest.mark.parametrize(
    "value",
    ["3 sections", "estimated 25 min, normal 15 min", "gpt-oss-120b: 2 calls", "", "busy 80%"],
)
def test_code_written_summaries_are_kept(value: str) -> None:
    assert safe_summary(value) == value


def test_codes_models_and_details_follow_their_vocabularies() -> None:
    assert safe_code("provider:timeout") == "provider:timeout"
    assert safe_code("Timeout!") is None
    assert safe_code("a" * 30) is None
    assert safe_model("gemini-2.5-flash") == "gemini-2.5-flash"
    # Reported versions can be long or dated; they are still model IDs.
    assert safe_model("gemini-3.5-flash-lite-preview-09-2025") != "unknown"
    assert safe_model("model-20250514") == "model-20250514"
    assert safe_model("a" * 40) == "unknown"
    assert safe_code("sk-live-abcdefghijklmnop") is None
    assert safe_code("call_5551234567") is None
    assert safe_model("model with spaces") == "unknown"
    assert safe_model(SECRETS[0] * 2) == "unknown"
    details = {"dishes": 3, "busy": True, "note": 5, "estimatedMinutes": "25", "stations": -4}
    assert safe_details(details, frozenset({"dishes", "busy", "estimatedMinutes", "stations"})) == {
        "dishes": 3,
        "busy": True,
    }


def test_recorded_history_holds_no_customer_text_secrets_or_reasoning() -> None:
    history = make_history()
    run = begin(history, "session-a", turn_id=TURN_ID, review_id="not-an-id")
    run.describe(intent=CUSTOMER_TEXT, intents=["MENU_QUESTION", "ignore me"], route="free")
    run.correlate(order_id="BR; DROP TABLE", review_version=True)
    run.step_completed("supervisor", "node", "completed", 3, CUSTOMER_TEXT)
    run.step_completed("knowledge", "tool", "failed", 7, SECRETS[0])
    run.step_completed("evaluate", "check", "completed", 2, "", {"dishes": 2, "note": 9})
    run.provider_call(call(model=SECRETS[1], usage=Usage(reasoning_tokens=40)))
    # A retrieval payload with anything outside the schema is dropped whole.
    run.retrieval(retrieval(query=CUSTOMER_TEXT))
    run.retrieval(retrieval(steps=[{"name": "rrf", "status": "completed", "duration_ms": 1,
                                    "cycle": 1, "summary": CUSTOMER_TEXT}]))  # fmt: skip
    run.human_input("waiting", decision="free text", pending=2)
    run.finish("completed", outcome="completed", error=CUSTOMER_TEXT)

    kept = everything_kept(history, "session-a")
    for forbidden in (CUSTOMER_TEXT, "peanuts", "555", "DROP TABLE", "not-an-id", *SECRETS):
        assert forbidden not in kept
    summary = history.runs("session-a").runs[0]
    assert summary.intent is None
    assert summary.intents == ["MENU_QUESTION"]
    assert summary.route is None
    assert summary.error is None
    assert summary.correlation.model_dump(by_alias=False, exclude_none=True) == {"turn_id": TURN_ID}
    assert summary.metrics.models == ["unknown"]
    # Reasoning appears only as a count the provider reported, never as content.
    assert summary.metrics.tokens.reasoning == 40
    _, events = history.run("session-a", summary.run_id)  # type: ignore[misc]
    types = [event["type"] for event in events]
    assert types.count("retrieval") == 1  # the one with the unsafe step summary, emptied
    human = next(event["human"] for event in events if event["type"] == "human_input")
    assert human == {"state": "waiting", "decision": None, "reviewVersion": None, "pending": 2}
    steps = [event["step"] for event in events if event["type"] == "step_completed"]
    assert [step["summary"] for step in steps] == ["", "", ""]
    assert steps[2]["details"] == {"dishes": 2}
    assert history.metrics.snapshot()["counters"]["summaries_redacted"] == 3  # type: ignore[index]


# --- Metrics ------------------------------------------------------------------------------


def test_run_metrics_count_only_what_was_measured() -> None:
    history = make_history()
    run = begin(history, "session-a")
    run.step_completed("knowledge", "tool", "completed", 30)
    run.provider_call(call(outcome=ErrorKind.TIMEOUT))
    run.provider_call(
        call(provider="gemini", model="gemini-2.5-flash", fallback=True,
             usage=Usage(input_tokens=100, output_tokens=20))
    )  # fmt: skip
    run.provider_call(
        call(provider="gemini", model="gemini-embedding-001", purpose="embedding",
             usage=Usage(input_tokens=8))
    )  # fmt: skip
    run.retrieval(retrieval())
    run.finish("completed", outcome="completed")

    metrics = history.runs("session-a").runs[0].metrics
    assert metrics.duration_ms is not None
    assert (metrics.steps, metrics.tool_calls, metrics.tools) == (1, 1, ["knowledge"])
    assert (metrics.llm_calls, metrics.embedding_calls, metrics.provider_calls) == (2, 1, 3)
    assert metrics.fallbacks == 1
    assert metrics.providers == ["cerebras", "gemini"]
    assert metrics.models == ["gpt-oss-120b", "gemini-2.5-flash", "gemini-embedding-001"]
    assert metrics.tokens.model_dump(by_alias=False) == {
        "input": 108,
        "output": 20,
        "reasoning": None,  # no call reported it: unknown, not 0
        "cached_input": None,
    }
    assert metrics.errors == ["provider:timeout"]
    assert metrics.retrieval is not None
    assert (metrics.retrieval.method, metrics.retrieval.documents) == ("hybrid", 3)
    assert metrics.retrieval.duration_ms == 42


def test_a_run_without_model_calls_reports_no_tokens_or_retrieval() -> None:
    history = make_history()
    run = begin(history, "session-a")
    run.step_completed("menu", "tool", "completed", 2)
    run.finish("completed")

    metrics = history.runs("session-a").runs[0].metrics
    assert (metrics.llm_calls, metrics.provider_calls, metrics.fallbacks) == (0, 0, 0)
    assert metrics.tokens.model_dump(by_alias=False) == dict.fromkeys(
        ("input", "output", "reasoning", "cached_input")
    )
    assert metrics.retrieval is None
    assert metrics.models == []
    snapshot = history.metrics.snapshot()
    counters = snapshot["counters"]
    assert isinstance(counters, dict)
    assert "tokens" not in counters
    assert "llm_calls" not in counters
    assert "retrieval_duration_ms" not in snapshot["histograms"]  # type: ignore[operator]


def test_operational_metrics_aggregate_finished_runs() -> None:
    history = make_history()
    for status in ("completed", "failed"):
        run = begin(history, "session-a")
        run.step_completed("knowledge", "tool", "failed" if status == "failed" else "completed", 5,
                           "tool_error")  # fmt: skip
        run.provider_call(call(usage=Usage(input_tokens=10, output_tokens=5)))
        run.retrieval(retrieval(duration_ms=300))
        run.finish(status)  # type: ignore[arg-type]

    snapshot = history.metrics.snapshot()
    counters = snapshot["counters"]
    histograms = snapshot["histograms"]
    assert isinstance(counters, dict)
    assert isinstance(histograms, dict)
    assert counters["runs"] == {"assistant_turn:completed": 1, "assistant_turn:failed": 1}
    assert counters["llm_calls"] == 2
    assert counters["tool_calls"] == 2
    assert counters["tokens"] == {"input": 20, "output": 10}
    assert counters["errors"] == {"tool_error": 1}
    assert counters["provider_call_outcomes"] == {"cerebras:generation:ok": 2}
    assert histograms["run_duration_ms:assistant_turn"]["count"] == 2
    assert histograms["retrieval_duration_ms"]["count"] == 2
    assert histograms["retrieval_duration_ms"]["sumMs"] == 600

    summed = totals(history.runs("session-a").runs)
    assert (summed.runs, summed.llm_calls, summed.tool_calls) == (2, 2, 2)
    assert summed.tokens.input == 20
    assert summed.tokens.reasoning is None
    assert summed.errors == {"tool_error": 1}


def test_metric_series_are_bounded() -> None:
    metrics = OperationalMetrics()
    for index in range(MAX_SERIES + 40):
        metrics.incr("errors", f"code_{index}")
    metrics.incr("streams_opened")  # unlabelled series are never relabelled
    snapshot = metrics.snapshot()
    counters = snapshot["counters"]
    assert isinstance(counters, dict)
    assert len(counters["errors"]) == MAX_SERIES + 1  # the cap plus "other"
    assert counters["errors"]["other"] == 40
    assert counters["streams_opened"] == 1


def test_budget_observer_sees_calls_and_cannot_break_the_workflow() -> None:
    history = make_history()
    run = begin(history, "session-a")
    budget = WorkflowBudget(WorkflowLimits())
    budget.observer = run.provider_call
    budget.record_call(call(usage=Usage(input_tokens=7)))

    def broken(record: CallRecord) -> None:
        raise RuntimeError("observer failed")

    budget.observer = broken
    budget.record_call(call())  # must not raise
    assert len(budget.calls) == 2
    run.finish("completed")
    assert history.runs("session-a").runs[0].metrics.provider_calls == 1


def test_recording_failures_are_counted_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    history = make_history()
    run = begin(history, "session-a")

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(history_module.WorkflowHistory, "publish", fail)
    run.step_completed("menu", "tool", "completed", 1)
    counters = history.metrics.snapshot()["counters"]
    assert counters["events_dropped"] == {"error": 1}  # type: ignore[index]
