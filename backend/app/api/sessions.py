"""Demo sessions: start, read, change seating, reset, and read the session's kitchen stock.

The session token travels only in the ``baratie_session`` cookie: HttpOnly,
SameSite=Lax, path ``/api``, and Secure in production. It is never in a
response body, a URL or a log line.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request, Response, status

from app.api.deps import (
    ServiceHoursDep,
    SessionServiceDep,
    SessionTokenDep,
    SettingsDep,
    no_store,
)
from app.config import Settings
from app.errors import ApiError
from app.schemas import (
    DishHoursResponse,
    ErrorResponse,
    InventoryItemResponse,
    InventoryResponse,
    PieceName,
    ServiceClockResponse,
    SessionResponse,
    StartSessionRequest,
    UpdateSessionRequest,
)
from app.service_hours import clock_data, dish_hours
from app.sessions import (
    SESSION_COOKIE_NAME,
    SESSION_COOKIE_PATH,
    UNSET,
    IssuedSession,
    SessionExpired,
    SessionLimitReached,
    SessionRequired,
    SessionService,
    SessionView,
)

SESSION_REQUIRED_MESSAGE = "No demo session. Start one with POST /api/sessions."
SESSION_EXPIRED_MESSAGE = "This demo session has ended. Start a new one with POST /api/sessions."
SESSION_LIMIT_MESSAGE = "The demo is at capacity. Please try again in a few minutes."

_SESSION_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {
        "model": ErrorResponse,
        "description": "`session_required` (no cookie) or `session_expired` (ended, reset or "
        "unknown). Start a new session with POST /api/sessions.",
    },
}

_INVALID_BODY: dict[int | str, dict[str, Any]] = {
    422: {"model": ErrorResponse, "description": "Invalid request body"},
}

router = APIRouter(prefix="/sessions", tags=["sessions"], dependencies=[Depends(no_store)])


def _cookie_options(settings: Settings) -> dict[str, Any]:
    return {
        "path": SESSION_COOKIE_PATH,
        "secure": settings.secure_cookies,
        "httponly": True,
        "samesite": "lax",
    }


def _set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    # No Max-Age: the browser drops it when closed; the server enforces the idle timeout.
    response.set_cookie(SESSION_COOKIE_NAME, token, **_cookie_options(settings))


def _clear_cookie_header(settings: Settings) -> dict[str, str]:
    template = Response()
    template.delete_cookie(SESSION_COOKIE_NAME, **_cookie_options(settings))
    return {"Set-Cookie": template.headers["set-cookie"]}


@contextmanager
def session_errors(settings: Settings) -> Iterator[None]:
    """Turn session outcomes into 401 responses; an ended session's cookie is cleared."""
    try:
        yield
    except SessionRequired as exc:
        headers = _clear_cookie_header(settings) if exc.malformed else {}
        raise ApiError(401, "session_required", SESSION_REQUIRED_MESSAGE, headers=headers) from None
    except SessionExpired:
        raise ApiError(
            401, "session_expired", SESSION_EXPIRED_MESSAGE, headers=_clear_cookie_header(settings)
        ) from None


def _forget_replaced(request: Request, issued: IssuedSession) -> None:
    """The replaced session's workflow history goes with it, and its live streams end."""
    history = getattr(request.app.state, "workflow_history", None)
    if history is not None and issued.replaced_public_id is not None:
        history.forget(issued.replaced_public_id)


def _session_response(view: SessionView, service: SessionService) -> SessionResponse:
    return SessionResponse(
        session_id=view.public_id,
        table_id=view.table_id,
        guest_count=view.guest_count,
        created_at=view.created_at,
        last_active_at=view.last_active_at,
        expires_at=view.expires_at,
        idle_timeout_minutes=int(service.idle_timeout.total_seconds() // 60),
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Start a new demo session with fresh kitchen stock",
    description=(
        "Sets the session cookie. A session the caller already holds is ended first. "
        "Any number of sessions may choose the same table."
    ),
    responses={
        **_INVALID_BODY,
        503: {
            "model": ErrorResponse,
            "description": "`session_limit_reached`: too many active sessions; honour the "
            "Retry-After header (seconds). Or `service_unavailable`: the database is not ready.",
        },
    },
)
def start_session(
    request: Request,
    response: Response,
    service: SessionServiceDep,
    settings: SettingsDep,
    token: SessionTokenDep,
    body: Annotated[StartSessionRequest | None, Body()] = None,
) -> SessionResponse:
    seating = body or StartSessionRequest()
    try:
        issued = service.create(token, table_id=seating.table_id, guest_count=seating.guest_count)
    except SessionLimitReached as exc:
        raise ApiError(
            503,
            "session_limit_reached",
            SESSION_LIMIT_MESSAGE,
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    _forget_replaced(request, issued)
    _set_session_cookie(response, issued.token, settings)
    return _session_response(issued.session, service)


@router.get(
    "/current",
    summary="The caller's session; extends its idle timeout",
    responses=_SESSION_ERRORS,
)
def get_current_session(
    service: SessionServiceDep, settings: SettingsDep, token: SessionTokenDep
) -> SessionResponse:
    with session_errors(settings):
        view = service.current(token)
    return _session_response(view, service)


@router.patch(
    "/current",
    summary="Change the table (T1 to T7, or null) and/or the guest count (1 to 4)",
    responses={**_SESSION_ERRORS, **_INVALID_BODY},
)
def update_current_session(
    changes: UpdateSessionRequest,
    service: SessionServiceDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> SessionResponse:
    fields = changes.model_fields_set
    with session_errors(settings):
        view = service.update_seating(
            token,
            table_id=changes.table_id if "table_id" in fields else UNSET,
            guest_count=changes.guest_count
            if "guest_count" in fields and changes.guest_count is not None
            else UNSET,
        )
    return _session_response(view, service)


@router.post(
    "/reset",
    summary="Replace the caller's session: new cookie, fresh kitchen stock, same seating",
    description="The old session and everything in it are deleted; its cookie stops working.",
    responses=_SESSION_ERRORS,
)
def reset_session(
    request: Request,
    response: Response,
    service: SessionServiceDep,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> SessionResponse:
    with session_errors(settings):
        issued = service.reset(token)
    _forget_replaced(request, issued)
    _set_session_cookie(response, issued.token, settings)
    return _session_response(issued.session, service)


@router.get(
    "/current/inventory",
    summary="The caller's simulated kitchen stock for every dish, in pieces",
    responses=_SESSION_ERRORS,
)
def get_current_inventory(
    service: SessionServiceDep,
    settings: SettingsDep,
    token: SessionTokenDep,
    hours: ServiceHoursDep,
) -> InventoryResponse:
    with session_errors(settings):
        lines = service.inventory(token)
    moment = hours.now()
    return InventoryResponse(
        simulated=True,
        service=ServiceClockResponse.model_validate(clock_data(moment)),
        items=[
            InventoryItemResponse(
                food_id=line.food_id,
                pieces_per_serving=line.pieces_per_serving,
                piece_name=PieceName(one=line.piece_name[0], many=line.piece_name[1]),
                ready_pieces=line.ready_pieces,
                makeable_pieces=line.makeable_pieces,
                batch_pieces=line.batch_pieces,
                batch_minutes=line.batch_minutes,
                min_prep_minutes=line.min_prep_minutes,
                queue_delay_minutes=line.queue_delay_minutes,
                availability=line.availability,
                served_now=moment.served(line.food_id),
                orderable_now=moment.served(line.food_id)
                and line.availability == "available"
                and line.ready_pieces + line.makeable_pieces >= line.pieces_per_serving,
                service_hours=DishHoursResponse.model_validate(dish_hours(moment, line.food_id)),
            )
            for line in lines
        ],
    )
