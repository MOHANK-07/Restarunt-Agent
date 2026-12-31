"""``Orchestrator.handle``: one validated turn through the graph on the caller's own session.

``POST /api/assistant/message`` (``app.api.assistant``) admits a customer message with
``UsageGuard.admit`` and passes the admission's budget here; explicit app actions
(buttons) never call a model and run on a budget of their own.

For each turn ``handle``:

1. Validates the request (``TurnRequest``). A customer message must come with a
   ``WorkflowBudget`` (from the usage guard), so no message can reach a provider
   outside the daily cap; an action gets a fresh budget from the settings.
2. Resolves the caller's session from the token and reads the constraints
   stored with it (``PreferenceStore.load``), which also counts as activity.
   Without an active session nothing runs.
3. Takes the session's lock (``TurnInProgress`` if a turn is already running)
   and runs the compiled graph on the session's thread with the session token,
   budget and trace in the run context, a recursion limit, the budget's time
   limit, ``durability="exit"`` and LangSmith's automatic tracing switched off for the
   run (it would send the graph state: messages, model output). Only the history's
   sanitized record of the run can be exported, when ``app.observability.tracing`` is on.
4. Stores the session's constraints in SQLite if the turn changed them, prunes
   the thread to its latest checkpoint and returns a ``TurnResult``.

With a workflow history (``app.observability``), every turn that gets past steps 1
to 3 is recorded as one ``assistant_turn`` run of the caller's session while it
runs: each node, tool and model step as it starts and ends (``Trace``), each
provider call as it ends (``WorkflowBudget.observer``), the knowledge tool's
retrieval, then the outcome. A turn that times out, is cancelled or fails ends its
run as ``failed`` with a code, and steps still running end with it. A repeated
message answered from its stored result is a run of its own (``record_replay``):
no step, no provider call, linked to the run it repeats. Recording never changes
what a turn does or returns.

A turn that runs out of steps or time returns ``status="failed"`` and a fixed
apology. Its conversation history is left as it was; constraints the guest
stated in it (an allergy) are kept and stored, because they are true whether or
not the turn finished.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langgraph.errors import GraphRecursionError
from langsmith.run_helpers import tracing_context
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.drafts import DraftService
from app.llm.budget import WorkflowBudget, WorkflowLimits
from app.llm.errors import BudgetExceeded
from app.llm.router import LLMRouter
from app.observability.history import (
    NULL_RECORDER,
    Recorder,
    WorkflowHistory,
    notify,
    run_status_of_turn,
)
from app.orchestration.graph import Step, Trace, TurnContext, build_graph
from app.orchestration.interpret import Interpreter
from app.orchestration.memory import BoundedInMemorySaver, SessionMemory
from app.orchestration.preferences import PreferenceStore, SessionFacts
from app.orchestration.replies import failure_reply
from app.orchestration.state import (
    RESULT_CHANNELS,
    BranchResult,
    CartLine,
    ChatMessage,
    Constraints,
    Plan,
    RecommendationMemory,
    Reply,
    SuggestedAction,
    TurnRequest,
    TurnStatus,
    no_constraints,
    turn_input,
)
from app.orchestration.supervisor import session_constraints
from app.orchestration.tools import SessionTools, Tools
from app.orchestration.weather import WeatherService
from app.rag.analysis import QueryAnalyzer
from app.rag.service import KnowledgeServices
from app.service_hours import ServiceHours
from app.sessions import SessionError, SessionService
from app.table_service import TableService

if TYPE_CHECKING:  # app.ordering imports app.orchestration.memory
    from app.ordering import OrderWorkflow

logger = logging.getLogger(__name__)

# Supersteps per turn: supervisor, interpret, branches, recommend, respond. The graph has no
# cycle today; the limit stops any future loop long before the step budget would.
RECURSION_LIMIT = 8
# The whole run is cancelled this long after the workflow deadline; branches stop
# before it (``RESPOND_RESERVE_SECONDS``), so this only catches a stuck node.
DEADLINE_GRACE_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class MemoryView:
    """What the session's short-term memory holds now."""

    messages: tuple[ChatMessage, ...]
    constraints: Constraints  # with the allergies stored for the session in SQLite
    cart: tuple[CartLine, ...]
    focus: tuple[str, ...]
    recommendation: RecommendationMemory | None


@dataclass(frozen=True, slots=True)
class TurnResult:
    turn_id: str
    status: TurnStatus
    intent: str
    intents: tuple[str, ...]
    route: str  # "action" (button), "rules" (deterministic) or "model" (validated tool choice)
    reply: str
    citations: tuple[dict[str, object], ...]
    operations: dict[str, str]
    suggested: tuple[SuggestedAction, ...]  # actions the guest may confirm; nothing ran
    # The branches that were planned, and ``recommendation`` when one was made. Its
    # ``choices`` are what a later draft order review starts from.
    results: dict[str, BranchResult | None]
    steps: tuple[Step, ...]
    provider_calls: int
    elapsed_ms: int
    error: str | None = None  # stable code when status is "failed"
    recommendation_id: str | None = None  # select a choice with it and the choice ID
    ai_unavailable: str | None = None  # why the model could not be used this turn
    # The server clock reading this turn used (app.service_hours.ClockData), when it read one.
    service: dict[str, object] | None = None

    def summary(self) -> dict[str, object]:
        """JSON-safe, without customer text, for traces and the workflow view."""
        return {
            "turnId": self.turn_id,
            "status": self.status,
            "intent": self.intent,
            "intents": list(self.intents),
            "route": self.route,
            "operations": dict(self.operations),
            "steps": [dict(step) for step in self.steps],
            "toolCalls": sum(1 for step in self.steps if step["kind"] == "tool"),
            "modelCalls": sum(1 for step in self.steps if step["kind"] == "model"),
            "providerCalls": self.provider_calls,
            "elapsedMs": self.elapsed_ms,
            "error": self.error,
        }


class Orchestrator:
    def __init__(
        self,
        sessions: SessionService,
        tools: Tools,
        analyzer: QueryAnalyzer,
        *,
        limits: WorkflowLimits,
        max_message_chars: int,
        max_threads: int,
        interpreter: Interpreter | None = None,
        history: WorkflowHistory | None = None,
    ) -> None:
        self._sessions = sessions
        self._history = history
        self._preferences = PreferenceStore(sessions)
        self._limits = limits
        self._max_message_chars = max_message_chars
        self.interpreter = interpreter
        self.saver = BoundedInMemorySaver()
        self.memory = SessionMemory(self.saver, max_threads=max_threads)
        self.graph = build_graph(tools, analyzer, checkpointer=self.saver, interpreter=interpreter)

    async def handle(
        self,
        token: str | None,
        request: TurnRequest | Mapping[str, Any],
        *,
        budget: WorkflowBudget | None = None,
        request_key: str | None = None,
        ai_unavailable: str | None = None,
    ) -> TurnResult:
        """Raises ``pydantic.ValidationError`` or ``ValueError`` for an invalid request,
        ``SessionRequired``/``SessionExpired`` without an active session, and
        ``TurnInProgress`` while another turn of the session runs.

        ``request_key`` makes the turn's draft changes and service requests replay-safe
        (one is generated when absent). ``ai_unavailable`` names a limit that rules
        out model calls this turn (from ``UsageGuard``): the turn runs without them.
        """
        turn = request if isinstance(request, TurnRequest) else TurnRequest.model_validate(request)
        if turn.message is not None:
            if len(turn.message) > self._max_message_chars:
                raise ValueError("the message is too long")
            if budget is None:
                raise ValueError("a customer message runs on the budget of UsageGuard.admit")
        facts = await run_in_threadpool(self._preferences.session, token)
        assert token is not None  # session() accepted it
        thread_id = self.memory.thread_id(facts.public_id)
        if thread_id not in self.memory and len(self.memory) >= self.memory.max_threads:
            await self.sweep()  # ended sessions go first, so no active session is evicted
        lock = self.memory.lock(thread_id)
        async with lock:
            return await self._run(
                thread_id,
                token,
                turn,
                budget if budget is not None else WorkflowBudget(self._limits),
                facts,
                request_key or uuid.uuid4().hex,
                ai_unavailable,
            )

    async def record_replay(self, token: str | None, stored: Mapping[str, Any] | None) -> None:
        """Record a repeated message answered with its stored response (``UsageGuard``):
        a run of its own, marked as a replay and linked to the run it repeats. Nothing
        runs for it, so it has no step and no provider call. Never raises."""
        if self._history is None or not stored:
            return
        try:
            view = await run_in_threadpool(self._sessions.peek, token)  # extends nothing
            run = self._history.begin(
                view.public_id, "assistant_turn", trigger="message", turn_id=stored.get("turnId")
            )
            run.describe(
                intent=stored.get("intent"),
                intents=stored.get("intents") or (),
                route=stored.get("route"),
            )
            run.mark_replay()
            status = stored.get("status")
            run.finish(run_status_of_turn(str(status)), outcome=status, error=stored.get("error"))
        except Exception:
            logger.debug("Replayed turn not recorded")

    async def session_memory(self, token: str | None) -> MemoryView:
        """The caller's memory. Counts as session activity, like every session read."""
        public_id, stored = await run_in_threadpool(self._preferences.load, token)
        thread_id = self.memory.thread_id(public_id)
        values: dict[str, Any] = {}
        if thread_id in self.memory:
            values = (await self.graph.aget_state(self._config(thread_id))).values
        return MemoryView(
            messages=tuple(values.get("messages") or ()),
            constraints=session_constraints(values.get("constraints"), stored),
            cart=tuple(values.get("cart") or ()),
            focus=tuple(values.get("focus") or ()),
            recommendation=values.get("recommendation_memory"),
        )

    async def sweep(self) -> int:
        """Delete the memory of sessions that ended (expired or reset). Returns how many."""
        active = await run_in_threadpool(self._sessions.active_public_ids)
        return self.memory.retain(active)

    @staticmethod
    def _config(thread_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}

    async def _run(
        self,
        thread_id: str,
        token: str,
        turn: TurnRequest,
        budget: WorkflowBudget,
        facts: SessionFacts,
        request_key: str,
        ai_unavailable: str | None,
    ) -> TurnResult:
        turn_id = uuid.uuid4().hex
        recorder = self._begin_run(facts.public_id, turn, turn_id)
        trace = Trace(recorder=recorder)
        budget.observer = recorder.provider_call  # every provider call, when it ends
        try:
            result = await self._execute(
                thread_id, token, turn, budget, facts, request_key, ai_unavailable, turn_id, trace
            )
        except asyncio.CancelledError:
            self._end_run(recorder, trace, "cancelled")
            raise
        except SessionError:
            self._end_run(recorder, trace, "session_ended")
            raise
        except Exception:
            self._end_run(recorder, trace, "internal_error")
            raise
        finally:
            budget.observer = None
        if result.error is not None:
            trace.abandon(result.error)  # steps the timeout or the budget cut short
        notify(
            recorder.describe,
            intent=result.intent,
            intents=result.intents,
            route=result.route,
            ai_unavailable=ai_unavailable,
        )
        status = run_status_of_turn(result.status)
        notify(recorder.finish, status, outcome=result.status, error=result.error)
        return result

    def _begin_run(self, public_id: str, turn: TurnRequest, turn_id: str) -> Recorder:
        if self._history is None:
            return NULL_RECORDER
        action = turn.action.type if turn.action is not None else None
        trigger = "message" if action is None else f"action:{action}"
        try:
            return self._history.begin(
                public_id, "assistant_turn", trigger=trigger, turn_id=turn_id
            )
        except Exception:  # never stops the turn
            return NULL_RECORDER

    @staticmethod
    def _end_run(recorder: Recorder, trace: Trace, error: str) -> None:
        trace.abandon(error)
        notify(recorder.finish, "failed", error=error)

    async def _execute(
        self,
        thread_id: str,
        token: str,
        turn: TurnRequest,
        budget: WorkflowBudget,
        facts: SessionFacts,
        request_key: str,
        ai_unavailable: str | None,
        turn_id: str,
        trace: Trace,
    ) -> TurnResult:
        stored = facts.stored
        context = TurnContext(
            token=token,
            budget=budget,
            trace=trace,
            request_key=request_key,
            ai_unavailable=ai_unavailable,
            guest_count=facts.guest_count,
        )
        config = self._config(thread_id)
        started = time.perf_counter()
        values: dict[str, Any] | None = None
        error: str | None = None
        try:
            # Never traced automatically, whatever LANGSMITH_TRACING says (see above).
            with tracing_context(enabled=False):
                async with asyncio.timeout(budget.remaining_seconds() + DEADLINE_GRACE_SECONDS):
                    values = await self.graph.ainvoke(
                        turn_input(turn_id, turn, stored),
                        config,
                        context=context,
                        durability="exit",
                    )
        except SessionError:
            self.memory.forget(thread_id)
            raise
        except BudgetExceeded as exc:
            error = f"budget_{exc.limit}"
        except TimeoutError:
            error = "timeout"
        except GraphRecursionError:
            error = "recursion_limit"
        finally:
            self.memory.compact(thread_id)
        if values is None:
            values = (await self.graph.aget_state(config)).values
        await self._remember(token, values.get("constraints"), stored)
        plan: Plan | None = values.get("plan") if values.get("turn_id") == turn_id else None
        reply: Reply | None = values.get("reply") if error is None else None
        if reply is None:
            reply = failure_reply(plan["branches"] if plan else ())
            error = error or "no_reply"
        branches = plan["branches"] if plan else []
        return TurnResult(
            turn_id=turn_id,
            status=reply["status"],
            intent=plan["intent"] if plan else "",
            intents=tuple(plan["intents"]) if plan else (),
            route=plan["source"] if plan else "",
            reply=reply["text"],
            citations=tuple(reply["citations"]),
            operations=dict(reply["operations"]),
            suggested=tuple(reply.get("suggested") or ()),
            results={
                channel: values.get(channel)
                for channel in RESULT_CHANNELS
                if channel in branches
                or (channel == "recommendation" and plan and plan["recommendation"] is not None)
            },
            steps=tuple(trace.steps),
            provider_calls=budget.provider_calls,
            elapsed_ms=round((time.perf_counter() - started) * 1000),
            error=error,
            recommendation_id=turn_id
            if plan and plan["recommendation"] is not None and error is None
            else None,
            ai_unavailable=ai_unavailable,
            service=_clock_of(values, turn_id),
        )

    async def _remember(
        self, token: str, constraints: Constraints | None, stored: Constraints | None
    ) -> None:
        """Store the session's constraints in SQLite when the turn changed them."""
        if constraints is None:
            return
        merged = session_constraints(constraints, stored)
        if merged != (stored or no_constraints()):
            await run_in_threadpool(self._preferences.save, token, merged)


def _clock_of(values: dict[str, Any], turn_id: str) -> dict[str, object] | None:
    clock = values.get("clock") if values.get("turn_id") == turn_id else None
    if clock and clock.get("status") == "completed" and clock.get("data"):
        return dict(clock["data"])
    return None


def build_orchestrator(
    settings: Settings,
    sessions: SessionService,
    knowledge: KnowledgeServices,
    weather: WeatherService,
    *,
    router: LLMRouter | None = None,
    drafts: DraftService | None = None,
    table_service: TableService | None = None,
    orders: "OrderWorkflow | None" = None,
    history: WorkflowHistory | None = None,
    hours: ServiceHours | None = None,
) -> Orchestrator:
    return Orchestrator(
        sessions,
        SessionTools(
            sessions,
            knowledge.answerer,
            weather,
            drafts=drafts,
            table_service=table_service,
            orders=orders,
            hours=hours,
        ),
        knowledge.retriever.analyzer,
        limits=WorkflowLimits.from_settings(settings),
        max_message_chars=settings.max_customer_message_length,
        max_threads=settings.max_active_demo_sessions,
        interpreter=Interpreter(router) if router is not None else None,
        history=history,
    )
