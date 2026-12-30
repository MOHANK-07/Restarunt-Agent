"""One JSON error shape for every failure, without echoing payloads or internals."""

from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse, Response

from app.request_id import get_request_id
from app.schemas import ErrorBody, ErrorCode, ErrorDetail, ErrorResponse

MAX_ERROR_DETAILS = 20
_MAX_TEXT = 200
_MAX_LOCATION_PART = 100

_CODES_BY_STATUS: dict[int, ErrorCode] = {
    400: "bad_request",
    404: "not_found",
    405: "method_not_allowed",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    500: "internal_error",
}

INTERNAL_ERROR_MESSAGE = "An unexpected error occurred."
VALIDATION_ERROR_MESSAGE = "The request is invalid."


class ApiError(Exception):
    """An expected failure with a fixed, client-safe message, rendered in the error shape."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        *,
        details: list[ErrorDetail] | None = None,
        headers: Mapping[str, str] | None = None,
        extra: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code: ErrorCode = code
        self.message = message
        self.details = details
        self.headers = dict(headers or {})
        # JSON-ready siblings of ``error`` in the body, such as the current order review.
        self.extra = dict(extra or {})


class RequestBodyTooLarge(StarletteHTTPException):
    """Raised while reading a body that grows past the configured limit."""

    def __init__(self, limit: int) -> None:
        super().__init__(status_code=413, detail=body_too_large_message(limit))


def body_too_large_message(limit: int) -> str:
    return f"The request body is too large. The limit is {limit} bytes."


def error_response(
    status_code: int,
    code: ErrorCode,
    message: str,
    request_id: str,
    *,
    details: list[ErrorDetail] | None = None,
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, object] | None = None,
) -> JSONResponse:
    return JSONResponse(
        error_body(code, message, request_id, details=details, extra=extra),
        status_code=status_code,
        headers=headers,
    )


def error_body(
    code: ErrorCode,
    message: str,
    request_id: str,
    *,
    details: list[ErrorDetail] | None = None,
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """The JSON error body: ``{"error": {...}}`` plus any ``extra`` siblings."""
    body = ErrorResponse(
        error=ErrorBody(code=code, message=message, request_id=request_id, details=details)
    )
    return {**body.model_dump(mode="json", exclude_none=True), **(extra or {})}


async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> Response:
    status_code = exc.status_code
    if status_code in {204, 304}:  # these statuses cannot carry a body
        return Response(status_code=status_code, headers=exc.headers)
    message = exc.detail if isinstance(exc.detail, str) and exc.detail else _phrase(status_code)
    return error_response(
        status_code,
        _CODES_BY_STATUS.get(status_code, "http_error"),
        _clip(message, _MAX_TEXT),
        get_request_id(request.scope),
        headers=exc.headers,
    )


async def handle_validation_error(request: Request, exc: RequestValidationError) -> Response:
    # Keep only location, message and type: pydantic's `input` and `ctx` can contain
    # whatever the client sent, including secrets.
    details = [
        ErrorDetail(
            location=[_location_part(part) for part in error.get("loc", ())],
            message=_clip(str(error.get("msg", "Invalid value")), _MAX_TEXT),
            type=_clip(str(error.get("type", "value_error")), _MAX_LOCATION_PART),
        )
        for error in exc.errors()[:MAX_ERROR_DETAILS]
    ]
    return error_response(
        422,
        "validation_error",
        VALIDATION_ERROR_MESSAGE,
        get_request_id(request.scope),
        details=details,
    )


async def handle_api_error(request: Request, exc: ApiError) -> Response:
    return error_response(
        exc.status_code,
        exc.code,
        exc.message,
        get_request_id(request.scope),
        details=exc.details,
        headers=exc.headers,
        extra=exc.extra,
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(ApiError, handle_api_error)


def _phrase(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "Error"


def _location_part(part: object) -> str | int:
    if isinstance(part, int) and not isinstance(part, bool):
        return part
    return _clip(str(part), _MAX_LOCATION_PART)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."
