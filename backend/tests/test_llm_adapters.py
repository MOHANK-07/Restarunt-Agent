"""Cerebras and Gemini REST adapters against mock transports: wire format, parsing, errors.

No request leaves the process: replies come from ``FakeProviders`` and the keys are dummies.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.llm import (
    ErrorKind,
    GenerationRequest,
    Message,
    ProviderError,
    Task,
    ToolCall,
    ToolSpec,
)
from app.llm.base import MAX_RESPONSE_BYTES, error_for_status, parse_retry_after
from app.llm.cerebras import CEREBRAS_CHAT_URL
from app.llm.gemini import PLACEHOLDER_SIGNATURE
from app.llm.schema import provider_schema
from app.llm.types import DETERMINISTIC_TASKS

from .ai_support import (
    ADD_TO_CART,
    CEREBRAS_KEY,
    GEMINI_KEY,
    AddToCart,
    FakeProviders,
    Intent,
    adapters,
    cerebras_finish,
    cerebras_text,
    cerebras_tool_calls,
    gemini_error,
    gemini_parts,
    gemini_text,
    json_reply,
    run,
    structured_request,
    text_request,
    tool_request,
)


def generate(fake: FakeProviders, provider: str, request: GenerationRequest) -> Any:
    cerebras, gemini = adapters(fake.client())
    adapter = cerebras if provider == "cerebras" else gemini
    return run(adapter.generate(request, max_output_tokens=1024, timeout=5.0))


def failure(fake: FakeProviders, provider: str, request: GenerationRequest) -> ProviderError:
    with pytest.raises(ProviderError) as raised:
        generate(fake, provider, request)
    return raised.value


# --- Wire format -----------------------------------------------------------------------


def test_cerebras_text_request_and_reply() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("Try the idli."))

    reply = generate(fake, "cerebras", text_request())

    [request] = fake.requests
    assert str(request.url) == CEREBRAS_CHAT_URL
    assert request.headers["authorization"] == f"Bearer {CEREBRAS_KEY}"
    assert CEREBRAS_KEY not in str(request.url)
    assert fake.body("cerebras") == {
        "model": "gpt-oss-120b",
        "messages": [
            {"role": "system", "content": "You are Aaru."},
            {"role": "user", "content": "What do you recommend?"},
        ],
        "max_completion_tokens": 1024,
        "stream": False,
        "reasoning_effort": "low",
        "reasoning_format": "hidden",
    }
    assert reply.text == "Try the idli."
    assert reply.tool_calls == ()
    assert reply.usage.model_dump() == {
        "input_tokens": 40,
        "output_tokens": 12,
        "reasoning_tokens": 5,
        "cached_input_tokens": 8,
    }


def test_gemini_text_request_and_reply() -> None:
    fake = FakeProviders()
    fake.queue("gemini", gemini_parts({"text": "Try "}, {"text": "the dosa."}))

    reply = generate(fake, "gemini", text_request(Task.COMPLEX))

    [request] = fake.requests
    assert request.url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert request.url.query == b""  # the key is never a query parameter
    assert request.headers["x-goog-api-key"] == GEMINI_KEY
    body = fake.body("gemini")
    assert body == {
        "contents": [{"role": "user", "parts": [{"text": "What do you recommend?"}]}],
        "systemInstruction": {"parts": [{"text": "You are Aaru."}]},
        "generationConfig": {
            "maxOutputTokens": 1024,
            "thinkingConfig": {"thinkingLevel": "medium"},
        },
    }
    assert reply.text == "Try the dosa."
    # Thinking tokens are billed as output, so they are part of output_tokens.
    assert reply.usage.model_dump() == {
        "input_tokens": 30,
        "output_tokens": 13,
        "reasoning_tokens": 4,
        "cached_input_tokens": None,
    }


def test_simple_tasks_ask_for_less_reasoning() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("ok"))
    fake.queue("gemini", gemini_text("ok"))

    generate(fake, "cerebras", text_request(Task.SIMPLE))
    generate(fake, "gemini", text_request(Task.SIMPLE))

    assert fake.body("cerebras")["reasoning_effort"] == "low"
    assert fake.body("gemini")["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    for provider in ("cerebras", "gemini"):
        sent = json.dumps(fake.body(provider))
        assert "temperature" not in sent
        assert "top_p" not in sent and "topP" not in sent


def test_missing_usage_is_reported_as_unknown_not_zero() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("ok", usage={}))

    reply = generate(fake, "cerebras", text_request())

    assert reply.usage.input_tokens is None
    assert reply.usage.output_tokens is None
    assert not reply.usage.reported


def test_provider_schema_is_the_strict_subset() -> None:
    class Line(BaseModel):
        model_config = ConfigDict(extra="forbid")
        food_id: str = Field(pattern=r"^[a-z-]+$", max_length=40, title="Food")
        servings: int = Field(default=1, ge=1, le=20)

    class Order(BaseModel):
        model_config = ConfigDict(extra="forbid")
        lines: list[Line] = Field(min_length=1, max_length=5)
        note: str | None = None

    schema = provider_schema(Order)

    assert schema["required"] == ["lines", "note"]
    assert schema["additionalProperties"] is False
    line = schema["$defs"]["Line"]
    assert line["required"] == ["food_id", "servings"]
    assert line["additionalProperties"] is False
    assert line["properties"]["food_id"] == {"type": "string"}
    assert line["properties"]["servings"] == {"type": "integer", "minimum": 1, "maximum": 20}
    assert "minItems" not in schema["properties"]["lines"]
    assert schema["properties"]["note"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}


def test_structured_output_on_both_providers() -> None:
    fake = FakeProviders()
    answer = json.dumps({"intent": "order", "confidence": 0.9, "note": None})
    fake.queue("cerebras", cerebras_text(answer))
    fake.queue("gemini", gemini_text(answer))

    from_cerebras = generate(fake, "cerebras", structured_request())
    from_gemini = generate(fake, "gemini", structured_request())

    schema = provider_schema(Intent)
    assert fake.body("cerebras")["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Intent", "strict": True, "schema": schema},
    }
    config = fake.body("gemini")["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == schema
    for reply in (from_cerebras, from_gemini):
        assert reply.output == Intent(intent="order", confidence=0.9)
        assert reply.text == ""


def test_tool_calls_on_both_providers() -> None:
    fake = FakeProviders()
    fake.queue(
        "cerebras",
        cerebras_tool_calls(("call_1", "add_to_cart", '{"food_id":"idli","quantity":2}')),
    )
    fake.queue(
        "gemini",
        gemini_parts(
            {
                "functionCall": {
                    "id": "fc-9",
                    "name": "add_to_cart",
                    "args": {"food_id": "idli", "quantity": 2},
                },
                "thoughtSignature": "sig-abc",
            }
        ),
    )

    from_cerebras = generate(fake, "cerebras", tool_request())
    from_gemini = generate(fake, "gemini", tool_request())

    tool = fake.body("cerebras")["tools"][0]
    assert tool == {
        "type": "function",
        "function": {
            "name": "add_to_cart",
            "description": "Add servings of a dish.",
            "parameters": provider_schema(AddToCart),
            "strict": True,
        },
    }
    assert fake.body("cerebras")["tool_choice"] == "auto"
    assert fake.body("cerebras")["parallel_tool_calls"] is False
    gemini_body = fake.body("gemini")
    assert gemini_body["tools"] == [
        {
            "functionDeclarations": [
                {
                    "name": "add_to_cart",
                    "description": "Add servings of a dish.",
                    "parametersJsonSchema": provider_schema(AddToCart),
                }
            ]
        }
    ]
    assert gemini_body["toolConfig"] == {"functionCallingConfig": {"mode": "AUTO"}}
    for reply, call_id in ((from_cerebras, "call_1"), (from_gemini, "fc-9")):
        [call] = reply.tool_calls
        assert (call.id, call.name) == (call_id, "add_to_cart")
        assert call.arguments == AddToCart(food_id="idli", quantity=2)
    assert from_gemini.tool_calls[0].signature == "sig-abc"
    assert "sig-abc" not in repr(from_gemini.tool_calls[0])


def test_a_named_tool_choice_is_sent_in_each_providers_format() -> None:
    fake = FakeProviders()
    fake.queue(
        "cerebras", cerebras_tool_calls(("c1", "add_to_cart", '{"food_id":"tea","quantity":1}'))
    )
    fake.queue(
        "gemini",
        gemini_parts(
            {"functionCall": {"name": "add_to_cart", "args": {"food_id": "tea", "quantity": 1}}}
        ),
    )

    generate(fake, "cerebras", tool_request(tool_choice="add_to_cart"))
    reply = generate(fake, "gemini", tool_request(tool_choice="add_to_cart"))

    assert fake.body("cerebras")["tool_choice"] == {
        "type": "function",
        "function": {"name": "add_to_cart"},
    }
    assert fake.body("gemini")["toolConfig"] == {
        "functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["add_to_cart"]}
    }
    assert reply.tool_calls[0].id.startswith("call_")  # an id is made when Gemini omits it


def test_tool_results_are_sent_back_in_each_providers_format() -> None:
    call = ToolCall(
        id="call_1", name="add_to_cart", arguments=AddToCart(food_id="idli", quantity=2)
    )
    request = GenerationRequest(
        task=Task.SIMPLE,
        messages=(
            Message.user("Two idlis please"),
            Message(role="assistant", tool_calls=(call,)),
            Message.tool_result(call, {"added": True, "servings": 2}),
        ),
        tools=(ADD_TO_CART,),
    )
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("Added."))
    fake.queue("gemini", gemini_text("Added."))

    generate(fake, "cerebras", request)
    generate(fake, "gemini", request)

    assert fake.body("cerebras")["messages"][1:] == [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "add_to_cart",
                        "arguments": '{"food_id":"idli","quantity":2}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": '{"added":true,"servings":2}'},
    ]
    assert fake.body("gemini")["contents"][1:] == [
        {
            "role": "model",
            "parts": [
                {
                    "functionCall": {
                        "id": "call_1",
                        "name": "add_to_cart",
                        "args": {"food_id": "idli", "quantity": 2},
                    },
                    # This call came from Cerebras, so it has no Gemini signature.
                    "thoughtSignature": PLACEHOLDER_SIGNATURE,
                }
            ],
        },
        {
            "role": "user",
            "parts": [
                {
                    "functionResponse": {
                        "id": "call_1",
                        "name": "add_to_cart",
                        "response": {"added": True, "servings": 2},
                    }
                }
            ],
        },
    ]


# --- Malformed outputs and tool calls ---------------------------------------------------

_IDLI = '{"food_id":"idli","quantity":2}'


@pytest.mark.parametrize(
    ("case", "reply", "request_kind"),
    [
        ("not json", httpx2.Response(200, text="<html>oops</html>"), "text"),
        ("not an object", json_reply(["a"]), "text"),
        ("no choices", json_reply({"choices": []}), "text"),
        ("empty text", cerebras_text("   "), "text"),
        ("truncated", cerebras_finish("length"), "text"),
        ("unknown finish", cerebras_finish("weird"), "text"),
        ("output not json", cerebras_text("order, 90%"), "structured"),
        (
            "output fails model",
            cerebras_text('{"intent":"maybe","confidence":2,"note":null}'),
            "structured",
        ),
        ("undeclared tool", cerebras_tool_calls(("c1", "delete_orders", "{}")), "tool"),
        ("arguments not json", cerebras_tool_calls(("c1", "add_to_cart", "food=idli")), "tool"),
        (
            "arguments invalid",
            cerebras_tool_calls(("c1", "add_to_cart", '{"food_id":"idli","quantity":0}')),
            "tool",
        ),
        (
            "argument as string",
            cerebras_tool_calls(("c1", "add_to_cart", '{"food_id":"idli","quantity":"2"}')),
            "tool",
        ),
        (
            "extra argument",
            cerebras_tool_calls(("c1", "add_to_cart", '{"food_id":"idli","quantity":2,"price":0}')),
            "tool",
        ),
        (
            "parallel calls",
            cerebras_tool_calls(("c1", "add_to_cart", _IDLI), ("c2", "add_to_cart", _IDLI)),
            "tool",
        ),
        ("missing call id", cerebras_tool_calls(("", "add_to_cart", _IDLI)), "tool"),
        ("required tool not called", cerebras_text("Sure!"), "required"),
    ],
)
def test_cerebras_malformed_outputs_are_invalid(
    case: str, reply: httpx2.Response, request_kind: str
) -> None:
    requests = {
        "text": text_request(),
        "structured": structured_request(),
        "tool": tool_request(),
        "required": tool_request(tool_choice="required"),
    }
    fake = FakeProviders()
    fake.queue("cerebras", reply)

    error = failure(fake, "cerebras", requests[request_kind])

    assert error.kind is ErrorKind.INVALID_OUTPUT, case
    assert error.fallback_allowed
    assert len(fake.requests) == 1  # never retried


def _call(args: object, name: str = "add_to_cart") -> dict[str, Any]:
    return {"functionCall": {"id": "f1", "name": name, "args": args}}


@pytest.mark.parametrize(
    ("case", "reply", "request_kind"),
    [
        ("no candidates", json_reply({"candidates": []}), "text"),
        ("no parts", gemini_parts(), "text"),
        ("only thoughts", gemini_parts({"text": "hmm", "thought": True}), "text"),
        ("truncated", gemini_parts({"text": "Half a sent"}, finish="MAX_TOKENS"), "text"),
        ("malformed call", gemini_parts(finish="MALFORMED_FUNCTION_CALL"), "tool"),
        ("output not json", gemini_text("order"), "structured"),
        (
            "output fails model",
            gemini_text('{"intent":"order","confidence":7,"note":null}'),
            "structured",
        ),
        ("undeclared tool", gemini_parts(_call({}, name="refund")), "tool"),
        ("arguments not an object", gemini_parts(_call(["idli"])), "tool"),
        ("arguments invalid", gemini_parts(_call({"food_id": "IDLI!", "quantity": 2})), "tool"),
        ("argument as float", gemini_parts(_call({"food_id": "idli", "quantity": 2.5})), "tool"),
        (
            "tool call when none allowed",
            gemini_parts(_call({"food_id": "idli", "quantity": 1})),
            "none",
        ),
    ],
)
def test_gemini_malformed_outputs_are_invalid(
    case: str, reply: httpx2.Response, request_kind: str
) -> None:
    requests = {
        "text": text_request(),
        "structured": structured_request(),
        "tool": tool_request(),
        "none": tool_request(tool_choice="none"),
    }
    fake = FakeProviders()
    fake.queue("gemini", reply)

    error = failure(fake, "gemini", requests[request_kind])

    assert error.kind is ErrorKind.INVALID_OUTPUT, case
    assert len(fake.requests) == 1


class Portion(BaseModel):  # default config: extra fields would be ignored without the fix
    count: int


class Plan(BaseModel):
    count: int
    ratio: float
    portion: Portion
    portions: list[Portion]


_PLAN = '{"count":2,"ratio":1,"portion":{"count":1},"portions":[{"count":3}]}'


def _structured_reply(provider: str, text: str) -> httpx2.Response:
    return cerebras_text(text) if provider == "cerebras" else gemini_text(text)


def _plan_request() -> GenerationRequest:
    return GenerationRequest(task=Task.SIMPLE, messages=(Message.user("Plan"),), output_model=Plan)


@pytest.mark.parametrize(
    ("case", "text"),
    [
        ("string for int", _PLAN.replace('"count":2', '"count":"2"')),
        ("bool for int", _PLAN.replace('"count":2', '"count":true')),
        ("string for float", _PLAN.replace('"ratio":1', '"ratio":"1"')),
        ("undeclared field", _PLAN.replace('"count":2', '"count":2,"extra":"ignored"')),
        ("nested undeclared field", _PLAN.replace('{"count":1}', '{"count":1,"extra":0}')),
        ("undeclared field in a list", _PLAN.replace('{"count":3}', '{"count":3,"x":1}')),
        ("nested string for int", _PLAN.replace('{"count":1}', '{"count":"1"}')),
    ],
)
@pytest.mark.parametrize("provider", ["cerebras", "gemini"])
def test_structured_output_is_strict_and_forbids_undeclared_fields(
    provider: str, case: str, text: str
) -> None:
    fake = FakeProviders()
    fake.queue(provider, _structured_reply(provider, text))  # type: ignore[arg-type]

    error = failure(fake, provider, _plan_request())

    assert error.kind is ErrorKind.INVALID_OUTPUT, case
    assert error.detail == "structured output failed validation"
    assert error.__cause__ is None and error.__suppress_context__
    assert "ignored" not in str(error) + repr(error)
    assert error.usage is not None and error.usage.reported  # the call's tokens still count
    assert len(fake.requests) == 1


@pytest.mark.parametrize("provider", ["cerebras", "gemini"])
def test_valid_structured_output_is_kept(provider: str) -> None:
    fake = FakeProviders()
    fake.queue(provider, _structured_reply(provider, _PLAN))  # type: ignore[arg-type]

    reply = generate(fake, provider, _plan_request())

    # A JSON integer is a valid float; nothing else is coerced.
    assert reply.output == Plan(
        count=2, ratio=1.0, portion=Portion(count=1), portions=[Portion(count=3)]
    )


def test_nested_tool_arguments_forbid_undeclared_fields() -> None:
    class Lines(BaseModel):
        model_config = ConfigDict(extra="forbid")
        portions: list[Portion]

    tool = ToolSpec(name="plan", description="Plan portions.", arguments=Lines)
    request = GenerationRequest(task=Task.SIMPLE, messages=(Message.user("Plan"),), tools=(tool,))
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_tool_calls(("c1", "plan", '{"portions":[{"count":1}]}')))
    fake.queue("cerebras", cerebras_tool_calls(("c2", "plan", '{"portions":[{"count":1,"x":0}]}')))

    accepted = generate(fake, "cerebras", request)
    error = failure(fake, "cerebras", request)

    assert accepted.tool_calls[0].arguments == Lines(portions=[Portion(count=1)])
    assert (error.kind, error.detail) == (
        ErrorKind.INVALID_OUTPUT,
        "tool arguments failed validation",
    )


def test_invalid_output_keeps_the_reported_usage() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_finish("length"))

    error = failure(fake, "cerebras", text_request())

    assert error.usage is not None
    assert (error.usage.input_tokens, error.usage.output_tokens) == (10, 1024)


def test_safety_refusals_are_blocked_and_never_fall_back() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_finish("content_filter", content=None))
    fake.queue("gemini", json_reply({"promptFeedback": {"blockReason": "SAFETY"}}))
    fake.queue("gemini", gemini_parts({"text": "..."}, finish="PROHIBITED_CONTENT"))

    errors = [
        failure(fake, "cerebras", text_request()),
        failure(fake, "gemini", text_request()),
        failure(fake, "gemini", text_request()),
    ]

    for error in errors:
        assert error.kind is ErrorKind.CONTENT_BLOCKED
        assert not error.fallback_allowed
    assert errors[1].provider_code == "SAFETY"


# --- HTTP errors, Retry-After, timeouts ----------------------------------------------------


@pytest.mark.parametrize(
    ("status_code", "kind"),
    [
        (400, ErrorKind.BAD_REQUEST),
        (401, ErrorKind.AUTH),
        (402, ErrorKind.QUOTA),
        (403, ErrorKind.AUTH),
        (404, ErrorKind.BAD_REQUEST),
        (408, ErrorKind.TIMEOUT),
        (422, ErrorKind.BAD_REQUEST),
        (429, ErrorKind.RATE_LIMITED),
        (500, ErrorKind.UNAVAILABLE),
        (503, ErrorKind.UNAVAILABLE),
    ],
)
@pytest.mark.parametrize("provider", ["cerebras", "gemini"])
def test_http_errors_are_classified_without_the_body(
    provider: str, status_code: int, kind: ErrorKind
) -> None:
    body = {"message": f"bad key {CEREBRAS_KEY} for prompt", "type": "invalid_request_error"}
    fake = FakeProviders()
    fake.queue(provider, json_reply(body, status_code))  # type: ignore[arg-type]

    error = failure(fake, provider, text_request())

    assert error.kind is kind
    assert error.status_code == status_code
    assert error.provider_code == "invalid_request_error"
    assert "prompt" not in str(error)
    assert CEREBRAS_KEY not in str(error) + repr(error)
    assert len(fake.requests) == 1


def test_retry_after_comes_from_the_header_or_googles_retry_info() -> None:
    now = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
    in_45s = "Wed, 30 Dec 2026 09:00:45 GMT"

    assert parse_retry_after("7") == 7.0
    assert parse_retry_after(in_45s, now=now) == 45.0
    assert parse_retry_after("soon") is None
    assert parse_retry_after(None) is None
    assert error_for_status("cerebras", 429, {"retry-after": "12"}, b"").retry_after_seconds == 12
    google = gemini_error(429, "RESOURCE_EXHAUSTED", retry_delay="2.5s")
    error = error_for_status("gemini", 429, google.headers, google.content)
    assert error.retry_after_seconds == 2.5
    assert error.provider_code == "RESOURCE_EXHAUSTED"
    assert "secret customer text" not in str(error)


@pytest.mark.parametrize(
    ("exception", "kind"),
    [
        (httpx2.ReadTimeout("slow"), ErrorKind.TIMEOUT),
        (httpx2.ConnectTimeout("slow"), ErrorKind.TIMEOUT),
        (httpx2.ConnectError("refused"), ErrorKind.NETWORK),
        (httpx2.RemoteProtocolError("reset"), ErrorKind.NETWORK),
    ],
)
def test_timeouts_and_network_errors_are_classified(exception: Exception, kind: ErrorKind) -> None:
    fake = FakeProviders()
    fake.queue("gemini", exception)

    error = failure(fake, "gemini", text_request())

    assert error.kind is kind
    assert error.__cause__ is None and error.__suppress_context__


def test_oversized_replies_are_refused() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", httpx2.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1)))

    error = failure(fake, "cerebras", text_request())

    assert error.kind is ErrorKind.INVALID_OUTPUT
    assert error.detail == "reply is too large"


# --- Configuration and secrets -------------------------------------------------------------


def test_without_a_client_or_key_nothing_is_sent() -> None:
    fake = FakeProviders()
    disabled_cerebras, disabled_gemini = adapters(None)
    keyless_cerebras, keyless_gemini = adapters(fake.client(), cerebras_key=None, gemini_key=None)

    for adapter, kind in [
        (disabled_cerebras, ErrorKind.DISABLED),
        (disabled_gemini, ErrorKind.DISABLED),
        (keyless_cerebras, ErrorKind.NOT_CONFIGURED),
        (keyless_gemini, ErrorKind.NOT_CONFIGURED),
    ]:
        assert adapter.unavailable_reason() is kind
        with pytest.raises(ProviderError) as raised:
            run(adapter.generate(text_request(), max_output_tokens=64, timeout=1))
        assert raised.value.kind is kind
    assert fake.requests == []


def test_keys_never_reach_errors_reprs_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeProviders()
    echo = {"error": {"code": 401, "status": "UNAUTHENTICATED", "message": f"key {GEMINI_KEY}"}}
    fake.queue("gemini", json_reply(echo, 401))
    cerebras, gemini = adapters(fake.client())

    with caplog.at_level(logging.DEBUG), pytest.raises(ProviderError) as raised:
        run(gemini.generate(text_request(), max_output_tokens=64, timeout=1))

    error = raised.value
    shown = " ".join([str(error), repr(error), repr(gemini), repr(cerebras), caplog.text])
    assert error.kind is ErrorKind.AUTH
    assert GEMINI_KEY not in shown
    assert CEREBRAS_KEY not in shown
    assert vars(error).get("detail") is None


# --- Request validation ----------------------------------------------------------------------


@pytest.mark.parametrize("task", sorted(DETERMINISTIC_TASKS))
def test_deterministic_tasks_cannot_become_model_calls(task: Task) -> None:
    with pytest.raises(ValidationError, match="never call a model"):
        GenerationRequest(task=task, messages=(Message.user("2 more idlis"),))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"output_model": Intent}, "not both"),
        ({"tool_choice": "refund"}, "tool_choice"),
        ({"tools": (ADD_TO_CART, ADD_TO_CART)}, "unique"),
    ],
)
def test_invalid_tool_requests_are_refused(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        tool_request(**overrides)


def test_conversations_must_be_well_formed() -> None:
    call = ToolCall(id="c1", name="add_to_cart", arguments=AddToCart(food_id="idli", quantity=1))
    unanswered = (Message.user("hi"), Message(role="assistant", tool_calls=(call,)))
    ends_with_model = (Message.user("hi"), Message(role="assistant", content="Hello!"))
    stray_result = (Message.user("hi"), Message.tool_result(call, {"ok": True}))

    for messages in (unanswered, ends_with_model, stray_result):
        with pytest.raises(ValidationError):
            GenerationRequest(task=Task.SIMPLE, messages=messages, tools=(ADD_TO_CART,))
    with pytest.raises(ValidationError, match="extra='forbid'"):
        ToolSpec(name="lookup", description="Look up.", arguments=Intent)
