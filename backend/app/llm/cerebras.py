"""Cerebras Inference adapter: OpenAI-style chat completions over REST.

Wire format, from https://inference-docs.cerebras.ai/api-reference/chat-completions
(checked for Phase 4):

- ``POST https://api.cerebras.ai/v1/chat/completions`` with ``Authorization: Bearer``.
- ``max_completion_tokens`` includes reasoning tokens. Cerebras reserves it against
  the rate limit before running the request, so a small value avoids early 429s.
- gpt-oss-120b takes ``reasoning_effort`` low, medium or high (not none);
  ``reasoning_format: hidden`` leaves reasoning text out but still counts it.
  Other models get neither field.
- Structured output: ``response_format`` ``json_schema`` with ``strict: true``.
  Tools: ``tools[].function`` with ``strict: true``, ``tool_choice`` and
  ``parallel_tool_calls``. The docs advise against combining the two.
- gpt-oss-120b "may call tools that aren't directly specified", so every call's
  name and arguments are checked (``app.llm.base.tool_call``).
- Reply: ``choices[0].message.content`` and ``.tool_calls[]``, ``finish_reason``
  stop, length, content_filter or tool_calls, and ``usage``.
"""

from collections.abc import Mapping
from typing import Any, ClassVar

from app.llm.base import ProviderReply, RestAdapter, token_count, tool_call
from app.llm.errors import ErrorKind, ProviderError
from app.llm.schema import provider_schema, schema_name
from app.llm.types import TOOL_CHOICES, GenerationRequest, ProviderName, Task, ToolCall, Usage

CEREBRAS_CHAT_URL = "https://api.cerebras.ai/v1/chat/completions"
_REASONING_MODELS = frozenset({"gpt-oss-120b"})


class CerebrasAdapter(RestAdapter):
    name: ClassVar[ProviderName] = "cerebras"

    def url(self) -> str:
        return CEREBRAS_CHAT_URL

    def auth_headers(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def build_payload(self, request: GenerationRequest, max_output_tokens: int) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _messages(request),
            "max_completion_tokens": max_output_tokens,
            "stream": False,
        }
        if self.model in _REASONING_MODELS:
            payload["reasoning_effort"] = "low" if request.task is Task.SIMPLE else "medium"
            payload["reasoning_format"] = "hidden"
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": provider_schema(tool.arguments),
                        "strict": True,
                    },
                }
                for tool in request.tools
            ]
            payload["tool_choice"] = (
                request.tool_choice
                if request.tool_choice in TOOL_CHOICES
                else {"type": "function", "function": {"name": request.tool_choice}}
            )
            payload["parallel_tool_calls"] = request.parallel_tool_calls
        if request.output_model is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name(request.output_model),
                    "strict": True,
                    "schema": provider_schema(request.output_model),
                },
            }
        return payload

    def parse_usage(self, data: Mapping[str, Any]) -> Usage:
        usage = _object(data.get("usage"))
        prompt = _object(usage.get("prompt_tokens_details"))
        completion = _object(usage.get("completion_tokens_details"))
        return Usage(
            input_tokens=token_count(usage.get("prompt_tokens")),
            output_tokens=token_count(usage.get("completion_tokens")),
            reasoning_tokens=token_count(completion.get("reasoning_tokens")),
            cached_input_tokens=token_count(prompt.get("cached_tokens")),
        )

    def parse_reply(
        self, request: GenerationRequest, data: Mapping[str, Any], usage: Usage
    ) -> ProviderReply:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise self.invalid("no choices")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise self.invalid("no message")
        finish_reason = choice.get("finish_reason")
        if finish_reason == "content_filter":
            raise ProviderError(self.name, ErrorKind.CONTENT_BLOCKED)
        if finish_reason == "length":
            raise self.invalid("cut off at the output token limit")
        if finish_reason not in ("stop", "tool_calls"):
            raise self.invalid("unexpected finish reason")
        raw_calls = message.get("tool_calls") or []
        content = message.get("content")
        if not isinstance(raw_calls, list) or not isinstance(content, str | None):
            raise self.invalid("malformed message")
        calls = tuple(self._tool_call(request, raw) for raw in raw_calls)
        return self.finish(
            request,
            model=self.reported_model(data.get("model")),
            text=content or "",
            calls=calls,
            usage=usage,
        )

    def _tool_call(self, request: GenerationRequest, raw: object) -> ToolCall:
        function = raw.get("function") if isinstance(raw, dict) else None
        call_id = raw.get("id") if isinstance(raw, dict) else None
        if not isinstance(function, dict) or not isinstance(call_id, str):
            raise self.invalid("malformed tool call")
        if not 1 <= len(call_id) <= 128:
            raise self.invalid("malformed tool call")
        return tool_call(
            self.name,
            request,
            call_id=call_id,
            name=function.get("name"),
            arguments_json=function.get("arguments"),
        )


def _messages(request: GenerationRequest) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if request.system:
        messages.append({"role": "system", "content": request.system})
    for message in request.messages:
        if message.role == "user":
            messages.append({"role": "user", "content": message.content})
        elif message.role == "tool":
            messages.append(
                {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
            )
        else:
            item: dict[str, Any] = {"role": "assistant"}
            if message.content:
                item["content"] = message.content
            if message.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": call.arguments.model_dump_json(by_alias=True),
                        },
                    }
                    for call in message.tool_calls
                ]
            messages.append(item)
    return messages


def _object(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}
