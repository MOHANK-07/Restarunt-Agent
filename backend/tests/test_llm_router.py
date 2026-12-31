"""Routing, bounded fallback, cooldowns and deadlines, against mock providers only."""

import asyncio
import json
import logging
import socket
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest

from app.config import Settings
from app.database import Database
from app.llm import (
    AIUnavailable,
    BudgetExceeded,
    ErrorKind,
    ProviderError,
    Task,
    UsageLimitExceeded,
    WorkflowBudget,
    WorkflowLimits,
    build_ai_services,
)
from app.llm.router import REJECTED_KEY_COOLDOWN, LLMRouter, cooldown_seconds
from app.llm.types import DETERMINISTIC_TASKS
from app.sessions import SessionService

from .ai_support import (
    CEREBRAS_KEY,
    GEMINI_KEY,
    FakeMonotonic,
    FakeProviders,
    budget,
    cerebras_finish,
    cerebras_text,
    cerebras_tool_calls,
    gemini_error,
    gemini_text,
    json_reply,
    make_router,
    run,
    slow,
    structured_request,
    text_request,
    tool_request,
)
from .support import OutboundNetworkBlocked, SettingsFactory


def test_simple_goes_to_cerebras_and_complex_to_gemini() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("simple answer"))
    fake.queue("gemini", gemini_text("complex answer"))
    router = make_router(fake)
    spent = budget()

    simple = run(router.generate(text_request(Task.SIMPLE), spent))
    complex_ = run(router.generate(text_request(Task.COMPLEX), spent))

    assert (simple.provider, simple.text, simple.fallback) == ("cerebras", "simple answer", False)
    assert (complex_.provider, complex_.text) == ("gemini", "complex answer")
    assert [call.provider for call in spent.calls] == ["cerebras", "gemini"]
    assert spent.usage().input_tokens == 40 + 30


def test_deterministic_tasks_have_no_route() -> None:
    for task in DETERMINISTIC_TASKS:
        assert LLMRouter.route(task) == ()
    assert LLMRouter.route(Task.SIMPLE) == ("cerebras", "gemini")
    assert LLMRouter.route(Task.COMPLEX) == ("gemini", "cerebras")


@pytest.mark.parametrize(
    "failure",
    [
        json_reply({}, 429),
        json_reply({}, 500),
        json_reply({}, 503),
        json_reply({}, 401),
        json_reply({}, 402),
        json_reply({}, 404),
        httpx2.ReadTimeout("slow"),
        httpx2.ConnectError("down"),
        cerebras_text("not json at all"),  # invalid structured output below
        cerebras_finish("length"),
    ],
)
def test_one_fallback_after_a_failure_and_no_hidden_retries(
    failure: httpx2.Response | Exception,
) -> None:
    fake = FakeProviders()
    fake.queue("cerebras", failure)
    fake.queue("gemini", gemini_text('{"intent":"order","confidence":1,"note":null}'))
    router = make_router(fake)
    spent = budget()

    result = run(router.generate(structured_request(Task.SIMPLE), spent))

    assert result.provider == "gemini"
    assert result.fallback is True
    assert len(fake.calls("cerebras")) == 1
    assert len(fake.calls("gemini")) == 1
    assert spent.provider_calls == 2
    assert spent.calls[0].outcome != "ok"


@pytest.mark.parametrize(
    "failure",
    [
        json_reply({}, 500),
        gemini_error(429, "RESOURCE_EXHAUSTED", retry_delay="20s"),
        httpx2.ReadTimeout("slow"),
        gemini_text("not json at all"),  # invalid structured output
    ],
)
def test_a_failing_gemini_falls_back_once_to_cerebras(
    failure: httpx2.Response | Exception,
) -> None:
    """Gemini is first for complex tasks; its failure gets one controlled fallback."""
    fake = FakeProviders()
    fake.queue("gemini", failure)
    fake.queue("cerebras", cerebras_text('{"intent":"order","confidence":1,"note":null}'))
    router = make_router(fake)
    spent = budget()

    result = run(router.generate(structured_request(Task.COMPLEX), spent))

    assert (result.provider, result.fallback) == ("cerebras", True)
    assert len(fake.calls("gemini")) == 1
    assert len(fake.calls("cerebras")) == 1
    assert spent.provider_calls == 2
    assert spent.calls[0].provider == "gemini" and spent.calls[0].outcome != "ok"


def test_a_safety_refusal_is_not_sent_to_the_other_provider() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_finish("content_filter", content=None))
    router = make_router(fake)

    with pytest.raises(AIUnavailable) as raised:
        run(router.generate(text_request(), budget()))

    assert raised.value.reason == "blocked"
    assert raised.value.code == "ai_unavailable"
    assert raised.value.status_code == 422
    assert fake.calls("gemini") == []


def test_fallbacks_can_be_turned_off() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", json_reply({}, 503))
    router = make_router(fake)

    with pytest.raises(AIUnavailable) as raised:
        run(router.generate(text_request(), budget(max_provider_fallbacks=0)))

    assert raised.value.attempts == (("cerebras", ErrorKind.UNAVAILABLE),)
    assert fake.calls("gemini") == []


def test_both_providers_down_raises_and_never_makes_up_an_answer() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", json_reply({}, 503, headers={"Retry-After": "40"}))
    fake.queue("gemini", gemini_error(429, "RESOURCE_EXHAUSTED", retry_delay="20s"))
    router = make_router(fake)
    spent = budget()

    with pytest.raises(AIUnavailable) as raised:
        run(router.generate(text_request(), spent))

    error = raised.value
    assert error.reason == "failed"
    assert error.attempts == (
        ("cerebras", ErrorKind.UNAVAILABLE),
        ("gemini", ErrorKind.RATE_LIMITED),
    )
    assert error.retry_after_seconds == 20  # the sooner of the two providers
    assert "temporarily unavailable" in error.message
    assert "cart" in error.message
    assert spent.provider_calls == 2
    assert [call.outcome for call in spent.calls] == [
        ErrorKind.UNAVAILABLE,
        ErrorKind.RATE_LIMITED,
    ]


def test_skipped_providers_cost_nothing_and_are_not_fallbacks() -> None:
    fake = FakeProviders()
    fake.queue("gemini", gemini_text("from gemini"))
    router = make_router(fake, cerebras_key=None)
    spent = budget(max_provider_fallbacks=0)

    result = run(router.generate(text_request(Task.SIMPLE), spent))

    assert (result.provider, result.fallback) == ("gemini", False)
    assert fake.calls("cerebras") == []
    assert router.availability() == {"cerebras": "not_configured", "gemini": "ready"}


def test_no_keys_or_live_calls_off_send_nothing() -> None:
    fake = FakeProviders()
    keyless = make_router(fake, cerebras_key=None, gemini_key=None)
    disabled = make_router(None)  # live calls off: no client, even with keys

    with pytest.raises(AIUnavailable) as no_keys:
        run(keyless.generate(text_request(), budget()))
    with pytest.raises(AIUnavailable) as off:
        run(disabled.generate(text_request(), budget()))

    assert no_keys.value.reason == "not_configured"
    assert off.value.reason == "disabled"
    assert "turned off" in off.value.message
    assert disabled.availability() == {"cerebras": "disabled", "gemini": "disabled"}
    assert fake.requests == []


def test_a_rate_limit_skips_the_provider_until_retry_after() -> None:
    clock = FakeMonotonic()
    fake = FakeProviders()
    fake.queue("cerebras", json_reply({}, 429, headers={"Retry-After": "20"}))
    fake.queue("gemini", gemini_text("one"), gemini_text("two"))
    fake.queue("cerebras", cerebras_text("three"))
    router = make_router(fake, clock=clock)

    first = run(router.generate(text_request(), budget(clock=clock)))
    clock.advance(19)
    second = run(router.generate(text_request(), budget(clock=clock)))
    clock.advance(2)
    third = run(router.generate(text_request(), budget(clock=clock)))

    assert [first.provider, second.provider, third.provider] == ["gemini", "gemini", "cerebras"]
    assert second.fallback is False  # Cerebras was skipped, not tried
    assert len(fake.calls("cerebras")) == 2


def test_a_rejected_key_is_not_retried_for_fifteen_minutes() -> None:
    clock = FakeMonotonic()
    fake = FakeProviders()
    fake.queue("gemini", json_reply({}, 401))
    router = make_router(fake, clock=clock, cerebras_key=None)

    for _ in range(3):
        with pytest.raises(AIUnavailable):
            run(router.generate(text_request(Task.COMPLEX), budget(clock=clock)))
        clock.advance(60)

    assert len(fake.calls("gemini")) == 1
    assert router.availability()["gemini"] == "cooling_down"
    clock.advance(REJECTED_KEY_COOLDOWN)
    assert router.availability()["gemini"] == "ready"


def test_cooldowns_by_error_kind() -> None:
    def seconds(kind: ErrorKind, **kwargs: object) -> float:
        return cooldown_seconds(ProviderError("gemini", kind, **kwargs))  # type: ignore[arg-type]

    assert seconds(ErrorKind.RATE_LIMITED) == 30
    assert seconds(ErrorKind.RATE_LIMITED, retry_after_seconds=999_999) == 3600  # capped
    assert seconds(ErrorKind.QUOTA) == 3600
    assert seconds(ErrorKind.AUTH) == 900
    assert seconds(ErrorKind.BAD_REQUEST, status_code=404) == 900
    assert seconds(ErrorKind.BAD_REQUEST, status_code=400) == 0
    assert seconds(ErrorKind.TIMEOUT) == 15
    assert seconds(ErrorKind.UNAVAILABLE, retry_after_seconds=3) == 3
    assert seconds(ErrorKind.INVALID_OUTPUT) == 0


def test_each_attempt_is_bounded_by_the_time_left_in_the_workflow() -> None:
    clock = FakeMonotonic()
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("ok"))
    router = make_router(fake, clock=clock, timeout=15)
    spent = budget(clock=clock, max_seconds=30)
    clock.advance(27.5)

    run(router.generate(text_request(), spent))

    assert fake.calls("cerebras")[0].extensions["timeout"]["read"] == pytest.approx(2.5)


def test_a_slow_provider_times_out_and_the_other_answers() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", slow(5.0, cerebras_text("too late")))
    fake.queue("gemini", gemini_text("in time"))
    router = make_router(fake, timeout=0.2)

    result = run(router.generate(text_request(), budget()))

    assert (result.provider, result.text) == ("gemini", "in time")
    assert router.availability()["cerebras"] == "cooling_down"


def test_no_call_starts_when_the_workflow_is_out_of_time() -> None:
    clock = FakeMonotonic()
    fake = FakeProviders()
    router = make_router(fake, clock=clock)
    spent = budget(clock=clock, max_seconds=30)
    clock.advance(29.5)

    with pytest.raises(BudgetExceeded) as raised:
        run(router.generate(text_request(), spent))

    assert raised.value.limit == "workflow_seconds"
    assert raised.value.code == "ai_timeout"
    assert fake.requests == []


def test_generative_calls_per_workflow_are_capped() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("one"), json_reply({}, 500))
    router = make_router(fake)
    spent = budget(max_generative_calls=2)

    run(router.generate(text_request(), spent))
    with pytest.raises(BudgetExceeded) as raised:
        run(router.generate(text_request(), spent))  # fails, and the fallback has no call left

    assert raised.value.limit == "generative_calls"
    assert spent.provider_calls == 2
    assert fake.calls("gemini") == []


def test_tool_calls_per_workflow_are_capped() -> None:
    idli = '{"food_id":"idli","quantity":1}'
    fake = FakeProviders()
    fake.queue(
        "cerebras", cerebras_tool_calls(("a", "add_to_cart", idli), ("b", "add_to_cart", idli))
    )
    router = make_router(fake)
    spent = budget(max_tool_calls=1)

    with pytest.raises(BudgetExceeded) as raised:
        run(router.generate(tool_request(parallel_tool_calls=True), spent))

    assert raised.value.limit == "tool_calls"
    assert spent.calls[0].usage.input_tokens == 60  # the call still counts


def test_usage_is_recorded_for_failed_calls_too() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_finish("length"))
    fake.queue("gemini", httpx2.ReadTimeout("slow"))
    router = make_router(fake)
    spent = budget()

    with pytest.raises(AIUnavailable):
        run(router.generate(text_request(), spent))

    truncated, timed_out = spent.calls
    assert (truncated.outcome, truncated.usage.output_tokens) == (ErrorKind.INVALID_OUTPUT, 1024)
    assert (timed_out.outcome, timed_out.usage.reported) == (ErrorKind.TIMEOUT, False)
    assert spent.usage().output_tokens == 1024  # unknown usage is not counted as zero tokens


def test_concurrent_calls_each_get_their_own_answer() -> None:
    fake = FakeProviders()

    async def echo(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(0.01)
        question = json.loads(request.content)["messages"][-1]["content"]
        return cerebras_text(f"re: {question}")

    fake.queue("cerebras", *[echo] * 8)
    router = make_router(fake)

    async def ask_all() -> list[str]:
        results = await asyncio.gather(
            *(router.generate(text_request(text=f"q{i}"), budget()) for i in range(8))
        )
        return [result.text for result in results]

    assert run(ask_all()) == [f"re: q{i}" for i in range(8)]
    assert len(fake.requests) == 8


def test_failures_are_logged_without_secrets(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeProviders()
    fake.queue("cerebras", json_reply({"message": f"key {CEREBRAS_KEY} rejected"}, 401))
    fake.queue("gemini", json_reply({"error": {"status": "UNAUTHENTICATED"}}, 403))
    router = make_router(fake)

    with caplog.at_level(logging.INFO), pytest.raises(AIUnavailable):
        run(router.generate(text_request(text="my phone is 98765"), budget()))

    assert "provider=cerebras" in caplog.text and "outcome=auth" in caplog.text
    assert "code=UNAUTHENTICATED" in caplog.text
    for secret in (CEREBRAS_KEY, GEMINI_KEY, "98765", "You are Aaru"):
        assert secret not in caplog.text


def test_the_daily_quota_is_asked_before_every_call() -> None:
    class Quota:
        def __init__(self, allowed: int) -> None:
            self.allowed = allowed
            self.asked = 0

        async def reserve_call(self) -> None:
            self.asked += 1
            if self.asked > self.allowed:
                raise UsageLimitExceeded("daily_calls")

    fake = FakeProviders()
    fake.queue("cerebras", json_reply({}, 503))
    router = make_router(fake)
    quota = Quota(allowed=1)

    with pytest.raises(UsageLimitExceeded) as raised:
        run(router.generate(text_request(), WorkflowBudget(WorkflowLimits(), quota=quota)))

    assert raised.value.code == "ai_daily_limit"
    assert quota.asked == 2
    assert fake.calls("gemini") == []


# --- Wiring from settings -----------------------------------------------------------------


@pytest.fixture
def database(database_path: Path) -> Iterator[Database]:
    database = Database(database_path)
    database.initialize()
    yield database
    database.dispose()


@pytest.fixture
def sessions(database: Database) -> SessionService:
    return SessionService(database, idle_timeout=timedelta(minutes=30), max_active=5)


def test_live_calls_stay_off_even_with_keys(
    make_settings: SettingsFactory, database: Database, sessions: SessionService
) -> None:
    settings = make_settings(CEREBRAS_API_KEY=CEREBRAS_KEY, GEMINI_API_KEY=GEMINI_KEY)
    fake = FakeProviders()

    services = build_ai_services(settings, database, sessions, transport=fake.transport)

    assert settings.ai_live_calls is False
    assert services.live is False
    assert services.router.availability() == {"cerebras": "disabled", "gemini": "disabled"}
    with pytest.raises(AIUnavailable):
        run(services.router.generate(text_request(), budget()))
    assert fake.requests == []


def test_live_calls_need_the_explicit_switch(
    make_settings: SettingsFactory, database: Database, sessions: SessionService
) -> None:
    settings: Settings = make_settings(ai_live_calls=True, GEMINI_API_KEY=GEMINI_KEY)
    fake = FakeProviders()
    fake.queue("gemini", gemini_text("hello"))

    async def scenario() -> str:
        services = build_ai_services(settings, database, sessions, transport=fake.transport)
        try:
            assert services.router.availability() == {
                "cerebras": "not_configured",
                "gemini": "ready",
            }
            return (await services.router.generate(text_request(), budget())).text
        finally:
            await services.aclose()

    assert run(scenario()) == "hello"
    assert fake.calls("gemini")[0].headers["x-goog-api-key"] == GEMINI_KEY


def test_the_test_suite_cannot_reach_a_provider() -> None:
    with pytest.raises(OutboundNetworkBlocked):
        socket.getaddrinfo("api.cerebras.ai", 443)

    async def real_transport() -> None:
        async with httpx2.AsyncClient(trust_env=False) as client:
            await client.post("https://generativelanguage.googleapis.com/v1beta/models")

    with pytest.raises(OutboundNetworkBlocked):
        run(real_transport())
