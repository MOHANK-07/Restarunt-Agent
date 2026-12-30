"""Errors from providers, the router and the usage guard.

Every message here is fixed text written by this app, so ``SafeMessageError``
lets the redacted log formatter keep it. None of them carries a provider's
response body, a prompt, a header or a key.

- ``ProviderError``: one failed provider attempt, classified by ``ErrorKind``.
  Internal: the router decides what to do with it.
- ``AIError`` and its subclasses: outcomes for the customer, each with a stable
  ``code``, a suggested HTTP status, a customer-safe message and, where useful,
  ``retry_after_seconds``.
"""

import math
import re
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from app.redaction import SafeMessageError

if TYPE_CHECKING:
    from app.llm.types import ProviderName, Usage

_SAFE_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


class ErrorKind(StrEnum):
    # Nothing was sent to the provider.
    DISABLED = "disabled"  # BARATIE_AI_LIVE_CALLS is off
    NOT_CONFIGURED = "not_configured"  # no API key
    COOLING_DOWN = "cooling_down"  # skipped after a recent rate limit or failure
    # A request was sent (or attempted).
    TIMEOUT = "timeout"
    NETWORK = "network"
    RATE_LIMITED = "rate_limited"  # 429
    UNAVAILABLE = "unavailable"  # 5xx
    AUTH = "auth"  # 401, 403
    QUOTA = "quota"  # 402: credits used up
    BAD_REQUEST = "bad_request"  # other 4xx, such as an unknown model or schema
    INVALID_OUTPUT = "invalid_output"  # malformed, truncated, empty or failed validation
    CONTENT_BLOCKED = "content_blocked"  # the provider's safety filter refused it


SKIPPED_KINDS = frozenset({ErrorKind.DISABLED, ErrorKind.NOT_CONFIGURED, ErrorKind.COOLING_DOWN})


def safe_code(value: object) -> str | None:
    """A provider's machine-readable error code, if it is a short identifier."""
    if isinstance(value, str) and _SAFE_CODE.fullmatch(value):
        return value
    return None


class ProviderError(SafeMessageError):
    """One failed provider attempt. ``usage`` is set when the provider reported it."""

    def __init__(
        self,
        provider: "ProviderName",
        kind: ErrorKind,
        *,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        provider_code: str | None = None,
        detail: str | None = None,
        usage: "Usage | None" = None,
    ) -> None:
        self.provider: ProviderName = provider
        self.kind = kind
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.provider_code = safe_code(provider_code)
        self.detail = detail  # fixed text from this app, never provider text
        self.usage = usage
        parts = [f"{provider} {kind.value}"]
        if status_code is not None:
            parts.append(f"HTTP {status_code}")
        if self.provider_code:
            parts.append(f"code {self.provider_code}")
        if detail:
            parts.append(detail)
        super().__init__(", ".join(parts))

    @property
    def fallback_allowed(self) -> bool:
        # Another provider must not be used to get around a safety refusal.
        return self.kind is not ErrorKind.CONTENT_BLOCKED


class AIError(SafeMessageError):
    """An outcome for the customer. ``str(exc)`` is the customer-safe message."""

    code: str = "ai_error"
    status_code: int = 503

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after_seconds = (
            None if retry_after_seconds is None else max(1, math.ceil(retry_after_seconds))
        )


_STILL_WORKS = "The menu, your cart and ordering still work."

UsageLimit = Literal[
    "session_messages",
    "ip_rate",
    "concurrency",
    "daily_calls",
    "generative_calls",
    "provider_fallbacks",
    "tool_calls",
    "steps",
    "embedding_requests",
    "retrieval_retries",
    "workflow_seconds",
]

_LIMITS: dict[str, tuple[int, str, str]] = {
    "session_messages": (
        429,
        "ai_session_limit",
        f"This session has used all of its AI assistant messages. {_STILL_WORKS}",
    ),
    "ip_rate": (
        429,
        "ai_rate_limited",
        f"Too many AI assistant messages from your network. Please wait a moment. {_STILL_WORKS}",
    ),
    "concurrency": (
        503,
        "ai_busy",
        f"The AI assistant is busy right now. Please try again in a moment. {_STILL_WORKS}",
    ),
    "daily_calls": (
        429,
        "ai_daily_limit",
        f"The demo's AI assistant has reached today's limit. {_STILL_WORKS}",
    ),
    "workflow_seconds": (
        504,
        "ai_timeout",
        f"The AI assistant took too long to answer. Please try again. {_STILL_WORKS}",
    ),
}
_WORKFLOW_LIMIT = (
    429,
    "ai_workflow_limit",
    f"That message needs more AI work than this demo allows. Try a shorter request. {_STILL_WORKS}",
)


class UsageLimitExceeded(AIError):
    """A usage protection limit was reached. ``limit`` names which one."""

    def __init__(self, limit: UsageLimit, *, retry_after_seconds: float | None = None) -> None:
        status_code, code, message = _LIMITS.get(limit, _WORKFLOW_LIMIT)
        super().__init__(message, retry_after_seconds=retry_after_seconds)
        self.limit = limit
        self.code = code
        self.status_code = status_code


class BudgetExceeded(UsageLimitExceeded):
    """A per-workflow budget (calls, fallbacks, tool calls, steps, time) ran out."""


class MessageRejected(AIError):
    """The customer's message is empty or too long. Nothing was counted."""

    code = "ai_message_invalid"
    status_code = 422


class AIRequestConflict(AIError):
    """A request key that is in use, was used for another message, or already failed."""

    status_code = 409

    def __init__(self, code: str, message: str, *, retry_after_seconds: float | None = None):
        super().__init__(message, retry_after_seconds=retry_after_seconds)
        self.code = code


UnavailableReason = Literal["disabled", "not_configured", "cooling_down", "failed", "blocked"]

_UNAVAILABLE_MESSAGES: dict[str, str] = {
    "disabled": f"The AI assistant is turned off in this demo. {_STILL_WORKS}",
    "blocked": "The AI assistant could not answer that message. Please rephrase it.",
}
_DEFAULT_UNAVAILABLE = f"The AI assistant is temporarily unavailable. {_STILL_WORKS}"


class AIUnavailable(AIError):
    """No provider produced a valid answer. Never paired with a made-up answer.

    ``attempts`` lists each provider tried or skipped, with the reason.
    """

    code = "ai_unavailable"
    status_code = 503

    def __init__(
        self,
        reason: UnavailableReason,
        attempts: tuple[tuple["ProviderName", ErrorKind], ...],
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            _UNAVAILABLE_MESSAGES.get(reason, _DEFAULT_UNAVAILABLE),
            retry_after_seconds=retry_after_seconds,
        )
        self.reason: UnavailableReason = reason
        self.attempts = attempts
        if reason == "blocked":
            self.status_code = 422
