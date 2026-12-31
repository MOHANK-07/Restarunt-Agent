"""Dependencies shared by the routers."""

from typing import Annotated

from fastapi import Depends, Request, Response
from fastapi.security import APIKeyCookie

from app.config import Settings
from app.database import Database
from app.errors import ApiError
from app.service_hours import ServiceHours
from app.sessions import SESSION_COOKIE_NAME, SessionService

_UNAVAILABLE_MESSAGE = "The service is starting or temporarily unavailable. Try again shortly."

# Documents the cookie in OpenAPI. A missing cookie yields None; routes decide what that means.
session_cookie = APIKeyCookie(
    name=SESSION_COOKIE_NAME,
    scheme_name="sessionCookie",
    description=(
        "HttpOnly demo session cookie, set by POST /api/sessions. "
        "Browsers send it automatically; scripts cannot read it."
    ),
    auto_error=False,
)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_database(request: Request) -> Database:
    database: Database | None = getattr(request.app.state, "database", None)
    if database is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE_MESSAGE)
    return database


def get_session_service(request: Request) -> SessionService:
    service: SessionService | None = getattr(request.app.state, "sessions", None)
    if service is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE_MESSAGE)
    return service


def get_service_hours(request: Request) -> ServiceHours:
    hours: ServiceHours | None = getattr(request.app.state, "service_hours", None)
    if hours is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE_MESSAGE)
    return hours


def no_store(response: Response) -> None:
    """Responses about a session must never be cached by browsers or proxies."""
    response.headers["Cache-Control"] = "no-store"


SettingsDep = Annotated[Settings, Depends(get_settings)]
DatabaseDep = Annotated[Database, Depends(get_database)]
SessionServiceDep = Annotated[SessionService, Depends(get_session_service)]
SessionTokenDep = Annotated[str | None, Depends(session_cookie)]
ServiceHoursDep = Annotated[ServiceHours, Depends(get_service_hours)]
