"""Google Gemini adapter: ``generateContent`` over REST.

Wire format, from https://aistudio.google.com/api-reference/generate-content/generate-content
and the Gemini 3.5 Flash-Lite migration notes (checked for Phase 4):

- ``POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent``
  with the key in the ``x-goog-api-key`` header, never in the URL.
- ``generationConfig.maxOutputTokens``; ``thinkingConfig.thinkingLevel`` (minimal is
  the 3.5 Flash-Lite default; Gemini 1.x and 2.x models reject it, so they get none).
  ``temperature``, ``topP`` and ``topK`` are deprecated and never sent.
- Structured output: ``responseMimeType: application/json`` and ``responseJsonSchema``.
- Tools: ``tools[].functionDeclarations[]`` with ``parametersJsonSchema``, and
  ``toolConfig.functionCallingConfig`` (AUTO, ANY, NONE, ``allowedFunctionNames``).
- The conversation may not end with a model turn (checked in ``GenerationRequest``).
- Function calls carry a ``thoughtSignature`` that must be sent back with the call.
  Calls from another provider get Google's documented placeholder signature.
  Tool results go back in one user turn, ``functionResponse`` with the call's id.
- Reply: ``candidates[0].content.parts[]`` (``text`` or ``functionCall``), ``finishReason``,
  ``promptFeedback.blockReason`` and ``usageMetadata``.
"""

import json
import secrets
from collections.abc import Mapping
from typing import Any, ClassVar

from app.llm.base import ProviderReply, RestAdapter, token_count, tool_call
from app.llm.errors import ErrorKind, ProviderError
from app.llm.schema import provider_schema
from app.llm.types import TOOL_CHOICES, GenerationRequest, ProviderName, Task, ToolCall, Usage

GEMINI_GENERATE_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
# Google's documented value for function calls that the API did not generate.
PLACEHOLDER_SIGNATURE = "skip_thought_signature_validator"
_NO_THINKING_LEVEL = ("gemini-1", "gemini-2")
_BLOCKED = frozenset(
    {
        "SAFETY",
        "PROHIBITED_CONTENT",
        "BLOCKLIST",
        "SPII",
        "IMAGE_SAFETY",
        "IMAGE_PROHIBITED_CONTENT",
    }
)
_MODES = {"auto": "AUTO", "required": "ANY", "none": "NONE"}
_MAX_SIGNATURE_CHARS = 64 * 1024


class GeminiAdapter(RestAdapter):
    name: ClassVar[ProviderName] = "gemini"

    def url(self) -> str:
        return GEMINI_GENERATE_URL.format(model=self.model)

    def auth_headers(self, key: str) -> dict[str, str]:
        return {"x-goog-api-key": key}

    def build_payload(self, request: GenerationRequest, max_output_tokens: int) -> dict[str, Any]:
        config: dict[str, Any] = {"maxOutputTokens": max_output_tokens}
        if not self.model.startswith(_NO_THINKING_LEVEL):
            level = "minimal" if request.task is Task.SIMPLE else "medium"
            config["thinkingConfig"] = {"thinkingLevel": level}
        payload: dict[str, Any] = {"contents": _contents(request), "generationConfig": config}
        if request.system:
            payload["systemInstruction"] = {"parts": [{"text": request.system}]}
        if request.tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parametersJsonSchema": provider_schema(tool.arguments),
                        }
                        for tool in request.tools
                    ]
                }
            ]
            calling: dict[str, Any] = {"mode": _MODES.get(request.tool_choice, "ANY")}
            if request.tool_choice not in TOOL_CHOICES:
                calling["allowedFunctionNames"] = [request.tool_choice]
            payload["toolConfig"] = {"functionCallingConfig": calling}
        if request.output_model is not None:
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = provider_schema(request.output_model)
        return payload

    def parse_usage(self, data: Mapping[str, Any]) -> Usage:
        meta = data.get("usageMetadata")
        meta = meta if isinstance(meta, dict) else {}
        prompt = token_count(meta.get("promptTokenCount"))
        tool_prompt = token_count(meta.get("toolUsePromptTokenCount"))
        candidates = token_count(meta.get("candidatesTokenCount"))
        thoughts = token_count(meta.get("thoughtsTokenCount"))
        return Usage(
            input_tokens=None if prompt is None else prompt + (tool_prompt or 0),
            # Thinking tokens are billed as output, as Cerebras counts reasoning tokens.
            output_tokens=(
                None
                if candidates is None and thoughts is None
                else (candidates or 0) + (thoughts or 0)
            ),
            reasoning_tokens=thoughts,
            cached_input_tokens=token_count(meta.get("cachedContentTokenCount")),
        )

    def parse_reply(
        self, request: GenerationRequest, data: Mapping[str, Any], usage: Usage
    ) -> ProviderReply:
        feedback = data.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            raise ProviderError(
                self.name, ErrorKind.CONTENT_BLOCKED, provider_code=feedback.get("blockReason")
            )
        candidates = data.get("candidates")
        if (
            not isinstance(candidates, list)
            or not candidates
            or not isinstance(candidates[0], dict)
        ):
            raise self.invalid("no candidates")
        candidate = candidates[0]
        finish_reason = candidate.get("finishReason")
        if finish_reason in _BLOCKED:
            raise ProviderError(self.name, ErrorKind.CONTENT_BLOCKED, provider_code=finish_reason)
        if finish_reason == "MAX_TOKENS":
            raise self.invalid("cut off at the output token limit")
        if finish_reason != "STOP":
            # MALFORMED_FUNCTION_CALL, UNEXPECTED_TOOL_CALL, RECITATION, OTHER, ...
            raise ProviderError(
                self.name,
                ErrorKind.INVALID_OUTPUT,
                provider_code=finish_reason,
                detail="unexpected finish reason",
            )
        content = candidate.get("content")
        parts = content.get("parts", []) if isinstance(content, dict) else []
        if not isinstance(parts, list):
            raise self.invalid("malformed content")
        texts: list[str] = []
        calls: list[ToolCall] = []
        for part in parts:
            if not isinstance(part, dict):
                raise self.invalid("malformed content")
            if part.get("thought") is True:
                continue  # thought summaries are never shown or kept
            if "functionCall" in part:
                calls.append(self._tool_call(request, part))
            elif isinstance(part.get("text"), str):
                texts.append(part["text"])
        return self.finish(
            request,
            model=self.reported_model(data.get("modelVersion")),
            text="".join(texts),
            calls=tuple(calls),
            usage=usage,
        )

    def _tool_call(self, request: GenerationRequest, part: Mapping[str, Any]) -> ToolCall:
        call = part["functionCall"]
        if not isinstance(call, dict):
            raise self.invalid("malformed tool call")
        args = call.get("args", {})
        call_id = call.get("id")
        if not isinstance(args, dict):
            raise self.invalid("tool arguments not JSON")
        if not (isinstance(call_id, str) and 1 <= len(call_id) <= 128):
            call_id = f"call_{secrets.token_hex(8)}"  # older models leave the id out
        signature = part.get("thoughtSignature")
        if not (isinstance(signature, str) and len(signature) <= _MAX_SIGNATURE_CHARS):
            signature = None
        return tool_call(
            self.name,
            request,
            call_id=call_id,
            name=call.get("name"),
            arguments_json=json.dumps(args),
            signature=signature,
        )


def _contents(request: GenerationRequest) -> list[dict[str, Any]]:
    contents: list[dict[str, Any]] = []
    previous_was_tool = False
    for message in request.messages:
        if message.role == "tool":
            part = {
                "functionResponse": {
                    "id": message.tool_call_id,
                    "name": message.tool_name,
                    "response": _response_object(message.content),
                }
            }
            if previous_was_tool:
                contents[-1]["parts"].append(part)  # parallel results share one turn
            else:
                contents.append({"role": "user", "parts": [part]})
            previous_was_tool = True
            continue
        previous_was_tool = False
        if message.role == "user":
            contents.append({"role": "user", "parts": [{"text": message.content}]})
            continue
        parts: list[dict[str, Any]] = []
        if message.content:
            parts.append({"text": message.content})
        for index, call in enumerate(message.tool_calls):
            function_part: dict[str, Any] = {
                "functionCall": {
                    "id": call.id,
                    "name": call.name,
                    "args": call.arguments.model_dump(mode="json", by_alias=True),
                }
            }
            # The first call of each step must carry a signature.
            signature = call.signature or (PLACEHOLDER_SIGNATURE if index == 0 else None)
            if signature:
                function_part["thoughtSignature"] = signature
            parts.append(function_part)
        contents.append({"role": "model", "parts": parts})
    return contents


def _response_object(content: str) -> dict[str, Any]:
    try:
        value = json.loads(content)
    except ValueError:
        return {"output": content}
    return value if isinstance(value, dict) else {"output": value}
