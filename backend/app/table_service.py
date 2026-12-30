"""Simulated table service requests: water, tissues, cleaning, cutlery and the bill.

``TableService.request`` records one request for the caller's own session, at the
session's table, in one SQLite write transaction:

1. **Replay.** The caller's request key (16 to 128 of ``A-Z a-z 0-9 . _ : -``) is
   unique per session. The same key for the same service returns the stored record
   with ``replayed=True``; for another service it raises ``ServiceRequestConflict``.
2. **Table.** The request goes to the table the session is seated at; without one
   it raises ``TableRequired``. The client never names a table.
3. **Repeat.** The same service again within ``BARATIE_SERVICE_REQUEST_REPEAT_SECONDS``
   returns the open request (``already_requested=True``) instead of a new one.
4. **Limit.** At most ``BARATIE_MAX_SERVICE_REQUESTS_PER_SESSION`` requests per
   session; beyond that it raises ``ServiceRequestLimit``.

No model is involved and nothing costs an AI message. Requests are simulated:
no staff member is notified, which every response says (``simulated``). Records
are deleted with their session and never shared between sessions.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, get_args

from sqlalchemy import func, select

from app.kitchen_service import check_idempotency_key
from app.models import DemoSession, ServiceRequest
from app.sessions import SessionService

ServiceKind = Literal["water", "tissues", "cleaning", "cutlery", "bill"]
SERVICE_KINDS: tuple[str, ...] = get_args(ServiceKind)
Source = Literal["button", "assistant"]

LABELS: dict[str, str] = {
    "water": "water",
    "tissues": "tissues",
    "cleaning": "table cleaning",
    "cutlery": "cutlery",
    "bill": "the bill",
}


class ServiceError(Exception):
    """Base for outcomes the API turns into error responses."""


class TableRequired(ServiceError):
    def __init__(self) -> None:
        super().__init__("table required")


class ServiceRequestConflict(ServiceError):
    """The request key was already used in this session for another service."""

    def __init__(self) -> None:
        super().__init__("request key reused for another service")


class ServiceRequestLimit(ServiceError):
    def __init__(self) -> None:
        super().__init__("service request limit reached")


@dataclass(frozen=True, slots=True)
class ServiceRecord:
    request_id: str
    kind: str
    table_id: str
    status: Literal["requested"]
    source: str
    created_at: datetime
    replayed: bool  # this key was already recorded: nothing new now
    already_requested: bool  # the same service was requested moments ago: no new record
    simulated: bool = True


def _record(row: ServiceRequest, *, replayed: bool, already: bool) -> ServiceRecord:
    return ServiceRecord(
        request_id=row.public_id,
        kind=row.kind,
        table_id=row.table_id,
        status="requested",
        source=row.source,
        created_at=row.created_at,
        replayed=replayed,
        already_requested=already,
    )


class TableService:
    def __init__(
        self, sessions: SessionService, *, max_per_session: int, repeat_seconds: float
    ) -> None:
        if max_per_session < 1 or repeat_seconds < 0:
            raise ValueError("invalid service request limits")
        self._sessions = sessions
        self.max_per_session = max_per_session
        self.repeat_window = timedelta(seconds=repeat_seconds)

    def request(
        self, token: str | None, kind: str, *, request_key: str, source: Source
    ) -> ServiceRecord:
        if kind not in SERVICE_KINDS:
            raise ValueError("unknown service")
        if source not in get_args(Source):
            raise ValueError("unknown source")
        check_idempotency_key(request_key)
        with self._sessions.active(token) as active:
            db, session_id, now = active.db, active.session_id, active.now
            existing = db.scalar(
                select(ServiceRequest).where(
                    ServiceRequest.session_id == session_id,
                    ServiceRequest.request_key == request_key,
                )
            )
            if existing is not None:
                if existing.kind != kind:
                    raise ServiceRequestConflict()
                return _record(existing, replayed=True, already=False)
            table_id = db.scalar(select(DemoSession.table_id).where(DemoSession.id == session_id))
            if table_id is None:
                raise TableRequired()
            if self.repeat_window > timedelta(0):
                recent = db.scalar(
                    select(ServiceRequest)
                    .where(
                        ServiceRequest.session_id == session_id,
                        ServiceRequest.kind == kind,
                        ServiceRequest.table_id == table_id,
                        ServiceRequest.created_at > now - self.repeat_window,
                    )
                    .order_by(ServiceRequest.id.desc())
                    .limit(1)
                )
                if recent is not None:
                    return _record(recent, replayed=False, already=True)
            count = db.scalar(
                select(func.count())
                .select_from(ServiceRequest)
                .where(ServiceRequest.session_id == session_id)
            )
            if (count or 0) >= self.max_per_session:
                raise ServiceRequestLimit()
            row = ServiceRequest(
                public_id=uuid.uuid4().hex,
                session_id=session_id,
                request_key=request_key,
                kind=kind,
                table_id=table_id,
                source=source,
                status="requested",
                created_at=now,
            )
            db.add(row)
            db.flush()
            return _record(row, replayed=False, already=False)
