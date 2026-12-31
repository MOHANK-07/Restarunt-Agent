"""Query embeddings for semantic search: bounded cache, workflow budget, cooldown, fallback.

``QueryEmbedder.embed`` never raises for a provider problem or a used-up limit.
It returns a vector, or ``None`` with the reason, and the retriever then searches
by keyword only.

- **Cache.** At most ``BARATIE_EMBEDDING_CACHE_SIZE`` vectors, least recently used
  first out. Keys are SHA-256 hashes of model, size and the formatted query, so the
  cache holds no question text. A hit sends nothing and costs no budget.
- **Budget.** Each request is counted with ``WorkflowBudget.begin_embedding_request``
  (time left, ``BARATIE_MAX_EMBEDDING_REQUESTS_PER_WORKFLOW``, the daily call cap)
  and recorded with ``record_call``, failed or not.
- **Timeout.** ``BARATIE_EMBEDDING_TIMEOUT_SECONDS``, never more than the workflow has left.
- **Cooldown.** A failure skips the endpoint for every request for a while, with the
  same rules as the generative router (``app.llm.router.cooldown_seconds``).
"""

import asyncio
import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

import numpy as np

from app.llm.budget import CallRecord, Monotonic, WorkflowBudget
from app.llm.errors import ErrorKind, ProviderError, UsageLimitExceeded
from app.llm.router import cooldown_seconds
from app.llm.types import Usage
from app.rag.embeddings import GeminiEmbedder, format_query

# Limits that end semantic search for this workflow. With under a second left
# ("no_time"), keyword search still completes; the caller's next step decides.
_FALLBACK_LIMITS = {
    "embedding_requests": "embedding_budget",
    "daily_calls": "daily_limit",
    "workflow_seconds": "no_time",
}


@dataclass(frozen=True, slots=True)
class QueryVector:
    vector: np.ndarray | None
    source: Literal["cache", "provider"] | None
    reason: str | None  # why there is no vector: disabled, cooling_down, timeout, ...

    @property
    def ok(self) -> bool:
        return self.vector is not None


class QueryEmbedder:
    def __init__(
        self,
        embedder: GeminiEmbedder,
        *,
        cache_size: int,
        timeout_seconds: float,
        clock: Monotonic = time.monotonic,
    ) -> None:
        if cache_size < 0 or timeout_seconds <= 0:
            raise ValueError("invalid cache size or timeout")
        self.embedder = embedder
        self.cache_size = cache_size
        self.timeout_seconds = timeout_seconds
        self._clock = clock
        self._cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self._cooldown_until = 0.0
        self.hits = 0
        self.requests = 0
        self.failures = 0

    @property
    def model(self) -> str:
        return self.embedder.model

    def unavailable_reason(self) -> str | None:
        """Why no request can be sent now, or None. The cache may still answer."""
        reason = self.embedder.unavailable_reason()
        if reason is not None:
            return reason.value
        if self.cooldown_remaining() > 0:
            return ErrorKind.COOLING_DOWN.value
        return None

    def cooldown_remaining(self) -> float:
        return max(0.0, self._cooldown_until - self._clock())

    def cache_len(self) -> int:
        return len(self._cache)

    def stats(self) -> dict[str, int]:
        return {
            "cache_entries": len(self._cache),
            "cache_hits": self.hits,
            "requests": self.requests,
            "failures": self.failures,
        }

    def _key(self, formatted: str) -> str:
        material = f"{self.embedder.model}|{self.embedder.dimensions}|{formatted}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    async def embed(self, query: str, budget: WorkflowBudget) -> QueryVector:
        """A unit vector for the question, from the cache or one request. See the module doc."""
        formatted = format_query(query)  # ValueError for an empty question
        key = self._key(formatted)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            self.hits += 1
            return QueryVector(cached, "cache", None)
        reason = self.unavailable_reason()
        if reason is not None:
            return QueryVector(None, None, reason)
        try:
            await budget.begin_embedding_request()
        except UsageLimitExceeded as exc:
            reason = _FALLBACK_LIMITS.get(exc.limit)
            if reason is None:
                raise
            return QueryVector(None, None, reason)
        timeout = min(self.timeout_seconds, budget.remaining_seconds())
        started = self._clock()
        self.requests += 1
        try:
            batch = await self.embedder.embed([formatted], timeout=timeout)
        except ProviderError as exc:
            self._failed(budget, exc, started)
            return QueryVector(None, None, exc.kind.value)
        except asyncio.CancelledError:
            # Sent, so it counts even though nobody waits for the answer.
            self._failed(budget, ProviderError("gemini", ErrorKind.TIMEOUT), started)
            raise
        budget.record_call(
            CallRecord(
                "gemini",
                self.embedder.model,
                "ok",
                Usage(input_tokens=batch.prompt_tokens),
                self._ms(started),
                purpose="embedding",
            )
        )
        vector = batch.vectors[0].copy()
        vector.flags.writeable = False
        if self.cache_size:
            self._cache[key] = vector
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return QueryVector(vector, "provider", None)

    def _failed(self, budget: WorkflowBudget, error: ProviderError, started: float) -> None:
        self.failures += 1
        budget.record_call(
            CallRecord(
                "gemini",
                self.embedder.model,
                error.kind,
                Usage(),
                self._ms(started),
                purpose="embedding",
            )
        )
        cooldown = cooldown_seconds(error)
        if cooldown > 0:
            self._cooldown_until = max(self._cooldown_until, self._clock() + cooldown)

    def _ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * 1000))
