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
from app import service_hours as service_hours_module
from app.api import (
    assistant,
    cart,
    health,
    menu,
    orders,
    services,
    sessions,
    workflow,
)
from app.api import service_hours as service_hours_api
from app.config import Settings, load_settings
from app.database import Database
from app.drafts import DraftService
from app.errors import install_error_handlers
from app.frontend import StaticFrontend
from app.kitchen_service import KitchenService
from app.llm import build_ai_services
from app.middleware import BodySizeLimitMiddleware, RequestContextMiddleware
from app.observability.history import WorkflowHistory
from app.observability.tracing import LangSmithExporter, build_trace_exporter
from app.orchestration import Orchestrator, build_orchestrator
from app.orchestration.weather import build_weather_service
from app.ordering import OrderWorkflow
from app.rag.service import build_knowledge_services
from app.redaction import describe_exception
from app.schemas import ErrorResponse
from app.service_hours import ServiceHours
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
    orchestrator: Orchestrator,
    orders: OrderWorkflow,
    sessions: SessionService,
    history: WorkflowHistory,
) -> Callable[[], Awaitable[None]]:
    """After each session cleanup: drop the chat memory, order reviews and workflow
    history of ended sessions, and log the workflow metrics when they changed."""

    async def sweep() -> None:
        try:
            await orchestrator.sweep()
        finally:
            try:
                dropped = await run_in_threadpool(orders.sweep)
                if dropped:
                    logger.info("Dropped %d order reviews of ended sessions or timed out", dropped)
            finally:
                await _sweep_history(sessions, history)

    return sweep


async def _sweep_history(sessions: SessionService, history: WorkflowHistory) -> None:
    active = await run_in_threadpool(sessions.active_public_ids)
    dropped = history.retain(active)
    if dropped:
        logger.info("Dropped %d workflow runs of ended sessions or past retention", dropped)
    history.metrics.maybe_log()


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
    # Recorded workflow runs per session, in this process only; read through
    # /api/workflow. Bounded by sessions, runs, events, bytes, age and open streams.
    history = WorkflowHistory(
        clock=app.state.clock,
        max_sessions=settings.max_active_demo_sessions,
        runs_per_session=settings.workflow_history_runs,
        retention=timedelta(minutes=settings.workflow_history_minutes),
        max_streams=settings.max_workflow_streams,
    )
    app.state.workflow_history = history
    # Internal kitchen reviews. Only POST /api/orders/confirm deducts stock (app.ordering).
    hours: ServiceHours = app.state.service_hours
    schedule = hours.schedule
    logger.info(
        "Service hours: schedule %s, %d services, orders %s to %s (Asia/Kolkata)",
        schedule.name,
        len(schedule.periods),
        service_hours_module.clock_text(schedule.first_order),
        service_hours_module.clock_text(schedule.last_order),
    )
    app.state.kitchen = KitchenService(service, hours=hours)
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
        app.state.workflow_history = None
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
    drafts = DraftService(service, hours=hours)
    # POST /api/orders/*: review, explicit decisions and the only stock deduction. Open
    # reviews are LangGraph checkpoints in this process; placed orders are in SQLite.
    orders = OrderWorkflow(
        service,
        max_sessions=settings.max_active_demo_sessions,
        clock=app.state.clock,
        history=history,
        hours=hours,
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
        history=history,
        hours=hours,
    )
    app.state.orders = orders
    app.state.drafts = drafts
    app.state.table_service = table_service
    app.state.orchestrator = orchestrator
    logger.info("Weather: %s", weather.mode)
    cleanup = asyncio.create_task(
        run_cleanup_loop(
            service,
            CLEANUP_INTERVAL_SECONDS,
            after_cleanup=_after_cleanup(orchestrator, orders, service, history),
        ),
        name="session-cleanup",
    )
    exporter: LangSmithExporter | None = None
    try:
        # Optional, off unless BARATIE_LANGSMITH_TRACING=true and LANGSMITH_API_KEY is set:
        # each finished run, sanitized, to LangSmith from a bounded queue and one thread.
        # Built last, inside this try: no startup step can fail after its thread starts,
        # and the shutdown below is the only place that closes it.
        exporter = build_trace_exporter(settings, history.metrics)
        history.exporter = exporter
        app.state.trace_exporter = exporter
        yield
    finally:
        # Live streams still open end now (``shutdown``); nothing more is recorded.
        history.close()
        cleanup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup
        try:
            try:
                await weather.aclose()
            finally:
                try:
                    await ai.aclose()
                finally:
                    # Traces still queued are sent for up to 2 seconds, then dropped.
                    if exporter is not None:
                        await run_in_threadpool(exporter.close)
        finally:
            app.state.orchestrator = None
            app.state.orders = None
            app.state.drafts = None
            app.state.table_service = None
            app.state.knowledge = None
            app.state.ai = None
            app.state.kitchen = None
            app.state.workflow_history = None
            app.state.trace_exporter = None
            app.state.sessions = None
            app.state.database = None
            database.dispose()
            logger.info("Database connections closed")


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock = utc_now,
    service_hours: ServiceHours | None = None,
) -> FastAPI:
    """Build the app. A factory, so tests and the entry point choose settings and clock.

    ``service_hours`` defaults to Baratie's schedule on ``clock`` (the real clock in
    India Standard Time unless a test passes another)."""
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
    app.state.service_hours = (
        service_hours
        if service_hours is not None
        else service_hours_module.default_service_hours(clock)
    )
    app.state.database = None
    app.state.sessions = None
    app.state.kitchen = None
    app.state.ai = None
    app.state.knowledge = None
    app.state.orchestrator = None
    app.state.orders = None
    app.state.drafts = None
    app.state.table_service = None
    app.state.workflow_history = None
    app.state.trace_exporter = None
    install_error_handlers(app)

    api = APIRouter(
        prefix=API_PREFIX,
        responses={500: {"model": ErrorResponse, "description": "Unexpected error"}},
    )
    api.include_router(health.router)
    api.include_router(menu.router)
    api.include_router(service_hours_api.router)
    api.include_router(sessions.router)
    api.include_router(cart.router)
    api.include_router(assistant.router)
    api.include_router(services.router)
    api.include_router(orders.router)
    api.include_router(workflow.router)
    app.include_router(api)
    if settings.frontend_dir is not None:
        # Raises FrontendError for a folder that is not a finished export (app.__main__
        # reports it), so a broken deploy never starts without its pages.
        frontend = StaticFrontend(settings.frontend_dir)
        app.state.frontend = frontend
        app.router.default = frontend.fallback(app.router.default)
    else:
        app.state.frontend = None
    return app
