"""What both REST adapters share: one bounded HTTP call, error classification, validation.

Adapters send exactly one HTTP request per ``generate`` call. There are no
retries here or in the transport (``retries=0``); the router alone decides
whether to try the other provider. Response bodies are read up to
``MAX_RESPONSE_BYTES`` and never copied into exceptions or logs; only a short
error identifier (such as ``RESOURCE_EXHAUSTED``) and the retry delay are kept.
"""

import email.utils
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol

import httpx2
from pydantic import BaseModel, SecretStr, ValidationError

from app.config import MODEL_ID_PATTERN
from app.llm.errors import ErrorKind, ProviderError, safe_code
from app.llm.types import (
    TOOL_CHOICES,
    GenerationRequest,
    ProviderName,
    ToolCall,
    Usage,
)

MAX_RESPONSE_BYTES = 512 * 1024
MAX_ARGUMENT_CHARS = 32_000
_DELTA_SECONDS = re.compile(r"\d{1,7}")
_DURATION = re.compile(r"(\d{1,7}(?:\.\d{1,9})?)s")


@dataclass(frozen=True, slots=True)
class ProviderReply:
    """A validated reply from one provider call, before the router adds timing."""

    model: str
    text: str
    output: BaseModel | None
    tool_calls: tuple[ToolCall, ...]
    usage: Usage


class ProviderAdapter(Protocol):
    name: ProviderName
    model: str

    def unavailable_reason(self) -> ErrorKind | None:
        """Why no request can be sent (disabled, no key), or None when one can."""
        ...

    async def generate(
        self, request: GenerationRequest, *, max_output_tokens: int, timeout: float
    ) -> ProviderReply:
        """Send one request. Raises ``ProviderError``; never retries."""
        ...


class RestAdapter:
    """Base for the REST adapters. ``client`` is None when live calls are off."""

    name: ClassVar[ProviderName]

    def __init__(
        self, *, api_key: SecretStr | None, model: str, client: httpx2.AsyncClient | None
    ) -> None:
        if re.fullmatch(MODEL_ID_PATTERN, model) is None:
            raise ValueError("invalid model id")
        self._api_key = api_key
        self.model = model
        self._client = client

    def __repr__(self) -> str:  # never shows the key
        return (
            f"{type(self).__name__}(model={self.model!r}, {self.unavailable_reason() or 'ready'})"
        )

    def unavailable_reason(self) -> ErrorKind | None:
        if self._client is None:
            return ErrorKind.DISABLED
        if self._api_key is None:
            return ErrorKind.NOT_CONFIGURED
        return None

    async def generate(
        self, request: GenerationRequest, *, max_output_tokens: int, timeout: float
    ) -> ProviderReply:
        reason = self.unavailable_reason()
        if reason is not None or self._client is None or self._api_key is None:
            raise ProviderError(self.name, reason or ErrorKind.DISABLED)
        data = await post_json(
            self._client,
            self.name,
            self.url(),
            headers=self.auth_headers(self._api_key.get_secret_value()),
            payload=self.build_payload(request, max_output_tokens),
            timeout=timeout,
        )
        usage = self.parse_usage(data)
        try:
            return self.parse_reply(request, data, usage)
        except ProviderError as exc:
            exc.usage = usage  # tokens were spent even though the reply is unusable
            raise

    # Provider-specific parts.
    def url(self) -> str:
        raise NotImplementedError

    def auth_headers(self, key: str) -> dict[str, str]:
        raise NotImplementedError

    def build_payload(self, request: GenerationRequest, max_output_tokens: int) -> dict[str, Any]:
        raise NotImplementedError

    def parse_usage(self, data: Mapping[str, Any]) -> Usage:
        raise NotImplementedError

    def parse_reply(
        self, request: GenerationRequest, data: Mapping[str, Any], usage: Usage
    ) -> ProviderReply:
        raise NotImplementedError

    def invalid(self, detail: str) -> ProviderError:
        return ProviderError(self.name, ErrorKind.INVALID_OUTPUT, detail=detail)

    def reported_model(self, value: object) -> str:
        """The model the provider says it used, if it looks like a model id."""
        if isinstance(value, str) and re.fullmatch(MODEL_ID_PATTERN, value):
            return value
        return self.model

    def finish(
        self,
        request: GenerationRequest,
        *,
        model: str,
        text: str,
        calls: tuple[ToolCall, ...],
        usage: Usage,
    ) -> ProviderReply:
        """The checks both providers share once text and tool calls are parsed."""
        check_tool_policy(self.name, request, calls)
        if calls:
            return ProviderReply(model=model, text=text, output=None, tool_calls=calls, usage=usage)
        output = structured_output(self.name, request, text)
        if output is None and not text.strip():
            raise self.invalid("empty reply")
        return ProviderReply(
            model=model, text="" if output else text, output=output, tool_calls=(), usage=usage
        )


async def post_json(
    client: httpx2.AsyncClient,
    provider: ProviderName,
    url: str,
    *,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout: float,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """POST ``payload`` and return the JSON object of a 200 response of at most ``max_bytes``."""
    request = client.build_request(
        "POST",
        url,
        headers={**headers, "Accept": "application/json"},
        json=payload,
        timeout=httpx2.Timeout(timeout),
    )
    try:
        response = await client.send(request, stream=True)
    except httpx2.TimeoutException:
        raise ProviderError(provider, ErrorKind.TIMEOUT) from None
    except httpx2.RequestError:
        raise ProviderError(provider, ErrorKind.NETWORK) from None
    try:
        body = await _read_limited(response, provider, max_bytes)
    finally:
        await response.aclose()
    if response.status_code != 200:
        raise error_for_status(provider, response.status_code, response.headers, body)
    try:
        data = json.loads(body)
    except ValueError:
        raise ProviderError(
            provider, ErrorKind.INVALID_OUTPUT, detail="reply is not JSON"
        ) from None
    if not isinstance(data, dict):
        raise ProviderError(provider, ErrorKind.INVALID_OUTPUT, detail="reply is not an object")
    return data


async def _read_limited(response: httpx2.Response, provider: ProviderName, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    try:
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > max_bytes:
                raise ProviderError(
                    provider,
                    ErrorKind.INVALID_OUTPUT,
                    status_code=response.status_code,
                    detail="reply is too large",
                )
            chunks.append(chunk)
    except httpx2.TimeoutException:
        raise ProviderError(provider, ErrorKind.TIMEOUT) from None
    except httpx2.DecodingError:
        raise ProviderError(
            provider, ErrorKind.INVALID_OUTPUT, detail="undecodable reply"
        ) from None
    except httpx2.RequestError:
        raise ProviderError(provider, ErrorKind.NETWORK) from None
    return b"".join(chunks)


def error_for_status(
    provider: ProviderName,
    status_code: int,
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: datetime | None = None,
) -> ProviderError:
    """Classify a non-200 reply. Only a short error code and the retry delay are kept."""
    code, body_delay = _error_facts(body)
    retry_after = parse_retry_after(headers.get("retry-after"), now=now)
    if retry_after is None:
        retry_after = body_delay
    if status_code == 429:
        kind = ErrorKind.RATE_LIMITED
    elif status_code in (401, 403):
        kind = ErrorKind.AUTH
    elif status_code == 402:
        kind = ErrorKind.QUOTA
    elif status_code == 408:
        kind = ErrorKind.TIMEOUT
    elif status_code >= 500:
        kind = ErrorKind.UNAVAILABLE
    else:
        kind = ErrorKind.BAD_REQUEST
    return ProviderError(
        provider,
        kind,
        status_code=status_code,
        retry_after_seconds=retry_after,
        provider_code=code,
    )


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Seconds from a ``Retry-After`` header: delta-seconds or an HTTP date."""
    if value is None:
        return None
    text = value.strip()
    if _DELTA_SECONDS.fullmatch(text):
        return float(text)
    if len(text) > 64:
        return None
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


def _error_facts(body: bytes) -> tuple[str | None, float | None]:
    """A short error identifier and Google's ``RetryInfo.retryDelay``, from an error body.

    Cerebras sends ``{"type", "code", "message"}``; Google sends
    ``{"error": {"code", "status", "message", "details"}}``. Messages are ignored.
    """
    try:
        data = json.loads(body)
    except ValueError:
        return None, None
    if not isinstance(data, dict):
        return None, None
    error = data.get("error") if isinstance(data.get("error"), dict) else data
    code = safe_code(error.get("status")) or safe_code(error.get("code"))
    code = code or safe_code(error.get("type"))
    delay = None
    details = error.get("details")
    if isinstance(details, list):
        for item in details[:10]:
            if isinstance(item, dict) and str(item.get("@type", "")).endswith(".RetryInfo"):
                match = _DURATION.fullmatch(str(item.get("retryDelay", "")))
                if match:
                    delay = float(match.group(1))
    return code, delay


def token_count(value: object) -> int | None:
    """A reported token count, or None when it is missing or not a non-negative integer."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def tool_call(
    provider: ProviderName,
    request: GenerationRequest,
    *,
    call_id: str,
    name: object,
    arguments_json: object,
    signature: str | None = None,
) -> ToolCall:
    """Validate one tool call: a declared tool, and arguments that its model accepts strictly."""
    spec = next((tool for tool in request.tools if tool.name == name), None)
    if spec is None:
        raise ProviderError(provider, ErrorKind.INVALID_OUTPUT, detail="call to an undeclared tool")
    if not isinstance(arguments_json, str) or len(arguments_json) > MAX_ARGUMENT_CHARS:
        raise ProviderError(provider, ErrorKind.INVALID_OUTPUT, detail="tool arguments not JSON")
    try:
        arguments = spec.arguments.model_validate_json(arguments_json, strict=True, extra="forbid")
    except ValidationError:
        # Not chained: the validation error quotes the model's output.
        raise ProviderError(
            provider, ErrorKind.INVALID_OUTPUT, detail="tool arguments failed validation"
        ) from None
    return ToolCall(id=call_id, name=spec.name, arguments=arguments, signature=signature)


def check_tool_policy(
    provider: ProviderName, request: GenerationRequest, calls: tuple[ToolCall, ...]
) -> None:
    """The calls respect ``tool_choice`` and ``parallel_tool_calls``, with unique ids."""
    if calls:
        if request.tool_choice == "none":
            detail = "tool call when none was allowed"
        elif len(calls) > 1 and not request.parallel_tool_calls:
            detail = "parallel tool calls were not allowed"
        elif request.tool_choice not in TOOL_CHOICES and any(
            call.name != request.tool_choice for call in calls
        ):
            detail = "call to a tool other than the one required"
        elif len({call.id for call in calls}) != len(calls):
            detail = "duplicate tool call ids"
        else:
            return
    elif request.tool_choice in ("auto", "none"):
        return
    else:
        detail = "no tool call although one was required"
    raise ProviderError(provider, ErrorKind.INVALID_OUTPUT, detail=detail)


def structured_output(
    provider: ProviderName, request: GenerationRequest, text: str
) -> BaseModel | None:
    """Validate structured output with the full model, or None for a text request.

    Strict, like tool arguments: no type coercion (``"2"`` is not an int) and no
    undeclared fields at any depth, whatever the model's own ``extra`` setting.
    """
    if request.output_model is None:
        return None
    try:
        return request.output_model.model_validate_json(text, strict=True, extra="forbid")
    except ValidationError:
        # Not chained: the validation error quotes the model's output.
        raise ProviderError(
            provider, ErrorKind.INVALID_OUTPUT, detail="structured output failed validation"
        ) from None
