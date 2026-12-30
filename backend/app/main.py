"""Application factory and lifespan."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import APIRouter, FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware

from app import __version__
from app.api import assistant, cart, health, menu, orders, services, sessions
from app.config import Settings, load_settings
from app.database import Database
from app.drafts import DraftService
from app.errors import install_error_handlers
from app.kitchen_service import KitchenService
from app.llm import build_ai_services
from app.middleware import BodySizeLimitMiddleware, RequestContextMiddleware
from app.orchestration import Orchestrator, build_orchestrator
from app.orchestration.weather import build_weather_service
from app.ordering import OrderWorkflow
from app.rag.service import build_knowledge_services
from app.redaction import describe_exception
from app.schemas import ErrorResponse
from app.sessions import (
    CLEANUP_INTERVAL_SECONDS,
    Clock,
    SessionService,
    run_cleanup_loop,
    utc_now,
)
from app.table_service import TableService

logger = logging.getLogger(__name__)

API_PREFIX = "/api"


def _after_cleanup(
    orchestrator: Orchestrator, orders: OrderWorkflow
) -> Callable[[], Awaitable[None]]:
    """After each session cleanup: drop the chat memory and order reviews of ended sessions."""

    async def sweep() -> None:
        try:
            await orchestrator.sweep()
        finally:
            dropped = await run_in_threadpool(orders.sweep)
            if dropped:
                logger.info("Dropped %d order reviews of ended sessions or timed out", dropped)

    return sweep


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create, upgrade or reuse the SQLite database before serving; close it on shutdown."""
    settings: Settings = app.state.settings
    database = Database(settings.database_path)
    try:
        result = database.initialize()
    except Exception as exc:
        database.dispose()
        # The redacted traceback follows in Uvicorn's "lifespan failed" message.
        logger.error(
            "Database initialisation failed; the server will not start: %s",
            describe_exception(exc),
        )
        raise
    if result.previous_version is None:
        logger.info("Database created with schema version %s", result.schema_version)
    elif result.previous_version != result.schema_version:
        logger.info(
            "Database upgraded from schema version %s to %s; existing rows kept",
            result.previous_version,
            result.schema_version,
        )
    logger.info("Database ready at %s (schema version %s)", database.path, result.schema_version)
    logger.info("Menu catalog %s loaded with %d dishes", result.catalog_version, result.menu_items)

    service = SessionService(
        database,
        idle_timeout=timedelta(minutes=settings.session_idle_timeout_minutes),
        max_active=settings.max_active_demo_sessions,
        clock=app.state.clock,
    )
    app.state.database = database
    app.state.sessions = service
    # Internal kitchen reviews. Only POST /api/orders/confirm deducts stock (app.ordering).
    app.state.kitchen = KitchenService(service)
    # Only POST /api/assistant/message reaches a model, through UsageGuard. Live
    # provider calls stay off unless BARATIE_AI_LIVE_CALLS=true and a key is set.
    ai = build_ai_services(settings, database, service, clock=app.state.clock)
    app.state.ai = ai
    providers = ", ".join(f"{name}={state}" for name, state in ai.router.availability().items())
    logger.info("AI providers: %s (live calls %s)", providers, "on" if ai.live else "off")
    # Used by the assistant's knowledge branch. Loads the precomputed index; never
    # builds it and sends nothing at startup.
    try:
        knowledge = build_knowledge_services(settings, client=ai.client, router=ai.router)
    except Exception as exc:
        logger.error("Knowledge base failed to load: %s", describe_exception(exc))
        await ai.aclose()
        database.dispose()
        raise
    app.state.knowledge = knowledge
    status = knowledge.status()
    logger.info(
        "Knowledge base: %s chunks, version %s; embedding index %s; semantic search %s",
        status["chunks"],
        status["knowledgeVersion"],
        status["index"],
        status["semantic"],
    )
    # POST /api/assistant/message runs it. Short-term memory lives in this process only;
    # stated constraints are also stored with the session. Weather is scripted unless
    # BARATIE_WEATHER_MODE=live, and is only asked for by weather-related requests.
    weather = build_weather_service(settings)
    drafts = DraftService(service)
    # POST /api/orders/*: review, explicit decisions and the only stock deduction. Open
    # reviews are LangGraph checkpoints in this process; placed orders are in SQLite.
    orders = OrderWorkflow(
        service, max_sessions=settings.max_active_demo_sessions, clock=app.state.clock
    )
    table_service = TableService(
        service,
        max_per_session=settings.max_service_requests_per_session,
        repeat_seconds=float(settings.service_request_repeat_seconds),
    )
    orchestrator = build_orchestrator(
        settings,
        service,
        knowledge,
        weather,
        router=ai.router,
        drafts=drafts,
        table_service=table_service,
        orders=orders,
    )
    app.state.orders = orders
    app.state.drafts = drafts
    app.state.table_service = table_service
    app.state.orchestrator = orchestrator
    logger.info("Weather: %s", weather.mode)
    cleanup = asyncio.create_task(
        run_cleanup_loop(
            service, CLEANUP_INTERVAL_SECONDS, after_cleanup=_after_cleanup(orchestrator, orders)
        ),
        name="session-cleanup",
    )
    try:
        yield
    finally:
        cleanup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup
        try:
            try:
                await weather.aclose()
            finally:
                await ai.aclose()
        finally:
            app.state.orchestrator = None
            app.state.orders = None
            app.state.drafts = None
            app.state.table_service = None
            app.state.knowledge = None
            app.state.ai = None
            app.state.kitchen = None
            app.state.sessions = None
            app.state.database = None
            database.dispose()
            logger.info("Database connections closed")


def create_app(settings: Settings | None = None, *, clock: Clock = utc_now) -> FastAPI:
    """Build the app. A factory, so tests and the entry point choose settings and clock."""
    settings = settings if settings is not None else load_settings()
    app = FastAPI(
        title="Baratie API",
        version=__version__,
        summary="Menu, demo sessions, server-side prices and order review for the Baratie "
        "ordering demo.",
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs" if settings.api_docs else None,
        openapi_url=f"{API_PREFIX}/openapi.json" if settings.api_docs else None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        middleware=[
            # Listed outermost first.
            Middleware(RequestContextMiddleware),
            Middleware(BodySizeLimitMiddleware, max_body_bytes=settings.max_body_bytes),
        ],
    )
    app.state.settings = settings
    app.state.clock = clock
    app.state.database = None
    app.state.sessions = None
    app.state.kitchen = None
    app.state.ai = None
    app.state.knowledge = None
    app.state.orchestrator = None
    app.state.orders = None
    app.state.drafts = None
    app.state.table_service = None
    install_error_handlers(app)

    api = APIRouter(
        prefix=API_PREFIX,
        responses={500: {"model": ErrorResponse, "description": "Unexpected error"}},
    )
    api.include_router(health.router)
    api.include_router(menu.router)
    api.include_router(sessions.router)
    api.include_router(cart.router)
    api.include_router(assistant.router)
    api.include_router(services.router)
    api.include_router(orders.router)
    app.include_router(api)
    return app
