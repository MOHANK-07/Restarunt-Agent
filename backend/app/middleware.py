"""Pure ASGI middleware: request context and request body limit."""

import logging
import sys
import time
from urllib.parse import quote

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import (
    INTERNAL_ERROR_MESSAGE,
    RequestBodyTooLarge,
    body_too_large_message,
    error_response,
)
from app.redaction import redact_lifespan_message, safe_traceback
from app.request_id import REQUEST_ID_HEADER, get_request_id, resolve_request_id, set_request_id

logger = logging.getLogger("app.request")

# Successful probes are logged at DEBUG so they do not drown out real requests.
QUIET_PATHS = frozenset({"/api/health", "/api/ready"})
_MAX_LOGGED_PATH = 200


class RequestContextMiddleware:
    """Outermost of the app's own middleware.

    Assigns a request ID (response header and error bodies), logs one line per
    request without the query string, and turns unhandled exceptions into a
    generic 500 so no traceback or exception text reaches the client. Logged
    tracebacks are redacted (see ``app.redaction``), and so are the lifespan
    failure messages that Uvicorn would otherwise print with exception text.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":

            async def send_redacted(message: Message) -> None:
                # Starlette sends the failure message while handling the exception.
                await send(redact_lifespan_message(message, sys.exception()))

            await self.app(scope, receive, send_redacted)
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = resolve_request_id(Headers(scope=scope).get(REQUEST_ID_HEADER))
        set_request_id(scope, request_id)
        started_at = time.perf_counter()
        status_code: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            # Never `logger.exception`: the raw exception would reach every handler.
            logger.error(
                "Unhandled error request_id=%s method=%s path=%s\n%s",
                request_id,
                scope["method"],
                _loggable_path(scope["path"]),
                safe_traceback(exc),
            )
            if status_code is not None:
                raise  # too late for a clean error response; let the server drop the connection
            response = error_response(500, "internal_error", INTERNAL_ERROR_MESSAGE, request_id)
            await response(scope, receive, send_with_request_id)
        finally:
            path = scope["path"]
            # Probes and the static app's files (app.frontend) are logged at DEBUG when served.
            quiet = (
                (path in QUIET_PATHS or not path.startswith("/api"))
                and status_code is not None
                and status_code < 400
            )
            logger.log(
                logging.DEBUG if quiet else logging.INFO,
                "request_id=%s method=%s path=%s status=%s duration_ms=%.1f",
                request_id,
                scope["method"],
                _loggable_path(path),
                status_code if status_code is not None else "-",
                (time.perf_counter() - started_at) * 1000,
            )


class BodySizeLimitMiddleware:
    """Rejects request bodies larger than ``max_body_bytes`` with a 413.

    A declared ``Content-Length`` over the limit is refused before the app runs.
    Bodies without one (chunked) are counted as they are read. FastAPI's own
    ``max_body_size`` is not used because its early 413 is plain text and skips
    app middleware, so it would lose the JSON error shape and the request ID.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self.max_body_bytes
        declared = Headers(scope=scope).get("content-length")
        if declared is not None:
            if not (declared.isascii() and declared.isdigit()):
                response = error_response(
                    400, "bad_request", "Invalid Content-Length header.", get_request_id(scope)
                )
                await response(scope, receive, send)
                return
            if int(declared) > limit:
                response = error_response(
                    413, "payload_too_large", body_too_large_message(limit), get_request_id(scope)
                )
                await response(scope, receive, send)
                return

        received = 0

        async def receive_with_limit() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # An HTTPException, so FastAPI re-raises it from body parsing and
                    # the regular handler renders the 413.
                    raise RequestBodyTooLarge(limit)
            return message

        await self.app(scope, receive_with_limit, send)


def _loggable_path(path: str) -> str:
    # Percent-encode anything unusual so a crafted path cannot forge log lines.
    clipped = quote(path[:_MAX_LOGGED_PATH], safe="/:@!$&'()*+,;=-._~")
    return clipped + ("..." if len(path) > _MAX_LOGGED_PATH else "")
