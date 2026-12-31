"""Public JSON contracts.

Field names are camelCase on the wire to match the frontend types in ``src/types``.
"""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

from app.drafts import normalize_instructions
from app.models import MAX_INSTRUCTIONS_CHARS
from app.pricing import MAX_CART_LINES, MAX_SERVINGS_PER_ITEM


class ApiModel(BaseModel):
    """Base for every request and response body."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        extra="forbid",
    )


ErrorCode = Literal[
    "bad_request",
    "not_found",
    "method_not_allowed",
    "payload_too_large",
    "unsupported_media_type",
    "validation_error",
    "internal_error",
    "http_error",
    "session_required",
    "session_expired",
    "session_limit_reached",
    "service_unavailable",
    # Assistant (app.llm.errors codes, and the turn lock)
    "ai_error",
    "ai_message_invalid",
    "ai_busy",
    "ai_rate_limited",
    "ai_session_limit",
    "ai_daily_limit",
    "ai_timeout",
    "ai_workflow_limit",
    "ai_request_key_conflict",
    "ai_request_in_progress",
    "ai_request_failed",
    "ai_unavailable",
    "turn_in_progress",
    # Table service requests
    "table_required",
    "service_request_conflict",
    "service_request_limit",
    # Order review and confirmation
    "review_not_found",
    "review_expired",
    "review_busy",
    "review_closed",
    "review_stale",
    "review_changed",
    "review_key_conflict",
    "decision_rejected",
    "seating_mismatch",
    "cart_changed",
    "order_empty",
    "order_needs_edit",
    "order_key_conflict",
    "order_not_found",
    "order_unavailable",
    "ordering_closed",
    # Workflow history (app.observability)
    "workflow_run_not_found",
    "workflow_stream_limit",
    "workflow_stream_busy",
]


class ErrorDetail(ApiModel):
    """One invalid input. The submitted value is never echoed back."""

    location: list[str | int]
    message: str
    type: str


class ErrorBody(ApiModel):
    code: ErrorCode
    message: str
    request_id: str
    details: list[ErrorDetail] | None = None


class ErrorResponse(ApiModel):
    """Body of every error response from the API."""

    error: ErrorBody


class HealthResponse(ApiModel):
    status: Literal["ok"]


class ReadinessChecks(ApiModel):
    database: Literal["ok", "unavailable"]


class ReadinessResponse(ApiModel):
    status: Literal["ready", "unavailable"]
    checks: ReadinessChecks


# Menu


FoodCategory = Literal[
    "breakfast", "starters", "main-course", "biryani", "side-dishes", "beverages", "desserts"
]
FoodType = Literal["veg", "non-veg"]
Availability = Literal["available", "temporarily_unavailable"]
# Lower-case words joined by single hyphens, as in the frontend menu ("masala-dosa").
FoodId = Annotated[
    str,
    StringConstraints(
        strict=True, min_length=1, max_length=64, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$"
    ),
]


class PieceName(ApiModel):
    """Singular and plural name of one stock unit, such as idli / idlis."""

    one: str
    many: str


class MenuItemResponse(ApiModel):
    """One dish. Same fields as the frontend ``FoodItem``, except the price is in paise."""

    id: str
    name: str
    description: str
    price_paise: int = Field(description="Price of one serving in paise (₹30 = 3000).")
    category: FoodCategory
    food_type: FoodType
    image: str
    thumbnail: str
    preparation_time: int = Field(description="Typical preparation time in minutes.")
    serving_unit: str = Field(description='What one serving is, such as "Plate of 2".')
    pieces_per_serving: int = Field(description="Stock units (pieces) in one serving.")
    piece_name: PieceName
    is_best_seller: bool
    is_available: bool = Field(description="Menu-level availability. Kitchen stock is separate.")
    tags: list[str]
    spice_level: Literal[0, 1, 2, 3]


# Service hours (app.service_hours): always the server's clock, in Asia/Kolkata.

ServicePhase = Literal["ordering", "last_orders_passed", "closed"]


class ServiceClockResponse(ApiModel):
    """The server's clock and the service running at it. Never the client's time."""

    timezone: Literal["Asia/Kolkata"]
    instant: datetime = Field(description="When the server read its clock (UTC).")
    local_time: datetime = Field(description="The same instant in restaurant time (+05:30).")
    time_text: str = Field(description='"2:30 PM"')
    day_text: str = Field(description='"Wednesday 30 December"')
    phase: ServicePhase = Field(
        description="ordering (a service is running), last_orders_passed (dining room still "
        "open, no orders) or closed."
    )
    period: str | None = Field(description="The running service: morning, afternoon, ...")
    period_label: str | None
    period_until: str | None = Field(
        description='When the running service ends: "4:00 PM", "7:00 AM tomorrow".'
    )
    period_ends_at: datetime | None = Field(
        default=None, description="When the running service ends (restaurant time)."
    )
    period_demo: bool = Field(
        default=False, description="The running service is demo hours (overnight)."
    )
    always_open: bool = Field(
        default=False,
        description="The services cover the whole day: orders are taken around the clock.",
    )
    ordering_open: bool
    dining_open: bool
    first_order: str
    last_orders: str
    dining_closes: str
    next_period: str | None = Field(description="While ordering is closed: the next service.")
    next_opening: datetime | None = Field(description="While ordering is closed: when it opens.")
    next_opening_text: str | None


class DishHoursResponse(ApiModel):
    """One dish's service hours at the server's clock reading."""

    periods: list[str] = Field(description="The services that serve it.")
    served_now: bool
    hours_text: str
    next_period: str | None = Field(description="When not served now: the next service.")
    next_served_at: datetime | None
    next_text: str | None
    served_until: datetime | None = Field(description="When served now: the service's end.")


class ServicePeriodResponse(ApiModel):
    id: str
    label: str
    starts: str = Field(description='"07:00", restaurant time.')
    ends: str = Field(
        description='"11:00": exclusive. Earlier than `starts` when the service crosses '
        'midnight ("22:30" to "07:00").'
    )
    last_order: str = Field(description='"10:59": the last minute an order is taken.')
    food_ids: list[str] = Field(description="Dishes this service serves, in menu order.")
    demo: bool = Field(
        default=False,
        description="Demo hours: overnight, 22:30 to 07:00, serving exactly the night menu.",
    )


class ServiceDishResponse(DishHoursResponse):
    food_id: str


class ServiceHoursResponse(ApiModel):
    """The schedule, the server's clock and every dish's hours now. No stock: the
    session's inventory combines both (``orderableNow``)."""

    clock: ServiceClockResponse
    periods: list[ServicePeriodResponse]
    dining_opens: str
    dining_closes: str
    items: list[ServiceDishResponse]


class MenuResponse(ApiModel):
    catalog_version: str = Field(description="Changes whenever any price or menu field changes.")
    currency: Literal["INR"]
    items: list[MenuItemResponse]


# Sessions


TableId = Literal["T1", "T2", "T3", "T4", "T5", "T6", "T7"]
GuestCount = Annotated[int, Field(strict=True, ge=1, le=4)]


class StartSessionRequest(ApiModel):
    table_id: TableId | None = Field(default=None, description="Optional; may be set later.")
    guest_count: GuestCount = 1


class UpdateSessionRequest(ApiModel):
    """Send only the fields to change. ``tableId: null`` clears the table."""

    table_id: TableId | None = None
    guest_count: GuestCount | None = None

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        if not self.model_fields_set:
            raise PydanticCustomError("no_changes", "Send tableId, guestCount or both.")
        if "guest_count" in self.model_fields_set and self.guest_count is None:
            raise PydanticCustomError("guest_count_required", "guestCount cannot be null.")
        return self


class SessionResponse(ApiModel):
    """The caller's demo session. The session token is only ever in the cookie."""

    session_id: str = Field(description="Public identifier. Grants no access.")
    table_id: TableId | None
    guest_count: int
    created_at: datetime
    last_active_at: datetime
    expires_at: datetime = Field(description="When the session ends unless used again.")
    idle_timeout_minutes: int


class InventoryItemResponse(ApiModel):
    """Simulated kitchen stock for one dish. Quantities are pieces, not servings."""

    food_id: str
    pieces_per_serving: int
    piece_name: PieceName
    ready_pieces: int = Field(description="Cooked and ready to serve now.")
    makeable_pieces: int = Field(description="Can still be cooked this session.")
    batch_pieces: int = Field(description="Pieces one fresh batch yields.")
    batch_minutes: int = Field(description="Cooking time of one fresh batch.")
    min_prep_minutes: int = Field(description="Least time to serve ready pieces.")
    queue_delay_minutes: int = Field(description="Simulated wait before a fresh batch starts.")
    availability: Availability
    served_now: bool | None = Field(
        default=None, description="Served at the service running now (server clock)."
    )
    orderable_now: bool | None = Field(
        default=None,
        description="Served now, not paused and at least one serving in stock.",
    )
    service_hours: DishHoursResponse | None = None


class InventoryResponse(ApiModel):
    simulated: Literal[True] = Field(description="Kitchen stock is simulated demo data.")
    items: list[InventoryItemResponse]
    service: ServiceClockResponse | None = Field(
        default=None, description="The server clock reading the inventory was combined with."
    )


# Cart quote


def _unique_food_ids(lines: list["CartLineRequest"]) -> list["CartLineRequest"]:
    if len({line.food_id for line in lines}) != len(lines):
        raise PydanticCustomError("duplicate_item", "Each dish may appear only once.")
    return lines


class CartLineRequest(ApiModel):
    food_id: FoodId
    quantity: Annotated[
        int,
        Field(
            strict=True,
            ge=1,
            le=MAX_SERVINGS_PER_ITEM,
            description="Servings (menu units, such as plates), not pieces.",
        ),
    ]


class CartQuoteRequest(ApiModel):
    """Dishes and serving counts only. Prices, totals and times are never accepted."""

    items: Annotated[
        list[CartLineRequest],
        Field(min_length=1, max_length=MAX_CART_LINES),
        AfterValidator(_unique_food_ids),
    ]


class QuoteLineResponse(ApiModel):
    food_id: str
    name: str
    thumbnail: str
    food_type: FoodType
    serving_unit: str
    pieces_per_serving: int
    piece_name: PieceName
    quantity: int = Field(description="Servings.")
    pieces: int = Field(description="quantity x piecesPerServing.")
    unit_price_paise: int
    subtotal_paise: int


class CartQuoteResponse(ApiModel):
    catalog_version: str
    currency: Literal["INR"]
    lines: list[QuoteLineResponse]
    total_servings: int
    total_paise: int


# Assistant and table service

# The same shape as kitchen idempotency keys: generated by the client per request.
RequestKey = Annotated[
    str,
    StringConstraints(strict=True, min_length=16, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$"),
]
ServiceKind = Literal["water", "tissues", "cleaning", "cutlery", "bill"]
Course = Literal["breakfast", "snack", "main", "biryani", "side", "drink", "dessert"]
SpicePreference = Literal["not_spicy", "mild", "spicy", "very_spicy"]
Allergen = Literal[
    "peanut", "tree-nuts", "milk", "wheat", "egg", "fish", "shellfish", "soy", "sesame",
    "mustard", "coconut",
]  # fmt: skip
Quantity = Annotated[
    int, Field(strict=True, ge=1, le=MAX_SERVINGS_PER_ITEM, description="Servings, not pieces.")
]
PricePaise = Annotated[int, Field(strict=True, ge=1, le=100_000)]
MAX_ACTION_DISHES = 8


class DishQuantity(ApiModel):
    food_id: FoodId
    quantity: Quantity


def _unique_dishes(items: list[DishQuantity]) -> list[DishQuantity]:
    if len({item.food_id for item in items}) != len(items):
        raise PydanticCustomError("duplicate_item", "Each dish may appear only once.")
    return items


DishQuantities = Annotated[
    list[DishQuantity],
    Field(min_length=1, max_length=MAX_ACTION_DISHES),
    AfterValidator(_unique_dishes),
]


class CheckAvailabilityAction(ApiModel):
    type: Literal["check_availability"]
    items: DishQuantities


class BrowseMenuAction(ApiModel):
    type: Literal["browse_menu"]
    food_ids: Annotated[list[FoodId], Field(max_length=MAX_ACTION_DISHES)] = []
    category: FoodCategory | None = None
    food_type: FoodType | None = None
    max_price_paise: PricePaise | None = None
    period: Literal["morning", "afternoon", "evening", "night", "overnight", "now"] | None = Field(
        default=None,
        description="One service's dishes, or `now` for the service running at the server's clock.",
    )


class RecommendAction(ApiModel):
    """Suggestions with filters. The price limit is for one serving of each dish in a choice."""

    type: Literal["recommend"]
    courses: Annotated[list[Course], Field(max_length=7)] = []
    food_type: FoodType | None = None
    spice: SpicePreference | None = None
    max_price_paise: PricePaise | None = None
    price_inclusive: Annotated[bool, Field(strict=True)] = True
    max_minutes: Annotated[int, Field(strict=True, ge=1, le=180)] | None = None
    time_inclusive: Annotated[bool, Field(strict=True)] = True
    quick: Annotated[bool, Field(strict=True)] = False
    weather: Annotated[bool, Field(strict=True)] = False


class SetConstraintsAction(ApiModel):
    type: Literal["set_constraints"]
    allergies: Annotated[list[Allergen], Field(max_length=11)] = []
    food_type: Literal["veg", "any"] | None = None
    spice: SpicePreference | Literal["any"] | None = None


class SelectChoiceAction(ApiModel):
    """A choice of the session's latest recommendation, by the IDs the response gave."""

    type: Literal["select_choice"]
    recommendation_id: Annotated[
        str, StringConstraints(strict=True, min_length=1, max_length=64, pattern=r"^[0-9a-f]+$")
    ]
    choice_id: Annotated[
        str, StringConstraints(strict=True, min_length=1, max_length=4, pattern=r"^[0-9]+$")
    ]


class AddToDraftAction(ApiModel):
    type: Literal["add_to_draft"]
    items: DishQuantities


class UpdateDraftItemAction(ApiModel):
    type: Literal["update_draft_item"]
    food_id: FoodId
    quantity: Quantity


class RemoveFromDraftAction(ApiModel):
    type: Literal["remove_from_draft"]
    food_id: FoodId


class ClearDraftAction(ApiModel):
    type: Literal["clear_draft"]


class ServiceRequestAction(ApiModel):
    type: Literal["service_request"]
    request: ServiceKind


class OrderStatusAction(ApiModel):
    """The session's order status: one order by ``orderId``, or the newest ones. Reads only."""

    type: Literal["order_status"]
    order_id: Annotated[str, StringConstraints(strict=True, pattern=r"^BR[0-9A-F]{10}$")] | None = (
        None
    )


class OrderAction(ApiModel):
    """Answered without acting: orders are placed and cancelled through ``/api/orders``."""

    type: Literal["place_order", "modify_order"]


AssistantAction = Annotated[
    CheckAvailabilityAction
    | BrowseMenuAction
    | RecommendAction
    | SetConstraintsAction
    | SelectChoiceAction
    | AddToDraftAction
    | UpdateDraftItemAction
    | RemoveFromDraftAction
    | ClearDraftAction
    | ServiceRequestAction
    | OrderStatusAction
    | OrderAction,
    Field(discriminator="type"),
]


class AssistantMessageRequest(ApiModel):
    """One turn: a typed message or an explicit app action (a button), never both.

    Actions never call a model and never cost an AI message. ``cart`` is the
    client's cart for context ("is everything in my cart available?"); prices and
    stock never come from it.
    """

    request_key: RequestKey = Field(
        description="Unique per request; sending it again returns the stored answer."
    )
    message: Annotated[str, StringConstraints(min_length=1, max_length=4000)] | None = None
    action: AssistantAction | None = None
    cart: (
        Annotated[
            list[CartLineRequest],
            Field(max_length=MAX_CART_LINES),
            AfterValidator(_unique_food_ids),
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def _one_kind(self) -> Self:
        if (self.message is None) == (self.action is None):
            raise PydanticCustomError("message_or_action", "Send either message or action.")
        return self


class CitationResponse(ApiModel):
    id: str
    label: str


class AssistantReplyResponse(ApiModel):
    text: str
    citations: list[CitationResponse]


class ChoiceLineResponse(ApiModel):
    food_id: str
    name: str
    quantity: int
    unit_price_paise: int
    subtotal_paise: int


class ChoiceResponse(ApiModel):
    choice_id: str
    kind: Literal["dish", "combination"]
    lines: list[ChoiceLineResponse]
    total_paise: int
    estimated_minutes: int = Field(description="Until every dish can be served together.")
    outcome: Literal["available", "partial", "busy"]
    reasons: list[str]


class RecommendationResponse(ApiModel):
    recommendation_id: str = Field(description="Select a choice with this ID and its choiceId.")
    basis: Literal["one_serving_each"]
    simulated: Literal[True]
    choices: list[ChoiceResponse]


class DraftLineResponse(ApiModel):
    food_id: str
    name: str
    serving_unit: str
    quantity: int
    unit_price_paise: int
    subtotal_paise: int


class DraftResponse(ApiModel):
    """The session's draft, priced from the catalog. Never reserved or ordered by itself."""

    revision: int
    currency: Literal["INR"]
    lines: list[DraftLineResponse]
    total_servings: int
    total_paise: int
    special_instructions: str = ""
    reviewed: bool = Field(
        description="An open order review shows exactly this revision. Any change to the "
        "draft makes it false: review again before confirming."
    )


class ServiceRequestResponse(ApiModel):
    request_id: str
    kind: ServiceKind
    table_id: TableId
    status: Literal["requested"]
    simulated: Literal[True] = Field(description="No staff member is notified in this demo.")
    created_at: datetime
    replayed: bool = Field(description="This request key was already recorded.")
    already_requested: bool = Field(description="The same service was requested moments ago.")


class SuggestedActionResponse(ApiModel):
    """An action the client may show as a button. Nothing ran; send it to confirm."""

    label: str
    action: AssistantAction


class ExecutionStepResponse(ApiModel):
    name: str
    kind: Literal["node", "tool", "model"]
    status: Literal["completed", "failed"]
    duration_ms: int
    detail: str


class AIStatusResponse(ApiModel):
    available: bool
    reason: str | None = Field(
        description="Why not: session_messages, daily_calls, disabled, not_configured, ..."
    )


class ExecutionResponse(ApiModel):
    steps: list[ExecutionStepResponse]
    tool_calls: int
    model_calls: int
    provider_calls: int
    elapsed_ms: int
    ai: AIStatusResponse


TurnStatusName = Literal[
    "completed", "partial", "needs_clarification", "rejected", "not_supported", "failed"
]


class PendingReviewResponse(ApiModel):
    review_id: str
    version: int
    status: Literal["awaiting_customer", "ready_to_confirm"]
    total_paise: int


class AssistantOrderStatusResponse(ApiModel):
    """The session's orders as the assistant read them. Nothing was confirmed or changed."""

    orders: list["OrderStatusSummary"]
    pending_review: PendingReviewResponse | None = Field(
        description="An open review waiting for the guest; confirm it with POST "
        "/api/orders/confirm."
    )
    unknown_order: bool = Field(description="The order asked about is not this session's.")
    simulated: Literal[True]


class AssistantMessageResponse(ApiModel):
    request_key: str
    turn_id: str
    replayed: bool = Field(description="The stored answer to an earlier identical request.")
    status: TurnStatusName
    intent: str
    intents: list[str]
    route: Literal["action", "rules", "model", ""]
    reply: AssistantReplyResponse
    operations: dict[str, Literal["completed", "failed", "rejected", "not_supported"]]
    recommendation: RecommendationResponse | None
    draft: DraftResponse | None
    service_requests: list[ServiceRequestResponse]
    order_status: AssistantOrderStatusResponse | None = None
    suggested_actions: list[SuggestedActionResponse]
    execution: ExecutionResponse
    error: str | None
    service: ServiceClockResponse | None = Field(
        default=None,
        description="The server clock reading this turn used (order-related turns only).",
    )


class ServiceRequestBody(ApiModel):
    request_key: RequestKey
    request: ServiceKind


# Orders: review, decisions, confirmation, cancellation and status

# BR followed by 10 uppercase hexadecimal digits, as ``app.ordering.store`` makes them.
ORDER_ID_PATTERN = r"^BR[0-9A-F]{10}$"
ReviewId = Annotated[
    str, StringConstraints(strict=True, min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
]
ReviewVersion = Annotated[
    int, Field(strict=True, ge=1, le=1000, description="The review version the guest saw.")
]


def _instructions(text: str) -> str:
    try:
        return normalize_instructions(text)
    except ValueError as exc:
        raise PydanticCustomError("special_instructions", str(exc)) from None


SpecialInstructions = Annotated[
    str,
    StringConstraints(strict=True, max_length=MAX_INSTRUCTIONS_CHARS),
    AfterValidator(_instructions),
]


class OrderReviewRequest(ApiModel):
    """The order the guest sees: dishes and serving counts, and a note for the kitchen.

    Prices, totals, times and serving notes are never accepted (422). ``items`` and
    ``specialInstructions`` replace the session's draft; omit ``items`` to review the
    draft as it is (for example one built in the chat). ``tableId`` and
    ``guestCount``, when sent, must be the session's (409 ``seating_mismatch``).
    """

    request_key: RequestKey = Field(
        description="Unique per review request. Sending it again with the same order "
        "returns the same review (after a dropped stream, for example)."
    )
    items: (
        Annotated[
            list[CartLineRequest],
            Field(min_length=1, max_length=MAX_CART_LINES),
            AfterValidator(_unique_food_ids),
        ]
        | None
    ) = None
    special_instructions: SpecialInstructions | None = Field(
        default=None,
        description=f"At most {MAX_INSTRUCTIONS_CHARS} characters; whitespace runs become "
        "one space. No control characters.",
    )
    table_id: TableId | None = None
    guest_count: GuestCount | None = None


class DraftSyncRequest(ApiModel):
    """The order the guest sees in the app: dishes, serving counts and the kitchen note.

    ``PUT /api/assistant/draft`` makes the session's draft exactly this before a chat
    turn, so the assistant works on the order the guest sees. Prices, totals and times
    are never accepted (422).
    """

    request_key: RequestKey = Field(description="Unique per request.")
    items: Annotated[
        list[CartLineRequest],
        Field(max_length=MAX_CART_LINES, description="0 to 36 dishes, each once."),
        AfterValidator(_unique_food_ids),
    ]
    special_instructions: SpecialInstructions = Field(
        description=f"At most {MAX_INSTRUCTIONS_CHARS} characters; whitespace runs become "
        "one space. No control characters."
    )


class ServeDecision(ApiModel):
    """A partly ready dish: serve the ready pieces first (split) or all together."""

    kind: Literal["serve"]
    food_id: FoodId
    mode: Literal["split", "together"]


class ReduceDecision(ApiModel):
    """Lower the dish to the most servings the kitchen can serve (the offered quantity)."""

    kind: Literal["reduce"]
    food_id: FoodId


class ReplaceDecision(ApiModel):
    """Replace the dish with one of the offered replacements, same quantity."""

    kind: Literal["replace"]
    food_id: FoodId
    replacement_id: FoodId


class RemoveDecision(ApiModel):
    kind: Literal["remove"]
    food_id: FoodId


class ContinueDecision(ApiModel):
    """Accept the busy kitchen's longer estimate."""

    kind: Literal["continue"]


class EditDecision(ApiModel):
    """Close the review to edit the order; the draft is kept."""

    kind: Literal["edit"]


OrderDecision = Annotated[
    ServeDecision
    | ReduceDecision
    | ReplaceDecision
    | RemoveDecision
    | ContinueDecision
    | EditDecision,
    Field(discriminator="kind"),
]


class OrderDecisionRequest(ApiModel):
    review_id: ReviewId
    version: ReviewVersion
    decision: OrderDecision


class ConfirmOrderBody(ApiModel):
    """The guest's explicit confirmation of one review version. Nothing else is accepted:
    totals, times and serving notes come from the review on the server."""

    review_id: ReviewId
    version: ReviewVersion
    idempotency_key: RequestKey = Field(
        description="Unique per order; repeating it returns the placed order."
    )


class CancelOrderBody(ApiModel):
    review_id: ReviewId
    version: ReviewVersion


LineStatusName = Literal[
    "available", "partially_ready", "insufficient", "sold_out", "temporarily_unavailable"
]


class SplitOption(ApiModel):
    kind: Literal["split"]
    now_pieces: int
    now_minutes: int
    later_pieces: int
    later_minutes: int


class TogetherOption(ApiModel):
    kind: Literal["together"]
    minutes: int


class ReduceOption(ApiModel):
    kind: Literal["reduce"]
    quantity: int = Field(description="Servings the dish would be lowered to.")


class ReplacementResponse(ApiModel):
    food_id: str
    name: str
    thumbnail: str
    food_type: FoodType
    price_paise: int
    quantity: int
    status: LineStatusName
    minutes: int
    same_category: bool
    shared_tags: list[str]


class ReplaceOption(ApiModel):
    kind: Literal["replace"]
    replacements: list[ReplacementResponse]


class RemoveOption(ApiModel):
    kind: Literal["remove"]


class ContinueOption(ApiModel):
    kind: Literal["continue"]
    minutes: int
    normal_minutes: int


LineOption = Annotated[
    SplitOption | TogetherOption | ReduceOption | ReplaceOption | RemoveOption,
    Field(discriminator="kind"),
]


class ReviewLineResponse(ApiModel):
    food_id: str
    name: str
    thumbnail: str
    food_type: FoodType
    serving_unit: str
    pieces_per_serving: int
    piece_name: PieceName
    quantity: int = Field(description="Servings.")
    pieces: int
    unit_price_paise: int
    subtotal_paise: int
    status: LineStatusName
    from_ready_pieces: int
    fresh_pieces: int
    shortage_pieces: int = Field(description="Requested pieces not ready now.")
    uncovered_pieces: int = Field(description="Requested pieces the kitchen cannot supply.")
    max_quantity: int = Field(description="Most servings the kitchen can serve.")
    ready_quantity: int = Field(description="Whole servings ready now.")
    ready_minutes: int | None
    fresh_minutes: int | None
    minutes: int | None
    serving: Literal["standard", "split", "together"] | None = Field(
        description="null while a serving choice is open or the dish cannot be served."
    )
    options: list[LineOption]
    service_hours: DishHoursResponse | None = None
    unavailable_reason: Literal["outside_service_hours"] | None = Field(
        default=None, description="Set when the dish is not served at the running service."
    )


class PendingDecisionResponse(ApiModel):
    kind: Literal["serving", "unavailable", "busy"]
    food_id: str | None


ReviewStatusName = Literal[
    "awaiting_customer", "ready_to_confirm", "confirmed", "cancelled", "editing"
]
ReviewAction = Literal[
    "serve", "reduce", "replace", "remove", "continue", "edit", "cancel", "confirm"
]


class OrderReviewResponse(ApiModel):
    """The validated order summary the guest decides on. Every number is the server's."""

    review_id: str
    version: int = Field(description="Send it with every decision, confirmation or cancel.")
    status: ReviewStatusName
    table_id: TableId
    guest_count: int
    draft_revision: int
    special_instructions: str
    outcome: Literal["available", "partial", "unavailable", "busy"]
    lines: list[ReviewLineResponse]
    currency: Literal["INR"]
    total_servings: int
    total_paise: int
    estimated_minutes: int | None
    normal_minutes: int | None
    busy: bool
    busy_accepted: bool
    options: list[ContinueOption]
    pending: list[PendingDecisionResponse]
    actions: list[ReviewAction] = Field(description="Decisions accepted now.")
    simulated: Literal[True]
    service: ServiceClockResponse | None = Field(
        default=None, description="The server clock reading this version was reviewed at."
    )


class PartialResultResponse(ApiModel):
    food_id: str
    item_name: str
    piece_name: PieceName
    ordered_pieces: int
    ready_pieces: int
    fresh_batch_minutes: int


class SoldOutReplacementResponse(ApiModel):
    food_id: str
    name: str
    price_paise: int
    thumbnail: str
    food_type: FoodType


class SoldOutResultResponse(ApiModel):
    food_id: str
    item_name: str
    quantity: int
    replacements: list[SoldOutReplacementResponse]


class KitchenResultResponse(ApiModel):
    """The review in the shape of the frontend's ``KitchenReviewResult``, prices in paise.

    The first dish that needs a decision is shown; ``review`` holds all of them.
    """

    outcome: Literal["available", "partial", "sold_out", "busy", "error"]
    estimated_minutes: int | None = None
    normal_minutes: int | None = None
    partial: PartialResultResponse | None = None
    sold_out: SoldOutResultResponse | None = None
    message: str | None = None


ReviewOutcome = Literal[
    "started", "replayed", "applied", "changed", "editing", "failed", "cancelled", "confirmed"
]


class OrderReviewEnvelope(ApiModel):
    """What a review request or decision did, and the review as it stands now."""

    outcome: ReviewOutcome
    reason: str | None = Field(
        description="Why, for changed (draft_changed, seating_changed, kitchen_changed, "
        "service_hours_changed, ordering_closed, "
        "draft_rejected) and for an editing review that ended (empty)."
    )
    replayed: bool
    review: OrderReviewResponse | None
    result: KitchenResultResponse | None = Field(description="null once the review is closed.")


class PlacedLineResponse(ApiModel):
    food_id: str
    name: str
    quantity: int
    pieces: int
    unit_price_paise: int
    subtotal_paise: int
    from_ready_pieces: int
    fresh_pieces: int
    serving: Literal["standard", "split", "together"]
    ready_minutes: int | None = Field(description="split: when the ready pieces are served.")
    minutes: int


class PlacedOrderResponse(ApiModel):
    order_id: str
    review_id: str
    review_version: int
    table_id: TableId
    guest_count: int
    lines: list[PlacedLineResponse]
    currency: Literal["INR"]
    total_servings: int
    total_paise: int
    estimated_minutes: int
    special_instructions: str
    placed_at: datetime
    simulated: Literal[True]


class ConfirmOrderResponse(ApiModel):
    order_id: str
    placed_at: datetime
    simulated: Literal[True]
    replayed: bool = Field(description="This idempotency key already placed the order.")
    order: PlacedOrderResponse
    review: OrderReviewResponse | None


class CancelOrderResponse(ApiModel):
    cancelled: Literal[True]
    replayed: bool
    review: OrderReviewResponse | None


KitchenStage = Literal["received", "preparing", "almost_ready", "ready"]


class ReviewLookupResponse(ApiModel):
    """What became of one of the caller's reviews. Read-only; never confirms anything.

    ``confirmed`` always has ``order``; every other state has none. ``open`` can still
    be answered. ``cancelled``, ``editing``, ``expired`` and ``gone`` are final: no order
    can be placed from them.
    """

    session_id: str = Field(description="The public ID of the session that answered.")
    review_id: str
    state: Literal["open", "confirmed", "cancelled", "editing", "expired", "gone"]
    review: OrderReviewResponse | None = Field(
        description="The review as the server still holds it; null when it is gone."
    )
    order: PlacedOrderResponse | None = Field(description="The order placed from this review.")


class OrderStatusSummary(ApiModel):
    """An order's simulated kitchen stage, computed from the clock when asked."""

    order_id: str
    stage: KitchenStage
    minutes_remaining: int
    estimated_minutes: int
    placed_at: datetime
    total_servings: int
    total_paise: int
    simulated: Literal[True]


class OrderStatusResponse(OrderStatusSummary):
    order: PlacedOrderResponse


class OrderErrorResponse(ApiModel):
    """An order error. ``review`` is the current review when the request was answered
    against it (stale, rejected, changed, closed); ``order`` the placed order."""

    error: ErrorBody
    review: OrderReviewResponse | None = None
    order: PlacedOrderResponse | None = None
    service: ServiceClockResponse | None = Field(
        default=None, description="For ordering_closed: the server clock reading."
    )


# Workflow history (app.observability, /api/workflow)
#
# Every field is typed and allowlisted: node names, statuses and codes are fixed
# vocabularies, summaries are short code-written text that never holds customer text
# (``SAFE_SUMMARY_PATTERN``), and model IDs follow the configured ID pattern. Nothing
# here carries prompts, messages, model output, reasoning, exception text, notes,
# prices, the session token or another session's data.

HEX_ID_PATTERN = r"^[0-9a-f]{32}$"
# ``{epoch}-{seq}``: the session history's random epoch and an event number in it.
WORKFLOW_CURSOR_PATTERN = r"^[0-9a-f]{8}-[0-9]{1,9}$"
WORKFLOW_CODE_PATTERN = r"^[a-z][a-z0-9_.:-]{0,63}$"
WORKFLOW_INTENT_PATTERN = r"^[A-Z][A-Z_]{0,63}$"
# Letters, digits, spaces and a little punctuation: enough for counts, codes and model
# IDs, not for sentences with quotes, e-mail addresses or URLs.
SAFE_SUMMARY_PATTERN = r"^[A-Za-z0-9 _.,:;()+=/>%#-]*$"
MAX_SUMMARY_CHARS = 160
_MODEL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"  # app.config.MODEL_ID_PATTERN

HexId = Annotated[str, StringConstraints(pattern=HEX_ID_PATTERN)]
WorkflowCode = Annotated[str, StringConstraints(pattern=WORKFLOW_CODE_PATTERN)]
WorkflowIntent = Annotated[str, StringConstraints(pattern=WORKFLOW_INTENT_PATTERN)]
SafeSummary = Annotated[
    str, StringConstraints(max_length=MAX_SUMMARY_CHARS, pattern=SAFE_SUMMARY_PATTERN)
]
ModelName = Annotated[str, StringConstraints(pattern=_MODEL_ID_PATTERN)]
Count = Annotated[int, Field(ge=0)]

WorkflowRunKind = Literal[
    "assistant_turn", "order_review", "order_decision", "order_confirm", "order_cancel"
]  # fmt: skip
WorkflowRunStatus = Literal["running", "completed", "waiting_for_customer", "rejected", "failed"]
WorkflowStepKind = Literal["node", "tool", "model", "check"]
WorkflowStepStatus = Literal["completed", "failed", "skipped", "fallback", "waiting"]
# Nodes of the assistant graph (app.orchestration.graph), of the order graph
# (app.ordering.graph) and the order checks reported inside it.
WorkflowNode = Literal[
    "supervisor", "interpret", "availability", "menu", "knowledge", "weather", "kitchen",
    "recommend", "draft", "service", "orders", "respond", "clock",
    "review", "evaluate", "await_customer", "record", "change", "execute", "cancel", "edit",
    "timing",
]  # fmt: skip
RetrievalStepName = Literal[
    "query_analysis", "retrieval_decision", "query_rewrite", "metadata_filter", "bm25",
    "semantic", "rrf", "rerank", "relevance", "corrective_retrieval", "generation",
    "grounding_validation", "quoted_answer", "extractive_answer",
]  # fmt: skip
OrderCheckDetail = Literal[
    "dishes", "draftRevision", "draftChanged", "partlyReady", "unavailable", "freshDishes",
    "stations", "busy", "estimatedMinutes", "normalMinutes",
]  # fmt: skip
DecisionKind = Literal["serve", "continue", "reduce", "replace", "remove", "confirm", "cancel",
                       "edit"]  # fmt: skip


class WorkflowTokens(ApiModel):
    """Tokens as the providers reported them. null: no call reported that count."""

    input: Count | None = None
    output: Count | None = None
    reasoning: Count | None = None
    cached_input: Count | None = None


class WorkflowCorrelation(ApiModel):
    """What the run belongs to, once the workflow has validated it as the session's own."""

    turn_id: HexId | None = None
    review_id: HexId | None = None
    review_version: Count | None = None
    order_id: Annotated[str, StringConstraints(pattern=ORDER_ID_PATTERN)] | None = None


class WorkflowRetrievalMetrics(ApiModel):
    method: Literal["hybrid", "keyword", "semantic", "none"]
    semantic: WorkflowCode
    documents: Count = Field(description="Sections kept as evidence.")
    duration_ms: Count


class WorkflowMetrics(ApiModel):
    """Measured for this run only. Counts of operations that did not run are 0."""

    duration_ms: Count | None = Field(description="null while the run is running.")
    steps: Count = Field(description="Completed or failed node, tool, model and check steps.")
    tool_calls: Count
    llm_calls: Count = Field(description="Generative provider calls sent, failed ones included.")
    embedding_calls: Count = Field(description="Query embedding requests sent.")
    provider_calls: Count
    fallbacks: Count = Field(description="Provider calls made after another provider failed.")
    tokens: WorkflowTokens
    providers: list[Literal["cerebras", "gemini"]]
    models: list[ModelName] = Field(description="Model IDs the providers reported.")
    tools: list[WorkflowNode] = Field(description="Tools that ran, in order.")
    retrieval: WorkflowRetrievalMetrics | None = None
    errors: list[WorkflowCode] = Field(description="Error categories seen in this run.")


class WorkflowRunSummary(ApiModel):
    run_id: HexId
    kind: WorkflowRunKind
    status: WorkflowRunStatus
    outcome: WorkflowCode | None = Field(
        description="The workflow's own outcome: the turn status, or the order outcome."
    )
    error: WorkflowCode | None
    trigger: WorkflowCode = Field(
        description="message, action:<type>, review, decision:<kind>, confirm or cancel."
    )
    replayed: bool = Field(description="An idempotent retry: a stored result, no new work.")
    replay_of: HexId | None = Field(description="The recorded run it repeats, when still held.")
    correlation: WorkflowCorrelation
    intent: WorkflowIntent | None = None
    intents: list[WorkflowIntent] = Field(default_factory=list)
    route: Literal["action", "rules", "model"] | None = None
    ai_unavailable: WorkflowCode | None = Field(
        default=None, description="The limit that ruled out model calls for this turn."
    )
    human_approval: Literal["waiting", "received"] | None = None
    started_at: datetime
    ended_at: datetime | None
    metrics: WorkflowMetrics
    event_count: Count
    truncated: bool = Field(description="Events past the per-run limit were not kept.")


class WorkflowStepRef(ApiModel):
    node: WorkflowNode
    kind: WorkflowStepKind


class WorkflowStep(WorkflowStepRef):
    status: WorkflowStepStatus
    duration_ms: Count | None
    summary: SafeSummary = ""
    details: dict[OrderCheckDetail, int | bool] | None = None


class WorkflowProviderCall(ApiModel):
    provider: Literal["cerebras", "gemini"]
    model: ModelName
    purpose: Literal["generation", "embedding"]
    outcome: WorkflowCode = Field(description="ok, or the classified error kind.")
    fallback: bool
    duration_ms: Count
    tokens: WorkflowTokens


class WorkflowRetrievalStep(ApiModel):
    name: RetrievalStepName
    status: Literal["completed", "skipped", "fallback", "failed"]
    duration_ms: Count
    cycle: Annotated[int, Field(ge=1, le=3)]
    summary: SafeSummary = ""


class WorkflowRetrieval(ApiModel):
    """The knowledge tool's retrieval and answer, measured inside the tool."""

    decision: Literal["retrieve", "not_needed", "tools_only"]
    method: Literal["hybrid", "keyword", "semantic", "none"]
    semantic: WorkflowCode
    grade: Literal["sufficient", "insufficient", "not_needed"]
    cycles: Annotated[int, Field(ge=0, le=3)]
    corrected: bool
    documents: Count
    duration_ms: Count
    answer: Literal["answered", "abstained", "needs_tools", "not_needed"]
    generation: Literal["llm", "quoted", "extractive", "none"]
    citations: Count
    problems: list[WorkflowCode]
    steps: Annotated[list[WorkflowRetrievalStep], Field(max_length=32)]


class WorkflowHumanInput(ApiModel):
    state: Literal["waiting", "received"]
    decision: DecisionKind | None = None
    review_version: Count | None = None
    pending: Count | None = Field(default=None, description="Open questions while waiting.")


class _WorkflowEventBase(ApiModel):
    seq: Annotated[int, Field(ge=1)]
    cursor: Annotated[str, StringConstraints(pattern=WORKFLOW_CURSOR_PATTERN)]
    run_id: HexId
    at: datetime


class RunStartedEvent(_WorkflowEventBase):
    type: Literal["run_started"]
    run: WorkflowRunSummary


class StepStartedEvent(_WorkflowEventBase):
    type: Literal["step_started"]
    step: WorkflowStepRef


class StepCompletedEvent(_WorkflowEventBase):
    type: Literal["step_completed"]
    step: WorkflowStep


class ProviderCallEvent(_WorkflowEventBase):
    type: Literal["provider_call"]
    call: WorkflowProviderCall


class RetrievalEvent(_WorkflowEventBase):
    type: Literal["retrieval"]
    retrieval: WorkflowRetrieval


class HumanInputEvent(_WorkflowEventBase):
    type: Literal["human_input"]
    human: WorkflowHumanInput


class ReplayEvent(_WorkflowEventBase):
    type: Literal["replay"]
    replay_of: HexId | None


class RunCompletedEvent(_WorkflowEventBase):
    type: Literal["run_completed"]
    run: WorkflowRunSummary


WorkflowEvent = Annotated[
    RunStartedEvent
    | StepStartedEvent
    | StepCompletedEvent
    | ProviderCallEvent
    | RetrievalEvent
    | HumanInputEvent
    | ReplayEvent
    | RunCompletedEvent,
    Field(discriminator="type"),
]


class WorkflowTotals(ApiModel):
    """Sums over the runs listed."""

    runs: Count
    tool_calls: Count
    llm_calls: Count
    embedding_calls: Count
    provider_calls: Count
    fallbacks: Count
    tokens: WorkflowTokens
    errors: dict[WorkflowCode, Count]


class WorkflowHistoryLimits(ApiModel):
    runs_per_session: Count
    events_per_run: Count
    bytes_per_session: Count
    retention_minutes: Count
    stream_seconds: Count
    streams_per_session: Count


class WorkflowRunsResponse(ApiModel):
    """The caller's recorded workflow runs, oldest first. Read-only."""

    source: Literal["recorded"]
    session_id: str = Field(description="The public ID of the session that answered.")
    cursor: Annotated[str, StringConstraints(pattern=WORKFLOW_CURSOR_PATTERN)] = Field(
        description="Pass as `after` (or Last-Event-ID) to follow live from here."
    )
    runs: list[WorkflowRunSummary]
    totals: WorkflowTotals
    evicted: bool = Field(description="Older runs of this session were dropped (limits).")
    limits: WorkflowHistoryLimits


class WorkflowRunResponse(ApiModel):
    """One recorded run with every event kept for it, in order. Read-only."""

    source: Literal["recorded"]
    run: WorkflowRunSummary
    events: list[WorkflowEvent]


# Control events of the live stream (GET /api/workflow/events), next to WorkflowEvent.


class WorkflowStreamReady(ApiModel):
    """First event of every stream. History events after ``cursor`` follow."""

    type: Literal["ready"]
    source: Literal["live"]
    session_id: str = Field(description="The public ID of the session that answered.")
    cursor: Annotated[str, StringConstraints(pattern=WORKFLOW_CURSOR_PATTERN)]
    stream_seconds: Count = Field(description="The stream ends (`end`, `timeout`) after this.")
    heartbeat_seconds: Count


class WorkflowStreamReset(ApiModel):
    """Drop what was built from earlier events and rebuild from the events that follow."""

    type: Literal["reset"]
    reason: Literal["unknown_cursor", "evicted"] = Field(
        description="`unknown_cursor`: the cursor is from another history (a restart, a "
        "dropped history). `evicted`: events this stream had not read yet were dropped."
    )


class WorkflowStreamEnd(ApiModel):
    """Last event of a stream. Reconnect after `timeout` (and `evicted`), not otherwise."""

    type: Literal["end"]
    reason: Literal["timeout", "session_ended", "evicted", "shutdown"]


AssistantOrderStatusResponse.model_rebuild()
AssistantMessageResponse.model_rebuild()
