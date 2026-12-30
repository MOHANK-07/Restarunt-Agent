"""Simulated table service requests from the app's service buttons. No model is involved."""

from typing import Any

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import SessionTokenDep, SettingsDep, no_store
from app.api.sessions import session_errors
from app.errors import ApiError
from app.schemas import ErrorResponse, ServiceRequestBody, ServiceRequestResponse
from app.table_service import (
    ServiceRequestConflict,
    ServiceRequestLimit,
    TableRequired,
    TableService,
)

router = APIRouter(prefix="/services", tags=["services"], dependencies=[Depends(no_store)])

_UNAVAILABLE = "The service is starting or temporarily unavailable. Try again shortly."
_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "`session_required` or `session_expired`."},
    409: {
        "model": ErrorResponse,
        "description": "`table_required` (choose a table first) or `service_request_conflict` "
        "(the request key was used for another service).",
    },
    422: {"model": ErrorResponse, "description": "Invalid request body"},
    429: {"model": ErrorResponse, "description": "`service_request_limit` for this session."},
}


@router.post(
    "/request",
    status_code=status.HTTP_201_CREATED,
    summary="Ask for water, tissues, cleaning, cutlery or the bill at the session's table",
    description=(
        "Simulated: the request is recorded for the session's table and no staff member is "
        "notified. 201 for a new request; 200 when the same request key was already recorded "
        "(`replayed`) or the same service was requested moments ago (`alreadyRequested`)."
    ),
    responses=_ERRORS,
)
def request_service(
    body: ServiceRequestBody,
    request: Request,
    response: Response,
    settings: SettingsDep,
    token: SessionTokenDep,
) -> ServiceRequestResponse:
    service: TableService | None = getattr(request.app.state, "table_service", None)
    if service is None:
        raise ApiError(503, "service_unavailable", _UNAVAILABLE)
    with session_errors(settings):
        try:
            record = service.request(
                token, body.request, request_key=body.request_key, source="button"
            )
        except TableRequired:
            raise ApiError(
                409,
                "table_required",
                "Choose your table first, so a staff member knows where to come.",
            ) from None
        except ServiceRequestConflict:
            raise ApiError(
                409,
                "service_request_conflict",
                "This request key was already used for a different service.",
            ) from None
        except ServiceRequestLimit:
            raise ApiError(
                429,
                "service_request_limit",
                "This session has sent as many service requests as the demo allows. "
                "Please ask a staff member.",
            ) from None
    if record.replayed or record.already_requested:
        response.status_code = status.HTTP_200_OK
    return ServiceRequestResponse(
        request_id=record.request_id,
        kind=record.kind,  # type: ignore[arg-type]
        table_id=record.table_id,  # type: ignore[arg-type]
        status="requested",
        simulated=True,
        created_at=record.created_at,
        replayed=record.replayed,
        already_requested=record.already_requested,
    )
