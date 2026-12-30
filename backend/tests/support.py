"""Shared test helpers. The probe routes exist only in tests."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Body, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import Field
from sqlalchemy import text

from app.config import Settings
from app.kitchen import DishStock
from app.pricing import Quote, QuoteLine, line_total_paise, servings_to_pieces
from app.schemas import ApiModel
from app.seed import KITCHEN_SEED, MENU_SEED
from app.sessions import SESSION_COOKIE_NAME

SECRET = "sk-test-0123456789abcdef"
START_TIME = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)

SettingsFactory = Callable[..., Settings]


class OutboundNetworkBlocked(RuntimeError):
    """Raised by ``conftest.no_outbound_network`` instead of a network error, so a
    test that would reach the internet fails loudly instead of looking like an outage."""


class FakeClock:
    """A settable UTC clock for session expiry tests."""

    def __init__(self, now: datetime = START_TIME) -> None:
        self._now = now
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self._now

    def advance(self, **delta: float) -> None:
        with self._lock:
            self._now += timedelta(**delta)


def visitor(app: FastAPI, *, base_url: str = "http://testserver") -> TestClient:
    """Another browser with its own cookie jar, on an app whose lifespan already runs."""
    return TestClient(app, base_url=base_url)


def session_token(client: TestClient) -> str:
    token = client.cookies.get(SESSION_COOKIE_NAME)
    assert token, "no session cookie"
    return token


def seed_kitchen() -> dict[str, DishStock]:
    """Every dish with the starting stock a new session gets, without a database."""
    stock = {row.menu_item_id: row for row in KITCHEN_SEED}
    return {
        item.id: DishStock(
            food_id=item.id,
            name=item.name,
            thumbnail=item.thumbnail,
            category=item.category,
            food_type=item.food_type,
            tags=item.tags,
            spice_level=item.spice_level,
            price_paise=item.price_paise,
            position=position,
            pieces_per_serving=item.pieces_per_serving,
            on_menu=item.is_available,
            availability=stock[item.id].availability,
            ready_pieces=stock[item.id].ready,
            makeable_pieces=stock[item.id].makeable,
            batch_pieces=stock[item.id].batch_pieces,
            batch_minutes=stock[item.id].batch_minutes,
            min_prep_minutes=stock[item.id].min_prep_minutes,
            queue_delay_minutes=stock[item.id].queue_delay_minutes,
        )
        for position, item in enumerate(MENU_SEED)
    }


_MENU = {item.id: item for item in MENU_SEED}


def quote_for(kitchen: dict[str, DishStock], servings: dict[str, int]) -> Quote:
    """The quote ``app.pricing.quote_cart`` gives for ``servings``, built from ``kitchen``."""
    lines = tuple(
        QuoteLine(
            food_id=food_id,
            name=kitchen[food_id].name,
            thumbnail=kitchen[food_id].thumbnail,
            food_type=kitchen[food_id].food_type,
            serving_unit=_MENU[food_id].serving_unit,
            pieces_per_serving=kitchen[food_id].pieces_per_serving,
            piece_name=_MENU[food_id].piece_name,
            servings=count,
            pieces=servings_to_pieces(count, kitchen[food_id].pieces_per_serving),
            unit_price_paise=kitchen[food_id].price_paise,
            subtotal_paise=line_total_paise(kitchen[food_id].price_paise, count),
        )
        for food_id, count in servings.items()
    )
    return Quote(
        lines=lines,
        total_servings=sum(line.servings for line in lines),
        total_paise=sum(line.subtotal_paise for line in lines),
    )


class ProbeItem(ApiModel):
    name: Annotated[str, Field(min_length=1, max_length=20)]
    quantity: Annotated[int, Field(ge=1, le=10)]


class ProbeCalls:
    """Counts how often the test-only routes ran to completion."""

    def __init__(self) -> None:
        self.items = 0
        self.raw = 0


def add_probe_routes(app: FastAPI) -> ProbeCalls:
    """Test-only routes that exercise body parsing and failures. Never part of the app."""
    calls = ProbeCalls()
    router = APIRouter(prefix="/api/_test")

    @router.post("/items")
    def create_item(item: ProbeItem) -> ProbeItem:
        calls.items += 1
        return item

    @router.post("/numbers")
    def numbers(values: Annotated[list[int], Body()]) -> int:
        return len(values)

    @router.post("/raw")
    async def raw(request: Request) -> int:
        size = len(await request.body())
        calls.raw += 1
        return size

    @router.get("/boom")
    def boom() -> None:
        raise RuntimeError(f"database password is {SECRET}")

    @router.get("/sql-boom")
    def sql_boom(request: Request) -> None:
        # A real driver error whose bound parameter is a secret.
        with request.app.state.database.write() as db:
            db.execute(text("INSERT INTO no_such_table VALUES (:value)"), {"value": SECRET})

    app.include_router(router)
    return calls
