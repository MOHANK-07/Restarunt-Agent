"""Request IDs: accept a well-formed incoming ``X-Request-ID`` or generate one."""

import re
import uuid
from typing import Any

from starlette.types import Scope

REQUEST_ID_HEADER = "X-Request-ID"
_STATE_KEY = "request_id"
# Letters, digits and a few separators only, so an incoming ID cannot inject log lines.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}")


def resolve_request_id(incoming: str | None) -> str:
    if incoming is not None and _VALID_REQUEST_ID.fullmatch(incoming):
        return incoming
    return uuid.uuid4().hex


def set_request_id(scope: Scope, request_id: str) -> None:
    # `request.state.request_id` reads the same value.
    state: dict[str, Any] = scope.setdefault("state", {})
    state[_STATE_KEY] = request_id


def get_request_id(scope: Scope) -> str:
    state = scope.get("state")
    value = state.get(_STATE_KEY) if isinstance(state, dict) else None
    return value if isinstance(value, str) else resolve_request_id(None)
