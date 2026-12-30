"""Provider-neutral requests and results for generative calls.

A ``GenerationRequest`` is validated when it is built, so adapters only ever see
a well-formed conversation: it ends with a user message or tool results, every
tool call is answered before the next message, tool names are unique, and a
deterministic task can never be turned into a model call.

Tool arguments and structured outputs are Pydantic models. Providers are asked
to follow their JSON Schema, and every reply is validated again with the full
model here, so the providers' schema subsets never weaken validation.
"""

import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializeAsAny,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.llm.schema import provider_schema

ProviderName = Literal["cerebras", "gemini"]


class Task(StrEnum):
    """What a call is for. The deterministic tasks of spec section 12 never reach a model."""

    CART_CALCULATION = "cart_calculation"
    INVENTORY_CALCULATION = "inventory_calculation"
    QUANTITY_UPDATE = "quantity_update"
    SERVICE_REQUEST_BUTTON = "service_request_button"
    ORDER_STATUS_LOOKUP = "order_status_lookup"
    CONFIRM_ORDER_BUTTON = "confirm_order_button"
    CANCEL_ORDER_BUTTON = "cancel_order_button"
    KITCHEN_WAIT_TIME = "kitchen_wait_time"
    # Generative. SIMPLE: short replies and classification, Cerebras first.
    # COMPLEX: multi-step reasoning, Gemini first.
    SIMPLE = "simple"
    COMPLEX = "complex"


GENERATIVE_TASKS = frozenset({Task.SIMPLE, Task.COMPLEX})
DETERMINISTIC_TASKS = frozenset(Task) - GENERATIVE_TASKS


def requires_model(task: Task) -> bool:
    return task in GENERATIVE_TASKS


# Cerebras allows a-z A-Z 0-9 _ - up to 64 characters; Gemini a superset of that.
TOOL_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$"
TOOL_CHOICES = frozenset({"auto", "required", "none"})
MAX_TEXT_CHARS = 20_000
MAX_MESSAGES = 40
MAX_TOOLS = 16

_FROZEN = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)
ToolName = Annotated[str, StringConstraints(pattern=TOOL_NAME_PATTERN)]


class ToolSpec(BaseModel):
    """A tool the model may call. ``arguments`` validates every call's input."""

    model_config = _FROZEN

    name: ToolName
    description: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    arguments: type[BaseModel]

    @field_validator("name")
    @classmethod
    def _not_a_choice(cls, value: str) -> str:
        if value in TOOL_CHOICES:
            raise ValueError("tool names auto, required and none are reserved")
        return value

    @field_validator("arguments")
    @classmethod
    def _forbids_extra_fields(cls, value: type[BaseModel]) -> type[BaseModel]:
        if value.model_config.get("extra") != "forbid":
            raise ValueError("tool argument models must set extra='forbid'")
        provider_schema(value)  # the arguments must be a JSON object
        return value


class ToolCall(BaseModel):
    """A validated tool call from a model. ``arguments`` is an instance of the tool's model."""

    model_config = _FROZEN

    id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    name: ToolName
    arguments: SerializeAsAny[BaseModel]
    # Gemini's opaque thought signature, sent back unchanged with the call.
    signature: str | None = Field(default=None, repr=False)


class Message(BaseModel):
    """One conversation turn. System instructions go in ``GenerationRequest.system``."""

    model_config = _FROZEN

    role: Literal["user", "assistant", "tool"]
    content: Annotated[str, StringConstraints(max_length=MAX_TEXT_CHARS)] = ""
    tool_calls: tuple[ToolCall, ...] = ()  # assistant only
    tool_call_id: str | None = None  # tool only: the call this result answers
    tool_name: str | None = None  # tool only

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        if self.role != "assistant" and self.tool_calls:
            raise ValueError("only assistant messages carry tool calls")
        if self.role == "tool":
            if not self.tool_call_id or not self.tool_name:
                raise ValueError("a tool result needs tool_call_id and tool_name")
        elif self.tool_call_id is not None or self.tool_name is not None:
            raise ValueError("only tool results carry tool_call_id and tool_name")
        if self.role == "user" and not self.content.strip():
            raise ValueError("a user message needs text")
        if self.role == "assistant" and not self.content.strip() and not self.tool_calls:
            raise ValueError("an assistant message needs text or tool calls")
        return self

    @classmethod
    def user(cls, text: str) -> Self:
        return cls(role="user", content=text)

    @classmethod
    def tool_result(cls, call: ToolCall, result: Mapping[str, Any]) -> Self:
        """The result of running ``call``, as a JSON object."""
        content = json.dumps(dict(result), ensure_ascii=False, separators=(",", ":"))
        return cls(role="tool", content=content, tool_call_id=call.id, tool_name=call.name)


class GenerationRequest(BaseModel):
    """One generative call. ``output_model`` asks for structured output instead of text."""

    model_config = _FROZEN

    task: Task
    system: Annotated[str, StringConstraints(max_length=MAX_TEXT_CHARS)] = ""
    messages: Annotated[tuple[Message, ...], Field(min_length=1, max_length=MAX_MESSAGES)]
    tools: Annotated[tuple[ToolSpec, ...], Field(max_length=MAX_TOOLS)] = ()
    # "auto", "required", "none" or the name of one tool.
    tool_choice: str = "auto"
    parallel_tool_calls: bool = False
    output_model: type[BaseModel] | None = None
    # Lowered to BARATIE_MAX_OUTPUT_TOKENS if higher.
    max_output_tokens: Annotated[int, Field(ge=16)] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not requires_model(self.task):
            raise ValueError("deterministic tasks are handled in Python and never call a model")
        if self.tools and self.output_model is not None:
            # Cerebras documents the combination as unsupported: call tools first,
            # then ask for structured output in a separate request.
            raise ValueError("a request uses tools or structured output, not both")
        names = [tool.name for tool in self.tools]
        if len(set(names)) != len(names):
            raise ValueError("tool names must be unique")
        if self.tool_choice not in TOOL_CHOICES and self.tool_choice not in names:
            raise ValueError("tool_choice must be auto, required, none or a tool's name")
        if self.tool_choice != "auto" and not self.tools:
            raise ValueError("tool_choice needs tools")
        if self.output_model is not None:
            provider_schema(self.output_model)  # the root must be a JSON object
        _check_conversation(self.messages)
        return self


def _check_conversation(messages: tuple[Message, ...]) -> None:
    """Every tool call is answered, right after it, before the conversation moves on."""
    seen_ids: set[str] = set()
    pending: dict[str, str] = {}
    for message in messages:
        if message.role == "tool":
            if pending.get(message.tool_call_id or "") != message.tool_name:
                raise ValueError("a tool result must answer a tool call from the message before")
            del pending[message.tool_call_id or ""]
            continue
        if pending:
            raise ValueError("every tool call needs its result before the next message")
        for call in message.tool_calls:
            if call.id in seen_ids:
                raise ValueError("tool call ids must be unique")
            seen_ids.add(call.id)
            pending[call.id] = call.name
    if pending:
        raise ValueError("every tool call needs its result before the next message")
    if messages[-1].role not in ("user", "tool"):
        raise ValueError("the conversation must end with a user message or tool results")


class Usage(BaseModel):
    """Tokens as the provider reported them. ``None`` means not reported, never a guess.

    ``output_tokens`` includes reasoning (thinking) tokens, which both providers bill as output.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None

    @property
    def reported(self) -> bool:
        return self.input_tokens is not None or self.output_tokens is not None


class GenerationResult(BaseModel):
    """A validated answer from a real provider call."""

    model_config = _FROZEN

    provider: ProviderName
    model: str
    text: str  # empty when the answer is tool calls or structured output
    output: SerializeAsAny[BaseModel] | None = None  # an instance of the request's output_model
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: Literal["stop", "tool_calls"]
    usage: Usage
    duration_ms: int
    # True when an earlier provider failed during this call.
    fallback: bool = False

    def as_message(self) -> Message:
        """This answer as an assistant turn, for the next request in a conversation."""
        content = self.text or (self.output.model_dump_json() if self.output is not None else "")
        return Message(role="assistant", content=content, tool_calls=self.tool_calls)
