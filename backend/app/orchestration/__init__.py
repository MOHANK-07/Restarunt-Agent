"""LangGraph orchestration of one customer turn, behind ``POST /api/assistant/message``.

- ``state``: typed graph state, intents, reducers, and the validated ``TurnRequest``.
- ``supervisor``: deterministic intent routing, explicit-action bypass, follow-ups,
  stated constraints and preferences.
- ``criteria``: structured recommendation constraints (budget, time, diet, spice, courses).
- ``requests``: explicit draft changes and service requests in messages, negations excluded.
- ``interpret``: bounded model-assisted routing by one validated tool choice.
- ``tools``: typed tool inputs; session-scoped kitchen, menu, weather and read-only
  order status; cited answers.
- ``recommend``: ranked, kitchen-validated dishes and combinations (pure).
- ``weather``: scripted, live (Open-Meteo) or labelled fallback weather for the restaurant.
- ``graph``: the compiled state graph with parallel branches and per-node budgets.
- ``replies``: combines branch results into the reply, without a model call.
- ``memory``: bounded LangGraph checkpoints as short-term memory, one thread per session.
- ``preferences``: stated constraints stored with the session in SQLite.
- ``service``: ``Orchestrator.handle``, built at startup into ``app.state.orchestrator``.
"""

from app.orchestration.memory import TurnInProgress
from app.orchestration.service import MemoryView, Orchestrator, TurnResult, build_orchestrator
from app.orchestration.state import Intent, TurnRequest

__all__ = [
    "Intent",
    "MemoryView",
    "Orchestrator",
    "TurnInProgress",
    "TurnRequest",
    "TurnResult",
    "build_orchestrator",
]
