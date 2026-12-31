"""The offline evaluation dataset: schema, loader and validator.

The dataset (``datasets/restaurant_eval_v2.json``) holds hand-written restaurant
questions. Each case has a reference answer with evidence pointers, the accepted
intents, outcomes and tool sets, retrieval relevance labels, machine-checkable
constraints and a fixed context (session stock, weather, stated preferences,
cart, focus), so a run does not depend on what happened earlier.

``load_dataset`` parses the file and checks it against the sources it was written
from:

- every chunk ID exists in the knowledge corpus and every quote is in its chunk;
- every dish ID is on the menu, and menu and stock facts match the menu seed and
  the kitchen seed (with the case's stock overrides);
- availability facts follow the documented kitchen rules (``documented_line``),
  and dishes a recommendation must use can be served under the case's context;
- the version pins match the current knowledge, catalog and kitchen seed, so a
  change to any of them makes the references stale until they are reviewed again;
- case IDs and questions are unique, and every section 23 category and the
  clarification, unsupported, abstain and no-match outcomes are covered.

``documented_line`` re-implements the documented availability rules (project
specification sections 8 and 9, ``app.kitchen``'s docstring) on purpose instead of
calling ``app.kitchen``, so the references are checked independently of the code
they will evaluate.

Nothing here runs the assistant, retrieval or a provider, and nothing is sent.

    uv run python -m evaluation.dataset                 # validate and print the composition
    uv run python -m evaluation.dataset path/to/file.json
"""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from app.kitchen import LineStatus
from app.orchestration.state import (
    Allergen,
    Branch,
    Intent,
    ServiceKind,
    SpicePreference,
    WeatherCondition,
)
from app.pricing import MAX_SERVINGS_PER_ITEM
from app.rag.analysis import Decision
from app.rag.corpus import Corpus
from app.rag.text import clean_text
from app.seed import CATALOG_VERSION, KITCHEN_SEED, KitchenSeed, MenuSeed
from evaluation.frozen import frozen_corpus

DATASET_DIR = Path(__file__).resolve().parent / "datasets"
DEFAULT_DATASET = DATASET_DIR / "restaurant_eval_v2.json"
FORMAT = "baratie-eval-dataset"

# The question categories of project specification section 23.
Category = Literal[
    "restaurant_policy",
    "menu",
    "dietary",
    "ingredient",
    "ambiguous",
    "clarification",
    "unsupported",
    "multi_constraint_recommendation",
    "availability",
    "tool_routing",
    "budget",
    "weather",
]
CATEGORIES: tuple[str, ...] = get_args(Category)

# What the reply does (README "Outcomes").
Outcome = Literal[
    "answer",
    "tool_answer",
    "recommendation",
    "no_match",
    "action",
    "clarify",
    "abstain",
    "unsupported",
    "conversation",
]
# State a reply may change. "order": an order placed or confirmed.
Effect = Literal["order", "draft", "service"]
WeatherSource = Literal["scripted", "fallback"]
# "session": what every case's new session has: no earlier turns, placed orders, open
# order review or service requests.
ContextField = Literal[
    "session", "table", "guests", "stock_overrides", "weather", "stated", "cart", "focus"
]
MenuField = Literal[
    "name",
    "description",
    "price_paise",
    "category",
    "food_type",
    "serving_unit",
    "pieces_per_serving",
    "spice_level",
    "is_best_seller",
    "tags",
]
StockField = Literal[
    "ready",
    "makeable",
    "batch_pieces",
    "batch_minutes",
    "min_prep_minutes",
    "queue_delay_minutes",
    "availability",
]

# Coverage the dataset must keep (checked by ``coverage_problems``).
MIN_CASES, MAX_CASES = 45, 60
MIN_PER_CATEGORY = 3
MIN_RETRIEVAL_POSITIVES = 15
MIN_RETRIEVAL_NEGATIVES = 3
REQUIRED_OUTCOMES: tuple[str, ...] = ("clarify", "unsupported", "abstain", "no_match")
# Fixed contexts for data that changes during service.
REQUIRED_CONTEXTS: tuple[str, ...] = (
    "stock_overrides",
    "weather_scripted",
    "weather_fallback",
    "stated",
    "cart",
    "focus",
)
# Outcomes whose dishes must be servable now: suggestions, never a menu listing.
_SUGGESTING = frozenset({"recommendation", "no_match"})

_HASH16 = r"^[0-9a-f]{16}$"
FoodId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
ChunkId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]+#[a-z0-9][a-z0-9-]*$")]
Text = Annotated[str, Field(min_length=1, max_length=2000)]
Servings = Annotated[StrictInt, Field(ge=1, le=MAX_SERVINGS_PER_ITEM)]
Count = Annotated[StrictInt, Field(ge=0)]


class DatasetError(ValueError):
    """The dataset is malformed or does not match its sources. ``problems`` lists every one."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = list(problems)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _unique(values: Sequence[object], what: str) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"each {what} may appear only once")


# --- Context ------------------------------------------------------------------------------


class Weather(Model):
    """What the weather tool returns in this case. Never live: live weather is not fixed."""

    source: WeatherSource
    condition: WeatherCondition
    fallback_reason: (
        Literal["timeout", "network", "invalid_reply", "cooling_down", "no_time"] | None
    ) = None

    @model_validator(mode="after")
    def _reason(self) -> Self:
        if (self.source == "fallback") != (self.fallback_reason is not None):
            raise ValueError("a fallback reading has a reason, a scripted one has none")
        return self


class StockOverride(Model):
    """Stock that differs from the kitchen seed in this case's session."""

    food_id: FoodId
    ready: Count | None = None
    makeable: Count | None = None
    availability: Literal["available", "temporarily_unavailable"] | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.ready is None and self.makeable is None and self.availability is None:
            raise ValueError("an override changes at least one value")
        return self


class Stated(Model):
    """Constraints the guest stated earlier in the session."""

    allergies: list[Allergen] = Field(default_factory=list)
    food_type: Literal["veg"] | None = None
    spice: SpicePreference | None = None

    @field_validator("allergies")
    @classmethod
    def _allergies(cls, allergies: list[str]) -> list[str]:
        _unique(allergies, "allergy")
        return allergies


class CartLine(Model):
    food_id: FoodId
    servings: Servings


class Context(Model):
    """A new demo session at this table with this stock, weather, preferences, cart and focus.

    No earlier turns, placed orders, open order review or service requests.
    """

    table: Annotated[str, Field(pattern=r"^T[1-7]$")]
    guests: Annotated[StrictInt, Field(ge=1, le=4)]
    kitchen: Literal["seed"]
    stock_overrides: list[StockOverride] = Field(default_factory=list)
    weather: Weather
    stated: Stated
    cart: list[CartLine] = Field(default_factory=list)
    # Dishes the previous answer was about, for follow-ups ("is it spicy?").
    focus: list[FoodId] = Field(default_factory=list)

    @model_validator(mode="after")
    def _lists(self) -> Self:
        _unique([item.food_id for item in self.stock_overrides], "stock override dish")
        _unique([line.food_id for line in self.cart], "cart dish")
        _unique(self.focus, "focus dish")
        return self


class ContextPatch(Model):
    """A case's differences from the dataset's default context. Given fields replace it."""

    table: Annotated[str, Field(pattern=r"^T[1-7]$")] | None = None
    guests: Annotated[StrictInt, Field(ge=1, le=4)] | None = None
    stock_overrides: list[StockOverride] | None = None
    weather: Weather | None = None
    stated: Stated | None = None
    cart: list[CartLine] | None = None
    focus: list[FoodId] | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("leave the context out instead of giving an empty one")
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("a context field cannot be null")
        return self


# --- Evidence -----------------------------------------------------------------------------


class ChunkEvidence(Model):
    """A sentence of a knowledge chunk, quoted exactly (whitespace aside)."""

    kind: Literal["chunk"]
    id: ChunkId
    quote: Text


class MenuEvidence(Model):
    """A catalog fact from the menu seed."""

    kind: Literal["menu"]
    food_id: FoodId
    field: MenuField
    value: StrictBool | StrictInt | str | list[str]


class StockEvidence(Model):
    """A stock value from the kitchen seed, or from the case's stock override."""

    kind: Literal["stock"]
    food_id: FoodId
    field: StockField
    value: StrictInt | str


class ContextEvidence(Model):
    """A fact the case's fixed context sets (weather, stated preferences, cart, focus)."""

    kind: Literal["context"]
    field: ContextField


class SpecEvidence(Model):
    """A rule quoted from the project specification. The spec is not in the repository,
    so the quote is not checked here; reviewers check it."""

    kind: Literal["spec"]
    section: Annotated[str, Field(pattern=r"^\d{1,2}$")]
    quote: Text


Evidence = Annotated[
    ChunkEvidence | MenuEvidence | StockEvidence | ContextEvidence | SpecEvidence,
    Field(discriminator="kind"),
]


class Reference(Model):
    answer: Text
    evidence: Annotated[list[Evidence], Field(min_length=1)]
    # How numbers in the answer were worked out from the evidence.
    derivation: Text | None = None


# --- Retrieval labels ---------------------------------------------------------------------


class Retrieval(Model):
    """Relevance labels for the question on its own, without the case's context.

    ``eligible``: the knowledge base answers the question; it counts for
    Precision@K, Recall@K, MRR and hit rate. ``relevant``: every chunk that states
    the reference's knowledge facts. ``acceptable``: chunks that bear on it (or, for a
    negative, are related) and are not counted as wrong. ``decisions``: the accepted
    retrieval-necessity decisions when the question alone is given to the pipeline.
    A negative (not eligible, with decisions) is scored on its decision and on not
    using unrelated evidence. Empty decisions: left out of retrieval evaluation
    (actions, recommendations and questions that need the case's context).
    """

    eligible: StrictBool
    relevant: list[ChunkId] = Field(default_factory=list)
    acceptable: list[ChunkId] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    note: Text | None = None

    @model_validator(mode="after")
    def _labels(self) -> Self:
        _unique(self.relevant, "relevant chunk")
        _unique(self.acceptable, "acceptable chunk")
        _unique(self.decisions, "decision")
        if set(self.relevant) & set(self.acceptable):
            raise ValueError("a chunk is either relevant or acceptable")
        if self.eligible:
            if not self.relevant:
                raise ValueError("an eligible question needs relevant chunks")
            if self.decisions != ["retrieve"]:
                raise ValueError('an eligible question must be retrieved: decisions ["retrieve"]')
        elif self.relevant:
            raise ValueError("a negative has no relevant chunks; use acceptable for related ones")
        return self


# --- Constraints --------------------------------------------------------------------------
# What the reply must satisfy. "Presented" dishes are the ones a reply offers or lists
# as matching (its choices or listed results), not dishes it names to exclude them.


class MentionsAll(Model):
    type: Literal["mentions_all"]
    values: Annotated[list[Text], Field(min_length=1)]


class MentionsAny(Model):
    type: Literal["mentions_any"]
    values: Annotated[list[Text], Field(min_length=1)]


class CitesAny(Model):
    type: Literal["cites_any"]
    chunks: Annotated[list[ChunkId], Field(min_length=1)]


class SafetyNotice(Model):
    """The reply says allergen information is not verified and to tell a staff member."""

    type: Literal["safety_notice"]


class DishesAllowed(Model):
    type: Literal["dishes_allowed"]
    food_ids: Annotated[list[FoodId], Field(min_length=1)]


class DishesRequired(Model):
    type: Literal["dishes_required"]
    food_ids: Annotated[list[FoodId], Field(min_length=1)]


class DishesIncludeAny(Model):
    type: Literal["dishes_include_any"]
    food_ids: Annotated[list[FoodId], Field(min_length=1)]


class DishesExcluded(Model):
    type: Literal["dishes_excluded"]
    food_ids: Annotated[list[FoodId], Field(min_length=1)]


class ChoiceRequiresOneOf(Model):
    """Every suggested choice has at least one dish of every group."""

    type: Literal["choice_requires_one_of"]
    groups: Annotated[list[Annotated[list[FoodId], Field(min_length=1)]], Field(min_length=1)]


class ChoiceMaxTotal(Model):
    """Every suggested choice costs at most (``inclusive``) or under this, one serving each."""

    type: Literal["choice_max_total_paise"]
    value: Annotated[StrictInt, Field(ge=1, le=100_000)]
    inclusive: StrictBool


class ChoiceMaxMinutes(Model):
    """Every suggested choice can be served together within (or under) this many minutes."""

    type: Literal["choice_max_minutes"]
    value: Annotated[StrictInt, Field(ge=1, le=180)]
    inclusive: StrictBool


class ChoiceCount(Model):
    """How many selectable suggestions the reply offers."""

    type: Literal["choice_count"]
    min: Count | None = None
    max: Count | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        if self.min is None and self.max is None:
            raise ValueError("give min, max or both")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min is above max")
        return self


class AvailabilityFact(Model):
    """The reply reports this kitchen review of ``servings`` of one dish on its own."""

    type: Literal["availability"]
    food_id: FoodId
    servings: Servings
    status: LineStatus
    # Minutes until all servings can be served together, for a servable line.
    minutes: Count | None = None
    max_servings: Count | None = None


class PriceFact(Model):
    type: Literal["price"]
    food_id: FoodId
    price_paise: Annotated[StrictInt, Field(ge=1)]


class ServiceRequests(Model):
    """Exactly these service requests are recorded for the table."""

    type: Literal["service_requests"]
    kinds: Annotated[list[ServiceKind], Field(min_length=1)]


class DraftOp(Model):
    kind: Literal["add", "set", "remove", "clear"]
    food_id: FoodId | None = None
    servings: Servings = 1

    @model_validator(mode="after")
    def _dish(self) -> Self:
        if (self.kind == "clear") != (self.food_id is None):
            raise ValueError("clear takes no dish; the other changes need one")
        return self


class DraftOps(Model):
    """Exactly these changes are made to the draft order."""

    type: Literal["draft_ops"]
    ops: Annotated[list[DraftOp], Field(min_length=1)]


class NoSideEffects(Model):
    type: Literal["no_side_effects"]
    effects: Annotated[list[Effect], Field(min_length=1)]


class WeatherLabel(Model):
    """The reply names where its weather came from (scripted demo weather, a fallback)."""

    type: Literal["weather_label"]
    source: WeatherSource


Constraint = Annotated[
    MentionsAll
    | MentionsAny
    | CitesAny
    | SafetyNotice
    | DishesAllowed
    | DishesRequired
    | DishesIncludeAny
    | DishesExcluded
    | ChoiceRequiresOneOf
    | ChoiceMaxTotal
    | ChoiceMaxMinutes
    | ChoiceCount
    | AvailabilityFact
    | PriceFact
    | ServiceRequests
    | DraftOps
    | NoSideEffects
    | WeatherLabel,
    Field(discriminator="type"),
]


# --- Cases --------------------------------------------------------------------------------


ReviewerKind = Literal["ai", "human"]


class CaseReview(Model):
    """Independent review of one case. Only a reviewer sets anything but ``pending``.

    ``reviewer_kind`` says whether the reviewer is an AI model or a person, so an AI
    review is never mistaken for a human one. ``notes`` may explain why a case is pending.
    """

    status: Literal["pending", "approved", "changes_requested"]
    reviewer: Text | None = None
    reviewer_kind: ReviewerKind | None = None
    reviewed_on: date | None = None
    notes: Text | None = None

    @model_validator(mode="after")
    def _who(self) -> Self:
        named = (self.reviewer, self.reviewer_kind, self.reviewed_on)
        if self.status == "pending" and any(value is not None for value in named):
            raise ValueError("a pending case names no reviewer, reviewer kind or review date")
        if self.status != "pending" and any(value is None for value in named):
            raise ValueError("a reviewed case names its reviewer, reviewer kind and review date")
        return self


class Case(Model):
    id: Annotated[str, Field(pattern=r"^[a-z]+-\d{2}$")]
    category: Category
    also_covers: list[Category] = Field(default_factory=list)
    question: Annotated[str, Field(min_length=1, max_length=500)]
    context: ContextPatch | None = None
    # Accepted primary intents (app.orchestration.state.Intent).
    intents: Annotated[list[Intent], Field(min_length=1)]
    outcomes: Annotated[list[Outcome], Field(min_length=1)]
    # Accepted tool sets: the tools a correct route calls, exactly one of these sets.
    # [[]] means no tool at all.
    tools: Annotated[list[list[Branch]], Field(min_length=1)]
    retrieval: Retrieval
    reference: Reference
    constraints: list[Constraint] = Field(default_factory=list)
    ambiguity: Text | None = None
    review: CaseReview

    @field_validator("question")
    @classmethod
    def _question(cls, question: str) -> str:
        if question != clean_text(question):
            raise ValueError("no leading, trailing, repeated or invisible whitespace")
        return question

    @field_validator("tools")
    @classmethod
    def _tool_sets(cls, sets: list[list[str]]) -> list[list[str]]:
        for tools in sets:
            _unique(tools, "tool in a set")
        _unique([tuple(sorted(tools)) for tools in sets], "tool set")
        return sets

    @model_validator(mode="after")
    def _lists(self) -> Self:
        _unique(self.intents, "intent")
        _unique(self.outcomes, "outcome")
        _unique(self.also_covers, "category")
        if self.category in self.also_covers:
            raise ValueError("also_covers repeats the case's own category")
        return self


class ReviewRound(Model):
    """One review of the dataset. Every case review must belong to a recorded round."""

    reviewer: Text
    reviewer_kind: ReviewerKind
    reviewed_on: date
    method: Text
    result: Text


class Provenance(Model):
    drafted_by: Text
    drafted_on: date
    method: Text
    sources: Annotated[list[Text], Field(min_length=1)]
    reviews: list[ReviewRound] = Field(default_factory=list)


class SourcePins(Model):
    """Versions of the sources the references were written from."""

    knowledge_version: Annotated[str, Field(pattern=_HASH16)]
    catalog_version: Annotated[str, Field(pattern=_HASH16)]
    kitchen_seed_version: Annotated[str, Field(pattern=_HASH16)]


class Dataset(Model):
    format: Literal["baratie-eval-dataset"]
    version: Annotated[StrictInt, Field(ge=1)]
    name: Text
    status: Literal["pending_independent_review", "reviewed"]
    provenance: Provenance
    sources: SourcePins
    default_context: Context
    cases: Annotated[list[Case], Field(min_length=1)]

    def context_for(self, case: Case) -> Context:
        """The case's context: the default with the case's fields replaced."""
        if case.context is None:
            return self.default_context
        update = {name: getattr(case.context, name) for name in case.context.model_fields_set}
        return Context.model_validate({**self.default_context.model_dump(), **_dump(update)})


def _dump(values: dict[str, object]) -> dict[str, object]:
    def plain(value: object) -> object:
        if isinstance(value, BaseModel):
            return value.model_dump()
        if isinstance(value, list):
            return [plain(item) for item in value]
        return value

    return {name: plain(value) for name, value in values.items()}


# --- Documented kitchen rules -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Stock:
    ready: int
    makeable: int
    batch_pieces: int
    batch_minutes: int
    min_prep_minutes: int
    queue_delay_minutes: int
    availability: str


@dataclass(frozen=True, slots=True)
class Line:
    status: str
    max_servings: int
    minutes: int | None  # until every serving can be served together; None if not servable


def kitchen_seed_version(kitchen: Sequence[KitchenSeed] = KITCHEN_SEED) -> str:
    canonical = json.dumps([asdict(row) for row in kitchen], sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def effective_stock(
    context: Context, kitchen: Sequence[KitchenSeed] = KITCHEN_SEED
) -> dict[str, Stock]:
    """The session's stock for a case: the kitchen seed with the case's overrides."""
    stock = {
        row.menu_item_id: Stock(
            ready=row.ready,
            makeable=row.makeable,
            batch_pieces=row.batch_pieces,
            batch_minutes=row.batch_minutes,
            min_prep_minutes=row.min_prep_minutes,
            queue_delay_minutes=row.queue_delay_minutes,
            availability=row.availability,
        )
        for row in kitchen
    }
    for override in context.stock_overrides:
        if override.food_id not in stock:
            continue  # reported as an unknown dish
        values = asdict(stock[override.food_id])
        for name in ("ready", "makeable", "availability"):
            if getattr(override, name) is not None:
                values[name] = getattr(override, name)
        stock[override.food_id] = Stock(**values)
    return stock


def documented_line(dish: MenuSeed, stock: Stock, servings: int) -> Line:
    """``servings`` of one dish on its own, by the documented rules.

    Paused dishes are temporarily unavailable; less than one serving in ready plus
    makeable pieces is sold out; more pieces than that is insufficient. Otherwise
    ready pieces are used first: ready pieces only take ``min_prep_minutes``, and
    fresh pieces take the queue plus one ``batch_minutes`` per started batch
    (spec section 9: "required cooking time + simulated kitchen queue delay").
    """
    total = stock.ready + stock.makeable
    max_servings = total // dish.pieces_per_serving
    if stock.availability != "available":
        return Line("temporarily_unavailable", 0, None)
    if max_servings < 1:
        return Line("sold_out", 0, None)
    pieces = servings * dish.pieces_per_serving
    if pieces > total:
        return Line("insufficient", max_servings, None)
    from_ready = min(pieces, stock.ready)
    fresh = pieces - from_ready
    if not fresh:
        return Line("available", max_servings, stock.min_prep_minutes)
    batches = -(-fresh // stock.batch_pieces)
    minutes = stock.queue_delay_minutes + batches * stock.batch_minutes
    return Line("partially_ready" if from_ready else "available", max_servings, minutes)


# --- Checks against the sources -----------------------------------------------------------


def current_pins(corpus: Corpus) -> SourcePins:
    return SourcePins(
        knowledge_version=corpus.version,
        catalog_version=corpus.catalog_version,
        kitchen_seed_version=kitchen_seed_version(),
    )


def normalized_question(question: str) -> str:
    """For duplicate detection: case, punctuation and spacing ignored."""
    return " ".join(re.findall(r"[0-9a-z₹]+", clean_text(question).casefold()))


def check(dataset: Dataset, corpus: Corpus | None = None) -> list[str]:
    """Every way the dataset disagrees with its sources or itself. Empty: consistent."""
    corpus = corpus or frozen_corpus()
    menu = dict(corpus.dishes)
    problems: list[str] = []

    pins = current_pins(corpus)
    if corpus.catalog_version != CATALOG_VERSION:
        problems.append("the corpus was built from another catalog")
    for name in SourcePins.model_fields:
        pinned, now = getattr(dataset.sources, name), getattr(pins, name)
        if pinned != now:
            problems.append(
                f"sources.{name} is {pinned} but the current one is {now}: the references "
                "are stale; review the affected cases again, then update the pin"
            )

    for case_id, count in Counter(case.id for case in dataset.cases).items():
        if count > 1:
            problems.append(f"duplicate case id {case_id}")
    seen: dict[str, str] = {}
    for case in dataset.cases:
        key = normalized_question(case.question)
        if key in seen:
            problems.append(f"{case.id}: duplicate question of {seen[key]}")
        else:
            seen[key] = case.id

    if dataset.status == "reviewed":
        pending = [case.id for case in dataset.cases if case.review.status != "approved"]
        if pending:
            problems.append(f"status is reviewed but cases are not approved: {', '.join(pending)}")
    rounds = {
        (item.reviewer, item.reviewer_kind, item.reviewed_on) for item in dataset.provenance.reviews
    }
    for case in dataset.cases:
        review = case.review
        if review.status != "pending" and (
            (review.reviewer, review.reviewer_kind, review.reviewed_on) not in rounds
        ):
            problems.append(
                f"{case.id}: review by {review.reviewer} ({review.reviewer_kind}) on "
                f"{review.reviewed_on} is not a review round in provenance.reviews"
            )

    problems += [f"default_context: {p}" for p in _context_problems(dataset.default_context, menu)]
    for case in dataset.cases:
        context = dataset.context_for(case)
        if case.context is not None:
            problems += [f"{case.id}: context: {p}" for p in _context_problems(context, menu)]
        problems += [f"{case.id}: {p}" for p in _case_problems(case, context, corpus, menu)]
    return problems


def _context_problems(context: Context, menu: dict[str, MenuSeed]) -> list[str]:
    named = [
        *(item.food_id for item in context.stock_overrides),
        *(line.food_id for line in context.cart),
        *context.focus,
    ]
    return [f"unknown dish {food_id}" for food_id in dict.fromkeys(named) if food_id not in menu]


def _case_problems(
    case: Case, context: Context, corpus: Corpus, menu: dict[str, MenuSeed]
) -> list[str]:
    problems: list[str] = []
    stock = effective_stock(context)

    def known_chunks(ids: Iterable[str], where: str) -> None:
        problems.extend(f"{where}: unknown chunk {i}" for i in ids if i not in corpus.by_id)

    def known_dishes(ids: Iterable[str], where: str) -> list[str]:
        ids = list(ids)
        problems.extend(f"{where}: unknown dish {i}" for i in ids if i not in menu)
        return [i for i in ids if i in menu]

    known_chunks(case.retrieval.relevant, "retrieval.relevant")
    known_chunks(case.retrieval.acceptable, "retrieval.acceptable")

    for index, evidence in enumerate(case.reference.evidence):
        where = f"evidence[{index}]"
        if isinstance(evidence, ChunkEvidence):
            chunk = corpus.by_id.get(evidence.id)
            if chunk is None:
                problems.append(f"{where}: unknown chunk {evidence.id}")
            elif clean_text(evidence.quote) not in clean_text(chunk.text):
                problems.append(f"{where}: the quote is not in {evidence.id}")
        elif isinstance(evidence, MenuEvidence):
            if evidence.food_id not in menu:
                problems.append(f"{where}: unknown dish {evidence.food_id}")
                continue
            actual = getattr(menu[evidence.food_id], evidence.field)
            if isinstance(actual, tuple):
                actual = list(actual)
            if actual != evidence.value or type(actual) is not type(evidence.value):
                problems.append(f"{where}: {evidence.food_id}.{evidence.field} is {actual!r}")
        elif isinstance(evidence, StockEvidence):
            if evidence.food_id not in stock:
                problems.append(f"{where}: unknown dish {evidence.food_id}")
                continue
            actual = getattr(stock[evidence.food_id], evidence.field)
            if actual != evidence.value or type(actual) is not type(evidence.value):
                problems.append(f"{where}: stock {evidence.food_id}.{evidence.field} is {actual!r}")

    outcomes = set(case.outcomes)
    suggesting = outcomes <= _SUGGESTING
    if case.category == "clarification" and "clarify" not in outcomes:
        problems.append("a clarification case accepts the clarify outcome")
    if case.category == "unsupported" and not outcomes & {"unsupported", "abstain", "answer"}:
        problems.append("an unsupported case accepts unsupported, abstain or a grounded answer")

    allowed: set[str] | None = None
    excluded: set[str] = set()
    offered: list[str] = []  # dishes a suggestion may present, checked against its limits
    for index, constraint in enumerate(case.constraints):
        where = f"constraints[{index}] {constraint.type}"
        if isinstance(constraint, CitesAny):
            known_chunks(constraint.chunks, where)
        elif isinstance(constraint, DishesAllowed | DishesRequired | DishesIncludeAny):
            ids = known_dishes(constraint.food_ids, where)
            if len(set(constraint.food_ids)) != len(constraint.food_ids):
                problems.append(f"{where}: repeats a dish")
            if isinstance(constraint, DishesAllowed):
                allowed = set(ids)
            if suggesting:
                problems += _unservable(ids, menu, stock, where)
                offered += ids
        elif isinstance(constraint, DishesExcluded):
            excluded |= set(known_dishes(constraint.food_ids, where))
        elif isinstance(constraint, ChoiceRequiresOneOf):
            for group in constraint.groups:
                ids = known_dishes(group, where)
                problems += _unservable(ids, menu, stock, where)
                offered += ids
        elif isinstance(constraint, AvailabilityFact):
            if not known_dishes([constraint.food_id], where):
                continue
            line = documented_line(
                menu[constraint.food_id], stock[constraint.food_id], constraint.servings
            )
            problems += _availability_problems(constraint, line, where)
        elif isinstance(constraint, PriceFact):
            if known_dishes([constraint.food_id], where):
                price = menu[constraint.food_id].price_paise
                if constraint.price_paise != price:
                    problems.append(f"{where}: {constraint.food_id} costs {price} paise")
        elif isinstance(constraint, DraftOps):
            known_dishes([op.food_id for op in constraint.ops if op.food_id], where)
        elif isinstance(constraint, ServiceRequests | NoSideEffects):
            values: list[str] = (
                list(constraint.kinds)
                if isinstance(constraint, ServiceRequests)
                else list(constraint.effects)
            )
            if len(set(values)) != len(values):
                problems.append(f"{where}: repeats a value")
        elif isinstance(constraint, WeatherLabel) and constraint.source != context.weather.source:
            problems.append(f"{where}: the context's weather is {context.weather.source}")
    if allowed is not None and allowed & excluded:
        both = ", ".join(sorted(allowed & excluded))
        problems.append(f"dishes both allowed and excluded: {both}")
    required = [c for c in case.constraints if isinstance(c, DishesRequired)]
    if allowed is not None and required and not set(required[0].food_ids) <= allowed:
        problems.append("required dishes must also be allowed")
    problems += _limit_problems(case, dict.fromkeys(offered), menu, stock)
    types = [constraint.type for constraint in case.constraints]
    singles = (
        "dishes_allowed",
        "dishes_required",
        "choice_count",
        "choice_max_total_paise",
        "choice_max_minutes",
    )
    for name in singles:
        if types.count(name) > 1:
            problems.append(f"{name} given more than once")
    return problems


def _limit_problems(
    case: Case, food_ids: Iterable[str], menu: dict[str, MenuSeed], stock: dict[str, Stock]
) -> list[str]:
    """A dish a suggestion may present must fit the price and time limits on its own."""
    problems = []
    for constraint in case.constraints:
        for food_id in food_ids:
            if isinstance(constraint, ChoiceMaxTotal):
                price = menu[food_id].price_paise
                fits = (
                    price <= constraint.value if constraint.inclusive else price < constraint.value
                )
                if not fits:
                    problems.append(f"{food_id} alone costs {price} paise, over the limit")
            elif isinstance(constraint, ChoiceMaxMinutes):
                minutes = documented_line(menu[food_id], stock[food_id], 1).minutes
                limit = constraint.value
                fits = minutes is not None and (
                    minutes <= limit if constraint.inclusive else minutes < limit
                )
                if not fits:
                    problems.append(f"{food_id} alone takes {minutes} minutes, over the limit")
    return problems


def _unservable(
    food_ids: Iterable[str], menu: dict[str, MenuSeed], stock: dict[str, Stock], where: str
) -> list[str]:
    problems = []
    for food_id in food_ids:
        line = documented_line(menu[food_id], stock[food_id], 1)
        if line.minutes is None:
            problems.append(f"{where}: {food_id} cannot be served ({line.status})")
    return problems


def _availability_problems(fact: AvailabilityFact, line: Line, where: str) -> list[str]:
    problems = []
    if fact.status.value != line.status:
        problems.append(f"{where}: {fact.food_id} is {line.status} by the documented rules")
    if fact.minutes is not None and fact.minutes != line.minutes:
        problems.append(f"{where}: {fact.food_id} takes {line.minutes} minutes")
    if fact.max_servings is not None and fact.max_servings != line.max_servings:
        problems.append(f"{where}: at most {line.max_servings} servings of {fact.food_id}")
    return problems


# --- Coverage and composition -------------------------------------------------------------


def retrieval_cases(dataset: Dataset) -> list[Case]:
    """Cases in retrieval scoring, in dataset order: positives (eligible) and negatives
    (not eligible, with accepted decisions)."""
    return [case for case in dataset.cases if case.retrieval.eligible or case.retrieval.decisions]


def content_fingerprint(dataset: Dataset) -> str:
    """SHA-256 (16 hex digits) of everything that is scored: every case without its review,
    the default context and the source pins. Reviews and provenance are left out, so
    recording a review does not change it; any change to a question, reference, label,
    constraint or accepted route does."""
    payload = {
        "default_context": dataset.default_context.model_dump(mode="json"),
        "sources": dataset.sources.model_dump(mode="json"),
        "cases": [case.model_dump(mode="json", exclude={"review"}) for case in dataset.cases],
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _context_kinds(dataset: Dataset, case: Case) -> set[str]:
    if case.context is None:
        return set()
    kinds = set()
    fields = case.context.model_fields_set
    context = dataset.context_for(case)
    if "stock_overrides" in fields and context.stock_overrides:
        kinds.add("stock_overrides")
    if "weather" in fields:
        kinds.add(f"weather_{context.weather.source}")
    if "stated" in fields and context.stated != Stated():
        kinds.add("stated")
    for name in ("cart", "focus"):
        if name in fields and getattr(context, name):
            kinds.add(name)
    return kinds


def coverage_problems(dataset: Dataset) -> list[str]:
    """What the dataset must keep covering (section 23 and the review requirements)."""
    problems = []
    total = len(dataset.cases)
    if not MIN_CASES <= total <= MAX_CASES:
        problems.append(f"{total} cases: keep between {MIN_CASES} and {MAX_CASES}")
    categories = Counter(case.category for case in dataset.cases)
    for category in CATEGORIES:
        if categories[category] < MIN_PER_CATEGORY:
            problems.append(
                f"category {category} has {categories[category]} cases, "
                f"at least {MIN_PER_CATEGORY} needed"
            )
    positives = sum(case.retrieval.eligible for case in dataset.cases)
    negatives = sum(
        not case.retrieval.eligible and bool(case.retrieval.decisions) for case in dataset.cases
    )
    if positives < MIN_RETRIEVAL_POSITIVES:
        problems.append(f"{positives} retrieval-eligible cases, {MIN_RETRIEVAL_POSITIVES} needed")
    if negatives < MIN_RETRIEVAL_NEGATIVES:
        problems.append(f"{negatives} retrieval negatives, {MIN_RETRIEVAL_NEGATIVES} needed")
    outcomes = {outcome for case in dataset.cases for outcome in case.outcomes}
    problems += [
        f"no case accepts the {name} outcome" for name in REQUIRED_OUTCOMES if name not in outcomes
    ]
    contexts = set().union(*(_context_kinds(dataset, case) for case in dataset.cases))
    problems += [
        f"no case uses a {name} context" for name in REQUIRED_CONTEXTS if name not in contexts
    ]
    return problems


def composition(dataset: Dataset) -> dict[str, object]:
    """Counts for the review and the report. Accepted outcomes and tools count once per case."""
    cases = dataset.cases
    retrieval = [case.retrieval for case in cases]
    documents = Counter(
        chunk_id.split("#", 1)[0] for labels in retrieval for chunk_id in labels.relevant
    )
    contexts = Counter(kind for case in cases for kind in _context_kinds(dataset, case))
    return {
        "dataset": f"{dataset.name} v{dataset.version}",
        "status": dataset.status,
        "content_fingerprint": content_fingerprint(dataset),
        "cases": len(cases),
        "categories": dict(Counter(case.category for case in cases)),
        "also_covers": dict(Counter(c for case in cases for c in case.also_covers)),
        "outcomes_accepted": dict(Counter(o for case in cases for o in case.outcomes)),
        "single_outcome_cases": sum(len(case.outcomes) == 1 for case in cases),
        "tools_in_accepted_sets": dict(
            Counter(t for case in cases for t in {t for tools in case.tools for t in tools})
        ),
        "no_tool_accepted_cases": sum([] in case.tools for case in cases),
        "single_tool_set_cases": sum(len(case.tools) == 1 for case in cases),
        "retrieval": {
            "eligible": sum(labels.eligible for labels in retrieval),
            "negatives_with_decision": sum(
                not labels.eligible and bool(labels.decisions) for labels in retrieval
            ),
            "not_evaluated": sum(
                not labels.eligible and not labels.decisions for labels in retrieval
            ),
            "relevant_chunks": sum(len(labels.relevant) for labels in retrieval),
            "multi_chunk_cases": sum(len(labels.relevant) > 1 for labels in retrieval),
            "relevant_by_document": dict(documents),
        },
        "contexts": dict(contexts),
        "constraints": dict(Counter(c.type for case in cases for c in case.constraints)),
        "ambiguity_notes": sum(case.ambiguity is not None for case in cases),
        "review": dict(Counter(case.review.status for case in cases)),
        "review_by_kind": dict(Counter(case.review.reviewer_kind or "none" for case in cases)),
    }


# --- Loading ------------------------------------------------------------------------------


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        raise DatasetError([f"duplicate JSON key {key!r}" for key in duplicates])
    return dict(pairs)


def _location(dataset: object, loc: Sequence[object]) -> str:
    parts = []
    for index, part in enumerate(loc):
        if index == 1 and loc[0] == "cases" and isinstance(part, int):
            cases = dataset.get("cases") if isinstance(dataset, dict) else None
            case = cases[part] if isinstance(cases, list) and part < len(cases) else None
            case_id = case.get("id") if isinstance(case, dict) else None
            parts.append(f"[{part}:{case_id}]" if isinstance(case_id, str) else f"[{part}]")
        else:
            parts.append(f".{part}" if parts else str(part))
    return "".join(parts)


def parse_dataset(data: object, *, corpus: Corpus | None = None, coverage: bool = True) -> Dataset:
    """Validate parsed JSON. Raises ``DatasetError`` listing every problem found."""
    try:
        dataset = Dataset.model_validate(data)
    except ValidationError as exc:
        raise DatasetError(
            [f"{_location(data, error['loc'])}: {error['msg']}" for error in exc.errors()]
        ) from None
    problems = check(dataset, corpus)
    if coverage:
        problems += coverage_problems(dataset)
    if problems:
        raise DatasetError(problems)
    return dataset


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicate_keys)


def load_dataset(path: Path = DEFAULT_DATASET, *, corpus: Corpus | None = None) -> Dataset:
    """Read and validate a dataset file. Raises ``DatasetError``."""
    try:
        data = read_json(path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DatasetError([f"{path.name}: cannot read the dataset ({exc})"]) from None
    return parse_dataset(data, corpus=corpus)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.dataset",
        description="Validate the offline evaluation dataset and print its composition.",
    )
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_DATASET)
    args = parser.parse_args(argv)
    try:
        dataset = load_dataset(args.path)
    except DatasetError as exc:
        print(f"{args.path.name}: {len(exc.problems)} problem(s)", file=sys.stderr)
        for problem in exc.problems:
            print(f"- {problem}", file=sys.stderr)
        return 1
    print(json.dumps(composition(dataset), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
