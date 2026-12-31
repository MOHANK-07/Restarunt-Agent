"""Per-workflow budgets: one customer message may use only so many calls, steps and seconds.

A ``WorkflowBudget`` lives for one workflow (one customer message) and is not
shared. The router spends generative calls and fallbacks from it and records
every provider call with its usage. Later phases spend graph steps, tool calls,
embedding requests and corrective retrieval retries from the same object, so
every limit of spec section 24 has one place to be enforced.

``quota`` is the persisted daily cap (``app.llm.usage``). It is asked before each
provider call, so the cap holds across workflows, sessions and restarts.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from app.llm.errors import BudgetExceeded, ErrorKind, UsageLimit
from app.llm.types import ProviderName, Usage

if TYPE_CHECKING:
    from app.config import Settings

logger = logging.getLogger(__name__)

# An attempt needs at least this long; with less time left the workflow stops.
MIN_ATTEMPT_SECONDS = 1.0

Monotonic = Callable[[], float]


@dataclass(frozen=True, slots=True)
class WorkflowLimits:
    max_generative_calls: int = 4
    max_provider_fallbacks: int = 1
    max_tool_calls: int = 6
    max_steps: int = 12
    max_embedding_requests: int = 2
    max_corrective_retrieval_retries: int = 1
    max_seconds: float = 30.0

    @classmethod
    def from_settings(cls, settings: "Settings") -> "WorkflowLimits":
        return cls(
            max_generative_calls=settings.max_generative_calls_per_workflow,
            max_provider_fallbacks=settings.max_provider_fallbacks,
            max_tool_calls=settings.max_tool_calls_per_workflow,
            max_steps=settings.max_workflow_steps,
            max_embedding_requests=settings.max_embedding_requests_per_workflow,
            max_corrective_retrieval_retries=settings.max_corrective_retrieval_retries,
            max_seconds=float(settings.max_workflow_seconds),
        )


@dataclass(frozen=True, slots=True)
class CallRecord:
    """One provider call that was sent, successful or not."""

    provider: ProviderName
    model: str
    outcome: Literal["ok"] | ErrorKind
    usage: Usage
    duration_ms: int
    # Sent after another provider failed in the same request (``LLMRouter.generate``).
    fallback: bool = False
    purpose: Literal["generation", "embedding"] = "generation"


# Sees every call as it is recorded (the workflow history); must not raise.
CallObserver = Callable[[CallRecord], None]


class CallQuota(Protocol):
    async def reserve_call(self) -> None:
        """Count one provider call, or raise ``UsageLimitExceeded`` when the cap is reached."""
        ...


class WorkflowBudget:
    def __init__(
        self,
        limits: WorkflowLimits,
        *,
        quota: CallQuota | None = None,
        clock: Monotonic = time.monotonic,
    ) -> None:
        self.limits = limits
        self._quota = quota
        self._clock = clock
        self._deadline = clock() + limits.max_seconds
        self._calls: list[CallRecord] = []
        self._started_calls = 0
        self._fallbacks = 0
        self._tool_calls = 0
        self._steps = 0
        self._embedding_requests = 0
        self._retrieval_retries = 0
        # Set by the workflow that owns the budget; never part of the limits.
        self.observer: CallObserver | None = None

    def remaining_seconds(self) -> float:
        return max(0.0, self._deadline - self._clock())

    def check_deadline(self, needed: float = 0.0) -> None:
        if self.remaining_seconds() <= needed:
            raise BudgetExceeded("workflow_seconds")

    async def begin_call(self) -> None:
        """Before each provider call: time left, the per-workflow cap, then the daily cap."""
        self.check_deadline(MIN_ATTEMPT_SECONDS)
        if self._started_calls >= self.limits.max_generative_calls:
            raise BudgetExceeded("generative_calls")
        if self._quota is not None:
            await self._quota.reserve_call()
        self._started_calls += 1

    def record_call(self, record: CallRecord) -> None:
        self._calls.append(record)
        if self.observer is not None:
            try:
                self.observer(record)
            except Exception:  # an observer never changes what the workflow does
                logger.debug("Call observer failed", exc_info=False)

    def try_take_fallback(self) -> bool:
        if self._fallbacks >= self.limits.max_provider_fallbacks:
            return False
        self._fallbacks += 1
        return True

    def take_tool_calls(self, count: int) -> None:
        self._tool_calls = self._take(
            self._tool_calls, count, self.limits.max_tool_calls, "tool_calls"
        )

    def take_step(self) -> None:
        """One graph step (later phases)."""
        self.check_deadline()
        self._steps = self._take(self._steps, 1, self.limits.max_steps, "steps")

    def take_embedding_request(self) -> None:
        self._embedding_requests = self._take(
            self._embedding_requests, 1, self.limits.max_embedding_requests, "embedding_requests"
        )

    async def begin_embedding_request(self) -> None:
        """Before each embedding request: time left, the per-workflow cap, then the daily cap.

        An embedding request is a provider call, so it counts against the daily cap
        like a generative call. Record it with ``record_call`` once it was sent.
        """
        self.check_deadline(MIN_ATTEMPT_SECONDS)
        if self._embedding_requests >= self.limits.max_embedding_requests:
            raise BudgetExceeded("embedding_requests")
        if self._quota is not None:
            await self._quota.reserve_call()
        self._embedding_requests += 1

    @property
    def fallbacks(self) -> int:
        """Provider fallbacks taken in this workflow."""
        return self._fallbacks

    @property
    def embedding_requests(self) -> int:
        return self._embedding_requests

    @property
    def retrieval_retries(self) -> int:
        return self._retrieval_retries

    def take_retrieval_retry(self) -> None:
        self._retrieval_retries = self._take(
            self._retrieval_retries,
            1,
            self.limits.max_corrective_retrieval_retries,
            "retrieval_retries",
        )

    @property
    def calls(self) -> tuple[CallRecord, ...]:
        return tuple(self._calls)

    @property
    def provider_calls(self) -> int:
        """Calls sent to a provider, including failed ones. Skipped providers are not calls."""
        return len(self._calls)

    def usage(self) -> Usage:
        """Tokens summed over every call; a field stays None if no call reported it."""

        def total(field: str) -> int | None:
            values = [getattr(call.usage, field) for call in self._calls]
            known = [value for value in values if value is not None]
            return sum(known) if known else None

        return Usage(
            input_tokens=total("input_tokens"),
            output_tokens=total("output_tokens"),
            reasoning_tokens=total("reasoning_tokens"),
            cached_input_tokens=total("cached_input_tokens"),
        )

    @staticmethod
    def _take(used: int, count: int, limit: int, name: UsageLimit) -> int:
        if count < 0:
            raise ValueError("count must not be negative")
        if used + count > limit:
            raise BudgetExceeded(name)
        return used + count
