"""Cost-aware routing between Cerebras and Gemini, with bounded fallback.

- Deterministic tasks have no route and never reach a provider.
- ``Task.SIMPLE`` tries Cerebras, then Gemini. ``Task.COMPLEX`` tries Gemini, then Cerebras.
- A provider that cannot be used (live calls off, no key, cooling down) is skipped
  without a request. Skipping is not a fallback and costs nothing.
- After a failed call the other provider is tried only if the error allows it
  (never after a safety refusal) and the workflow has a fallback left
  (``BARATIE_MAX_PROVIDER_FALLBACKS``). A provider is never retried within a call,
  and the HTTP transport does not retry either.
- Each attempt is bounded by ``BARATIE_AI_REQUEST_TIMEOUT_SECONDS`` and by the time
  left in the workflow, measured on the monotonic clock.
- A failure puts the provider in a cooldown shared by every request, so a rate
  limit or a bad key cannot cause a retry storm (see ``cooldown_seconds``).
- When no provider answers, ``AIUnavailable`` is raised. No answer is ever made up.
"""

import asyncio
import logging
import time
from collections.abc import Sequence

from app.llm.base import ProviderAdapter
from app.llm.budget import CallRecord, Monotonic, WorkflowBudget
from app.llm.errors import (
    SKIPPED_KINDS,
    AIUnavailable,
    ErrorKind,
    ProviderError,
    UnavailableReason,
)
from app.llm.types import GenerationRequest, GenerationResult, ProviderName, Task, Usage

logger = logging.getLogger(__name__)

ROUTES: dict[Task, tuple[ProviderName, ...]] = {
    Task.SIMPLE: ("cerebras", "gemini"),
    Task.COMPLEX: ("gemini", "cerebras"),
}
MAX_COOLDOWN_SECONDS = 3600.0
DEFAULT_RATE_LIMIT_COOLDOWN = 30.0
TRANSIENT_COOLDOWN = 15.0
REJECTED_KEY_COOLDOWN = 900.0
NO_CREDIT_COOLDOWN = 3600.0


def cooldown_seconds(error: ProviderError) -> float:
    """How long every request skips a provider after ``error``."""
    retry_after = error.retry_after_seconds
    match error.kind:
        case ErrorKind.RATE_LIMITED:
            seconds = retry_after if retry_after is not None else DEFAULT_RATE_LIMIT_COOLDOWN
        case ErrorKind.QUOTA:
            seconds = max(retry_after or 0.0, NO_CREDIT_COOLDOWN)
        case ErrorKind.AUTH:
            seconds = REJECTED_KEY_COOLDOWN  # never hammer a provider with a rejected key
        case ErrorKind.BAD_REQUEST if error.status_code == 404:
            seconds = REJECTED_KEY_COOLDOWN  # unknown model: a configuration problem
        case ErrorKind.TIMEOUT | ErrorKind.NETWORK | ErrorKind.UNAVAILABLE:
            seconds = retry_after if retry_after is not None else TRANSIENT_COOLDOWN
        case _:
            seconds = 0.0  # invalid output and bad requests are specific to one request
    return min(max(seconds, 0.0), MAX_COOLDOWN_SECONDS)


class LLMRouter:
    def __init__(
        self,
        adapters: Sequence[ProviderAdapter],
        *,
        request_timeout_seconds: float,
        max_output_tokens: int,
        clock: Monotonic = time.monotonic,
    ) -> None:
        self._adapters: dict[ProviderName, ProviderAdapter] = {a.name: a for a in adapters}
        self.request_timeout_seconds = request_timeout_seconds
        self.max_output_tokens = max_output_tokens
        self._clock = clock
        self._cooldown_until: dict[ProviderName, float] = {}

    @staticmethod
    def route(task: Task) -> tuple[ProviderName, ...]:
        """Providers in the order they are tried. Empty for deterministic tasks."""
        return ROUTES.get(task, ())

    def availability(self) -> dict[ProviderName, str]:
        """``ready`` or why a provider is skipped. Contains no secrets."""
        return {
            name: (self._skip_reason(name) or "ready")
            for name in ("cerebras", "gemini")
            if name in self._adapters
        }

    def cooldown_remaining(self, provider: ProviderName) -> float:
        return max(0.0, self._cooldown_until.get(provider, 0.0) - self._clock())

    async def generate(
        self, request: GenerationRequest, budget: WorkflowBudget
    ) -> GenerationResult:
        """One answer from the first provider that gives a valid one. See the module docstring."""
        order = self.route(request.task)
        if not order:
            raise ValueError("deterministic tasks never call a model")
        max_tokens = min(
            request.max_output_tokens or self.max_output_tokens, self.max_output_tokens
        )
        attempts: list[tuple[ProviderName, ErrorKind]] = []
        failed_once = False
        for name in order:
            skip = self._skip_reason(name)
            if skip is not None:
                attempts.append((name, skip))
                continue
            if failed_once and not budget.try_take_fallback():
                break
            adapter = self._adapters[name]
            await budget.begin_call()  # deadline, calls per workflow, daily cap
            timeout = min(self.request_timeout_seconds, budget.remaining_seconds())
            started = self._clock()
            try:
                async with asyncio.timeout(timeout):
                    reply = await adapter.generate(
                        request, max_output_tokens=max_tokens, timeout=timeout
                    )
            except TimeoutError:
                error = ProviderError(name, ErrorKind.TIMEOUT)
            except ProviderError as exc:
                error = exc
            except asyncio.CancelledError:
                # The request was sent, so it counts even though nobody waits for it.
                budget.record_call(
                    CallRecord(
                        name,
                        adapter.model,
                        ErrorKind.TIMEOUT,
                        Usage(),
                        self._ms(started),
                        fallback=failed_once,
                    )
                )
                raise
            else:
                duration = self._ms(started)
                budget.record_call(
                    CallRecord(name, reply.model, "ok", reply.usage, duration, fallback=failed_once)
                )
                logger.info(
                    "AI call provider=%s model=%s outcome=ok input_tokens=%s output_tokens=%s "
                    "duration_ms=%d",
                    name,
                    reply.model,
                    reply.usage.input_tokens,
                    reply.usage.output_tokens,
                    duration,
                )
                budget.take_tool_calls(len(reply.tool_calls))
                return GenerationResult(
                    provider=name,
                    model=reply.model,
                    text=reply.text,
                    output=reply.output,
                    tool_calls=reply.tool_calls,
                    finish_reason="tool_calls" if reply.tool_calls else "stop",
                    usage=reply.usage,
                    duration_ms=duration,
                    fallback=failed_once,
                )
            self._record_failure(budget, adapter, error, started, fallback=failed_once)
            attempts.append((name, error.kind))
            if not error.fallback_allowed:
                break
            failed_once = True
        raise AIUnavailable(
            _reason(attempts), tuple(attempts), retry_after_seconds=self._retry_after(order)
        )

    def _skip_reason(self, name: ProviderName) -> ErrorKind | None:
        adapter = self._adapters.get(name)
        if adapter is None:
            return ErrorKind.NOT_CONFIGURED
        reason = adapter.unavailable_reason()
        if reason is not None:
            return reason
        if self.cooldown_remaining(name) > 0:
            return ErrorKind.COOLING_DOWN
        return None

    def _record_failure(
        self,
        budget: WorkflowBudget,
        adapter: ProviderAdapter,
        error: ProviderError,
        started: float,
        *,
        fallback: bool = False,
    ) -> None:
        duration = self._ms(started)
        budget.record_call(
            CallRecord(
                adapter.name,
                adapter.model,
                error.kind,
                error.usage or Usage(),
                duration,
                fallback=fallback,
            )
        )
        cooldown = cooldown_seconds(error)
        if cooldown > 0:
            until = self._clock() + cooldown
            self._cooldown_until[adapter.name] = max(
                until, self._cooldown_until.get(adapter.name, 0.0)
            )
        logger.warning(
            "AI call failed provider=%s model=%s outcome=%s status=%s code=%s duration_ms=%d "
            "cooldown_s=%d",
            adapter.name,
            adapter.model,
            error.kind.value,
            error.status_code if error.status_code is not None else "-",
            error.provider_code or "-",
            duration,
            cooldown,
        )

    def _retry_after(self, order: tuple[ProviderName, ...]) -> float | None:
        waits = [self.cooldown_remaining(name) for name in order]
        waits = [wait for wait in waits if wait > 0]
        return min(waits) if waits else None

    def _ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * 1000))


def _reason(attempts: list[tuple[ProviderName, ErrorKind]]) -> UnavailableReason:
    kinds = [kind for _, kind in attempts]
    if any(kind is ErrorKind.CONTENT_BLOCKED for kind in kinds):
        return "blocked"
    if any(kind not in SKIPPED_KINDS for kind in kinds):
        return "failed"
    if ErrorKind.COOLING_DOWN in kinds:
        return "cooling_down"
    if all(kind is ErrorKind.DISABLED for kind in kinds):
        return "disabled"
    return "not_configured"
