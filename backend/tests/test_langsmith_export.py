"""LangSmith export: off by default, sanitized when on, never in the way (spec section 22).

The real app on a temporary database with explicit settings (no ``backend/.env``),
the real LangGraph workflows and the real LangSmith SDK client. The client's HTTP
session is ``CapturingSession``: every request the SDK makes is recorded and answered
here, so nothing leaves the process (``conftest`` blocks real sockets as well). Model
providers are ``FakeProviders``. Every key is a dummy.
"""

import gc
import json
import logging
import os
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, get_args

import httpx2
import langsmith.client as ls_client
import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langsmith.run_trees import RunTree
from langsmith.utils import tracing_is_enabled
from pydantic import SecretStr

import app.main as main_module
import app.observability.tracing as tracing
from app.config import ConfigurationError, Settings, load_settings
from app.llm.budget import CallRecord
from app.llm.errors import ErrorKind, UnavailableReason, UsageLimit
from app.llm.types import Usage
from app.main import create_app
from app.observability.history import WorkflowHistory
from app.observability.metrics import OperationalMetrics
from app.observability.tracing import LangSmithExporter, build_trace
from app.orchestration.state import Intent, TurnStatus
from app.orchestration.tools import SessionTools
from app.ordering.store import OrderStore
from app.schemas import (
    DecisionKind,
    OrderCheckDetail,
    RetrievalStepName,
    WorkflowNode,
    WorkflowRunKind,
    WorkflowRunStatus,
    WorkflowStepKind,
    WorkflowStepStatus,
)

from .ai_support import (
    CEREBRAS_KEY,
    GEMINI_KEY,
    FakeProviders,
    cerebras_text,
    cerebras_tool_calls,
    gemini_parts,
    json_reply,
)
from .rag_support import FakeEmbeddings, use_frozen_knowledge
from .support import FakeClock, session_token

AppFactory = Callable[..., FastAPI]

LANGSMITH_KEY = "lsv2_pt_dummy0langsmith0key00000000_00000000"
ENDPOINT = "https://langsmith.test"
MODELS = ("gpt-oss-120b", "gemini-3.5-flash-lite", "gemini-embedding-2")
CUISINE = "What kind of food does Baratie serve?"
ANSWER = "Baratie is a South Indian kitchen serving idli, dosa, biryani and desserts."
EMAIL = "guest@example.com"
SURPRISE = f"Surprise me, write to {EMAIL}"
REASONING = "The guest seems hungry so I will pick conversation"
NOTE = "I'm allergic to peanuts, call me on 555-123-4567 or guest@example.com"
SUGGEST = {"courses": ["drink"], "food_type": None, "spice": None, "max_price_rupees": 50,
           "price_inclusive": True, "max_minutes": None, "time_inclusive": True,
           "quick": False, "current_weather": False}  # fmt: skip
# Partly ready idli and a busy kitchen: a serving and a busy decision.
BUSY_ORDER = {"idli": 3, "plain-dosa": 1, "masala-dosa": 1, "ghee-roast": 1, "gobi-65": 1}
_keys = iter(range(1, 1_000_000))


def new_key(prefix: str = "export") -> str:
    return f"{prefix}-{next(_keys):08d}-key"


# --- The capturing HTTP session -------------------------------------------------------------


@dataclass
class Captured:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None
    timeout: object


def response(status: int, body: bytes = b"{}", url: str = ENDPOINT) -> requests.Response:
    reply = requests.Response()
    reply.status_code = status
    reply._content = body
    reply.url = url
    reply.reason = "OK" if status < 400 else "Error"
    return reply


class CapturingSession(requests.Session):
    """Records every request the SDK sends and answers it itself (200 unless told)."""

    def __init__(self) -> None:
        super().__init__()
        self.captured: list[Captured] = []
        self.reply: Callable[[], requests.Response | BaseException] = lambda: response(200)
        self.gate: threading.Event | None = None  # requests wait for it
        self.arrived = threading.Condition()

    def request(self, method: Any, url: Any, *args: Any, **kwargs: Any) -> requests.Response:
        with self.arrived:  # the reply is chosen when the request arrives
            outcome = self.reply()
            self.captured.append(
                Captured(str(method), str(url), dict(kwargs.get("headers") or {}),
                         kwargs.get("data"), kwargs.get("timeout"))
            )  # fmt: skip
            self.arrived.notify_all()
        if self.gate is not None:
            assert self.gate.wait(10), "the test never released the request"
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def wait_for(self, count: int, timeout: float = 5.0) -> None:
        with self.arrived:
            assert self.arrived.wait_for(lambda: len(self.captured) >= count, timeout), (
                f"expected {count} request(s), got {len(self.captured)}"
            )

    def batches(self) -> list[dict[str, Any]]:
        return [json.loads(item.body or b"{}") for item in self.captured]

    def runs(self) -> list[dict[str, Any]]:
        return [run for batch in self.batches() for run in batch.get("post", [])]


@pytest.fixture(autouse=True)
def no_ambient_langsmith(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test sets the LangSmith and LangChain variables it is about, nothing else."""
    for name in list(os.environ):
        if name.upper().startswith(("LANGSMITH_", "LANGCHAIN_")):
            monkeypatch.delenv(name)


@pytest.fixture
def sessions(monkeypatch: pytest.MonkeyPatch) -> list[CapturingSession]:
    """Every HTTP session the exporter gets is a capturing one."""
    made: list[CapturingSession] = []

    def factory() -> CapturingSession:
        made.append(CapturingSession())
        return made[-1]

    monkeypatch.setattr(tracing, "new_session", factory)
    return made


@pytest.fixture
def providers() -> FakeProviders:
    return FakeProviders()


@pytest.fixture
def make_app(
    tmp_path: Path, clock: FakeClock, providers: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> AppFactory:
    real = main_module.build_ai_services

    def build(settings: Any, database: Any, sessions: Any, *, clock: Any) -> Any:
        return real(settings, database, sessions, clock=clock, transport=providers.transport)

    monkeypatch.setattr(main_module, "build_ai_services", build)

    def factory(*, export: bool = True, folder: str = "data", **overrides: Any) -> FastAPI:
        values: dict[str, Any] = {"rag_semantic_search": False}
        if export:
            values |= {"langsmith_tracing": True, "LANGSMITH_API_KEY": LANGSMITH_KEY,
                       "LANGSMITH_ENDPOINT": ENDPOINT}  # fmt: skip
        settings = Settings(
            _env_file=None,
            database_path=tmp_path / folder / "baratie.sqlite3",
            **(values | overrides),
        )
        assert settings.database_path.resolve().is_relative_to(tmp_path.resolve())
        return create_app(settings, clock=clock)

    return factory


# --- Requests -------------------------------------------------------------------------------


def seat(client: TestClient) -> str:
    response = client.post("/api/sessions", json={"tableId": "T3", "guestCount": 2})
    assert response.status_code == 201
    return response.json()["sessionId"]


def say(client: TestClient, message: str) -> dict[str, Any]:
    body = {"requestKey": new_key("message"), "message": message}
    reply = client.post("/api/assistant/message", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


def act(client: TestClient, action: dict[str, Any]) -> dict[str, Any]:
    reply = client.post("/api/assistant/message",
                        json={"requestKey": new_key("action"), "action": action})  # fmt: skip
    assert reply.status_code == 200, reply.text
    return reply.json()


def review(client: TestClient, order: dict[str, int], **extra: Any) -> dict[str, Any]:
    items = [{"foodId": food, "quantity": servings} for food, servings in order.items()]
    body = {"requestKey": extra.pop("requestKey", new_key("review")), "items": items, **extra}
    reply = client.post("/api/orders/review", json=body)
    assert reply.status_code == 201, reply.text
    return reply.json()["review"]


def decide(client: TestClient, current: dict[str, Any], **decision: Any) -> dict[str, Any]:
    body = {"reviewId": current["reviewId"], "version": current["version"], "decision": decision}
    reply = client.post("/api/orders/decision", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()["review"]


def confirm(client: TestClient, current: dict[str, Any], key: str) -> requests.Response | Any:
    body = {"reviewId": current["reviewId"], "version": current["version"],
            "idempotencyKey": key}  # fmt: skip
    return client.post("/api/orders/confirm", json=body)


def recorded(client: TestClient) -> list[dict[str, Any]]:
    """The session's runs as served, each with its events."""
    reply = client.get("/api/workflow/runs")
    assert reply.status_code == 200
    runs = reply.json()["runs"]
    for run in runs:
        run["events"] = client.get(f"/api/workflow/runs/{run['runId']}").json()["events"]
    return runs


def tool_reply(name: str, arguments: dict[str, Any]) -> httpx2.Response:
    return cerebras_tool_calls(("call_1", name, json.dumps(arguments)))


def grounded(answer: str, sources: list[int]) -> httpx2.Response:
    return cerebras_text(json.dumps({"answerable": True, "answer": answer, "sources": sources}))


# --- Reading traces -------------------------------------------------------------------------


def traces(runs: list[dict[str, Any]]) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """(root, children in the order sent) per trace, in the order the roots were sent."""
    roots = [run for run in runs if "parent_run_id" not in run]
    return [(root, [run for run in runs if run["trace_id"] == root["id"] and run is not root])
            for root in roots]  # fmt: skip


def meta(run: dict[str, Any]) -> dict[str, Any]:
    return run["extra"]["metadata"]


def by_id(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {run["id"]: run for run in runs}


def parent(run: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    return by_id(runs)[run["parent_run_id"]]


def steps_of(children: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    kinds = set(get_args(WorkflowStepKind))
    return sorted((run["name"], meta(run)["kind"], run["outputs"]["status"]) for run in children
                  if meta(run).get("kind") in kinds)  # fmt: skip


def recorded_steps(run: dict[str, Any]) -> list[tuple[str, str, str]]:
    return sorted((e["step"]["node"], e["step"]["kind"], e["step"]["status"])
                  for e in run["events"] if e["type"] == "step_completed")  # fmt: skip


# --- What may appear in a payload -----------------------------------------------------------

RUN_FIELDS = {"id", "trace_id", "dotted_order", "parent_run_id", "name", "run_type",
              "session_name", "start_time", "end_time", "inputs", "outputs", "extra", "error",
              "tags"}  # fmt: skip
PAYLOAD_KEYS = {
    "metadata", "app", "workflow", "trigger", "status", "outcome", "error", "replayed", "route",
    "intent", "intents", "ai_unavailable", "human_approval", "duration_ms", "steps",
    "tool_calls", "llm_calls", "embedding_calls", "provider_calls", "fallbacks", "tokens",
    "input", "output", "reasoning", "cached_input", "providers", "models", "tools", "errors",
    "retrieval", "method", "semantic", "documents", "complete", "kind", "details",
    "usage_metadata", "input_tokens", "output_tokens", "total_tokens", "input_token_details",
    "cache_read", "output_token_details", "ls_provider", "ls_model_name", "purpose",
    "fallback", "decision", "grade", "answer", "generation", "document_count",
    "citation_count", "cycles", "corrected", "problem_count", "stages", "name", "cycle",
    "state", "review_version", "pending",
} | set(get_args(OrderCheckDetail))  # fmt: skip


def _literals(*types: Any) -> set[str]:
    return {value for kind in types for value in get_args(kind)}


# Built from the app's own vocabularies (schemas and enums), not from the exporter's lists.
ALLOWED_STRINGS = (
    _literals(WorkflowRunKind, WorkflowRunStatus, WorkflowNode, WorkflowStepKind,
              WorkflowStepStatus, DecisionKind, RetrievalStepName, TurnStatus, UsageLimit)
    | {intent.value for intent in Intent}
    | {f"provider:{kind.value}" for kind in ErrorKind} | {kind.value for kind in ErrorKind}
    | {f"ai_unavailable:{reason}" for reason in get_args(UnavailableReason)}
    | {f"decision:{kind}" for kind in get_args(DecisionKind)}
    | {"cerebras", "gemini", "generation", "embedding", "llm", "chain", "tool", "retriever",
       "retrieval", "human_approval", "baratie", "ok", "other", "unknown", "step_failed",
       "not_recorded", "message", "review", "confirm", "cancel", "action", "rules", "model",
       "action:recommend", "waiting", "received", "started", "applied", "confirmed", "replayed",
       "retrieve", "not_needed", "tools_only", "hybrid", "keyword", "semantic", "none",
       "sufficient", "insufficient", "answered", "abstained", "needs_tools", "quoted",
       "extractive", "used", "cache", "not_used", "off", "kitchen_unavailable"}
    | set(MODELS)
)  # fmt: skip


def strings(value: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], str]]:
    if isinstance(value, dict):
        for key, item in value.items():
            assert key in PAYLOAD_KEYS, f"unexpected key {key!r} at {path}"
            yield from strings(item, (*path, key))
    elif isinstance(value, list):
        for item in value:
            yield from strings(item, path)
    elif isinstance(value, str):
        yield path, value
    else:
        assert value is None or isinstance(value, bool | int | float), (path, type(value))


def assert_sanitized(
    session: CapturingSession, *, forbidden: list[str], foreign_ids: set[str]
) -> list[dict[str, Any]]:
    """Every request went to the configured endpoint with the configured key, and every run
    holds only allowlisted keys and values. Returns the runs sent."""
    assert session.captured, "nothing was exported"
    for item in session.captured:
        assert (item.method, item.url) == ("POST", f"{ENDPOINT}/runs/batch")
        assert item.headers["x-api-key"] == LANGSMITH_KEY
        assert "X-Tenant-Id" not in item.headers
        assert item.timeout == (3.0, 5.0)
        body = (item.body or b"").decode()
        for text in forbidden:
            assert text not in body, text
        for text in ("Traceback", "Error(", "Exception"):
            assert text not in body, text
    runs = session.runs()
    for run in runs:
        assert set(run) <= RUN_FIELDS, set(run) - RUN_FIELDS
        assert set(run["extra"]) == {"metadata"}  # no runtime or environment metadata
        assert run["session_name"] == "baratie"
        for field in ("id", "trace_id", *(["parent_run_id"] if "parent_run_id" in run else [])):
            found = uuid.UUID(run[field])
            assert found.version == 7 and found.hex not in foreign_ids
        assert run["dotted_order"].split(".")[-1].endswith(run["id"])
        for value in (run["name"], run["run_type"], *(run.get("tags") or [])):
            assert value in ALLOWED_STRINGS, value
        if "error" in run:
            assert run["error"] in ALLOWED_STRINGS | {"failed"}, run["error"]
        for part in ("inputs", "outputs", "extra"):
            for path, text in strings(run[part], (part,)):
                assert text in ALLOWED_STRINGS, (path, text)
    return runs


def identifiers(runs: list[dict[str, Any]]) -> set[str]:
    """Every ID the history holds for the session's runs, as hex."""
    found = set()
    for run in runs:
        found.add(run["runId"])
        for value in run["correlation"].values():
            if isinstance(value, str):
                found.add(value)
    return found


def counters(history: WorkflowHistory) -> dict[str, Any]:
    return history.metrics.snapshot()["counters"]


# --- Off unless switched on -----------------------------------------------------------------


@pytest.fixture
def constructed(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every LangSmith client built in the process, by anyone (its session argument)."""
    built: list[object] = []
    real = ls_client.Client.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        built.append(kwargs.get("session"))
        real(self, *args, **kwargs)

    monkeypatch.setattr(ls_client.Client, "__init__", init)
    return built


def run_a_visit(client: TestClient) -> tuple[str, list[dict[str, Any]]]:
    """A rules-only message, a review and its confirmation. No model call."""
    seat(client)
    assert say(client, "Do you allow pets?")["status"] in ("completed", "partial")
    current = review(client, {"veg-meals": 1}, specialInstructions=NOTE)
    assert confirm(client, current, new_key("confirm")).status_code == 201
    return session_token(client), recorded(client)


def test_export_is_off_by_default_even_with_a_key_in_the_environment(
    make_app: AppFactory,
    sessions: list[CapturingSession],
    constructed: list[object],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("LANGSMITH_API_KEY", LANGSMITH_KEY)
    monkeypatch.setenv("LANGSMITH_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    app = make_app(export=False)
    settings: Settings = app.state.settings
    assert settings.langsmith_tracing is False
    assert settings.langsmith_api_key is not None  # present, and still unused
    caplog.set_level(logging.INFO, logger="app.observability.tracing")

    with TestClient(app) as client:
        assert app.state.trace_exporter is None
        _token, runs = run_a_visit(client)
        assert [run["kind"] for run in runs] == ["assistant_turn", "order_review",
                                                 "order_confirm"]  # fmt: skip
        assert "trace_exports" not in counters(app.state.workflow_history)

    assert constructed == [] and sessions == []  # no client, no session, no request
    assert "LangSmith export off" in caplog.messages


def test_switched_on_without_a_key_it_warns_and_the_app_works(
    make_app: AppFactory,
    sessions: list[CapturingSession],
    constructed: list[object],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = make_app(export=False, langsmith_tracing=True)
    assert app.state.settings.langsmith_api_key is None

    with TestClient(app) as client:
        assert app.state.trace_exporter is None
        _token, runs = run_a_visit(client)
        assert len(runs) == 3

    assert constructed == [] and sessions == []
    assert any("LANGSMITH_API_KEY is not set" in message for message in caplog.messages)


def test_langsmith_values_are_checked_only_when_the_export_is_on(tmp_path: Path) -> None:
    database = tmp_path / "data" / "baratie.sqlite3"
    bad = {"LANGSMITH_ENDPOINT": "http://example.com/runs?key=abc", "LANGSMITH_PROJECT": "a/b",
           "LANGSMITH_API_KEY": "has spaces in it"}  # fmt: skip
    off = Settings(_env_file=None, database_path=database, **bad)  # other tools' values
    assert off.database_path.resolve().is_relative_to(tmp_path.resolve())
    assert off.langsmith_endpoint == bad["LANGSMITH_ENDPOINT"]
    blank = Settings(_env_file=None, database_path=database, langsmith_tracing=True,
                     LANGSMITH_ENDPOINT=" ", LANGSMITH_PROJECT="",
                     LANGSMITH_API_KEY="")  # fmt: skip
    assert (blank.langsmith_endpoint, blank.langsmith_project, blank.langsmith_api_key) == (
        None, None, None)  # fmt: skip
    for name, value in bad.items():
        with pytest.raises(ConfigurationError) as raised:
            load_settings(_env_file=None, database_path=database, langsmith_tracing=True,
                          **{name: value})  # fmt: skip
        assert name in str(raised.value) and value not in str(raised.value)
    for endpoint in ("https://eu.api.smith.langchain.com", "http://localhost:1984/api/v1/",
                     "https://langsmith.example.org:8443/api"):  # fmt: skip
        Settings(_env_file=None, database_path=database, langsmith_tracing=True,
                 LANGSMITH_ENDPOINT=endpoint)  # fmt: skip
    for endpoint in ("http://langsmith.example.org", "https://user:pw@host.test",
                     "https://host.test/#x", "ftp://host.test"):  # fmt: skip
        with pytest.raises(ConfigurationError):
            load_settings(_env_file=None, database_path=database, langsmith_tracing=True,
                          LANGSMITH_ENDPOINT=endpoint)  # fmt: skip


# --- What is sent ---------------------------------------------------------------------------


def test_assistant_turns_are_sent_as_sanitized_traces_that_match_the_history(
    make_app: AppFactory,
    providers: FakeProviders,
    sessions: list[CapturingSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = make_app(ai_live_calls=True, CEREBRAS_API_KEY=CEREBRAS_KEY, GEMINI_API_KEY=GEMINI_KEY,
                   rag_semantic_search=True, **use_frozen_knowledge(monkeypatch))  # fmt: skip
    # 1. Routed by the model, a query embedding, a grounded answer.
    providers.queue("cerebras", tool_reply("restaurant_question", {"topic": "dish_info"}))
    providers.queue("gemini", FakeEmbeddings()._handle)
    providers.queue("cerebras", grounded(ANSWER, [1]))
    # 2. Cerebras fails, Gemini answers (with reasoning text that must never be sent).
    providers.queue("cerebras", json_reply({}, 503))
    providers.queue(
        "gemini",
        gemini_parts(
            {"text": REASONING, "thought": True},
            {"functionCall": {"name": "suggest_dishes", "args": SUGGEST}},
        ),
    )

    with TestClient(app) as client:
        public_id = seat(client)
        say(client, CUISINE)
        say(client, SURPRISE)
        act(client, {"type": "recommend", "courses": ["breakfast"]})  # 3. a button, no model
        token = session_token(client)
        runs = recorded(client)
        history = app.state.workflow_history
    assert len(providers.requests) == 5

    [session] = sessions
    sent = assert_sanitized(
        session,
        forbidden=[CUISINE, "Baratie serve", ANSWER, "South Indian", SURPRISE, EMAIL, REASONING,
                   "You route one message", "Sources:", LANGSMITH_KEY, CEREBRAS_KEY, GEMINI_KEY,
                   token, public_id, *identifiers(runs)],
        foreign_ids=identifiers(runs),
    )  # fmt: skip
    found = traces(sent)
    assert [root["name"] for root, _ in found] == ["assistant_turn"] * 3
    for (root, children), run in zip(found, runs, strict=True):
        metrics, md = run["metrics"], meta(root)
        assert (md["status"], md["trigger"], md["outcome"], md.get("route")) == (
            run["status"], run["trigger"], run["outcome"], run["route"])  # fmt: skip
        for name in ("steps", "toolCalls", "llmCalls", "embeddingCalls", "providerCalls",
                     "fallbacks", "durationMs"):  # fmt: skip
            snake = "".join(f"_{c.lower()}" if c.isupper() else c for c in name)
            assert md[snake] == metrics[name], name
        tokens = {"cached_input" if key == "cachedInput" else key: value
                  for key, value in metrics["tokens"].items() if value is not None}  # fmt: skip
        assert md["tokens"] == tokens
        for name in ("providers", "models", "tools", "errors"):
            assert md[name] == metrics[name], name
        assert md["complete"] is True and root["tags"] == ["baratie", "assistant_turn"]
        # Every recorded step is a run, with its status; nothing else was invented.
        assert steps_of(children) == recorded_steps(run)
        calls = [e["call"] for e in run["events"] if e["type"] == "provider_call"]
        llm = [c for c in children if c["run_type"] in ("llm", "embedding")]
        assert [(c["name"], meta(c)["purpose"], meta(c)["fallback"]) for c in llm] == [
            (c["provider"], c["purpose"], c["fallback"]) for c in calls]  # fmt: skip
        for child, call in zip(llm, calls, strict=True):
            assert meta(child)["ls_model_name"] == call["model"]
            assert meta(child)["duration_ms"] == call["durationMs"]
            usage = child["outputs"].get("usage_metadata", {})
            assert usage.get("input_tokens") == call["tokens"]["input"]
            assert usage.get("output_tokens") == call["tokens"]["output"]

    # 1: routing inside the interpret model step; embedding, answer and retrieval inside the
    # knowledge tool.
    first = found[0][1]
    calls = [c for c in first if c["run_type"] in ("llm", "embedding")]
    assert [(parent(c, sent)["name"], meta(parent(c, sent))["kind"]) for c in calls] == [
        ("interpret", "model"), ("knowledge", "tool"), ("knowledge", "tool")]  # fmt: skip
    [retrieval] = [c for c in first if c["run_type"] == "retriever"]
    assert (parent(retrieval, sent)["name"], meta(parent(retrieval, sent))["kind"]) == (
        "knowledge", "tool")  # fmt: skip
    [recorded_retrieval] = [e["retrieval"] for e in runs[0]["events"] if e["type"] == "retrieval"]
    assert retrieval["inputs"] == {"decision": "retrieve"}
    assert (retrieval["outputs"]["method"], retrieval["outputs"]["semantic"]) == ("hybrid", "used")
    assert retrieval["outputs"]["document_count"] == recorded_retrieval["documents"]
    assert [s["name"] for s in meta(retrieval)["stages"]] == [
        s["name"] for s in recorded_retrieval["steps"]]  # fmt: skip
    tool = parent(retrieval, sent)
    assert parent(tool, sent)["name"] == "knowledge" and meta(parent(tool, sent))["kind"] == "node"
    # 2: the failed call and the fallback, with the reasoning token count only.
    failed, fell_back = (c for c in found[1][1] if c["run_type"] == "llm")
    assert (failed["name"], failed["error"], meta(failed)["outcome"]) == (
        "cerebras", "provider:unavailable", "unavailable")  # fmt: skip
    assert (fell_back["name"], meta(fell_back)["fallback"], "error" in fell_back) == (
        "gemini", True, False)  # fmt: skip
    assert fell_back["outputs"]["usage_metadata"]["output_token_details"] == {"reasoning": 4}
    # 3: a button: no model, no provider call.
    assert not [c for c in found[2][1] if c["run_type"] in ("llm", "embedding")]
    assert counters(history)["trace_exports"] == {"sent": 3}


def test_order_review_pause_resumption_and_confirmation_are_traced(
    make_app: AppFactory, sessions: list[CapturingSession]
) -> None:
    app = make_app()
    review_key, confirm_key = new_key("review-secret"), new_key("confirm-secret")
    with TestClient(app) as client:
        public_id = seat(client)
        first = review(client, BUSY_ORDER, requestKey=review_key, specialInstructions=NOTE)
        served = decide(client, first, kind="serve", foodId="idli", mode="split")
        ready = decide(client, served, kind="continue")
        placed = confirm(client, ready, confirm_key)
        assert placed.status_code == 201
        order_id = placed.json()["orderId"]
        assert confirm(client, ready, confirm_key).json()["replayed"] is True
        token = session_token(client)
        runs = recorded(client)
        history = app.state.workflow_history

    [session] = sessions
    sent = assert_sanitized(
        session,
        forbidden=["peanuts", "555-123", EMAIL, "allergic", review_key, confirm_key, token,
                   public_id, order_id, first["reviewId"], "Paise", "price", "special",
                   LANGSMITH_KEY],
        foreign_ids=identifiers(runs),
    )  # fmt: skip
    found = traces(sent)
    assert [(meta(root)["workflow"], meta(root)["trigger"], meta(root)["status"],
             meta(root)["outcome"], meta(root)["replayed"]) for root, _ in found] == [
        ("order_review", "review", "waiting_for_customer", "started", False),
        ("order_decision", "decision:serve", "waiting_for_customer", "applied", False),
        ("order_decision", "decision:continue", "waiting_for_customer", "applied", False),
        ("order_confirm", "confirm", "completed", "confirmed", False),
        ("order_confirm", "confirm", "completed", "confirmed", True),
    ]  # fmt: skip
    for (root, children), run in zip(found, runs, strict=True):
        assert steps_of(children) == recorded_steps(run)
        assert meta(root).get("human_approval") == run["humanApproval"]

    def human(children: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [c["outputs"] for c in children if c["name"] == "human_approval"]

    # The pause: the request check, the kitchen engine's checks inside evaluate, the wait.
    paused = found[0][1]
    assert human(paused) == [{"state": "waiting", "review_version": 1, "pending": 2}]
    checks = {c["name"]: c for c in paused if meta(c).get("kind") == "check"}
    assert set(checks) == {"review", "availability", "kitchen", "timing"}
    assert parent(checks["review"], sent) is found[0][0]
    for name in ("availability", "kitchen", "timing"):
        assert parent(checks[name], sent)["name"] == "evaluate"
    assert checks["kitchen"]["outputs"]["details"]["busy"] is True
    [waiting] = [c for c in paused if c["name"] == "await_customer"]
    assert waiting["outputs"] == {"status": "waiting"}
    # The resumptions: the guest's decision, then the next pause.
    assert human(found[1][1]) == [
        {"state": "received", "decision": "serve", "review_version": 1},
        {"state": "waiting", "review_version": 2, "pending": 1},
    ]  # fmt: skip
    assert human(found[3][1]) == [{"state": "received", "decision": "confirm",
                                   "review_version": 3}]  # fmt: skip
    assert ("execute", "node", "completed") in steps_of(found[3][1])
    assert found[4][1] == []  # the replay: a stored result, nothing ran
    assert counters(history)["trace_exports"] == {"sent": 5}


def test_ambient_sdk_variables_neither_trace_the_graph_nor_redirect_the_export(
    make_app: AppFactory,
    sessions: list[CapturingSession],
    constructed: list[object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    profile = tmp_path / "langsmith-profile.json"
    profile.write_text(json.dumps({"current_profile": "default", "profiles": {"default": {
        "api_url": "https://profile.test", "api_key": "profile-dummy-key-000"}}}))  # fmt: skip
    ambient = {
        "LANGSMITH_TRACING": "true",
        "LANGCHAIN_TRACING_V2": "true",
        "LANGSMITH_API_KEY": LANGSMITH_KEY,  # the app's own setting, shared with the SDK
        "LANGCHAIN_API_KEY": "ambient-langchain-dummy-key",
        "LANGSMITH_RUNS_ENDPOINTS": json.dumps({"https://replica.test": "replica-dummy-key"}),
        "LANGSMITH_WORKSPACE_ID": "11111111-1111-1111-1111-111111111111",
        "LANGCHAIN_PROJECT": "ambient-project",
        "LANGSMITH_HIDE_INPUTS": "true",
        "LANGSMITH_HIDE_OUTPUTS": "true",
        "LANGSMITH_HIDE_METADATA": "true",
        "LANGSMITH_TRACING_SAMPLING_RATE": "0",
        "LANGSMITH_TRACING_MODE": "otel",
        "LANGSMITH_CONFIG_FILE": str(profile),
    }
    for name, value in ambient.items():
        monkeypatch.setenv(name, value)
    assert tracing_is_enabled() is True
    inside: list[bool] = []  # tracing as seen inside each graph

    knowledge, load = SessionTools.knowledge, OrderStore.load

    async def knowledge_spy(*args: Any, **kwargs: Any) -> Any:  # in the assistant graph
        inside.append(bool(tracing_is_enabled()))
        return await knowledge(*args, **kwargs)

    def load_spy(*args: Any, **kwargs: Any) -> Any:  # in the order graph
        inside.append(bool(tracing_is_enabled()))
        return load(*args, **kwargs)

    monkeypatch.setattr(SessionTools, "knowledge", knowledge_spy)
    monkeypatch.setattr(OrderStore, "load", load_spy)
    sent_elsewhere: list[str] = []
    real_send = requests.Session.send

    def send(self: requests.Session, request: Any, **kwargs: Any) -> Any:
        sent_elsewhere.append(str(request.url))
        return real_send(self, request, **kwargs)

    monkeypatch.setattr(requests.Session, "send", send)
    posted: list[str] = []
    monkeypatch.setattr(RunTree, "post", lambda self, *a, **k: posted.append(self.name))
    app = make_app(export=False, langsmith_tracing=True, LANGSMITH_ENDPOINT=ENDPOINT)

    with TestClient(app) as client:
        token, runs = run_a_visit(client)

    # LangGraph's tracing stayed off inside both graphs; nothing else made a client or sent.
    assert inside and not any(inside)
    assert [type(found) for found in constructed] == [CapturingSession]
    assert sent_elsewhere == [] and posted == []
    # Only the configured endpoint, key and project; nothing hidden, sampled out or added.
    [session] = sessions
    forbidden = [token, NOTE, "peanuts", "ambient", "replica", "profile"]
    sent = assert_sanitized(session, forbidden=forbidden, foreign_ids=identifiers(runs))
    found = traces(sent)
    assert len(found) == len(runs) == 3
    for root, _children in found:
        assert root["inputs"]["trigger"] and root["outputs"]["status"]
        assert meta(root)["app"] == "baratie"


def test_runs_endpoints_beside_the_endpoint_turn_the_export_off_safely(
    make_app: AppFactory,
    sessions: list[CapturingSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("LANGSMITH_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("LANGSMITH_RUNS_ENDPOINTS", json.dumps({"https://replica.test": "k" * 12}))
    app = make_app(export=False, langsmith_tracing=True, LANGSMITH_API_KEY=LANGSMITH_KEY)

    with TestClient(app) as client:
        assert app.state.trace_exporter is None
        _token, runs = run_a_visit(client)
        assert len(runs) == 3

    assert all(not session.captured for session in sessions)
    [warning] = [m for m in caplog.messages if m.startswith("LangSmith export stays off")]
    assert "LangSmithUserError" in warning and "replica" not in warning


# --- Failures never reach a guest -----------------------------------------------------------


class _NoSleep:
    """``time`` for the SDK module, without its retry sleeps."""

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)

    @staticmethod
    def sleep(_seconds: float) -> None:
        return None


def test_endpoint_outages_are_counted_logged_once_and_redacted(
    make_app: AppFactory,
    sessions: list[CapturingSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(ls_client, "time", _NoSleep())
    monkeypatch.setattr(tracing, "BACKOFF_SECONDS", (0.01,))
    caplog.set_level(logging.DEBUG)
    app = make_app()

    with TestClient(app) as client:
        [session] = sessions
        refused = requests.ConnectionError(f"refused {ENDPOINT}/runs/batch key {LANGSMITH_KEY}")
        session.reply = lambda: refused
        seat(client)
        assert say(client, "Do you allow pets?")["status"] in ("completed", "partial")
        session.wait_for(3)  # the SDK's three attempts
        session.reply = lambda: response(403, b'{"detail": "' + LANGSMITH_KEY.encode() + b'"}')
        assert say(client, "Is the masala dosa available?")["status"] in ("completed", "partial")
        session.wait_for(4)  # one attempt: a 403 is not retried
        time.sleep(0.05)
        session.reply = lambda: response(200)
        review(client, {"veg-meals": 1})
        session.wait_for(5)
        runs = recorded(client)
        history = app.state.workflow_history

    assert [run["status"] for run in runs] == ["completed", "completed", "waiting_for_customer"]
    assert counters(history)["trace_exports"] == {"failed": 2, "sent": 1}
    failures = [r.getMessage() for r in caplog.records if "export failed" in r.getMessage()]
    assert failures == ["LangSmith export failed (LangSmithConnectionError): 1 trace(s) "
                        "dropped; later batches back off"]  # fmt: skip
    assert any("recovered after 2 failed" in r.getMessage() for r in caplog.records)
    logged = "\n".join(r.getMessage() + str(r.exc_info or "") for r in caplog.records)
    for text in (LANGSMITH_KEY, LANGSMITH_KEY[:5] + "*", "API Key", "/runs/batch", "refused"):
        assert text not in logged, text
    assert not [r for r in caplog.records if r.name == tracing.SDK_LOGGER]  # withheld


def test_sdk_builder_and_sink_failures_change_nothing_the_guest_sees(
    make_app: AppFactory,
    sessions: list[CapturingSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(tracing, "BACKOFF_SECONDS", (0.01,))
    with TestClient(make_app(export=False, folder="plain")) as client:
        seat(client)
        expected = [say(client, "Do you allow pets?")["reply"],
                    review(client, {"veg-meals": 1})["status"]]  # fmt: skip

    app = make_app(folder="failing")
    with TestClient(app) as client:
        exporter: LangSmithExporter = app.state.trace_exporter
        history: WorkflowHistory = app.state.workflow_history

        def counted(label: str) -> None:
            deadline = time.monotonic() + 5
            while label not in counters(history).get("trace_exports", {}):
                assert time.monotonic() < deadline, label
                time.sleep(0.01)

        def broken_sdk(_self: Any, **_kwargs: Any) -> None:
            raise RuntimeError(f"SDK broke with {LANGSMITH_KEY}")

        def broken_builder(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
            raise ValueError("cannot build")

        class BrokenSink:
            def submit(self, *_args: Any, **_kwargs: Any) -> None:
                raise RuntimeError("sink broke")

        seat(client)
        monkeypatch.setattr(ls_client.Client, "batch_ingest_runs", broken_sdk)
        got = [say(client, "Do you allow pets?")["reply"]]
        counted("failed")
        monkeypatch.setattr(tracing, "build_trace", broken_builder)
        got.append(review(client, {"veg-meals": 1})["status"])
        counted("dropped_invalid")
        history.exporter = BrokenSink()
        assert say(client, "Is the masala dosa available?")["status"] in ("completed", "partial")
        history.exporter = exporter
        runs = recorded(client)

    assert got == expected
    assert [run["status"] for run in runs] == ["completed", "waiting_for_customer", "completed"]
    assert counters(history)["trace_exports"] == {"failed": 1, "dropped_invalid": 1,
                                                  "dropped_error": 1}  # fmt: skip
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "LangSmith export failed (RuntimeError)" in logged
    assert LANGSMITH_KEY not in logged and "SDK broke" not in logged


def test_a_client_that_cannot_be_built_leaves_the_export_off(
    make_app: AppFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(**_kwargs: Any) -> None:
        raise ValueError(f"bad key {LANGSMITH_KEY}")

    monkeypatch.setattr(tracing, "Client", refuse)
    app = make_app()
    with TestClient(app) as client:
        assert app.state.trace_exporter is None
        _token, runs = run_a_visit(client)
        assert len(runs) == 3
    assert "LangSmith export stays off: ValueError" in caplog.messages
    assert LANGSMITH_KEY not in "\n".join(caplog.messages)


# --- Bounds and shutdown --------------------------------------------------------------------


def exporter_with(session: CapturingSession, metrics: OperationalMetrics,
                  **limits: Any) -> LangSmithExporter:  # fmt: skip
    return LangSmithExporter(api_key=SecretStr(LANGSMITH_KEY), endpoint=ENDPOINT,
                             project="baratie", models=MODELS, metrics=metrics,
                             session=session, **limits)  # fmt: skip


def history_with(exporter: LangSmithExporter, metrics: OperationalMetrics,
                 clock: FakeClock) -> WorkflowHistory:  # fmt: skip
    return WorkflowHistory(clock=clock, metrics=metrics, max_sessions=4, runs_per_session=100,
                           retention=timedelta(minutes=30), max_streams=2,
                           exporter=exporter)  # fmt: skip


def finish_run(history: WorkflowHistory, steps: int = 1) -> float:
    """Record and finish one run. Returns how long ``finish`` took, in seconds."""
    run = history.begin("public-session", "assistant_turn", trigger="message")
    for _ in range(steps):
        run.step_started("supervisor", "node")
        run.step_completed("supervisor", "node", "completed", 1, "rules: 1 branch")
    started = time.perf_counter()
    run.finish("completed", outcome="completed")
    return time.perf_counter() - started


def test_a_blocked_endpoint_never_blocks_a_workflow_and_shutdown_is_bounded(
    clock: FakeClock,
) -> None:
    metrics = OperationalMetrics()
    session = CapturingSession()
    session.gate = threading.Event()
    exporter = exporter_with(session, metrics, max_queued=3, batch_size=2, max_runs_per_trace=4)
    history = history_with(exporter, metrics, clock)
    try:
        assert finish_run(history, steps=10) < 0.1
        session.wait_for(1)  # the worker is now stuck in the request
        durations = [finish_run(history) for _ in range(5)]
        assert max(durations) < 0.1 and exporter.queued == 3
        assert metrics.snapshot()["counters"]["trace_exports"] == {"dropped_queue_full": 2}

        started = time.monotonic()
        assert exporter.close(timeout=0.2) is False  # still sending: it stops waiting
        assert time.monotonic() - started < 1.0
        finish_run(history)
        assert metrics.snapshot()["counters"]["trace_exports"] == {
            "dropped_queue_full": 2, "dropped_shutdown": 3, "dropped_closed": 1}  # fmt: skip
    finally:
        session.gate.set()
    exporter._thread.join(5)
    assert not exporter._thread.is_alive()
    # The one trace sent was cut at 4 runs (the root and 3 steps) and says so.
    [(root, children)] = traces(session.runs())
    assert len(children) == 3 and meta(root)["complete"] is False
    assert metrics.snapshot()["counters"]["trace_exports"]["sent"] == 1


def test_batches_are_bounded_and_shutdown_sends_what_is_queued(clock: FakeClock) -> None:
    metrics = OperationalMetrics()
    session = CapturingSession()
    session.gate = threading.Event()
    exporter = exporter_with(session, metrics, batch_size=2)
    history = history_with(exporter, metrics, clock)
    finish_run(history)
    session.wait_for(1)
    for _ in range(4):
        finish_run(history)
    assert exporter.queued == 4
    session.gate.set()
    assert exporter.close(timeout=2.0) is True
    assert [len(batch["post"]) // 2 for batch in session.batches()] == [1, 2, 2]  # root + 1 step
    assert metrics.snapshot()["counters"]["trace_exports"] == {"sent": 5}
    assert exporter._log_filter not in logging.getLogger(tracing.SDK_LOGGER).filters


class ClosedCountingSession(CapturingSession):
    def __init__(self) -> None:
        super().__init__()
        self.closes = 0

    def close(self) -> None:
        self.closes += 1
        super().close()


def test_a_closed_client_logs_nothing_later_when_garbage_collected(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The SDK client's own finalizer (``weakref.finalize(client, close_session, ...)``)
    runs while the exporter's log filter is on, not at some later garbage collection
    after the filter is gone: a forced collection afterwards logs nothing."""
    caplog.set_level(logging.DEBUG)
    sdk_logger = logging.getLogger(tracing.SDK_LOGGER)
    filters_before = list(sdk_logger.filters)
    gc.collect()  # garbage of earlier tests is not this test's
    gc.disable()  # nothing is collected before the test asks
    try:
        session = ClosedCountingSession()
        exporter = exporter_with(session, OperationalMetrics())
        client = weakref.ref(exporter._client)
        assert tracing._pending_finalizers(exporter._client)  # the SDK registered one
        assert exporter.close(timeout=2.0) is True
        assert not tracing._pending_finalizers(exporter._client)
        assert sdk_logger.filters == filters_before  # the filter is off again
        assert session.closes >= 1
        caplog.clear()
        del exporter
        # The client is held by reference cycles: only the collector frees it.
        assert client() is not None
        gc.collect()
        assert client() is None
    finally:
        gc.enable()
    assert not [r for r in caplog.records if r.name.startswith("langsmith")]
    assert sdk_logger.filters == filters_before


def test_a_failed_worker_start_closes_the_client_and_takes_the_filter_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    sdk_logger = logging.getLogger(tracing.SDK_LOGGER)
    filters_before = list(sdk_logger.filters)
    made: list[weakref.ref[Any]] = []
    real = LangSmithExporter._new_client

    def tracked(self: LangSmithExporter, api_key: str, session: requests.Session) -> Any:
        client = real(self, api_key, session)
        made.append(weakref.ref(client))
        return client

    def no_thread(_self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(LangSmithExporter, "_new_client", tracked)
    monkeypatch.setattr(threading.Thread, "start", no_thread)
    gc.collect()
    with pytest.raises(RuntimeError, match="can't start new thread"):
        exporter_with(CapturingSession(), OperationalMetrics())
    [client] = made
    assert client() is None or not tracing._pending_finalizers(client())
    caplog.clear()
    gc.collect()
    assert client() is None
    assert not [r for r in caplog.records if r.name.startswith("langsmith")]
    assert sdk_logger.filters == filters_before


def test_after_a_failure_the_next_batch_waits_and_shutdown_drops_it(clock: FakeClock) -> None:
    metrics = OperationalMetrics()
    session = CapturingSession()
    session.reply = lambda: response(403)
    exporter = exporter_with(session, metrics, backoff=(60.0,))
    history = history_with(exporter, metrics, clock)
    finish_run(history)
    session.wait_for(1)
    finish_run(history)
    finish_run(history)
    time.sleep(0.1)
    assert len(session.captured) == 1 and exporter.queued == 2  # backing off
    started = time.monotonic()
    assert exporter.close(timeout=2.0) is True
    assert time.monotonic() - started < 1.0  # the wait ends with the shutdown
    assert len(session.captured) == 1
    assert metrics.snapshot()["counters"]["trace_exports"] == {"failed": 1,
                                                               "dropped_shutdown": 2}  # fmt: skip


# --- The allowlists -------------------------------------------------------------------------


def test_values_outside_the_allowlists_are_sent_as_other_and_text_never(clock: FakeClock) -> None:
    metrics = OperationalMetrics()
    history = WorkflowHistory(clock=clock, metrics=metrics, max_sessions=2, runs_per_session=5,
                              retention=timedelta(minutes=30), max_streams=1)  # fmt: skip
    turn_id, review_id = uuid.uuid4().hex, uuid.uuid4().hex
    run = history.begin("public-session", "order_review", trigger="action:made_up",
                        turn_id=turn_id, review_id=review_id)  # fmt: skip
    run.correlate(order_id="BR0123456789")
    run.describe(intent="MADE_UP_INTENT", intents=["FOOD_ORDER", "MADE_UP_INTENT"],
                 ai_unavailable="made_up_limit")  # fmt: skip
    run.step_started("knowledge", "node")
    run.step_started("knowledge", "tool")
    run.provider_call(CallRecord(provider="gemini", model="secret-model-x", outcome="ok",
                                 usage=Usage(input_tokens=5, output_tokens=2),
                                 duration_ms=7))  # fmt: skip
    run.provider_call(CallRecord(provider="gemini", model="gemini-3.5-flash-lite-preview-09-2025",
                                 outcome=ErrorKind.TIMEOUT, usage=Usage(), duration_ms=3,
                                 fallback=True))  # fmt: skip
    run.retrieval({"decision": "retrieve", "method": "keyword", "semantic": "made_up_state",
                   "grade": "sufficient", "cycles": 1, "corrected": False, "documents": 2,
                   "duration_ms": 4, "answer": "answered", "generation": "quoted",
                   "citations": 1, "problems": ["made_up_problem"],
                   "steps": [{"name": "bm25", "status": "completed", "duration_ms": 1, "cycle": 1,
                              "summary": "Jane Doe asked about dosa"}]})  # fmt: skip
    run.step_completed("knowledge", "tool", "completed", 9, "Jane Doe asked about dosa")
    run.step_completed("knowledge", "node", "failed", 9, "zz_made_up_code")
    run.human_input("waiting", version=2, pending=1)
    run.finish("failed", outcome="weird_outcome", error="zz_made_up_code")
    [summary] = history.runs("public-session").runs
    events = [json.dumps(e) for e in history.run("public-session", summary.run_id)[1]]

    runs = build_trace(summary, events, project="baratie", models=MODELS)
    body = json.dumps(runs, default=str)
    for text in ("Jane Doe", "secret-model-x", "made_up", "MADE_UP", "zz_made_up", "weird",
                 turn_id, review_id, summary.run_id, "BR0123456789", "public-session"):  # fmt: skip
        assert text not in body, text
    [(root, children)] = traces(runs)
    md = meta(root)
    assert (md["trigger"], md["outcome"], md["error"], md["intent"], md["ai_unavailable"]) == (
        "other", "other", "other", "other", "other")  # fmt: skip
    assert md["intents"] == ["FOOD_ORDER", "other"] and md["errors"][0] == "other"
    assert md["models"] == ["other", "gemini-3.5-flash-lite-preview-09-2025"]
    assert (root["error"], root["outputs"]["error"]) == ("other", "other")
    names = [(c["name"], c["run_type"]) for c in children]
    assert names == [("knowledge", "chain"), ("knowledge", "tool"), ("gemini", "llm"),
                     ("gemini", "llm"), ("retrieval", "retriever"),
                     ("human_approval", "chain")]  # fmt: skip
    node, tool, call, timeout, retrieval, human = children
    assert parent(tool, runs) is node and parent(call, runs) is tool
    assert parent(retrieval, runs) is tool and parent(human, runs) is root
    assert meta(call)["ls_model_name"] == "other"
    assert call["outputs"]["usage_metadata"] == {"input_tokens": 5, "output_tokens": 2,
                                                 "total_tokens": 7}  # fmt: skip
    assert (timeout["error"], meta(timeout)["outcome"], timeout["outputs"]) == (
        "provider:timeout", "timeout", {})  # fmt: skip
    assert retrieval["outputs"]["semantic"] == "other"
    assert retrieval["outputs"]["problem_count"] == 1
    assert meta(retrieval)["stages"] == [{"name": "bm25", "status": "completed",
                                          "duration_ms": 1, "cycle": 1}]  # fmt: skip
    assert node["error"] == "step_failed" and "summary" not in json.dumps(node, default=str)
    assert human["outputs"] == {"state": "waiting", "review_version": 2, "pending": 1}
    assert md["complete"] is True


# --- Startup and shutdown -------------------------------------------------------------------


class FakeSdkClient:
    """Stands in for ``langsmith.Client``: records what the exporter does with it, sends
    nothing."""

    def __init__(self, **options: Any) -> None:
        self.options = options
        self.batches: list[list[dict[str, Any]]] = []
        self.closed = 0

    def batch_ingest_runs(self, *, create: list[dict[str, Any]]) -> None:
        self.batches.append(create)

    def close(self, timeout: float | None = None) -> None:
        self.closed += 1


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> list[FakeSdkClient]:
    made: list[FakeSdkClient] = []

    def build(**options: Any) -> FakeSdkClient:
        made.append(FakeSdkClient(**options))
        return made[-1]

    monkeypatch.setattr(tracing, "Client", build)
    return made


def export_workers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "langsmith-export" and t.is_alive()]


def sdk_log_filters() -> list[logging.Filter]:
    return [f for f in logging.getLogger(tracing.SDK_LOGGER).filters
            if isinstance(f, tracing._WithheldSdkLog)]  # fmt: skip


def broken(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("startup step failed")


@pytest.mark.parametrize(
    "step", ["build_ai_services", "build_knowledge_services", "build_orchestrator"]
)
def test_a_failed_startup_leaves_no_export_worker_client_or_log_filter(
    make_app: AppFactory,
    fake_sdk: list[FakeSdkClient],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    assert export_workers() == [] and sdk_log_filters() == []
    app = make_app()  # export on, with a key
    monkeypatch.setattr(main_module, step, broken)

    with pytest.raises(RuntimeError, match="startup step failed"), TestClient(app):
        pass

    assert export_workers() == [] and sdk_log_filters() == []
    assert all(client.closed == 1 for client in fake_sdk)
    assert app.state.trace_exporter is None


def test_a_worker_that_cannot_start_closes_its_client_and_the_app_runs_without_export(
    make_app: AppFactory,
    fake_sdk: list[FakeSdkClient],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    real_start = threading.Thread.start

    def start(self: threading.Thread) -> None:
        if self.name == "langsmith-export":
            raise RuntimeError("can't start new thread")
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    app = make_app()

    with TestClient(app) as client:
        assert app.state.trace_exporter is None
        _token, runs = run_a_visit(client)
        assert len(runs) == 3
        history = app.state.workflow_history

    [sdk] = fake_sdk  # made, never used, closed once
    assert (sdk.closed, sdk.batches) == (1, [])
    assert export_workers() == [] and sdk_log_filters() == []
    assert "trace_exports" not in counters(history)
    assert "LangSmith export stays off: RuntimeError" in caplog.messages


def test_normal_shutdown_closes_the_exporter_once(
    make_app: AppFactory, fake_sdk: list[FakeSdkClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    closes: list[float] = []
    real_close = LangSmithExporter.close

    def close(self: LangSmithExporter, timeout: float = tracing.SHUTDOWN_SECONDS) -> bool:
        closes.append(timeout)
        return real_close(self, timeout)

    monkeypatch.setattr(LangSmithExporter, "close", close)
    app = make_app()

    with TestClient(app) as client:
        exporter = app.state.trace_exporter
        assert isinstance(exporter, LangSmithExporter)
        assert app.state.workflow_history.exporter is exporter
        assert len(export_workers()) == 1 and len(sdk_log_filters()) == 1
        _token, runs = run_a_visit(client)
        history = app.state.workflow_history

    [sdk] = fake_sdk
    assert closes == [tracing.SHUTDOWN_SECONDS]
    assert sdk.closed == 1
    assert export_workers() == [] and sdk_log_filters() == []
    assert app.state.trace_exporter is None
    # Everything finished before shutdown was sent: one trace per run.
    roots = [run for batch in sdk.batches for run in batch if "parent_run_id" not in run]
    assert [meta(root)["workflow"] for root in roots] == [run["kind"] for run in runs]
    assert counters(history)["trace_exports"] == {"sent": 3}
