"""Mock providers for the AI tests. Nothing here, or anywhere in the tests, reaches a provider.

``FakeProviders`` is an ``httpx2.MockTransport`` with a queue of replies per
provider; every request it receives is recorded. An unexpected request fails
the test, and ``conftest.no_outbound_network`` blocks real sockets as well.
The keys are dummies.
"""

import asyncio
import json
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

import httpx2
from pydantic import BaseModel, ConfigDict, Field

from app.llm import (
    GenerationRequest,
    Message,
    Task,
    ToolSpec,
    WorkflowBudget,
    WorkflowLimits,
)
from app.llm.cerebras import CerebrasAdapter
from app.llm.gemini import GeminiAdapter
from app.llm.router import LLMRouter
from app.llm.types import ProviderName

CEREBRAS_KEY = "csk-dummy-cerebras-key-0000000000"
GEMINI_KEY = "AIza-dummy-gemini-key-00000000000"
_HOSTS: dict[str, ProviderName] = {
    "api.cerebras.ai": "cerebras",
    "generativelanguage.googleapis.com": "gemini",
}

Reply = httpx2.Response | BaseException | Callable[[httpx2.Request], Awaitable[httpx2.Response]]


class FakeProviders:
    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self._replies: dict[ProviderName, deque[Reply]] = {"cerebras": deque(), "gemini": deque()}
        self.transport = httpx2.MockTransport(self._handle)

    def queue(self, provider: ProviderName, *replies: Reply) -> None:
        self._replies[provider].extend(replies)

    def calls(self, provider: ProviderName) -> list[httpx2.Request]:
        return [request for request in self.requests if _HOSTS[request.url.host] == provider]

    def body(self, provider: ProviderName, index: int = -1) -> dict[str, Any]:
        return json.loads(self.calls(provider)[index].content)

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        provider = _HOSTS.get(request.url.host)
        assert provider is not None, "request to an unknown host"
        assert self._replies[provider], f"unexpected {provider} request"
        reply = self._replies[provider].popleft()
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, httpx2.Response):
            return reply
        return await reply(request)

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=self.transport, trust_env=False)


def run[T](coroutine: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coroutine)


def json_reply(
    body: object, status_code: int = 200, headers: dict[str, str] | None = None
) -> httpx2.Response:
    return httpx2.Response(status_code, json=body, headers=headers)


def slow(seconds: float, reply: httpx2.Response) -> Callable[[httpx2.Request], Awaitable[Any]]:
    async def handler(_request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(seconds)
        return reply

    return handler


# --- Provider reply bodies, in each provider's documented shape ---


def cerebras_text(text: str, *, usage: dict[str, Any] | None = None) -> httpx2.Response:
    return json_reply(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "model": "gpt-oss-120b",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text, "tool_calls": None},
                }
            ],
            "usage": usage
            if usage is not None
            else {
                "prompt_tokens": 40,
                "completion_tokens": 12,
                "total_tokens": 52,
                "prompt_tokens_details": {"cached_tokens": 8},
                "completion_tokens_details": {"reasoning_tokens": 5},
            },
        }
    )


def cerebras_tool_calls(
    *calls: tuple[str, str, str], finish: str = "tool_calls"
) -> httpx2.Response:
    """``calls`` are (id, name, arguments JSON text)."""
    return json_reply(
        {
            "model": "gpt-oss-120b",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {"name": name, "arguments": arguments},
                            }
                            for call_id, name, arguments in calls
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 60, "completion_tokens": 20, "total_tokens": 80},
        }
    )


def cerebras_finish(reason: str, content: str | None = "partial") -> httpx2.Response:
    return json_reply(
        {
            "choices": [{"index": 0, "finish_reason": reason, "message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 1024},
        }
    )


def gemini_parts(
    *parts: dict[str, Any], finish: str = "STOP", usage: dict[str, Any] | None = None
) -> httpx2.Response:
    return json_reply(
        {
            "candidates": [
                {"content": {"role": "model", "parts": list(parts)}, "finishReason": finish}
            ],
            "usageMetadata": usage
            if usage is not None
            else {
                "promptTokenCount": 30,
                "candidatesTokenCount": 9,
                "thoughtsTokenCount": 4,
                "totalTokenCount": 43,
            },
            "modelVersion": "gemini-3.5-flash-lite",
            "responseId": "resp-test",
        }
    )


def gemini_text(text: str) -> httpx2.Response:
    return gemini_parts({"text": text})


def gemini_error(
    status_code: int, status: str, *, retry_delay: str | None = None
) -> httpx2.Response:
    details = []
    if retry_delay is not None:
        details.append(
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}
        )
    return json_reply(
        {
            "error": {
                "code": status_code,
                "message": "Quota exceeded for prompt 'secret customer text'",
                "status": status,
                "details": details,
            }
        },
        status_code,
    )


# --- Request building blocks ---


class AddToCart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    food_id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    quantity: int = Field(ge=1, le=20)


class Intent(BaseModel):
    intent: str = Field(pattern=r"^(order|question|other)$")
    confidence: float = Field(ge=0, le=1)
    note: str | None = None


ADD_TO_CART = ToolSpec(
    name="add_to_cart", description="Add servings of a dish.", arguments=AddToCart
)


def text_request(
    task: Task = Task.SIMPLE, text: str = "What do you recommend?"
) -> GenerationRequest:
    return GenerationRequest(task=task, system="You are Aaru.", messages=(Message.user(text),))


def tool_request(**overrides: Any) -> GenerationRequest:
    fields: dict[str, Any] = {
        "task": Task.SIMPLE,
        "messages": (Message.user("Two idlis please"),),
        "tools": (ADD_TO_CART,),
    }
    return GenerationRequest(**(fields | overrides))


def structured_request(task: Task = Task.SIMPLE) -> GenerationRequest:
    return GenerationRequest(
        task=task, messages=(Message.user("Classify: two idlis"),), output_model=Intent
    )


def adapters(
    client: httpx2.AsyncClient | None,
    *,
    cerebras_key: str | None = CEREBRAS_KEY,
    gemini_key: str | None = GEMINI_KEY,
) -> tuple[CerebrasAdapter, GeminiAdapter]:
    from pydantic import SecretStr

    return (
        CerebrasAdapter(
            api_key=SecretStr(cerebras_key) if cerebras_key else None,
            model="gpt-oss-120b",
            client=client,
        ),
        GeminiAdapter(
            api_key=SecretStr(gemini_key) if gemini_key else None,
            model="gemini-3.5-flash-lite",
            client=client,
        ),
    )


class FakeMonotonic:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_router(
    fake: FakeProviders | None,
    *,
    clock: Callable[[], float] | None = None,
    timeout: float = 15.0,
    **keys: str | None,
) -> LLMRouter:
    client = fake.client() if fake is not None else None
    kwargs: dict[str, Any] = {"clock": clock} if clock is not None else {}
    return LLMRouter(
        adapters(client, **keys),
        request_timeout_seconds=timeout,
        max_output_tokens=1024,
        **kwargs,
    )


def budget(**limits: Any) -> WorkflowBudget:
    clock = limits.pop("clock", None)
    kwargs: dict[str, Any] = {"clock": clock} if clock is not None else {}
    return WorkflowBudget(WorkflowLimits(**limits), **kwargs)
