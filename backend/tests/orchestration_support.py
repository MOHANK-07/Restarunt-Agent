"""Shared helpers for the orchestration tests: orchestrators, synthetic tools and mock weather.

Nothing here reaches a network: the model router talks to ``FakeProviders``, live
weather to ``FakeWeather`` (an ``httpx2.MockTransport``), and ``conftest`` blocks
real sockets as well.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx2
from langsmith.utils import tracing_is_enabled

from app.llm import WorkflowBudget, WorkflowLimits
from app.orchestration import Orchestrator, TurnResult
from app.orchestration.recommend import DishSnapshot
from app.orchestration.tools import (
    AvailabilityData,
    AvailabilityQuery,
    KitchenSnapshot,
    KnowledgeData,
    KnowledgeQuery,
    MenuData,
    MenuQuery,
    SessionTools,
    named_in,
)
from app.orchestration.weather import WeatherInfo, WeatherService, scripted
from app.rag.answer import KnowledgeAnswerer
from app.rag.retrieval import KnowledgeRetriever
from app.seed import KITCHEN_SEED, MENU_SEED
from app.service_hours import ALL_DAY_SCHEDULE, ClockData, ServiceHours, clock_data
from app.sessions import SessionService

from .ai_support import FakeProviders, make_router
from .support import FakeClock

MIXED = "Is the masala dosa available and can I pay with UPI?"
OPEN_METEO_HOST = "api.open-meteo.com"

Reply = httpx2.Response | BaseException | Callable[[], Awaitable[httpx2.Response]]


def scripted_weather(scenario: str = "sunny") -> WeatherService:
    return WeatherService(
        mode="scripted",
        scenario=scenario,
        latitude=9.9252,
        longitude=78.1198,
        timeout_seconds=3,
        cache_seconds=600,
    )


class FakeWeather:
    """A mock Open-Meteo endpoint. Replies are queued; every request is recorded."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.replies: list[Reply] = []
        self.transport = httpx2.MockTransport(self._handle)

    def queue(
        self, *replies: httpx2.Response | BaseException | Callable[[], Awaitable[Any]]
    ) -> None:
        self.replies.extend(replies)

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        assert request.url.host == OPEN_METEO_HOST, "request to an unknown host"
        assert self.replies, "unexpected weather request"
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, httpx2.Response):
            return reply
        return await reply()

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=self.transport, trust_env=False)

    def service(self, clock: Callable[[], float] | None = None, **options: Any) -> WeatherService:
        kwargs: dict[str, Any] = {
            "mode": "live",
            "scenario": "sunny",
            "latitude": 9.9252,
            "longitude": 78.1198,
            "timeout_seconds": 3,
            "cache_seconds": 600,
            **options,
        }
        if clock is not None:
            kwargs["clock"] = clock
        return WeatherService(client=self.client(), **kwargs)


def open_meteo(
    code: int = 63, temperature: float = 24.3, precipitation: float = 1.2
) -> httpx2.Response:
    """A reply in Open-Meteo's documented shape for ``current=...``."""
    return httpx2.Response(
        200,
        content=json.dumps(
            {
                "latitude": 9.875,
                "longitude": 78.125,
                "generationtime_ms": 0.05,
                "utc_offset_seconds": 19800,
                "timezone": "Asia/Kolkata",
                "timezone_abbreviation": "GMT+5:30",
                "elevation": 134.0,
                "current_units": {
                    "time": "iso8601",
                    "interval": "seconds",
                    "temperature_2m": "°C",
                    "precipitation": "mm",
                    "weather_code": "wmo code",
                },
                "current": {
                    "time": "2026-12-30T20:15",
                    "interval": 900,
                    "temperature_2m": temperature,
                    "precipitation": precipitation,
                    "weather_code": code,
                },
            }
        ).encode(),
        headers={"content-type": "application/json"},
    )


@dataclass
class World:
    sessions: SessionService
    orchestrator: Orchestrator
    providers: FakeProviders
    clock: FakeClock

    def token(self) -> str:
        return self.sessions.create().token


def make_orchestrator(
    sessions: SessionService,
    retriever: KnowledgeRetriever,
    *,
    tools: Any = None,
    providers: FakeProviders | None = None,
    weather: WeatherService | None = None,
    max_threads: int = 5,
) -> Orchestrator:
    answerer = KnowledgeAnswerer(retriever, make_router(providers) if providers else None)
    return Orchestrator(
        sessions,
        tools
        if tools is not None
        else SessionTools(sessions, answerer, weather or scripted_weather()),
        retriever.analyzer,
        limits=WorkflowLimits(),
        max_message_chars=600,
        max_threads=max_threads,
    )


def budget(**limits: Any) -> WorkflowBudget:
    return WorkflowBudget(WorkflowLimits(**limits))


async def say(orchestrator: Orchestrator, token: str, text: str, **limits: Any) -> TurnResult:
    return await orchestrator.handle(token, {"message": text}, budget=budget(**limits))


def run_say(orchestrator: Orchestrator, token: str, text: str, **limits: Any) -> TurnResult:
    return asyncio.run(say(orchestrator, token, text, **limits))


def names(result: TurnResult, kind: str = "node") -> list[str]:
    return [step["name"] for step in result.steps if step["kind"] == kind]


# --- Synthetic tools ----------------------------------------------------------------------

KNOWLEDGE = KnowledgeData(
    status="answered",
    generation="quoted",
    text="You pay at the table by cash, card or UPI.",
    references="Sources: Restaurant policies · Paying the bill",
    citations=[{"id": "policies#paying", "label": "Restaurant policies · Paying the bill"}],
    safety_notice=False,
    provider=None,
    model=None,
)


def seed_snapshot() -> list[DishSnapshot]:
    """The kitchen tool's result for a new session, built from the seed data alone."""
    stock = {row.menu_item_id: row for row in KITCHEN_SEED}
    dishes = []
    for position, item in enumerate(MENU_SEED):
        allergens, ingredients = named_in(item.name, item.description, item.tags)
        row = stock[item.id]
        dishes.append(
            DishSnapshot(
                food_id=item.id,
                name=item.name,
                thumbnail=item.thumbnail,
                category=item.category,
                food_type=item.food_type,
                tags=list(item.tags),
                spice_level=item.spice_level,
                price_paise=item.price_paise,
                position=position,
                serving_unit=item.serving_unit,
                pieces_per_serving=item.pieces_per_serving,
                piece_name=list(item.piece_name),
                is_best_seller=item.is_best_seller,
                on_menu=item.is_available,
                availability=row.availability,
                ready_pieces=row.ready,
                makeable_pieces=row.makeable,
                batch_pieces=row.batch_pieces,
                batch_minutes=row.batch_minutes,
                min_prep_minutes=row.min_prep_minutes,
                queue_delay_minutes=row.queue_delay_minutes,
                allergens=allergens,
                ingredients=ingredients,
            )
        )
    return dishes


class FakeTools:
    """Records each call with its start and end time on the event loop clock."""

    def __init__(self, weather: WeatherInfo | None = None) -> None:
        self.hours = ServiceHours(ALL_DAY_SCHEDULE, clock=FakeClock())
        self.calls: list[tuple[str, float, float]] = []
        self.hooks: dict[str, Callable[[], Any]] = {}
        self.tracing: list[object] = []
        self.weather_info = weather or scripted("rainy")

    @property
    def availability_hook(self) -> Callable[[], Any] | None:
        return self.hooks.get("availability")

    @availability_hook.setter
    def availability_hook(self, hook: Callable[[], Any]) -> None:
        self.hooks["availability"] = hook

    @property
    def knowledge_hook(self) -> Callable[[], Any] | None:
        return self.hooks.get("knowledge")

    @knowledge_hook.setter
    def knowledge_hook(self, hook: Callable[[], Any]) -> None:
        self.hooks["knowledge"] = hook

    async def _run(self, name: str) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        self.tracing.append(tracing_is_enabled())
        if (hook := self.hooks.get(name)) is not None:
            await hook()
        self.calls.append((name, started, loop.time()))

    async def availability(
        self, token: str, query: AvailabilityQuery, budget: WorkflowBudget
    ) -> AvailabilityData:
        await self._run("availability")
        return AvailabilityData(
            simulated=True,
            dishes=[
                {
                    "food_id": item.food_id,
                    "name": item.food_id,
                    "servings": item.servings,
                    "status": "sold_out",
                    "max_servings": 0,
                    "ready_servings": 0,
                    "minutes": None,
                }
                for item in query.items
            ],
        )

    async def menu(self, token: str, query: MenuQuery, budget: WorkflowBudget) -> MenuData:
        await self._run("menu")
        return MenuData(dishes=[], total=0, filters={})

    async def knowledge(self, query: KnowledgeQuery, budget: WorkflowBudget) -> KnowledgeData:
        await self._run("knowledge")
        return KNOWLEDGE

    async def kitchen(
        self, token: str, budget: WorkflowBudget, at: datetime | None = None
    ) -> KitchenSnapshot:
        await self._run("kitchen")
        return KitchenSnapshot(simulated=True, dishes=seed_snapshot())

    async def clock(self, budget: WorkflowBudget) -> ClockData:
        # A local read: not recorded as a tool call of the fake, like the real one.
        return clock_data(self.hours.now())

    async def weather(self, budget: WorkflowBudget) -> WeatherInfo:
        await self._run("weather")
        return self.weather_info
