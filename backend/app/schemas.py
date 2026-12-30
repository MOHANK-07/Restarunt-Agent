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


class InventoryResponse(ApiModel):
    simulated: Literal[True] = Field(description="Kitchen stock is simulated demo data.")
    items: list[InventoryItemResponse]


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


AssistantOrderStatusResponse.model_rebuild()
AssistantMessageResponse.model_rebuild()
