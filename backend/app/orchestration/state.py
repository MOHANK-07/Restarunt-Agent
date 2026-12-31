"""Typed state of the orchestration graph, its reducers, and the validated turn request.

The graph state has two kinds of channels:

- **Session memory**, kept in the session's LangGraph checkpoint between turns:
  ``messages`` (the recent conversation, at most ``MAX_HISTORY_MESSAGES``),
  ``constraints`` (allergies, vegetarian and spice preferences the guest stated),
  ``cart`` (the latest cart the client sent), ``focus`` (the dishes the last
  answer was about, for follow-ups such as "is it spicy?") and
  ``recommendation_memory`` (the last recommendation's criteria and choices).
  Constraints live outside the message history, so trimming old messages never
  drops an allergy; they are also stored with the session in SQLite
  (``app.orchestration.preferences``), so a restart that loses the checkpoint
  does not lose them.
- **Turn channels**, set afresh by every turn's input: the request, the
  constraints stored with the session, the supervisor's plan and each branch's result.

Every value is plain data (str, int, bool, None, lists and dicts), so checkpoints
are serialized without custom types and can be deserialized with LangGraph's
strict allowlist. Session tokens, HTTP clients, services and budgets are never
part of the state: they travel in the run's ``TurnContext`` (``app.orchestration.graph``).
"""

from enum import StrEnum
from typing import Annotated, Literal, NotRequired, Self, TypedDict

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.pricing import MAX_CART_LINES, MAX_SERVINGS_PER_ITEM
from app.seed import CATEGORIES, FOOD_TYPES, MENU_SEED

# --- Bounds -------------------------------------------------------------------------------

# Messages kept per session (customer and assistant, so 6 exchanges). Older ones are dropped.
MAX_HISTORY_MESSAGES = 12
# Text kept per stored message. Customer messages are already limited by the usage guard.
MAX_STORED_MESSAGE_CHARS = 1_000
# The configuration's upper limit for a customer message (BARATIE_MAX_CUSTOMER_MESSAGE_LENGTH).
MAX_MESSAGE_CHARS = 4_000
# Dishes one availability or menu lookup may name.
MAX_LOOKUP_DISHES = 8
# Dishes a menu answer lists.
MAX_MENU_RESULTS = 8
# The highest menu price filter: ₹1,000.
MAX_PRICE_FILTER_PAISE = 100_000
# The longest waiting-time limit a guest can set, in minutes.
MAX_TIME_FILTER_MINUTES = 180
# Dishes the focus of a follow-up may hold, and choices a recommendation remembers.
MAX_FOCUS_DISHES = 3
MAX_REMEMBERED_CHOICES = 6

FOOD_IDS = frozenset(item.id for item in MENU_SEED)


class Intent(StrEnum):
    """The intent categories of spec section 10."""

    FOOD_ORDER = "FOOD_ORDER"
    FOOD_RECOMMENDATION = "FOOD_RECOMMENDATION"
    MENU_QUERY = "MENU_QUERY"
    AVAILABILITY_QUERY = "AVAILABILITY_QUERY"
    RESTAURANT_POLICY = "RESTAURANT_POLICY"
    SERVICE_REQUEST = "SERVICE_REQUEST"
    ORDER_STATUS = "ORDER_STATUS"
    ORDER_MODIFICATION = "ORDER_MODIFICATION"
    GENERAL_CONVERSATION = "GENERAL_CONVERSATION"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"


# Operations the chat recognises but never performs: an order is placed only by the
# guest's explicit confirmation of an order review (``app.ordering``, POST
# /api/orders/confirm), and a placed order is not changed. They are answered with
# where to do it instead; nothing is ordered or changed. Order status is read-only
# and has its own branch (``orders``).
DEFERRED_OPERATIONS = frozenset({"order", "order_change"})

# Canonical allergen names kept in memory. Free text is never stored as a constraint.
Allergen = Literal[
    "peanut",
    "tree-nuts",
    "milk",
    "wheat",
    "egg",
    "fish",
    "shellfish",
    "soy",
    "sesame",
    "mustard",
    "coconut",
]
# Diets Baratie does not verify (``app.orchestration.criteria.UNVERIFIED_DIET``), as kept in
# memory when the guest says they follow one. Free text is never stored.
UnverifiedDiet = Literal[
    "vegan",
    "jain",
    "halal",
    "kosher",
    "gluten_free",
    "dairy_free",
    "lactose_free",
    "nut_free",
    "egg_free",
    "allergen_free",
    "no_onion_garlic",
]
Category = Literal[CATEGORIES]
FoodType = Literal[FOOD_TYPES]
ServiceKind = Literal["water", "tissues", "cleaning", "cutlery", "bill"]
# A spice preference and the spice levels (0 to 3) it allows.
SpicePreference = Literal["not_spicy", "mild", "spicy", "very_spicy"]
SPICE_RANGES: dict[str, tuple[int | None, int | None]] = {
    "not_spicy": (None, 0),
    "mild": (None, 1),
    "spicy": (2, None),
    "very_spicy": (3, None),
}
WeatherCondition = Literal["rainy", "sunny", "cloudy", "cool"]
# Services of the day (app.service_hours), or "now" for the one running at the server's clock.
ServicePeriodFilter = Literal["morning", "afternoon", "evening", "night", "overnight", "now"]
# Questions about time and service hours, answered from the turn's clock reading:
# "time" (what time is it), "open" (are you open, can I still order), "dish" (when is a
# dish served). A service's or the current menu is a ``menu`` listing with a period.
HoursQuestion = Literal["time", "open", "dish"]
# Kinds of dish a guest can ask for (``app.orchestration.recommend.COURSES``).
Course = Literal["breakfast", "snack", "main", "biryani", "side", "drink", "dessert"]
# Branches the supervisor starts, in parallel. ``recommend`` is not one: it runs after
# ``kitchen`` (and ``weather``) and is listed in ``Plan.recommendation``. ``draft`` and
# ``service`` change state, so only explicit actions and explicit requests start them.
# ``orders`` reads the session's placed orders and open review; it never changes them.
Branch = Literal[
    "availability", "menu", "knowledge", "weather", "kitchen", "draft", "service", "orders"
]
BRANCHES: tuple[Branch, ...] = (
    "availability", "menu", "knowledge", "weather", "kitchen", "draft", "service", "orders",
)  # fmt: skip
# Channels with a branch result, in the order results are reported.
RESULT_CHANNELS = (
    "availability", "menu", "knowledge", "weather", "kitchen", "recommendation", "draft",
    "service", "orders",
)  # fmt: skip
# BR followed by 10 uppercase hexadecimal digits (``app.ordering.store``).
ORDER_ID_PATTERN = r"^BR[0-9A-F]{10}$"
# completed: every requested operation ran; partial: some failed, were refused or are
# not available yet; rejected: what was asked was understood but refused (a stale
# choice, a draft rule); not_supported: nothing requested is available yet; failed:
# the turn stopped.
TurnStatus = Literal[
    "completed", "partial", "needs_clarification", "rejected", "not_supported", "failed",
]  # fmt: skip
Operation = Literal[
    "availability", "menu", "knowledge", "weather", "recommendation", "constraints",
    "conversation", "clarification", "draft", "service_request", "interpretation", "order",
    "order_status", "order_change", "service_hours",
]  # fmt: skip
OperationOutcome = Literal["completed", "failed", "rejected", "not_supported"]
# How the plan was made: an explicit action, deterministic rules, or the model's
# validated tool choice for a message the rules could not place.
PlanSource = Literal["action", "rules", "model"]


def check_food_ids(values: list[str]) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError("each dish may appear only once")
    unknown = [value for value in values if value not in FOOD_IDS]
    if unknown:
        raise ValueError("unknown dish")
    return values


# --- The turn request (validated before the graph runs) -----------------------------------


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DishLine(StrictModel):
    food_id: str
    servings: Annotated[StrictInt, Field(ge=1, le=MAX_SERVINGS_PER_ITEM)] = 1


class CheckAvailability(StrictModel):
    """An availability button: the kitchen check runs without classification."""

    type: Literal["check_availability"]
    items: Annotated[list[DishLine], Field(min_length=1, max_length=MAX_LOOKUP_DISHES)]

    @field_validator("items")
    @classmethod
    def _known(cls, items: list[DishLine]) -> list[DishLine]:
        check_food_ids([item.food_id for item in items])
        return items


class BrowseMenu(StrictModel):
    """A menu filter: dishes, section, vegetarian mark, price limit and service.

    ``period`` lists one service's dishes ("morning", "afternoon", "evening", "night"),
    or "now" for the service running at the server's clock."""

    type: Literal["browse_menu"]
    food_ids: Annotated[list[str], Field(default_factory=list, max_length=MAX_LOOKUP_DISHES)]
    category: Category | None = None
    food_type: FoodType | None = None
    max_price_paise: Annotated[StrictInt, Field(ge=1, le=MAX_PRICE_FILTER_PAISE)] | None = None
    period: ServicePeriodFilter | None = None

    @field_validator("food_ids")
    @classmethod
    def _known(cls, food_ids: list[str]) -> list[str]:
        return check_food_ids(food_ids)


class SetConstraints(StrictModel):
    """The guest states allergies or preferences through the app.

    Allergies are only ever added during a session; a new session starts without any.
    ``food_type`` "veg" asks for vegetarian dishes, "any" clears that, None keeps it;
    ``spice`` likewise sets a spice preference, "any" clears it.
    """

    type: Literal["set_constraints"]
    allergies: Annotated[list[Allergen], Field(default_factory=list, max_length=11)]
    food_type: Literal["veg", "any"] | None = None
    spice: SpicePreference | Literal["any"] | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not self.allergies and self.food_type is None and self.spice is None:
            raise ValueError("nothing to set")
        return self


class Recommend(StrictModel):
    """A suggestion button with filters: no classification, no model call.

    ``price_inclusive`` and ``time_inclusive`` say whether the limit itself is allowed
    ("up to ₹300", the default) or must be undercut ("under ₹100").
    """

    type: Literal["recommend"]
    courses: Annotated[list[Course], Field(default_factory=list, max_length=7)]
    food_type: FoodType | None = None
    spice: SpicePreference | None = None
    max_price_paise: Annotated[StrictInt, Field(ge=1, le=MAX_PRICE_FILTER_PAISE)] | None = None
    price_inclusive: bool = True
    max_minutes: Annotated[StrictInt, Field(ge=1, le=MAX_TIME_FILTER_MINUTES)] | None = None
    time_inclusive: bool = True
    quick: bool = False
    weather: bool = False  # take the restaurant's current weather into account

    @field_validator("courses")
    @classmethod
    def _unique(cls, courses: list[str]) -> list[str]:
        if len(set(courses)) != len(courses):
            raise ValueError("each course may appear only once")
        return courses


class ServiceRequestAction(StrictModel):
    """A service button (water, tissues, ...): recorded for the session's table."""

    type: Literal["service_request"]
    request: ServiceKind


class SelectChoice(StrictModel):
    """Choose a suggestion of the session's latest recommendation for the draft."""

    type: Literal["select_choice"]
    recommendation_id: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[0-9a-f]+$")]
    choice_id: Annotated[str, Field(min_length=1, max_length=4, pattern=r"^[0-9]+$")]


class AddToDraft(StrictModel):
    type: Literal["add_to_draft"]
    items: Annotated[list[DishLine], Field(min_length=1, max_length=MAX_LOOKUP_DISHES)]

    @field_validator("items")
    @classmethod
    def _known(cls, items: list[DishLine]) -> list[DishLine]:
        check_food_ids([item.food_id for item in items])
        return items


class UpdateDraftItem(StrictModel):
    type: Literal["update_draft_item"]
    food_id: str
    servings: Annotated[StrictInt, Field(ge=1, le=MAX_SERVINGS_PER_ITEM)]

    @field_validator("food_id")
    @classmethod
    def _known(cls, food_id: str) -> str:
        check_food_ids([food_id])
        return food_id


class RemoveFromDraft(StrictModel):
    type: Literal["remove_from_draft"]
    food_id: str

    @field_validator("food_id")
    @classmethod
    def _known(cls, food_id: str) -> str:
        check_food_ids([food_id])
        return food_id


class ClearDraft(StrictModel):
    type: Literal["clear_draft"]


class OrderStatusAction(StrictModel):
    """The session's order status: one order, or the newest ones. Reads only."""

    type: Literal["order_status"]
    order_id: Annotated[str, StringConstraints(pattern=ORDER_ID_PATTERN)] | None = None


class DeferredAction(StrictModel):
    """Buttons the chat answers without acting: orders are placed from the order review."""

    type: Literal["place_order", "modify_order"]


Action = Annotated[
    CheckAvailability
    | BrowseMenu
    | SetConstraints
    | Recommend
    | SelectChoice
    | AddToDraft
    | UpdateDraftItem
    | RemoveFromDraft
    | ClearDraft
    | ServiceRequestAction
    | OrderStatusAction
    | DeferredAction,
    Field(discriminator="type"),
]
DRAFT_ACTIONS = frozenset(
    {"select_choice", "add_to_draft", "update_draft_item", "remove_from_draft", "clear_draft"}
)


class TurnRequest(StrictModel):
    """One turn: a customer message or an explicit app action, plus the current cart.

    Exactly one of ``message`` and ``action``. ``cart`` is the client's cart at the
    time of the turn; prices and stock never come from it.
    """

    message: Annotated[str, Field(min_length=1, max_length=MAX_MESSAGE_CHARS)] | None = None
    action: Action | None = None
    cart: Annotated[list[DishLine], Field(max_length=MAX_CART_LINES)] | None = None

    @field_validator("message")
    @classmethod
    def _text(cls, message: str | None) -> str | None:
        if message is not None and not message.strip():
            raise ValueError("the message is empty")
        return message

    @field_validator("cart")
    @classmethod
    def _cart(cls, cart: list[DishLine] | None) -> list[DishLine] | None:
        if cart is not None:
            check_food_ids([line.food_id for line in cart])
        return cart

    @model_validator(mode="after")
    def _one_kind(self) -> Self:
        if (self.message is None) == (self.action is None):
            raise ValueError("a turn is either a message or an action")
        return self


# --- Graph state --------------------------------------------------------------------------


class ChatMessage(TypedDict):
    role: Literal["customer", "assistant"]
    text: str
    intent: str


class CartLine(TypedDict):
    food_id: str
    servings: int


class Constraints(TypedDict):
    allergies: list[str]  # canonical Allergen names, sorted
    allergy_mentioned: bool  # the guest said they have an allergy, named or not
    food_type: str | None  # "veg" when the guest asked for vegetarian dishes only
    spice: str | None  # a SpicePreference the guest stated about themselves
    # UnverifiedDiet names the guest said they follow, sorted. Absent in checkpoints and
    # rows from before it existed: read it with ``diets_of``.
    diets: NotRequired[list[str]]


def no_constraints() -> Constraints:
    return Constraints(allergies=[], allergy_mentioned=False, food_type=None, spice=None, diets=[])


def diets_of(constraints: Constraints | None) -> list[str]:
    """The unverified diets in ``constraints``; none for an older record without the field."""
    return list((constraints or {}).get("diets") or [])


class Limit(TypedDict):
    value: int  # paise for prices, minutes for times
    inclusive: bool  # True: "up to" the value; False: strictly "under" it


class Criteria(TypedDict):
    """One recommendation request, as extracted (``app.orchestration.criteria``)."""

    courses: list[str]  # Course names; empty: any
    food_type: str | None  # "veg" or "non-veg"
    spice_min: int | None
    spice_max: int | None
    price: Limit | None  # for the whole choice, one serving of each dish
    time: Limit | None  # until the whole choice can be served
    quick: bool  # fastest first; at most QUICK_MINUTES unless a time limit is given
    temperature: str | None  # "hot" or "cold": drinks and desserts only
    ingredients: list[str]  # ingredients the dish's name, description or tags must name
    avoid: list[str]  # ingredients it must not name ("without egg")
    weather: str | None  # a WeatherCondition the guest named ("for rainy weather")
    use_current_weather: bool  # "for this weather": ask the weather tool
    combos: bool  # also suggest a dish with a drink or dessert
    exclude: list[str]  # dishes not to suggest again ("something else")
    preferences: list[str]  # stated preferences that were applied: "veg", "spice"


class ChoiceLine(TypedDict):
    food_id: str
    name: str
    servings: int
    unit_price_paise: int


class Choice(TypedDict):
    """A selectable suggestion: what a later draft order review would start from."""

    id: str  # "1", "2", ... within one recommendation
    kind: Literal["dish", "combination"]
    lines: list[ChoiceLine]
    total_paise: int
    minutes: int  # until every dish can be served together, from the kitchen engine
    outcome: str  # app.kitchen.Outcome of the kitchen review
    spice_level: int  # the highest of its dishes
    reasons: list[str]


class RecommendationMemory(TypedDict):
    id: str  # the turn that made it; a choice is selected by this ID and its own
    criteria: Criteria
    choices: list[Choice]
    # The constraints the choices were filtered with. A choice is stale once the session's
    # allergies, diets or vegetarian preference became stricter (``constraints_tightened``).
    # Absent in memories from before it existed: read as no constraints.
    basis: NotRequired[Constraints]


class DraftOpData(TypedDict):
    kind: Literal["add", "set", "remove", "clear"]
    food_id: str | None
    servings: int


class SuggestedAction(TypedDict):
    """An action the client may offer as a button. Nothing runs until the guest sends it."""

    label: str
    action: dict[str, object]


class TurnInput(TypedDict):
    kind: Literal["message", "action"]
    text: str | None
    action: dict[str, object] | None


class MenuFilter(TypedDict):
    food_ids: list[str]
    category: str | None
    food_type: str | None
    max_price_paise: int | None
    period: NotRequired[str | None]  # ServicePeriodFilter


class Plan(TypedDict):
    intent: str  # primary Intent
    intents: list[str]  # every intent recognised, primary first
    source: PlanSource
    reason: str
    branches: list[str]  # Branch names, run in parallel
    deferred: list[str]  # Operations recognised but not available yet
    dish_lines: list[CartLine]  # availability: dishes and servings to check
    menu: MenuFilter | None  # menu: the filter
    aspect: str | None  # menu: the one fact a follow-up asks about ("spice", "diet")
    question: str | None  # knowledge: the question to answer
    recommendation: Criteria | None  # recommend: what to look for
    subject: list[str]  # the dishes this turn is about (named, or resolved from focus)
    clarify: str | None  # what to ask when the request is unclear or conflicting
    constraints_changed: bool
    draft_ops: list[DraftOpData]  # draft: explicit changes, applied together
    services: list[str]  # service: explicitly requested ServiceKinds
    order_id: str | None  # orders: the order asked about; None for the newest
    selection: dict[str, str] | None  # the choice selected, for the reply
    rejection: str | None  # why an explicit request is refused (a stale choice)
    notes: list[str]  # fixed sentences for the reply (a negated request, a group's servings)
    suggested: list[SuggestedAction]
    conversation: str | None  # a fixed conversational reply: greeting, thanks, goodbye...
    needs_model: bool  # the rules could not place the message: interpret it
    # draft: the selected choice is stale (constraints became stricter): refuse it unless
    # this request already applied it (a retry), with this text.
    stale_selection: NotRequired[str | None]
    # A question about the time or service hours (HoursQuestion), answered from the clock.
    hours: NotRequired[str | None]
    # A suggestion for a named meal ("for dinner": "night"): its menu is listed beside the
    # suggestions, which are kept only when that meal's service is the one running.
    meal_period: NotRequired[str | None]
    # Set by ``respond`` for a future meal: the sentence that introduces its menu.
    future_meal: NotRequired[str | None]


class BranchResult(TypedDict):
    status: Literal["completed", "failed"]
    error: str | None  # stable code when failed
    data: dict[str, object] | None


class Reply(TypedDict):
    status: TurnStatus
    text: str
    citations: list[dict[str, object]]
    operations: dict[str, str]  # Operation -> OperationOutcome
    suggested: list[SuggestedAction]


def append_bounded(left: list[ChatMessage], right: list[ChatMessage]) -> list[ChatMessage]:
    """The ``messages`` reducer: append, then keep the newest ``MAX_HISTORY_MESSAGES``."""
    return [*left, *right][-MAX_HISTORY_MESSAGES:]


class GraphState(TypedDict):
    # Session memory (checkpointed, survives turns).
    messages: Annotated[list[ChatMessage], append_bounded]
    constraints: NotRequired[Constraints]
    cart: NotRequired[list[CartLine]]
    focus: NotRequired[list[str]]
    recommendation_memory: NotRequired[RecommendationMemory | None]
    # Turn channels (every turn's input resets them).
    turn_id: str
    turn: TurnInput
    stored_constraints: Constraints | None  # from SQLite, read at the start of the turn
    plan: Plan | None
    availability: BranchResult | None
    menu: BranchResult | None
    knowledge: BranchResult | None
    weather: BranchResult | None
    kitchen: BranchResult | None  # the session's kitchen for recommend; emptied by respond
    recommendation: BranchResult | None
    draft: BranchResult | None
    service: BranchResult | None
    orders: BranchResult | None
    # The server clock reading of an order-related turn (app.service_hours.ClockData).
    clock: NotRequired[BranchResult | None]
    reply: Reply | None


def turn_input(
    turn_id: str, request: TurnRequest, stored: Constraints | None = None
) -> dict[str, object]:
    """The graph input for one turn: the request, and every turn channel reset."""
    state: dict[str, object] = {
        "turn_id": turn_id,
        "turn": TurnInput(
            kind="message" if request.message is not None else "action",
            text=request.message,
            action=request.action.model_dump() if request.action is not None else None,
        ),
        "stored_constraints": stored,
        "plan": None,
        **dict.fromkeys(RESULT_CHANNELS),
        "clock": None,
        "reply": None,
    }
    if request.cart is not None:
        state["cart"] = [
            CartLine(food_id=line.food_id, servings=line.servings) for line in request.cart
        ]
    return state
