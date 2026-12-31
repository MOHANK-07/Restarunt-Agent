"""The compiled LangGraph state graph: supervisor, parallel branches, and the reply.

::

    START -> supervisor -+-> availability / menu / knowledge / draft / service / orders
                         |                                                      |
                         +-> weather --+-> recommend ---------------------------+-> respond -> END
                         +-> kitchen --+                                        |   (deferred)
                         +-> interpret -> (any branch above, or respond) -------+
                         +------------------------------------------------------+

- ``supervisor`` classifies the turn (``app.orchestration.supervisor``) and records
  stated constraints. For an order-related turn (availability, menu, suggestions,
  draft changes, orders, placing an order, a time or hours question, or a message
  only the model can place) it then calls the ``clock`` tool: the server's clock in
  restaurant time, read afresh for every such turn and never taken from the client.
  The branches use that one reading, so the reply, the kitchen checks and a draft
  change agree on the service. A conditional edge sends the turn to every branch its
  plan names, or straight to ``respond``.
- Branches the plan names run in the same superstep, so LangGraph runs them
  concurrently: kitchen lookups run their SQLite work in worker threads while the
  knowledge and weather branches wait on the network on the event loop.
- ``recommend`` runs once after ``kitchen`` (the session's stock for every dish)
  and, when the guest asked about the current weather, ``weather``: both finish in
  the same superstep, so it waits for both. It ranks and validates choices with the
  kitchen engine (``app.orchestration.recommend``); it calls no tool and no model.
- ``interpret`` runs only for a message the rules cannot place (``Plan.needs_model``):
  one bounded model call whose validated tool choice becomes the plan
  (``app.orchestration.interpret``), or an honest clarification when the model is
  unavailable or answers invalidly. Its plan never runs ``draft`` or ``service``.
- ``draft`` and ``service`` change state, so only explicit actions and explicit,
  affirmative requests start them; both are replay-safe by the turn's request key.
- ``orders`` reads the session's placed orders and open review (an order status
  question or the ``order_status`` button). No node confirms, resumes or changes an
  order: that takes the guest's explicit request to ``/api/orders``.
- ``respond`` is deferred: it runs once, after every branch, however many steps
  each took. It combines the results (``app.orchestration.replies``), appends the
  exchange to the bounded history, and updates the follow-up focus and the
  remembered recommendation.

Every node spends one step of the turn's ``WorkflowBudget``. Each branch spends one
tool call, validates its tool input, and runs within the time the workflow has left
minus ``RESPOND_RESERVE_SECONDS``; a branch that fails, times out or runs out of
budget reports that, and the other branches still answer. When the supervisor or
``respond`` cannot take a step, the turn stops with ``BudgetExceeded``. Branch nodes
have no retry policy, so a tool runs at most once per turn (the knowledge answerer
keeps its own bounded provider fallback and corrective retrieval).

Run-scoped dependencies travel in ``TurnContext`` (LangGraph's runtime context),
never in the state: it is not checkpointed, so the session token and the budget
never reach a checkpoint.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypedDict, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from app.llm.budget import WorkflowBudget
from app.llm.errors import BudgetExceeded
from app.observability.history import NULL_RECORDER, Recorder, notify
from app.orchestration.interpret import Interpreter, Route
from app.orchestration.recommend import RecommendationData, WeatherUse, recommend
from app.orchestration.replies import compose
from app.orchestration.state import (
    BRANCHES,
    MAX_FOCUS_DISHES,
    MAX_REMEMBERED_CHOICES,
    MAX_STORED_MESSAGE_CHARS,
    RESULT_CHANNELS,
    BranchResult,
    ChatMessage,
    Constraints,
    Criteria,
    GraphState,
    Intent,
    Plan,
    RecommendationMemory,
    no_constraints,
)
from app.orchestration.supervisor import (
    Memory,
    guard_unverified_diets,
    plan_from_route,
    session_constraints,
    supervise,
)
from app.orchestration.tools import (
    AvailabilityQuery,
    DishLine,
    DraftData,
    DraftOpInput,
    DraftQuery,
    KitchenSnapshot,
    KnowledgeQuery,
    MenuData,
    MenuQuery,
    OrdersData,
    OrdersQuery,
    ServiceData,
    ServiceQuery,
    Tools,
)
from app.orchestration.weather import WeatherInfo
from app.rag.analysis import QueryAnalyzer
from app.rag.text import clean_text, scrub_private
from app.redaction import describe_exception
from app.service_hours import ClockData, clock_summary
from app.sessions import SessionError

logger = logging.getLogger(__name__)

StepStatus = Literal["completed", "failed"]
# Workflow time a branch leaves unused, so the reply can still be composed.
RESPOND_RESERVE_SECONDS = 0.25


StepKind = Literal["node", "tool", "model"]


class Step(TypedDict):
    name: str
    kind: StepKind
    status: StepStatus
    duration_ms: int
    detail: str  # never customer text


@dataclass
class Trace:
    """What actually ran in one turn, recorded by the nodes as it happens.

    ``steps`` is the turn's own record (``TurnResult.steps``, the response's
    ``execution``). Each step is also told to ``recorder``, the turn's run in the
    workflow history, when it starts (``begin``) and when it ends (``add``), with the
    same measured duration. The recorder gets only code-written details and codes.
    Whatever it does, it never changes the turn: its failures are swallowed.
    """

    timer: Callable[[], float] = time.perf_counter
    steps: list[Step] = field(default_factory=list)
    recorder: Recorder = NULL_RECORDER
    # Steps begun and not ended yet, by (name, kind): their start times.
    _open: dict[tuple[str, str], float] = field(default_factory=dict, repr=False)

    def start(self) -> float:
        return self.timer()

    def begin(self, name: str, kind: StepKind) -> float:
        """Start a step: the history shows it running from now. Returns its start time."""
        started = self.timer()
        self._open[(name, kind)] = started
        self._tell(self.recorder.step_started, name, kind)
        return started

    def add(
        self,
        name: str,
        kind: StepKind,
        status: StepStatus,
        started: float,
        detail: str = "",
        *,
        error: str | None = None,
    ) -> None:
        """End a step. ``error`` is the failure's code when ``detail`` is not one."""
        duration = max(0, round((self.timer() - started) * 1000))
        self.steps.append(
            Step(name=name, kind=kind, status=status, duration_ms=duration, detail=detail)
        )
        self._open.pop((name, kind), None)
        self._tell(self.recorder.step_completed, name, kind, status, duration, detail, error=error)

    def skip(self, name: str, kind: StepKind, started: float, detail: str) -> None:
        """End a begun step that did no work. Only the history sees it: it is not a step
        of the turn (no provider call was sent, say)."""
        duration = max(0, round((self.timer() - started) * 1000))
        self._open.pop((name, kind), None)
        self._tell(self.recorder.step_completed, name, kind, "skipped", duration, detail)

    def abandon(self, error: str) -> None:
        """The run stopped (timeout, cancellation, an error): every step still running
        ends as failed with ``error``, at the time it was stopped. History only."""
        now = self.timer()
        # The latest first: a model or tool step ends before the node that runs it.
        for (name, kind), started in reversed(list(self._open.items())):
            duration = max(0, round((now - started) * 1000))
            self._tell(
                self.recorder.step_completed,
                name,
                kind,
                "failed",
                duration,
                "stopped",
                error=error,
            )
        self._open.clear()

    _tell = staticmethod(notify)


@dataclass(frozen=True, slots=True)
class TurnContext:
    """Run-scoped and never checkpointed. ``token`` is the caller's session cookie value."""

    token: str
    budget: WorkflowBudget
    trace: Trace
    # Draft changes and service requests of this turn are recorded under this key, so
    # a repeated request never applies twice.
    request_key: str = ""
    # Why the model may not be used this turn (the session's or the day's AI limit).
    ai_unavailable: str | None = None
    guest_count: int = 1


def _stored(text: str) -> str:
    """Customer text as remembered: private data (emails, UPI IDs, numbers) removed."""
    return scrub_private(clean_text(text))[:MAX_STORED_MESSAGE_CHARS]


def _customer_message(state: GraphState, intent: str) -> ChatMessage:
    turn = state["turn"]
    if turn["text"] is not None:
        return ChatMessage(role="customer", text=_stored(turn["text"]), intent=intent)
    action = turn["action"] or {}
    return ChatMessage(role="customer", text=f"[{action.get('type', 'action')}]", intent=intent)


def _take_step(context: TurnContext, name: str) -> float:
    started = context.trace.begin(name, "node")
    try:
        context.budget.take_step()
    except BudgetExceeded as exc:
        context.trace.add(name, "node", "failed", started, f"budget: {exc.limit}")
        raise
    return started


async def _branch[Q](
    name: str,
    context: TurnContext,
    make_query: Callable[[], Q],
    call: Callable[[Q], Awaitable[Mapping[str, object]]],
    describe: Callable[[Mapping[str, object]], str] | None = None,
) -> BranchResult:
    started = context.trace.begin(name, "node")
    try:
        context.budget.take_step()
        query = make_query()
        # A tool stops early enough for ``respond`` to answer with what the others found.
        context.budget.check_deadline(RESPOND_RESERVE_SECONDS)
        context.budget.take_tool_calls(1)
    except BudgetExceeded as exc:
        context.trace.add(name, "node", "failed", started, f"budget: {exc.limit}")
        return BranchResult(status="failed", error=f"budget_{exc.limit}", data=None)
    except ValidationError:
        context.trace.add(name, "node", "failed", started, "invalid tool input")
        return BranchResult(status="failed", error="invalid_input", data=None)

    tool_started = context.trace.begin(name, "tool")
    error: str
    try:
        async with asyncio.timeout(context.budget.remaining_seconds() - RESPOND_RESERVE_SECONDS):
            data = await call(query)
    except SessionError:
        raise  # the session ended during the turn: the caller must start a new one
    except BudgetExceeded as exc:
        error = f"budget_{exc.limit}"
    except TimeoutError:
        error = "timeout"
    except Exception as exc:
        logger.warning("Tool %s failed: %s", name, describe_exception(exc))
        error = "tool_error"
    else:
        detail = describe(data) if describe is not None else ""
        context.trace.add(name, "tool", "completed", tool_started, detail)
        context.trace.add(name, "node", "completed", started)
        return BranchResult(status="completed", error=None, data=dict(data))
    context.trace.add(name, "tool", "failed", tool_started, error)
    context.trace.add(name, "node", "failed", started, error)
    return BranchResult(status="failed", error=error, data=None)


# Branches whose answers depend on the service running now: they get the turn's clock.
CLOCK_BRANCHES = frozenset({"availability", "menu", "kitchen", "draft", "orders"})


def needs_clock(plan: Plan) -> bool:
    """Whether the turn is order-related, so the clock is read for it."""
    return bool(
        CLOCK_BRANCHES & set(plan["branches"])
        or plan["recommendation"] is not None
        or plan.get("hours")
        or set(plan["deferred"]) & {"order", "order_change"}
        or plan["needs_model"]
    )


def _clock_at(state: GraphState) -> datetime | None:
    """The instant of this turn's clock reading (server data in the state), or None."""
    clock = state.get("clock")
    if clock and clock["status"] == "completed" and clock["data"]:
        return datetime.fromisoformat(str(clock["data"]["instant"]))
    return None


def _clock_data(state: GraphState) -> ClockData | None:
    clock = state.get("clock")
    if clock and clock["status"] == "completed" and clock["data"]:
        return cast(ClockData, clock["data"])
    return None


async def _read_clock(tools: "Tools", context: "TurnContext") -> BranchResult:
    """The ``clock`` tool: a local read of the server's clock, recorded as a tool step.
    It spends no tool call of the budget (no I/O), so it never crowds out a branch."""
    started = context.trace.begin("clock", "tool")
    try:
        data = await tools.clock(context.budget)
    except SessionError:
        raise
    except Exception as exc:
        logger.warning("Clock tool failed: %s", describe_exception(exc))
        context.trace.add("clock", "tool", "failed", started, "tool_error", error="tool_error")
        return BranchResult(status="failed", error="tool_error", data=None)
    context.trace.add("clock", "tool", "completed", started, clock_summary(data))
    return BranchResult(status="completed", error=None, data=dict(data))


def _plan(state: GraphState) -> Plan:
    plan = state["plan"]
    if plan is None:
        raise RuntimeError("the supervisor has not planned this turn")
    return plan


def _focus(state: GraphState, plan: Plan) -> list[str] | None:
    """The dishes this turn's answer was about, for the next follow-up; None keeps the old."""
    recommendation = state.get("recommendation")
    if recommendation and recommendation["status"] == "completed" and recommendation["data"]:
        choices = cast(RecommendationData, recommendation["data"])["choices"]
        dishes = [line["food_id"] for choice in choices for line in choice["lines"]]
        if dishes:
            return list(dict.fromkeys(dishes))[:MAX_FOCUS_DISHES]
    if plan["subject"]:
        return plan["subject"][:MAX_FOCUS_DISHES]
    for channel in ("availability", "menu"):
        result = state.get(channel)  # type: ignore[misc]
        if result and result["status"] == "completed" and result["data"]:
            dishes = [dish["food_id"] for dish in result["data"]["dishes"]]  # type: ignore[index]
            if 0 < len(dishes) <= MAX_FOCUS_DISHES:
                return dishes
    return None


def build_graph(
    tools: Tools,
    analyzer: QueryAnalyzer,
    *,
    checkpointer: BaseCheckpointSaver | None,
    interpreter: Interpreter | None = None,
) -> CompiledStateGraph:
    corpus = analyzer.corpus

    async def supervisor(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        started = _take_step(runtime.context, "supervisor")
        memory = Memory(
            constraints=session_constraints(state.get("constraints"), state["stored_constraints"]),
            cart=tuple(state.get("cart") or ()),
            focus=tuple(state.get("focus") or ()),
            recommendation=state.get("recommendation_memory"),
        )
        plan, constraints = supervise(state["turn"], memory, analyzer)
        # Diets the guest stated (this turn or earlier) rule out suggestions on every path.
        plan = guard_unverified_diets(plan, constraints)
        targets = ", ".join(plan["branches"]) or "respond"
        if plan["recommendation"] is not None:
            targets += " -> recommend"
        detail = f"{plan['source']}: {plan['intent']} -> {targets}"
        runtime.context.trace.add("supervisor", "node", "completed", started, detail)
        update: dict[str, object] = {"plan": plan, "constraints": constraints}
        if needs_clock(plan):
            # Read once the plan is known, before any branch starts: they all use it.
            update["clock"] = await _read_clock(tools, runtime.context)
        return update

    def route(state: GraphState) -> list[str]:
        plan = _plan(state)
        if plan["needs_model"] and interpreter is not None:
            return ["interpret"]
        return plan["branches"] or ["respond"]

    async def interpret(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context
        started = _take_step(context, "interpret")
        plan = _plan(state)
        text = state["turn"]["text"] or ""
        if context.ai_unavailable is not None:
            route_choice = Route(
                tool=None, arguments=None, failure=f"limit:{context.ai_unavailable}"
            )
        elif interpreter is None or not interpreter.available():
            route_choice = Route(tool=None, arguments=None, failure="ai_unavailable:not_ready")
        else:
            calls_before = context.budget.provider_calls
            model_started = context.trace.begin("interpret", "model")
            route_choice = await interpreter.interpret(text, state["messages"], context.budget)
            if context.budget.provider_calls > calls_before:
                status: StepStatus = "completed" if route_choice.tool else "failed"
                detail = f"{route_choice.provider} {route_choice.model}".strip()
                if route_choice.failure:
                    detail = f"{detail}: {route_choice.failure}".strip(": ")
                context.trace.add(
                    "interpret", "model", status, model_started, detail, error=route_choice.failure
                )
            else:
                context.trace.skip("interpret", "model", model_started, "no call sent")
        memory = Memory(
            constraints=state.get("constraints") or no_constraints(),
            cart=tuple(state.get("cart") or ()),
            focus=tuple(state.get("focus") or ()),
            recommendation=state.get("recommendation_memory"),
        )
        new_plan = guard_unverified_diets(
            plan_from_route(route_choice, text, memory, analyzer, plan), memory.constraints
        )
        # A model's choice never changes state: no draft change or service request runs.
        new_plan["draft_ops"], new_plan["services"] = [], []
        new_plan["branches"] = [b for b in new_plan["branches"] if b not in ("draft", "service")]
        if route_choice.tool:
            detail = f"model: {route_choice.tool} -> {', '.join(new_plan['branches']) or 'respond'}"
            context.trace.add("interpret", "node", "completed", started, detail)
        else:
            detail = f"no tool choice ({route_choice.failure}): clarification"
            context.trace.add(
                "interpret", "node", "failed", started, detail, error=route_choice.failure
            )
        return {"plan": new_plan}

    def after_interpret(state: GraphState) -> list[str]:
        return _plan(state)["branches"] or ["respond"]

    def after_weather(state: GraphState) -> str:
        return "recommend" if _plan(state)["recommendation"] is not None else "respond"

    async def availability(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context
        lines = _plan(state)["dish_lines"]
        constraints = state.get("constraints") or no_constraints()

        def query() -> AvailabilityQuery:
            return AvailabilityQuery(
                items=[DishLine(**line) for line in lines],
                at=_clock_at(state),
                food_type=constraints["food_type"],
                avoid_allergens=list(constraints["allergies"]),
            )

        async def call(query: AvailabilityQuery) -> Mapping[str, object]:
            return await tools.availability(context.token, query, context.budget)

        return {"availability": await _branch("availability", context, query, call)}

    async def menu(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context
        menu_filter = _plan(state)["menu"]
        # The session's allergies (this turn's and remembered ones) filter every listing,
        # whichever path planned it: rules, a button or the model's choice.
        allergies = (state.get("constraints") or no_constraints())["allergies"]

        def query() -> MenuQuery:
            return MenuQuery(
                **(menu_filter or {}), avoid_allergens=list(allergies), at=_clock_at(state)
            )

        async def call(query: MenuQuery) -> Mapping[str, object]:
            return await tools.menu(context.token, query, context.budget)

        return {"menu": await _branch("menu", context, query, call)}

    async def knowledge(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context
        question = _plan(state)["question"]

        def query() -> KnowledgeQuery:
            return KnowledgeQuery(question=question or "")

        async def call(query: KnowledgeQuery) -> Mapping[str, object]:
            data = dict(await tools.knowledge(query, context.budget))
            # The measured retrieval goes to the history only, never into the state.
            retrieval = data.pop("retrieval", None)
            if isinstance(retrieval, Mapping):
                notify(context.trace.recorder.retrieval, retrieval)
            return data

        return {"knowledge": await _branch("knowledge", context, query, call)}

    async def weather(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context

        async def call(_query: None) -> Mapping[str, object]:
            return await tools.weather(context.budget)

        return {"weather": await _branch("weather", context, lambda: None, call, _weather_detail)}

    async def kitchen(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context

        at = _clock_at(state)

        async def call(_query: None) -> Mapping[str, object]:
            return await tools.kitchen(context.token, context.budget, at)

        def detail(data: Mapping[str, object]) -> str:
            return f"{len(cast(KitchenSnapshot, data)['dishes'])} dishes of this session"

        return {"kitchen": await _branch("kitchen", context, lambda: None, call, detail)}

    async def draft(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context
        ops = _plan(state)["draft_ops"]
        refusal = _plan(state).get("stale_selection")

        def query() -> DraftQuery:
            return DraftQuery(
                ops=[DraftOpInput(**op) for op in ops],
                refuse_unless_replayed=refusal,
                at=_clock_at(state),
            )

        async def call(query: DraftQuery) -> Mapping[str, object]:
            return await tools.draft(context.token, query, context.request_key, context.budget)

        def detail(data: Mapping[str, object]) -> str:
            result = cast(DraftData, data)
            if result["rejected"]:
                return f"refused: {result['rejected']}"
            return (
                "replayed (no change)" if result["replayed"] else f"revision {result['revision']}"
            )

        return {"draft": await _branch("draft", context, query, call, detail)}

    async def service(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context
        kinds = _plan(state)["services"]

        def query() -> ServiceQuery:
            return ServiceQuery(services=list(kinds))

        async def call(query: ServiceQuery) -> Mapping[str, object]:
            return await tools.service(context.token, query, context.request_key, context.budget)

        def detail(data: Mapping[str, object]) -> str:
            result = cast(ServiceData, data)
            if result["problem"]:
                return f"refused: {result['problem']}"
            return f"{len(result['records'])} simulated request(s)"

        return {"service": await _branch("service", context, query, call, detail)}

    async def orders(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        # Reads only. Nothing in the chat confirms, resumes or changes an order review.
        context = runtime.context
        order_id = _plan(state)["order_id"]

        def query() -> OrdersQuery:
            return OrdersQuery(order_id=order_id)

        async def call(query: OrdersQuery) -> Mapping[str, object]:
            return await tools.orders(context.token, query, context.budget)

        def detail(data: Mapping[str, object]) -> str:
            result = cast(OrdersData, data)
            review = " and an open review" if result["review"] else ""
            return f"{len(result['orders'])} order(s){review} of this session"

        return {"orders": await _branch("orders", context, query, call, detail)}

    async def recommend_node(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        context = runtime.context
        started = context.trace.begin("recommend", "node")
        plan = _plan(state)
        criteria = plan["recommendation"]
        assert criteria is not None
        try:
            context.budget.take_step()
            context.budget.check_deadline(RESPOND_RESERVE_SECONDS)
        except BudgetExceeded as exc:
            context.trace.add("recommend", "node", "failed", started, f"budget: {exc.limit}")
            return {"recommendation": _failed(f"budget_{exc.limit}")}
        snapshot = state.get("kitchen")
        if snapshot is None or snapshot["status"] != "completed" or snapshot["data"] is None:
            context.trace.add(
                "recommend", "node", "failed", started, "kitchen unavailable",
                error="kitchen_unavailable",
            )  # fmt: skip
            return {"recommendation": _failed("kitchen_unavailable")}
        weather_use = _weather_use(criteria, state.get("weather"))
        constraints = state.get("constraints") or no_constraints()
        data = recommend(
            cast(KitchenSnapshot, snapshot["data"])["dishes"],
            criteria,
            constraints["allergies"],
            weather_use,
        )
        detail = f"{len(data['choices'])} choices from {data['considered']} dishes"
        if weather_use is not None:
            detail += f"; weather {weather_use['condition']} ({weather_use['source']})"
        context.trace.add("recommend", "node", "completed", started, detail)
        result = BranchResult(status="completed", error=None, data=dict(data))
        return {"recommendation": result}

    async def respond(state: GraphState, runtime: Runtime[TurnContext]) -> dict[str, object]:
        started = _take_step(runtime.context, "respond")
        plan = _plan(state)
        constraints = state.get("constraints") or no_constraints()
        results = {channel: state.get(channel) for channel in RESULT_CHANNELS}
        plan, future = _for_meal(plan, results, _clock_data(state))
        reply = compose(
            plan,
            results,  # type: ignore[arg-type]
            constraints,
            corpus,
            guest_count=runtime.context.guest_count,
            clock=_clock_data(state),
        )
        messages = [
            _customer_message(state, plan["intent"]),
            ChatMessage(
                role="assistant",
                text=reply["text"][:MAX_STORED_MESSAGE_CHARS],
                intent=plan["intent"],
            ),
        ]
        runtime.context.trace.add("respond", "node", "completed", started, reply["status"])
        update: dict[str, object] = {"reply": reply, "messages": messages}
        draft_result = state.get("draft")
        if draft_result and draft_result["status"] == "completed" and draft_result["data"]:
            dishes = [line["food_id"] for line in cast(DraftData, draft_result["data"])["lines"]]
            touched = [op["food_id"] for op in plan["draft_ops"] if op["food_id"] in dishes]
            if touched:
                update["focus"] = list(dict.fromkeys(touched))[:MAX_FOCUS_DISHES]
        if (focus := _focus(state, plan)) is not None:
            update["focus"] = focus
        recommendation = state.get("recommendation")
        if future:
            # Dishes of the menu served now were never offered for a later meal: nothing
            # can be selected from this turn, and nothing is remembered as a suggestion.
            update["recommendation"] = _failed("future_meal")
            recommendation = None
        if recommendation and recommendation["status"] == "completed" and recommendation["data"]:
            data = cast(RecommendationData, recommendation["data"])
            update["recommendation_memory"] = RecommendationMemory(
                id=state["turn_id"],
                criteria=data["criteria"],
                choices=data["choices"][:MAX_REMEMBERED_CHOICES],
                basis=Constraints(**constraints),  # what the choices were filtered with
            )
        snapshot = state.get("kitchen")
        if snapshot is not None:
            # The snapshot was only for this turn: the checkpoint keeps its outcome, not the data.
            update["kitchen"] = BranchResult(
                status=snapshot["status"], error=snapshot["error"], data=None
            )
        return update

    builder = StateGraph(GraphState, context_schema=TurnContext)
    builder.add_node("supervisor", supervisor)
    builder.add_node("availability", availability)
    builder.add_node("menu", menu)
    builder.add_node("knowledge", knowledge)
    builder.add_node("weather", weather)
    builder.add_node("kitchen", kitchen)
    builder.add_node("recommend", recommend_node)
    builder.add_node("interpret", interpret)
    builder.add_node("draft", draft)
    builder.add_node("service", service)
    builder.add_node("orders", orders)
    # Deferred: runs once, after every branch, however many steps each one takes.
    builder.add_node("respond", respond, defer=True)
    builder.add_edge(START, "supervisor")
    builder.add_conditional_edges("supervisor", route, [*BRANCHES, "interpret", "respond"])
    builder.add_conditional_edges("interpret", after_interpret, [*BRANCHES, "respond"])
    for branch in ("availability", "menu", "knowledge", "draft", "service", "orders"):
        builder.add_edge(branch, "respond")
    builder.add_conditional_edges("weather", after_weather, ["recommend", "respond"])
    builder.add_edge("kitchen", "recommend")
    builder.add_edge("recommend", "respond")
    builder.add_edge("respond", END)
    return builder.compile(checkpointer=checkpointer, name="baratie_turn")


def _for_meal(
    plan: Plan, results: dict[str, BranchResult | None], clock: ClockData | None
) -> tuple[Plan, bool]:
    """A suggestion for a named meal. Served now: the suggestions answer it and the meal's
    listing is dropped. Later (or while closed): the suggestions are dropped, because they
    come from the menu served now, and the meal's own menu is listed instead, introduced
    by when it starts. Returns the plan to reply with and whether the meal is later."""
    meal = plan.get("meal_period")
    if not meal or plan["recommendation"] is None:
        return plan, False
    shown = Plan(**plan)  # type: ignore[typeddict-item]
    listing = results.get("menu")
    data = (
        cast(MenuData, listing["data"])
        if listing and listing["status"] == "completed" and listing["data"]
        else None
    )
    # Served now: the meal's service is running, every dish of its menu is served now (a
    # "dinner" asked overnight: the overnight service serves the night menu), or the
    # schedule has no such service (all day).
    served_now = clock is not None and clock["period"] == meal
    if data is not None and (data.get("period_available_now") or data.get("period_unknown")):
        served_now = True
    if served_now:
        shown["branches"] = [branch for branch in plan["branches"] if branch != "menu"]
        shown["menu"] = None
        results["menu"] = None
        return shown, False
    shown["recommendation"] = None
    shown["branches"] = [b for b in plan["branches"] if b not in ("kitchen", "weather")]
    shown["intents"] = [Intent.MENU_QUERY.value]
    shown["intent"] = Intent.MENU_QUERY.value
    shown["suggested"] = []
    results["recommendation"] = None
    starts = data.get("period_starts") if data is not None else None
    now = (
        f"the {str(clock['period_label']).lower()} menu"
        if clock is not None and clock["ordering_open"]
        else "a menu being served"
    )
    when = f" starts at {starts}" if starts else " is served later"
    shown["future_meal"] = (
        f"I suggest dishes only from {now}, and the {meal} menu{when}, so I haven't "
        "picked any for it. Here is what it has; you can order these once it starts."
    )
    return shown, True


def _weather_detail(data: Mapping[str, object]) -> str:
    """Which weather was used, and whether a request was sent for it."""
    info = cast(WeatherInfo, data)
    if info["source"] == "live":
        return "live (cached, no request)" if info["cached"] else "live (Open-Meteo request)"
    if info["source"] == "fallback":
        return f"fallback ({info['fallback_reason']})"
    return "scripted (no request)"


def _failed(error: str) -> BranchResult:
    return BranchResult(status="failed", error=error, data=None)


def _weather_use(criteria: Criteria, result: BranchResult | None) -> WeatherUse | None:
    if criteria["weather"] is not None:
        return WeatherUse(condition=criteria["weather"], source="request", label="as you asked")
    if criteria["use_current_weather"] and result and result["status"] == "completed":
        info = cast(WeatherInfo, result["data"])
        return WeatherUse(condition=info["condition"], source=info["source"], label=info["label"])
    return None
