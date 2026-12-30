"""Generative AI providers, routing and usage protection. The assistant uses these services.

- ``types``: provider-neutral requests and results; deterministic tasks never call a model.
- ``cerebras``, ``gemini``: lightweight REST adapters (no SDKs, no retries).
- ``router``: cost-aware order, bounded fallback, deadlines and provider cooldowns.
- ``budget``: per-workflow limits on calls, fallbacks, tool calls, steps and time.
- ``usage``: per-session, per-address, concurrency and daily limits, and duplicates.
- ``service``: builds them from settings. Live calls are off unless explicitly enabled.
"""

from app.llm.budget import CallRecord, WorkflowBudget, WorkflowLimits
from app.llm.errors import (
    AIError,
    AIRequestConflict,
    AIUnavailable,
    BudgetExceeded,
    ErrorKind,
    MessageRejected,
    ProviderError,
    UsageLimitExceeded,
)
from app.llm.router import LLMRouter
from app.llm.service import AIServices, build_ai_services
from app.llm.types import (
    GenerationRequest,
    GenerationResult,
    Message,
    Task,
    ToolCall,
    ToolSpec,
    Usage,
    requires_model,
)
from app.llm.usage import Admission, UsageGuard, UsageLimits

__all__ = [
    "AIError",
    "AIRequestConflict",
    "AIServices",
    "AIUnavailable",
    "Admission",
    "BudgetExceeded",
    "CallRecord",
    "ErrorKind",
    "GenerationRequest",
    "GenerationResult",
    "LLMRouter",
    "Message",
    "MessageRejected",
    "ProviderError",
    "Task",
    "ToolCall",
    "ToolSpec",
    "Usage",
    "UsageGuard",
    "UsageLimitExceeded",
    "UsageLimits",
    "WorkflowBudget",
    "WorkflowLimits",
    "build_ai_services",
    "requires_model",
]
