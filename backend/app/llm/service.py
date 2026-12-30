"""Builds the router and usage guard from settings.

An HTTP client exists only when ``BARATIE_AI_LIVE_CALLS`` is true and at least
one key is configured. Otherwise both adapters report ``disabled`` (or
``not_configured``) and no code path can open a connection to a provider.

The client is small on purpose (512 MB hosts): HTTP/1.1, a pool of
``2 x BARATIE_MAX_CONCURRENT_AI_REQUESTS`` connections, no retries, no
redirects, and no proxy or ``.netrc`` settings read from the environment.
"""

import time
from dataclasses import dataclass

import httpx2

from app.config import Settings
from app.database import Database
from app.llm.budget import Monotonic
from app.llm.cerebras import CerebrasAdapter
from app.llm.gemini import GeminiAdapter
from app.llm.router import LLMRouter
from app.llm.usage import UsageGuard, UsageLimits
from app.sessions import Clock, SessionService, utc_now


@dataclass(frozen=True, slots=True)
class AIServices:
    router: LLMRouter
    guard: UsageGuard
    client: httpx2.AsyncClient | None

    @property
    def live(self) -> bool:
        return self.client is not None

    async def aclose(self) -> None:
        if self.client is not None:
            await self.client.aclose()


def build_ai_services(
    settings: Settings,
    database: Database,
    sessions: SessionService,
    *,
    clock: Clock = utc_now,
    monotonic: Monotonic = time.monotonic,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> AIServices:
    """``transport`` replaces the network in tests; it is only used when live calls are on."""
    configured = settings.cerebras_api_key is not None or settings.gemini_api_key is not None
    client = None
    if settings.ai_live_calls and configured:
        client = httpx2.AsyncClient(
            transport=transport
            or httpx2.AsyncHTTPTransport(
                retries=0,
                trust_env=False,
                limits=httpx2.Limits(
                    max_connections=2 * settings.max_concurrent_ai_requests,
                    max_keepalive_connections=2,
                    keepalive_expiry=30.0,
                ),
            ),
            timeout=httpx2.Timeout(float(settings.ai_request_timeout_seconds)),
            follow_redirects=False,
            trust_env=False,
        )
    adapters = (
        CerebrasAdapter(
            api_key=settings.cerebras_api_key, model=settings.cerebras_model, client=client
        ),
        GeminiAdapter(api_key=settings.gemini_api_key, model=settings.gemini_model, client=client),
    )
    router = LLMRouter(
        adapters,
        request_timeout_seconds=float(settings.ai_request_timeout_seconds),
        max_output_tokens=settings.max_output_tokens,
        clock=monotonic,
    )
    guard = UsageGuard(
        database,
        sessions,
        UsageLimits.from_settings(settings),
        clock=clock,
        monotonic=monotonic,
    )
    return AIServices(router=router, guard=guard, client=client)
