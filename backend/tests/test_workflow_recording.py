"""Assistant turns recorded in the workflow history: real requests, real graph, mock providers.

The real app on a temporary database with explicit settings (no ``backend/.env``).
Live AI calls are on with dummy keys, but every provider request goes to
``FakeProviders`` (a mock transport that fails on any request it was not told to
expect) and ``conftest`` blocks real sockets. Live streams are read over ASGI on the
test's own event loop, so events are seen while the turn is still running.
"""

import asyncio
import itertools
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.main import create_app
from app.observability.history import WorkflowHistory
from app.orchestration.tools import SessionTools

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
from .support import FakeClock
from .workflow_support import Frame, Stream, drive, history_of, join, running

AppFactory = Callable[..., FastAPI]

CUSTOMER_TEXT = "I'm allergic to peanuts, call me on 555-123-4567"
EMAIL = "guest@example.com"
REASONING = "The guest seems hungry so I will pick conversation"
WARMING = "I fancy something warming"
CUISINE = "What kind of food does Baratie serve?"
SUGGEST = {"courses": ["drink"], "food_type": None, "spice": None, "max_price_rupees": 50,
           "price_inclusive": True, "max_minutes": None, "time_inclusive": True,
           "quick": False, "current_weather": False}  # fmt: skip
NO_TOKENS = {"input": None, "output": None, "reasoning": None, "cachedInput": None}
_keys = itertools.count(1)


def new_key() -> str:
    return f"recording-{next(_keys):08d}"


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

    def factory(*, folder: str = "data", **overrides: Any) -> FastAPI:
        values = {"ai_live_calls": True, "CEREBRAS_API_KEY": CEREBRAS_KEY,
                  "rag_semantic_search": False, **overrides}  # fmt: skip
        settings = Settings(
            _env_file=None, database_path=tmp_path / folder / "baratie.sqlite3", **values
        )
        assert settings.database_path.resolve().is_relative_to(tmp_path.resolve())
        return create_app(settings, clock=clock)

    return factory


@pytest.fixture
def client(make_app: AppFactory) -> Iterator[TestClient]:
    with TestClient(make_app()) as test_client:
        yield test_client


def seat(client: TestClient) -> str:
    response = client.post("/api/sessions", json={"tableId": "T3"})
    assert response.status_code == 201
    return response.json()["sessionId"]


def say(client: TestClient, message: str, key: str | None = None) -> dict[str, Any]:
    body = {"requestKey": key or new_key(), "message": message}
    response = client.post("/api/assistant/message", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def act(client: TestClient, action: dict[str, Any], key: str | None = None) -> dict[str, Any]:
    body = {"requestKey": key or new_key(), "action": action}
    response = client.post("/api/assistant/message", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def runs(client: TestClient | Any) -> list[dict[str, Any]]:
    response = client.get("/api/workflow/runs")
    assert response.status_code == 200
    return response.json()["runs"]


def events(client: TestClient, run_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/workflow/runs/{run_id}")
    assert response.status_code == 200
    return response.json()["events"]


def completed_steps(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event["step"] for event in found if event["type"] == "step_completed"]


def tool_reply(name: str, arguments: dict[str, Any]) -> httpx2.Response:
    return cerebras_tool_calls(("call_1", name, json.dumps(arguments)))


def grounded(answer: str, sources: list[int]) -> httpx2.Response:
    return cerebras_text(json.dumps({"answerable": True, "answer": answer, "sources": sources}))


def gated(reply: httpx2.Response, release: asyncio.Event) -> Any:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        await release.wait()
        return reply

    return handler


async def until_done(stream: Stream) -> list[Frame]:
    """Frames up to and including the next ``run_completed``."""
    frames = [await stream.next()]
    while frames[-1].event != "run_completed":
        frames.append(await stream.next())
    return frames


# --- What ran is what is recorded ----------------------------------------------------------


def test_rules_only_turns_and_actions_are_recorded_as_they_ran(
    client: TestClient, providers: FakeProviders
) -> None:
    seat(client)
    body = say(client, "Is the masala dosa available?")
    act(client, {"type": "recommend", "courses": ["breakfast"]})

    message_run, action_run = runs(client)
    assert (message_run["kind"], message_run["trigger"]) == ("assistant_turn", "message")
    assert (message_run["status"], message_run["outcome"], message_run["route"]) == (
        "completed",
        body["status"],
        "rules",
    )
    assert message_run["intent"] == body["intent"] == "AVAILABILITY_QUERY"
    assert message_run["correlation"]["turnId"] == body["turnId"]
    assert message_run["replayed"] is False and message_run["humanApproval"] is None
    metrics = message_run["metrics"]
    assert (metrics["llmCalls"], metrics["embeddingCalls"], metrics["providerCalls"]) == (0, 0, 0)
    assert metrics["tokens"] == NO_TOKENS  # nothing measured: unknown, never 0
    # The server clock (app.service_hours) is read first: a local read, recorded as a tool.
    assert metrics["tools"] == ["clock", "availability"] and metrics["toolCalls"] == 2
    assert metrics["providers"] == metrics["models"] == metrics["errors"] == []
    assert metrics["retrieval"] is None and metrics["durationMs"] is not None
    execution = body["execution"]["steps"]
    assert metrics["steps"] == len(execution)

    found = events(client, message_run["runId"])
    assert found[0]["type"] == "run_started" and found[0]["run"]["status"] == "running"
    assert found[-1]["type"] == "run_completed" and found[-1]["run"]["status"] == "completed"
    assert {event["type"] for event in found} == {"run_started", "step_started",
                                                  "step_completed", "run_completed"}  # fmt: skip
    # The recorded steps are the response's own steps: same order, statuses, durations
    # and code-written details.
    assert [(s["node"], s["kind"], s["status"], s["durationMs"], s["summary"])
            for s in completed_steps(found)] == [
        (s["name"], s["kind"], s["status"], s["durationMs"], s["detail"]) for s in execution
    ]  # fmt: skip
    started = {(e["step"]["node"], e["step"]["kind"]): e["seq"] for e in found
               if e["type"] == "step_started"}  # fmt: skip
    ended = {(e["step"]["node"], e["step"]["kind"]): e["seq"] for e in found
             if e["type"] == "step_completed"}  # fmt: skip
    assert started.keys() == ended.keys()
    assert all(started[step] < ended[step] for step in started)

    assert (action_run["trigger"], action_run["route"]) == ("action:recommend", "action")
    assert action_run["metrics"]["tools"] == ["clock", "kitchen"]
    nodes = [step["node"] for step in completed_steps(events(client, action_run["runId"]))]
    assert "recommend" in nodes and nodes[-1] == "respond"
    assert providers.requests == []


def test_the_live_stream_sees_a_model_routed_turn_while_it_runs(
    make_app: AppFactory, providers: FakeProviders
) -> None:
    app = make_app()
    release = asyncio.Event()
    providers.queue("cerebras", gated(tool_reply("suggest_dishes", SUGGEST), release))

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            stream = await Stream(app, guest.token).open()
            await stream.next()  # ready
            post = asyncio.create_task(
                guest.http.post(
                    "/api/assistant/message", json={"requestKey": new_key(), "message": WARMING}
                )
            )
            early = await stream.events(7)
            assert [(f.event, f.data.get("step", {}).get("node"), f.data.get("step", {}).get(
                "kind")) for f in early] == [
                ("run_started", None, None),
                ("step_started", "supervisor", "node"),
                ("step_completed", "supervisor", "node"),
                # Only the model can place it, so the server clock is read for it.
                ("step_started", "clock", "tool"),
                ("step_completed", "clock", "tool"),
                ("step_started", "interpret", "node"),
                ("step_started", "interpret", "model"),
            ]  # fmt: skip
            # The model call is still waiting: the run is running and already recorded.
            await asyncio.sleep(0.05)
            assert not post.done()
            [held] = (await guest.http.get("/api/workflow/runs")).json()["runs"]
            assert (held["status"], held["metrics"]["durationMs"]) == ("running", None)

            release.set()
            rest = await until_done(stream)
            response = await post
            assert response.status_code == 200
            body = response.json()
            call = next(f.data["call"] for f in rest if f.event == "provider_call")
            assert call == {**call, "provider": "cerebras", "model": "gpt-oss-120b",
                            "purpose": "generation", "outcome": "ok", "fallback": False,
                            "tokens": {"input": 60, "output": 20, "reasoning": None,
                                       "cachedInput": None}}  # fmt: skip
            model = next(f.data["step"] for f in rest if f.event == "step_completed")
            assert (model["node"], model["kind"], model["status"]) == (
                "interpret",
                "model",
                "completed",
            )
            run = rest[-1].data["run"]
            assert (run["status"], run["route"], run["intent"]) == (
                "completed",
                "model",
                body["intent"],
            )
            metrics = run["metrics"]
            assert metrics["llmCalls"] == metrics["providerCalls"] == 1
            assert metrics["providerCalls"] == body["execution"]["providerCalls"]
            assert (metrics["providers"], metrics["models"]) == (["cerebras"], ["gpt-oss-120b"])
            assert metrics["tokens"] == call["tokens"]
            seqs = [int(f.id.split("-")[1]) for f in [*early, *rest]]  # type: ignore[union-attr]
            assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
            await stream.disconnect()

    drive(scenario())


def test_retrieval_with_embedding_and_generation_is_measured(
    make_app: AppFactory, providers: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(
        GEMINI_API_KEY=GEMINI_KEY, rag_semantic_search=True, **use_frozen_knowledge(monkeypatch)
    )
    providers.queue("cerebras", tool_reply("restaurant_question", {"topic": "dish_info"}))
    providers.queue("gemini", FakeEmbeddings()._handle)  # the query embedding
    answer = "Baratie is a South Indian kitchen serving idli, dosa, biryani and desserts."
    providers.queue("cerebras", grounded(answer, [1]))

    with TestClient(app) as client:
        seat(client)
        body = say(client, CUISINE)
        [run] = runs(client)
        found = events(client, run["runId"])

    calls = [event["call"] for event in found if event["type"] == "provider_call"]
    assert [(c["provider"], c["purpose"], c["outcome"]) for c in calls] == [
        ("cerebras", "generation", "ok"),  # routing
        ("gemini", "embedding", "ok"),  # the query embedding
        ("cerebras", "generation", "ok"),  # the grounded answer
    ]
    assert calls[1]["model"] == "gemini-embedding-2"
    [retrieval] = [event["retrieval"] for event in found if event["type"] == "retrieval"]
    assert (retrieval["decision"], retrieval["method"], retrieval["semantic"]) == (
        "retrieve",
        "hybrid",
        "used",
    )
    assert retrieval["generation"] == "llm" and retrieval["documents"] >= 1
    names = [step["name"] for step in retrieval["steps"]]
    assert {"query_analysis", "bm25", "semantic", "rrf", "rerank", "relevance",
            "generation"} <= set(names)  # fmt: skip
    assert all(step["durationMs"] >= 0 for step in retrieval["steps"])
    # The retrieval event comes from inside the knowledge tool, before it ends.
    order = [(e["type"], e.get("step", {}).get("node"), e.get("step", {}).get("kind"))
             for e in found]  # fmt: skip
    assert order.index(("retrieval", None, None)) < order.index(
        ("step_completed", "knowledge", "tool")
    )

    metrics = run["metrics"]
    assert (metrics["llmCalls"], metrics["embeddingCalls"], metrics["providerCalls"]) == (2, 1, 3)
    assert metrics["providerCalls"] == body["execution"]["providerCalls"]
    assert metrics["retrieval"] == {"method": "hybrid", "semantic": "used",
                                    "documents": retrieval["documents"],
                                    "durationMs": retrieval["durationMs"]}  # fmt: skip
    # 60 + 20 routing, 7 embedding, 40 + 12 (8 cached, 5 reasoning) answer.
    assert metrics["tokens"] == {"input": 107, "output": 32, "reasoning": 5, "cachedInput": 8}
    # Only the model could place it, so the server clock was read before routing.
    assert metrics["tools"] == ["clock", "knowledge"]
    assert len(providers.requests) == 3


def test_provider_fallback_and_failures_are_recorded(
    make_app: AppFactory, providers: FakeProviders
) -> None:
    app = make_app(GEMINI_API_KEY=GEMINI_KEY)
    providers.queue("cerebras", json_reply({}, 503))
    providers.queue(
        "gemini",
        gemini_parts(
            {"text": REASONING, "thought": True},
            {"functionCall": {"name": "suggest_dishes", "args": SUGGEST}},
        ),
    )
    providers.queue("gemini", json_reply({}, 500))

    with TestClient(app) as client:
        seat(client)
        fell_back = say(client, WARMING)
        failed = say(client, "what?")
        first, second = runs(client)
        first_events = events(client, first["runId"])
        second_events = events(client, second["runId"])

    calls = [e["call"] for e in first_events if e["type"] == "provider_call"]
    assert [(c["provider"], c["outcome"], c["fallback"]) for c in calls] == [
        ("cerebras", "unavailable", False),
        ("gemini", "ok", True),
    ]
    assert calls[1]["model"] == "gemini-3.5-flash-lite"
    assert calls[1]["tokens"]["reasoning"] == 4  # a count only; the thought text is not kept
    assert (first["status"], first["route"], fell_back["route"]) == ("completed", "model", "model")
    assert first["metrics"]["fallbacks"] == 1
    assert first["metrics"]["providers"] == ["cerebras", "gemini"]
    assert first["metrics"]["errors"] == ["provider:unavailable"]

    assert failed["status"] == "needs_clarification"
    assert (second["status"], second["outcome"]) == ("waiting_for_customer", "needs_clarification")
    # Cerebras is cooling down after its 503, so nothing is sent to it: only Gemini's
    # failed call is recorded, and it is not a fallback.
    second_calls = [e["call"] for e in second_events if e["type"] == "provider_call"]
    assert [(c["provider"], c["outcome"], c["fallback"]) for c in second_calls] == [
        ("gemini", "unavailable", False)
    ]
    assert (second["metrics"]["llmCalls"], second["metrics"]["fallbacks"]) == (1, 0)
    assert second["metrics"]["errors"] == ["provider:unavailable", "ai_unavailable:failed"]
    model = [s for s in completed_steps(second_events) if s["kind"] == "model"]
    assert [(s["node"], s["status"]) for s in model] == [("interpret", "failed")]
    assert REASONING not in json.dumps(first_events)


def test_turns_without_a_model_and_failing_tools_say_why(
    make_app: AppFactory, providers: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(max_ai_messages_per_session=1)

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(f"database said {CUSTOMER_TEXT}")

    providers.queue("cerebras", tool_reply("suggest_dishes", SUGGEST))

    with TestClient(app) as client:
        seat(client)
        say(client, WARMING)  # uses the session's one AI message
        limited = say(client, "what?")
        monkeypatch.setattr(SessionTools, "availability", broken)
        tool_failed = say(client, "Is the idli available?")
        _, no_model, failing = runs(client)
        failing_events = events(client, failing["runId"])
        no_model_events = events(client, no_model["runId"])

    assert limited["execution"]["ai"] == {"available": False, "reason": "session_messages"}
    assert no_model["aiUnavailable"] == "session_messages"
    assert no_model["metrics"]["providerCalls"] == 0 and no_model["metrics"]["errors"] == [
        "limit:session_messages"
    ]
    assert not any(e["step"]["kind"] == "model" for e in no_model_events if "step" in e)

    assert tool_failed["status"] == failing["outcome"]
    assert failing["metrics"]["errors"] == ["tool_error"]
    failed = [(s["node"], s["kind"], s["status"]) for s in completed_steps(failing_events)
              if s["status"] == "failed"]  # fmt: skip
    assert failed == [("availability", "tool", "failed"), ("availability", "node", "failed")]
    assert "peanuts" not in json.dumps(failing_events) and "database said" not in json.dumps(
        failing
    )
    assert len(providers.requests) == 1


def test_a_cancelled_turn_ends_its_run_and_its_open_steps(
    make_app: AppFactory, providers: FakeProviders
) -> None:
    app = make_app()
    never = asyncio.Event()
    providers.queue("cerebras", gated(tool_reply("suggest_dishes", SUGGEST), never))
    providers.queue("cerebras", tool_reply("suggest_dishes", SUGGEST))

    async def scenario() -> None:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            stream = await Stream(app, guest.token).open()
            await stream.next()  # ready
            body = {"requestKey": new_key(), "message": WARMING}
            post = asyncio.create_task(guest.http.post("/api/assistant/message", json=body))
            await stream.events(5)  # up to the model step
            while not providers.requests:  # the request reached the provider, which waits
                await asyncio.sleep(0.01)
            post.cancel()
            with pytest.raises(asyncio.CancelledError):
                await post
            rest = await until_done(stream)
            ends = [(f.data["step"]["node"], f.data["step"]["kind"], f.data["step"]["status"])
                    for f in rest if f.event == "step_completed"]  # fmt: skip
            assert ends == [("interpret", "model", "failed"), ("interpret", "node", "failed")]
            assert {f.data["step"]["summary"] for f in rest if f.event == "step_completed"} == {
                "stopped"
            }
            # The request was sent, so the abandoned call is recorded (and counted).
            [call] = [f.data["call"] for f in rest if f.event == "provider_call"]
            assert (call["provider"], call["outcome"], call["tokens"]) == (
                "cerebras",
                "timeout",
                NO_TOKENS,
            )
            run = rest[-1].data["run"]
            assert (run["status"], run["error"]) == ("failed", "cancelled")
            assert run["metrics"]["errors"] == ["provider:timeout", "cancelled"]
            assert run["metrics"]["llmCalls"] == 1
            # The session is free again: the next turn runs and is recorded.
            again = await guest.http.post(
                "/api/assistant/message", json={"requestKey": new_key(), "message": WARMING}
            )
            assert again.status_code == 200
            assert (await until_done(stream))[-1].data["run"]["status"] == "completed"
            await stream.disconnect()

    drive(scenario())


# --- Replays, concurrency and isolation ----------------------------------------------------


def test_a_repeated_message_is_a_replay_with_no_new_work(
    client: TestClient, providers: FakeProviders
) -> None:
    seat(client)
    providers.queue("cerebras", tool_reply("suggest_dishes", SUGGEST))
    key = new_key()
    first = say(client, WARMING, key)
    again = say(client, WARMING, key)
    draft_key = new_key()
    added = act(client, {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 1}]},
                draft_key)  # fmt: skip
    act(client, {"type": "add_to_draft", "items": [{"foodId": "idli", "quantity": 1}]}, draft_key)

    assert again["replayed"] is True and again["turnId"] == first["turnId"]
    assert len(providers.requests) == 1  # the model was asked once
    original, replay, draft, draft_again = runs(client)
    assert (replay["replayed"], replay["replayOf"]) == (True, original["runId"])
    assert replay["correlation"]["turnId"] == original["correlation"]["turnId"]
    assert (replay["status"], replay["intent"], replay["route"]) == (
        original["status"],
        original["intent"],
        "model",
    )
    metrics = replay["metrics"]
    assert (metrics["steps"], metrics["providerCalls"], metrics["toolCalls"]) == (0, 0, 0)
    assert metrics["tokens"] == NO_TOKENS
    assert [e["type"] for e in events(client, replay["runId"])] == [
        "run_started",
        "replay",
        "run_completed",
    ]
    # A repeated action runs the graph again; the draft tool reports that nothing changed.
    assert added["draft"]["revision"] == 1
    assert (draft["replayed"], draft_again["replayed"]) == (False, False)
    summary = [s["summary"] for s in completed_steps(events(client, draft_again["runId"]))
               if (s["node"], s["kind"]) == ("draft", "tool")]  # fmt: skip
    assert summary == ["replayed (no change)"]


def test_concurrent_sessions_record_and_stream_only_their_own_turns(
    make_app: AppFactory, providers: FakeProviders
) -> None:
    app = make_app()
    release = asyncio.Event()
    providers.queue("cerebras", gated(tool_reply("suggest_dishes", SUGGEST), release))

    async def scenario() -> None:
        async with running(app) as visitors:
            slow, quick = await join(app, visitors), await join(app, visitors)
            slow_stream = await Stream(app, slow.token).open()
            quick_stream = await Stream(app, quick.token).open()
            await slow_stream.next()  # ready
            await quick_stream.next()
            slow_post = asyncio.create_task(
                slow.http.post(
                    "/api/assistant/message", json={"requestKey": new_key(), "message": WARMING}
                )
            )
            await slow_stream.events(5)  # waiting on the model
            busy = await slow.http.post(  # an action: no usage guard, straight to the turn
                "/api/assistant/message",
                json={"requestKey": new_key(), "action": {"type": "order_status"}},
            )
            assert (busy.status_code, busy.json()["error"]["code"]) == (409, "turn_in_progress")
            answered = await quick.http.post(
                "/api/assistant/message",
                json={"requestKey": new_key(), "message": "Is the idli available?"},
            )
            assert answered.status_code == 200
            quick_frames = await until_done(quick_stream)
            release.set()
            slow_frames = await until_done(slow_stream)
            assert (await slow_post).status_code == 200

            quick_runs = (await quick.http.get("/api/workflow/runs")).json()["runs"]
            slow_runs = (await slow.http.get("/api/workflow/runs")).json()["runs"]
            assert [r["runId"] for r in quick_runs] == [quick_frames[0].data["runId"]]
            assert [r["runId"] for r in slow_runs] == [slow_frames[-1].data["runId"]]
            assert {f.data["runId"] for f in quick_frames} == {quick_runs[0]["runId"]}
            assert quick_runs[0]["metrics"]["providerCalls"] == 0
            assert slow_runs[0]["metrics"]["providerCalls"] == 1  # the refused turn left none
            foreign = await quick.http.get(f"/api/workflow/runs/{slow_runs[0]['runId']}")
            assert foreign.status_code == 404
            await slow_stream.disconnect()
            await quick_stream.disconnect()

    drive(scenario())


def test_history_and_stream_hold_no_customer_text_prompts_reasoning_or_secrets(
    make_app: AppFactory, providers: FakeProviders
) -> None:
    app = make_app(GEMINI_API_KEY=GEMINI_KEY)
    providers.queue(
        "cerebras",
        json_reply(
            {"model": "gpt-oss-120b", "choices": [{"index": 0, "finish_reason": "tool_calls",
             "message": {"role": "assistant", "content": None, "reasoning": REASONING,
                         "tool_calls": [{"id": "call_1", "type": "function", "function": {
                             "name": "conversation", "arguments": '{"kind": "unclear"}'}}]}}],
             "usage": {"prompt_tokens": 60, "completion_tokens": 20}}
        ),
    )  # fmt: skip
    messages = [
        f"Can I bring my dog? {CUSTOMER_TEXT}",  # rules: knowledge, an allergy question
        f"Surprise me, write to {EMAIL}",  # the rules cannot place it: the model routes it
    ]

    async def scenario() -> tuple[bytes, str, str]:
        async with running(app) as visitors:
            guest = await join(app, visitors)
            stream = await Stream(app, guest.token).open()
            await stream.next()
            for text in messages:
                response = await guest.http.post(
                    "/api/assistant/message", json={"requestKey": new_key(), "message": text}
                )
                assert response.status_code == 200
                await until_done(stream)
            listed = (await guest.http.get("/api/workflow/runs")).text
            details = ""
            for run in json.loads(listed)["runs"]:
                details += (await guest.http.get(f"/api/workflow/runs/{run['runId']}")).text
            await stream.disconnect()
            return stream.raw, listed + details, guest.token

    raw, served, token = asyncio.run(scenario())
    everything = raw.decode() + served
    assert len(providers.requests) == 1  # the second message reached the (mock) model
    assert '"type":"retrieval"' in everything and '"type":"provider_call"' in everything
    forbidden = ["peanuts", "555-123", "4567", EMAIL, "Surprise me", "bring my dog", REASONING,
                 CEREBRAS_KEY, GEMINI_KEY, token, "You route one message", "Sources:"]  # fmt: skip
    for text in forbidden:
        assert text not in everything, text


# --- Recording never changes the turn ------------------------------------------------------


class BrokenRecorder:
    """A recorder whose every method fails."""

    def __getattr__(self, name: str) -> Any:
        def fail(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("recorder failed")

        if name == "finished":
            raise RuntimeError("recorder failed")
        return fail


def _comparable(body: dict[str, Any]) -> dict[str, Any]:
    stable = {key: value for key, value in body.items()
              if key not in ("turnId", "requestKey", "execution", "recommendation")}  # fmt: skip
    steps = [(s["name"], s["kind"], s["status"], s["detail"]) for s in body["execution"]["steps"]]
    choices = (body["recommendation"] or {}).get("choices")
    return {**stable, "steps": steps, "choices": choices,
            "providerCalls": body["execution"]["providerCalls"]}  # fmt: skip


def _conversation(client: TestClient, providers: FakeProviders) -> list[dict[str, Any]]:
    seat(client)
    providers.queue("cerebras", tool_reply("suggest_dishes", SUGGEST))
    return [
        _comparable(say(client, "Is the masala dosa available?")),
        _comparable(say(client, WARMING)),
        _comparable(act(client, {"type": "recommend", "courses": ["breakfast"]})),
        _comparable(say(client, "Can I bring my dog?")),
    ]


def test_a_failing_recorder_changes_nothing_the_guest_sees(
    make_app: AppFactory, providers: FakeProviders, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(make_app(folder="normal")) as client:
        expected = _conversation(client, providers)
        assert len(runs(client)) == 4

    with monkeypatch.context() as patch:
        patch.setattr(WorkflowHistory, "begin", lambda *_a, **_k: BrokenRecorder())
        with TestClient(make_app(folder="broken")) as client:
            assert _conversation(client, providers) == expected
            assert runs(client) == []

    def publish_fails(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("history failed")

    with monkeypatch.context() as patch:
        patch.setattr(WorkflowHistory, "publish", publish_fails)
        app = make_app(folder="failing")
        with TestClient(app) as client:
            assert _conversation(client, providers) == expected
            counters = history_of(app).metrics.snapshot()["counters"]
            assert counters["events_dropped"]["error"] > 0  # type: ignore[index]
