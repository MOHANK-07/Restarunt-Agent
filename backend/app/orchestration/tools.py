"""The graph's tools: typed inputs, session-scoped kitchen lookups and cited knowledge answers.

Every tool takes a validated Pydantic input (``extra="forbid"``, bounded lists,
known dish IDs only) and returns plain data for the graph state.

- ``availability``: each dish reviewed on its own by the kitchen engine
  (``app.kitchen.review``) against the caller's own session stock: status, servings
  possible and waiting minutes. Reads only; nothing is reserved or deducted.
- ``menu``: catalog dishes matching a filter, with prices from the database and
  whether one serving can be served now from the caller's session stock. With the
  session's stated allergies (``avoid_allergens``), a listing leaves out dishes whose
  name, description or tags name one of them and reports them (``allergy_excluded``);
  a dish the guest named is still shown, with the allergen groups it names. Nothing
  shown is called safe: descriptions are not complete ingredient lists.
- ``knowledge``: ``KnowledgeAnswerer.answer`` (``app.rag.answer``): cited answers,
  quoted policies, abstentions, and at most one generative call within the budget.
- ``kitchen``: every dish with the catalog facts and the caller's session stock,
  plus the allergen groups and ingredients its name, description and tags name,
  for ``app.orchestration.recommend``. Reads only, in one transaction.
- ``weather``: the restaurant's weather (``app.orchestration.weather``): live,
  scripted or labelled fallback. Never the customer's location.
- ``draft``: explicit changes to the session's draft order (``app.drafts``), applied
  together, priced from the catalog. A rule it breaks is a refusal, not a failure.
  No stock is checked, reserved or deducted.
- ``service``: simulated table service requests for the session's table
  (``app.table_service``), one record per service, replay-safe by request key.
- ``orders``: the session's placed orders with their simulated kitchen stage, and
  whether an order review is waiting for the guest (``OrderWorkflow.overview``).
  Reads only: it cannot confirm, resume, change or cancel anything.
- ``clock``: the server's clock in restaurant time (``app.service_hours``): the
  running service, whether orders are taken and when they start again. Read afresh
  by every order-related turn; the client's time is never used. The kitchen tools
  take that reading (``at``) and combine each dish's service hours with the stock:
  a dish outside its hours is ``temporarily_unavailable`` and reports when it is
  served next, with dishes served now that can take its place (``alternatives``,
  vegetarian for a vegetarian dish or guest, none naming a stated allergen).

Kitchen tools resolve the session from the token on every call, in one SQLite
transaction (``SessionService.active``), so they can only ever read the caller's
session. The token is an argument here and never part of the graph state.
"""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal, NotRequired, Protocol, Self, TypedDict

from pydantic import (
    AwareDatetime,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.drafts import DraftOp, DraftRejected, DraftService, DraftView
from app.kitchen import SERVABLE, DishStock, classify, review, suggest_replacements
from app.kitchen_service import load_kitchen
from app.llm.budget import WorkflowBudget
from app.models import MenuItem
from app.observability.sanitize import safe_code
from app.orchestration.criteria import INGREDIENT_WORDS
from app.orchestration.recommend import DishSnapshot
from app.orchestration.state import (
    MAX_LOOKUP_DISHES,
    MAX_MENU_RESULTS,
    MAX_MESSAGE_CHARS,
    MAX_PRICE_FILTER_PAISE,
    ORDER_ID_PATTERN,
    Allergen,
    Category,
    DishLine,
    FoodType,
    ServiceKind,
    StrictModel,
    check_food_ids,
)
from app.orchestration.weather import WeatherInfo, WeatherService
from app.pricing import MAX_SERVINGS_PER_ITEM, CartRequestLine, Quote, quote_cart
from app.rag.answer import KnowledgeAnswer, KnowledgeAnswerer
from app.rag.menu_knowledge import ALLERGEN_TERMS
from app.rag.text import fold, raw_tokens
from app.service_hours import (
    ClockData,
    DishHours,
    ServiceHours,
    ServiceMoment,
    clock_data,
    dish_hours,
    period_phrase,
    resolve,
)
from app.sessions import SessionService
from app.table_service import (
    ServiceRecord,
    ServiceRequestConflict,
    ServiceRequestLimit,
    TableRequired,
    TableService,
)

if TYPE_CHECKING:  # app.ordering imports app.orchestration.memory
    from app.ordering import OrderWorkflow

# --- Inputs -------------------------------------------------------------------------------


# A service the menu can be filtered by, or "now" for the service running now.
ServiceFilter = Literal["morning", "afternoon", "evening", "night", "overnight", "now"]


class AvailabilityQuery(StrictModel):
    items: Annotated[list[DishLine], Field(min_length=1, max_length=MAX_LOOKUP_DISHES)]
    # The turn's server clock reading; None reads the clock now.
    at: AwareDatetime | None = None
    # For alternatives to a dish not served now: the guest's stated preference and allergies.
    food_type: FoodType | None = None
    avoid_allergens: Annotated[list[Allergen], Field(default_factory=list, max_length=11)]

    @field_validator("items")
    @classmethod
    def _known(cls, items: list[DishLine]) -> list[DishLine]:
        check_food_ids([item.food_id for item in items])
        return items


class MenuQuery(StrictModel):
    food_ids: Annotated[list[str], Field(default_factory=list, max_length=MAX_LOOKUP_DISHES)]
    category: Category | None = None
    food_type: FoodType | None = None
    max_price_paise: Annotated[StrictInt, Field(ge=1, le=MAX_PRICE_FILTER_PAISE)] | None = None
    limit: Annotated[StrictInt, Field(ge=1, le=MAX_MENU_RESULTS)] = MAX_MENU_RESULTS
    # The session's stated allergies: listed matches that name one are left out.
    avoid_allergens: Annotated[list[Allergen], Field(default_factory=list, max_length=11)]
    # Only dishes of this service ("now": the one running at ``at``).
    period: ServiceFilter | None = None
    at: AwareDatetime | None = None

    @field_validator("food_ids")
    @classmethod
    def _known(cls, food_ids: list[str]) -> list[str]:
        return check_food_ids(food_ids)

    @field_validator("avoid_allergens")
    @classmethod
    def _unique(cls, allergens: list[str]) -> list[str]:
        return sorted(set(allergens))


class KnowledgeQuery(StrictModel):
    question: Annotated[str, Field(min_length=1, max_length=MAX_MESSAGE_CHARS)]


class DraftOpInput(StrictModel):
    kind: Literal["add", "set", "remove", "clear"]
    food_id: str | None = None
    servings: Annotated[StrictInt, Field(ge=1, le=MAX_SERVINGS_PER_ITEM)] = 1

    @model_validator(mode="after")
    def _dish(self) -> Self:
        if self.kind == "clear":
            if self.food_id is not None:
                raise ValueError("clear takes no dish")
        elif self.food_id is None:
            raise ValueError("this change needs a dish")
        else:
            check_food_ids([self.food_id])
        return self


class DraftQuery(StrictModel):
    ops: Annotated[list[DraftOpInput], Field(min_length=1, max_length=MAX_LOOKUP_DISHES)]
    # Refuse the change with this text unless the request key already applied it (a retry).
    refuse_unless_replayed: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    # The turn's server clock reading: additions are checked against its service.
    at: AwareDatetime | None = None


class OrdersQuery(StrictModel):
    order_id: Annotated[str, StringConstraints(pattern=ORDER_ID_PATTERN)] | None = None


class ServiceQuery(StrictModel):
    services: Annotated[list[ServiceKind], Field(min_length=1, max_length=5)]

    @field_validator("services")
    @classmethod
    def _unique(cls, services: list[str]) -> list[str]:
        if len(set(services)) != len(services):
            raise ValueError("each service once")
        return services


# --- Results (plain data) -----------------------------------------------------------------


class AlternativeDish(TypedDict):
    food_id: str
    name: str


class DishAvailability(TypedDict):
    food_id: str
    name: str
    servings: int  # servings asked about
    status: str  # app.kitchen.LineStatus
    max_servings: int  # most servings the kitchen can serve now
    ready_servings: int  # whole servings ready now
    minutes: int | None  # until the asked servings can be served together
    # The dish's service hours at the reading the check used.
    hours: NotRequired[DishHours]
    # Served now and able to serve the same servings, when this dish is not served now.
    alternatives: NotRequired[list[AlternativeDish]]


class AvailabilityData(TypedDict):
    simulated: bool
    dishes: list[DishAvailability]
    service: NotRequired[ClockData]  # the clock reading the check used


class MenuDish(TypedDict):
    food_id: str
    name: str
    category: str
    food_type: str
    serving_unit: str
    price_paise: int
    spice_level: int
    status: str  # app.kitchen.LineStatus for one serving
    available: bool  # one serving can be served now
    # Stated allergen groups its name, description or tags name (a dish the guest named).
    named_allergens: NotRequired[list[str]]
    hours: NotRequired[DishHours]


class MenuData(TypedDict):
    dishes: list[MenuDish]
    total: int  # dishes matching the filter; ``dishes`` holds at most ``limit`` of them
    filters: dict[str, object]
    # Dishes that matched but were left out because they name a stated allergen.
    allergy_excluded: NotRequired[list[str]]
    service: NotRequired[ClockData]  # the clock reading the listing used
    period_text: NotRequired[str | None]  # the service listed: "the morning menu (...)"
    # The service listed: being served now, or when it starts ("7:00 PM today").
    period_now: NotRequired[bool]
    period_starts: NotRequired[str | None]
    # Every dish of the service listed is served now (the overnight service serves the
    # night menu), and whether the schedule has no such service (the all-day schedule).
    period_available_now: NotRequired[bool]
    period_unknown: NotRequired[bool]
    no_service: NotRequired[bool]  # "now" was asked for while no service is running


class Citation(TypedDict):
    id: str
    label: str


class KnowledgeData(TypedDict):
    status: str  # answered, abstained, needs_tools or not_needed
    generation: str  # llm, quoted, extractive or none
    text: str
    references: str
    citations: list[Citation]
    safety_notice: bool
    provider: str | None
    model: str | None
    # What retrieval measured, for the workflow history (``retrieval_record``). The
    # graph takes it out before the result reaches the state.
    retrieval: NotRequired[dict[str, object]]


def retrieval_record(answer: KnowledgeAnswer) -> dict[str, object]:
    """The answer's retrieval as the history keeps it (``WorkflowRetrieval``): fixed
    vocabularies, counts, measured durations and the pipeline's code-written step
    details. No question text, rewrite terms, evidence text or model output."""
    retrieval = answer.retrieval
    return {
        "decision": retrieval.decision,
        "method": retrieval.method,
        "semantic": safe_code(retrieval.semantic) or "unknown",
        "grade": retrieval.grade,
        "cycles": retrieval.cycles,
        "corrected": retrieval.corrected,
        "documents": len(retrieval.evidence),
        "duration_ms": retrieval.duration_ms,
        "answer": answer.status,
        "generation": answer.generation,
        "citations": len(answer.citations),
        "problems": list(answer.problems),
        "steps": [
            {
                "name": step.name,
                "status": step.status,
                "duration_ms": step.duration_ms,
                "cycle": step.cycle,
                "summary": step.detail,
            }
            for step in answer.trace
        ],
    }


class DraftLineData(TypedDict):
    food_id: str
    name: str
    serving_unit: str
    servings: int
    unit_price_paise: int
    subtotal_paise: int


class DraftData(TypedDict):
    applied: bool  # the change was made now (False for a refusal or a replay)
    replayed: bool  # this request was already applied: nothing changed now
    changed: bool
    rejected: str | None  # app.drafts.DraftRejected reason
    message: str | None  # the refusal, for the guest
    revision: int
    lines: list[DraftLineData]
    total_servings: int
    total_paise: int
    special_instructions: str


class ServiceRecordData(TypedDict):
    request_id: str
    kind: str
    table_id: str
    status: str
    created_at: str  # ISO 8601, UTC
    replayed: bool
    already_requested: bool
    simulated: bool


class ServiceData(TypedDict):
    records: list[ServiceRecordData]
    problem: str | None  # table_required, limit_reached or key_conflict: nothing recorded


class OrderStatusData(TypedDict):
    order_id: str
    stage: str  # received, preparing, almost_ready or ready (simulated, from the clock)
    minutes_remaining: int
    estimated_minutes: int
    placed_at: str  # ISO 8601, UTC
    total_servings: int
    total_paise: int


class PendingReviewData(TypedDict):
    review_id: str
    version: int
    status: str  # awaiting_customer or ready_to_confirm
    total_paise: int


class OrdersData(TypedDict):
    simulated: bool
    orders: list[OrderStatusData]  # newest first; the one asked about when an ID was given
    review: PendingReviewData | None  # an open review waiting for the guest
    unknown_order: bool  # an order ID was asked about that this session did not place


class KitchenSnapshot(TypedDict):
    simulated: bool
    dishes: list[DishSnapshot]
    service: NotRequired[ClockData]  # the clock reading the snapshot used


class Tools(Protocol):
    """What the graph needs. ``SessionTools`` in the app; synthetic fakes in tests."""

    async def availability(
        self, token: str, query: AvailabilityQuery, budget: WorkflowBudget
    ) -> AvailabilityData: ...

    async def menu(self, token: str, query: MenuQuery, budget: WorkflowBudget) -> MenuData: ...

    async def knowledge(self, query: KnowledgeQuery, budget: WorkflowBudget) -> KnowledgeData: ...

    async def kitchen(
        self, token: str, budget: WorkflowBudget, at: datetime | None = None
    ) -> KitchenSnapshot: ...

    async def clock(self, budget: WorkflowBudget) -> ClockData: ...

    async def weather(self, budget: WorkflowBudget) -> WeatherInfo: ...

    async def draft(
        self, token: str, query: DraftQuery, request_key: str, budget: WorkflowBudget
    ) -> DraftData: ...

    async def service(
        self, token: str, query: ServiceQuery, request_key: str, budget: WorkflowBudget
    ) -> ServiceData: ...

    async def orders(
        self, token: str, query: OrdersQuery, budget: WorkflowBudget
    ) -> OrdersData: ...


def draft_data(
    view: DraftView,
    *,
    applied: bool = False,
    replayed: bool = False,
    changed: bool = False,
    rejected: DraftRejected | None = None,
) -> DraftData:
    lines = view.quote.lines if view.quote is not None else ()
    return DraftData(
        applied=applied,
        replayed=replayed,
        changed=changed,
        rejected=rejected.reason if rejected else None,
        message=rejected.message if rejected else None,
        revision=view.revision,
        lines=[
            DraftLineData(
                food_id=line.food_id,
                name=line.name,
                serving_unit=line.serving_unit,
                servings=line.servings,
                unit_price_paise=line.unit_price_paise,
                subtotal_paise=line.subtotal_paise,
            )
            for line in lines
        ],
        total_servings=view.quote.total_servings if view.quote is not None else 0,
        total_paise=view.quote.total_paise if view.quote is not None else 0,
        special_instructions=view.special_instructions,
    )


def service_record_data(record: ServiceRecord) -> ServiceRecordData:
    return ServiceRecordData(
        request_id=record.request_id,
        kind=record.kind,
        table_id=record.table_id,
        status=record.status,
        created_at=record.created_at.isoformat(),
        replayed=record.replayed,
        already_requested=record.already_requested,
        simulated=record.simulated,
    )


def service_key(request_key: str, kind: str) -> str:
    """One record per service of a message, stable for the message's request key."""
    return f"{hashlib.sha256(request_key.encode('utf-8')).hexdigest()[:40]}:{kind}"


def named_in(name: str, description: str, tags: Sequence[str]) -> tuple[list[str], list[str]]:
    """(allergen groups, ingredients) a dish's own catalog text names. Not a full recipe."""
    words = set(raw_tokens(fold(" ".join([name, description, *tags]))))
    allergens = [group.id for group in ALLERGEN_TERMS if words & set(group.words)]
    ingredients = [name for name, names in INGREDIENT_WORDS.items() if words & set(names)]
    return allergens, ingredients


# --- The application's tools --------------------------------------------------------------


class SessionTools:
    def __init__(
        self,
        sessions: SessionService,
        answerer: KnowledgeAnswerer,
        weather: WeatherService,
        *,
        drafts: DraftService | None = None,
        table_service: TableService | None = None,
        orders: "OrderWorkflow | None" = None,
        hours: ServiceHours | None = None,
    ) -> None:
        self._sessions = sessions
        self._answerer = answerer
        self._weather = weather
        self._hours = resolve(hours)
        self._drafts = drafts or DraftService(sessions, hours=self._hours)
        self._table = table_service or TableService(sessions, max_per_session=20, repeat_seconds=60)
        if orders is None:
            from app.ordering import OrderWorkflow  # imported late: see TYPE_CHECKING above

            orders = OrderWorkflow(sessions, max_sessions=20, hours=self._hours)
        self._orders = orders

    def _moment(self, at: datetime | None) -> ServiceMoment:
        return self._hours.at(at) if at is not None else self._hours.now()

    async def clock(self, budget: WorkflowBudget) -> ClockData:
        """The server's clock now, in restaurant time. Never the client's."""
        return clock_data(self._hours.now())

    async def orders(self, token: str, query: OrdersQuery, budget: WorkflowBudget) -> OrdersData:
        return await run_in_threadpool(self._order_overview, token, query.order_id)

    def _order_overview(self, token: str, order_id: str | None) -> OrdersData:
        overview = self._orders.overview(token, order_id=order_id)
        statuses = overview.orders
        unknown = order_id is not None and not statuses
        review = overview.review
        return OrdersData(
            simulated=True,
            orders=[
                OrderStatusData(
                    order_id=status.order_id,
                    stage=status.stage,
                    minutes_remaining=status.minutes_remaining,
                    estimated_minutes=status.estimated_minutes,
                    placed_at=status.placed_at.isoformat(),
                    total_servings=status.total_servings,
                    total_paise=status.total_paise,
                )
                for status in statuses
            ],
            review=PendingReviewData(
                review_id=review.review_id,
                version=review.version,
                status=review.status,
                total_paise=review.total_paise,
            )
            if review is not None
            else None,
            unknown_order=unknown,
        )

    async def draft(
        self, token: str, query: DraftQuery, request_key: str, budget: WorkflowBudget
    ) -> DraftData:
        ops = [DraftOp(kind=op.kind, food_id=op.food_id, servings=op.servings) for op in query.ops]
        return await run_in_threadpool(
            self._draft, token, ops, request_key, query.refuse_unless_replayed, query.at
        )

    def _draft(
        self,
        token: str,
        ops: list[DraftOp],
        request_key: str,
        refusal: str | None = None,
        at: datetime | None = None,
    ) -> DraftData:
        if refusal is not None and not self._drafts.applied(token, request_key):
            return draft_data(
                self._drafts.get(token), rejected=DraftRejected("stale_choice", refusal)
            )
        try:
            change = self._drafts.apply(token, ops, request_key=request_key, at=at)
        except DraftRejected as exc:
            return draft_data(self._drafts.get(token), rejected=exc)
        return draft_data(
            change.draft,
            applied=not change.replayed,
            replayed=change.replayed,
            changed=change.changed,
        )

    async def service(
        self, token: str, query: ServiceQuery, request_key: str, budget: WorkflowBudget
    ) -> ServiceData:
        return await run_in_threadpool(self._service, token, query.services, request_key)

    def _service(self, token: str, kinds: Sequence[str], request_key: str) -> ServiceData:
        records: list[ServiceRecordData] = []
        try:
            for kind in kinds:
                record = self._table.request(
                    token, kind, request_key=service_key(request_key, kind), source="assistant"
                )
                records.append(service_record_data(record))
        except TableRequired:
            return ServiceData(records=records, problem="table_required")
        except ServiceRequestLimit:
            return ServiceData(records=records, problem="limit_reached")
        except ServiceRequestConflict:
            return ServiceData(records=records, problem="key_conflict")
        return ServiceData(records=records, problem=None)

    async def kitchen(
        self, token: str, budget: WorkflowBudget, at: datetime | None = None
    ) -> KitchenSnapshot:
        return await run_in_threadpool(self._kitchen, token, at)

    async def weather(self, budget: WorkflowBudget) -> WeatherInfo:
        return await self._weather.current(budget)

    def _kitchen(self, token: str, at: datetime | None = None) -> KitchenSnapshot:
        moment = self._moment(at)
        with self._sessions.active(token) as active:
            stock = load_kitchen(active.db, active.session_id, moment=moment)
            items = {item.id: item for item in active.db.scalars(select(MenuItem))}
            dishes = []
            for dish in sorted(stock.values(), key=lambda dish: dish.position):
                item = items[dish.food_id]
                allergens, ingredients = named_in(item.name, item.description, item.tags)
                dishes.append(
                    DishSnapshot(
                        food_id=dish.food_id,
                        name=dish.name,
                        thumbnail=dish.thumbnail,
                        category=dish.category,
                        food_type=dish.food_type,
                        tags=list(dish.tags),
                        spice_level=dish.spice_level,
                        price_paise=dish.price_paise,
                        position=dish.position,
                        serving_unit=item.serving_unit,
                        pieces_per_serving=dish.pieces_per_serving,
                        piece_name=[item.piece_name_one, item.piece_name_many],
                        is_best_seller=item.is_best_seller,
                        on_menu=dish.on_menu,
                        availability=dish.availability,
                        ready_pieces=dish.ready_pieces,
                        makeable_pieces=dish.makeable_pieces,
                        batch_pieces=dish.batch_pieces,
                        batch_minutes=dish.batch_minutes,
                        min_prep_minutes=dish.min_prep_minutes,
                        queue_delay_minutes=dish.queue_delay_minutes,
                        allergens=allergens,
                        ingredients=ingredients,
                        in_service=dish.in_service,
                        hours=dish_hours(moment, dish.food_id),
                    )
                )
        return KitchenSnapshot(simulated=True, dishes=dishes, service=clock_data(moment))

    async def availability(
        self, token: str, query: AvailabilityQuery, budget: WorkflowBudget
    ) -> AvailabilityData:
        # Synchronous SQLite work runs in a worker thread, so other branches keep running.
        return await run_in_threadpool(self._availability, token, query)

    async def menu(self, token: str, query: MenuQuery, budget: WorkflowBudget) -> MenuData:
        return await run_in_threadpool(self._menu, token, query)

    async def knowledge(self, query: KnowledgeQuery, budget: WorkflowBudget) -> KnowledgeData:
        answer = await self._answerer.answer(query.question, budget)
        return KnowledgeData(
            status=answer.status,
            generation=answer.generation,
            text=answer.text,
            references=answer.references,
            citations=[
                Citation(id=citation.chunk_id, label=citation.label)
                for citation in answer.citations
            ],
            safety_notice=answer.safety_notice,
            provider=answer.provider,
            model=answer.model,
            retrieval=retrieval_record(answer),
        )

    def _availability(self, token: str, query: AvailabilityQuery) -> AvailabilityData:
        items = query.items
        moment = self._moment(query.at)
        lines = [CartRequestLine(food_id=item.food_id, servings=item.servings) for item in items]
        with self._sessions.active(token) as active:
            kitchen = load_kitchen(active.db, active.session_id, moment=moment)
            quote = quote_cart(active.db, lines)
            catalog = {item.id: item for item in active.db.scalars(select(MenuItem))}
        asked = frozenset(item.food_id for item in items)
        dishes = []
        for quoted in quote.lines:
            # Each dish on its own: a question about two dishes is not one order.
            single = Quote(
                lines=(quoted,), total_servings=quoted.servings, total_paise=quoted.subtotal_paise
            )
            line = review(single, kitchen).lines[0]
            found = DishAvailability(
                food_id=line.food_id,
                name=line.name,
                servings=line.servings,
                status=line.status.value,
                max_servings=line.max_servings,
                ready_servings=line.ready_servings,
                minutes=line.minutes,
                hours=dish_hours(moment, line.food_id),
            )
            if line.out_of_service:
                found["alternatives"] = _alternatives(
                    kitchen[line.food_id], line.servings, kitchen, catalog, asked, query
                )
            dishes.append(found)
        return AvailabilityData(simulated=True, dishes=dishes, service=clock_data(moment))

    def _menu(self, token: str, query: MenuQuery) -> MenuData:
        moment = self._moment(query.at)
        with self._sessions.active(token) as active:
            kitchen = load_kitchen(active.db, active.session_id, moment=moment)
            items = {item.id: item for item in active.db.scalars(select(MenuItem))}
        period = moment.period.id if query.period == "now" and moment.period else query.period
        window = moment.period_window(period) if period is not None else None
        in_period = (
            set(moment.schedule.served_in(period))
            if period is not None and period in moment.schedule.by_id
            else (set() if query.period is not None else None)
        )
        units = {food_id: item.serving_unit for food_id, item in items.items()}
        wanted = set(query.food_ids)
        avoid = set(query.avoid_allergens)
        matches = []
        excluded: list[str] = []
        for dish in sorted(kitchen.values(), key=lambda dish: dish.position):
            if wanted and dish.food_id not in wanted:
                continue
            if query.category is not None and dish.category != query.category:
                continue
            if query.food_type is not None and dish.food_type != query.food_type:
                continue
            if query.max_price_paise is not None and dish.price_paise > query.max_price_paise:
                continue
            if in_period is not None and dish.food_id not in in_period:
                continue
            item = items[dish.food_id]
            named = sorted(avoid & set(named_in(item.name, item.description, item.tags)[0]))
            if named and dish.food_id not in wanted:
                excluded.append(dish.name)  # a listed match, not a dish the guest asked about
                continue
            status = classify(dish, dish.pieces_per_serving)[0]
            matches.append(
                MenuDish(
                    food_id=dish.food_id,
                    name=dish.name,
                    category=dish.category,
                    food_type=dish.food_type,
                    serving_unit=units[dish.food_id],
                    price_paise=dish.price_paise,
                    spice_level=dish.spice_level,
                    status=status.value,
                    available=status in SERVABLE,
                    named_allergens=named,
                    hours=dish_hours(moment, dish.food_id),
                )
            )
        return MenuData(
            dishes=matches[: query.limit],
            total=len(matches),
            filters={
                "food_ids": list(query.food_ids),
                "category": query.category,
                "food_type": query.food_type,
                "max_price_paise": query.max_price_paise,
                "avoid_allergens": list(query.avoid_allergens),
                "period": period,
            },
            allergy_excluded=excluded,
            service=clock_data(moment),
            period_text=period_phrase(moment.schedule, [period]) if period else None,
            period_now=bool(period and window is not None and window.current),
            period_starts=(
                moment.when(window.starts_at) if window is not None and not window.current else None
            ),
            no_service=query.period == "now" and period is None,
            period_available_now=bool(in_period)
            and bool(in_period)
            and in_period <= set(moment.served_now()),
            period_unknown=period is not None and period not in moment.schedule.by_id,
        )


def _alternatives(
    original: DishStock,
    servings: int,
    kitchen: Mapping[str, DishStock],
    catalog: Mapping[str, MenuItem],
    asked: frozenset[str],
    query: AvailabilityQuery,
) -> list[AlternativeDish]:
    """Dishes served now that can take the place of one that is not: the kitchen engine's
    replacements (vegetarian for a vegetarian dish), vegetarian for a guest who asked for
    vegetarian dishes, none whose catalog text names a stated allergen, and a drink or
    dessert only for a drink or dessert."""
    avoid = set(query.avoid_allergens)
    light = {"beverages", "desserts"}
    unsuitable = {
        food_id
        for food_id, item in catalog.items()
        if (query.food_type is not None and item.food_type != query.food_type)
        or avoid & set(named_in(item.name, item.description, item.tags)[0])
        or (item.category in light) != (original.category in light)
    }
    return [
        AlternativeDish(food_id=replacement.food_id, name=replacement.name)
        for replacement in suggest_replacements(
            original, servings, kitchen, asked | frozenset(unsuitable)
        )
    ]
