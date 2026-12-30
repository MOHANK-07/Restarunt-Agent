"""Usage protection for customer messages to the AI assistant (spec section 24).

``UsageGuard.admit`` wraps one customer message. Deterministic operations (menu,
cart, quantities, buttons, order status, waiting times) never go through it, so
they never cost an AI message. Checks run cheapest first, and a rejected
message changes nothing:

1. Text: not empty, at most ``BARATIE_MAX_CUSTOMER_MESSAGE_LENGTH`` characters.
2. Concurrency: at most ``BARATIE_MAX_CONCURRENT_AI_REQUESTS`` messages in
   progress in this process. A full house answers "busy" at once instead of queueing.
3. In one SQLite write transaction, on the caller's own session:
   - Duplicates: the caller's request key (16 to 128 of ``A-Z a-z 0-9 . _ : -``)
     is unique per session. A completed request with the same key and message
     returns the stored result without any provider call. The same key with
     another message, or while the first is still running, is refused, and a
     key whose request failed after calling a provider is not run again.
   - One message in progress per session.
   - ``BARATIE_MAX_AI_MESSAGES_PER_SESSION`` charged messages per session.
   - ``BARATIE_MAX_AI_CALLS_PER_DAY`` provider calls per UTC day, all visitors.
   - ``BARATIE_MAX_AI_REQUESTS_PER_MINUTE_PER_IP`` messages per minute per
     client address (IPv6 per /64), in memory, last so other refusals cost nothing.
   A row is then reserved in ``ai_requests``; it counts as a message until it ends.
   The duplicate check covers the message and the caller's ``context`` (the
   assistant passes the cart). With ``deterministic_fallback`` the session and
   daily limits admit the message without provider calls instead of refusing it.

While the workflow runs, every provider call is also counted against the daily
cap before it is sent. When the block ends, the outcome and token usage are
stored. A message that never reached a provider is not charged: if it failed,
its row is deleted, so the same key may be sent again.

Session and daily counters are in the database, so they survive restarts on the
same disk; a free hosting tier with an ephemeral disk resets them on restart, as
it resets sessions. The per-address window is in memory and resets on restart.
Provider-side quotas (Cerebras project limits, Google AI Studio limits) remain
the last line of defence.
"""

import hashlib
import ipaddress
import json
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

import anyio
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.database import Database
from app.kitchen_service import check_idempotency_key
from app.llm.budget import Monotonic, WorkflowBudget, WorkflowLimits
from app.llm.errors import (
    AIError,
    AIRequestConflict,
    MessageRejected,
    ProviderError,
    UsageLimitExceeded,
)
from app.models import AIDailyUsage, AIRequest
from app.redaction import describe_exception
from app.sessions import Clock, SessionService, utc_now

if TYPE_CHECKING:
    from app.config import Settings

logger = logging.getLogger(__name__)

IP_WINDOW_SECONDS = 60.0
MAX_TRACKED_CLIENTS = 4096
MAX_STORED_RESULT_BYTES = 16 * 1024
# Uncharged finished rows kept per session for duplicate detection.
MAX_UNCHARGED_ROWS_PER_SESSION = 20
DAILY_ROWS_KEPT = 7
BUSY_RETRY_SECONDS = 2
# An in-progress row older than the workflow limit plus this was abandoned (a crash).
STALE_GRACE_SECONDS = 30


@dataclass(frozen=True, slots=True)
class UsageLimits:
    max_messages_per_session: int = 15
    max_requests_per_minute_per_ip: int = 5
    max_message_length: int = 600
    max_concurrent_requests: int = 4
    max_calls_per_day: int = 200
    workflow: WorkflowLimits = field(default_factory=WorkflowLimits)

    @classmethod
    def from_settings(cls, settings: "Settings") -> "UsageLimits":
        return cls(
            max_messages_per_session=settings.max_ai_messages_per_session,
            max_requests_per_minute_per_ip=settings.max_ai_requests_per_minute_per_ip,
            max_message_length=settings.max_customer_message_length,
            max_concurrent_requests=settings.max_concurrent_ai_requests,
            max_calls_per_day=settings.max_ai_calls_per_day,
            workflow=WorkflowLimits.from_settings(settings),
        )


def client_key(client_ip: str | None) -> str:
    """The rate-limit bucket for an address: IPv4 as is, IPv6 per /64, else ``unknown``."""
    try:
        address = ipaddress.ip_address((client_ip or "").strip())
    except ValueError:
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, 64), strict=False))
    return str(address)


class IpRateLimiter:
    """A sliding window per client address, in memory, holding at most ``max_clients``."""

    def __init__(
        self,
        limit: int,
        *,
        window_seconds: float = IP_WINDOW_SECONDS,
        max_clients: int = MAX_TRACKED_CLIENTS,
        clock: Monotonic = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self.max_clients = max_clients
        self._clock = clock
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()  # called from worker threads

    def hit(self, client_ip: str | None) -> float | None:
        """Record one request. Returns None if allowed, else seconds until one is."""
        key = client_key(client_ip)
        now = self._clock()
        with self._lock:
            hits = self._hits.pop(key, None) or deque()
            while hits and hits[0] <= now - self.window_seconds:
                hits.popleft()
            if len(hits) >= self.limit:
                self._hits[key] = hits
                return max(0.001, hits[0] + self.window_seconds - now)
            hits.append(now)
            self._hits[key] = hits  # most recently used last
            while len(self._hits) > self.max_clients:
                self._hits.popitem(last=False)
            return None

    def __len__(self) -> int:
        return len(self._hits)


class Admission:
    """One admitted message. ``replayed`` means the stored ``result`` answers it.

    ``ai_unavailable`` names the limit (``session_messages`` or ``daily_calls``) that
    rules out provider calls for a message admitted with ``deterministic_fallback``:
    its budget allows no generative call and no embedding request, and it is never
    charged, so deterministic answers keep working when AI help has run out.
    """

    def __init__(
        self,
        *,
        budget: WorkflowBudget | None,
        result: dict[str, Any] | None = None,
        ai_unavailable: str | None = None,
    ) -> None:
        self._budget = budget
        self.replayed = budget is None
        self.result = result
        self.ai_unavailable = ai_unavailable

    @property
    def budget(self) -> WorkflowBudget:
        if self._budget is None:
            raise RuntimeError("a replayed request has no budget: return its stored result")
        return self._budget

    def complete(self, result: Mapping[str, Any]) -> None:
        """The workflow's answer, stored for duplicates. A JSON object up to 16 KiB."""
        if self.replayed:
            raise RuntimeError("a replayed request is already complete")
        encoded = json.dumps(dict(result), ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_STORED_RESULT_BYTES:
            raise ValueError("an AI request result is limited to 16 KiB of JSON")
        self.result = json.loads(encoded)


@dataclass(frozen=True, slots=True)
class _Reserved:
    kind: Literal["new", "replay", "failed"]
    row_id: int = 0
    result: dict[str, Any] | None = None
    ai_unavailable: str | None = None


class _DailyQuota:
    def __init__(self, guard: "UsageGuard") -> None:
        self._guard = guard

    async def reserve_call(self) -> None:
        await run_in_threadpool(self._guard._reserve_call)


class UsageGuard:
    def __init__(
        self,
        database: Database,
        sessions: SessionService,
        limits: UsageLimits,
        *,
        clock: Clock = utc_now,
        monotonic: Monotonic = time.monotonic,
    ) -> None:
        self._database = database
        self._sessions = sessions
        self.limits = limits
        self._clock = clock
        self._monotonic = monotonic
        self._ip_limiter = IpRateLimiter(limits.max_requests_per_minute_per_ip, clock=monotonic)
        self._active = 0
        self._active_lock = threading.Lock()

    @property
    def active_requests(self) -> int:
        return self._active

    @asynccontextmanager
    async def admit(
        self,
        token: str | None,
        *,
        client_ip: str | None,
        message: str,
        request_key: str,
        context: str = "",
        deterministic_fallback: bool = False,
    ) -> AsyncIterator[Admission]:
        """Admit one customer message, or raise. See the module docstring.

        ``context`` is the rest of the request that shapes the answer (such as the
        cart), as canonical text: a request key reused with a different message or a
        different context is a conflict. With ``deterministic_fallback``, the session
        and daily AI limits do not refuse the message: it is admitted without provider
        calls (``Admission.ai_unavailable``). The other checks still apply.

        Raises ``MessageRejected``, ``UsageLimitExceeded``, ``AIRequestConflict``,
        ``SessionRequired``/``SessionExpired`` and ``ValueError`` for a malformed key.
        """
        text = self._check_message(message)
        check_idempotency_key(request_key)
        hashed = text if not context else f"{text}\x00{context}"
        request_hash = hashlib.sha256(hashed.encode("utf-8")).hexdigest()
        if not self._take_slot():
            raise UsageLimitExceeded("concurrency", retry_after_seconds=BUSY_RETRY_SECONDS)
        try:
            reserved = await run_in_threadpool(
                self._reserve, token, client_ip, request_key, request_hash, deterministic_fallback
            )
            if reserved.kind == "replay":
                yield Admission(budget=None, result=reserved.result)
                return
            if reserved.kind == "failed":
                raise AIRequestConflict(
                    "ai_request_failed",
                    "That message could not be answered. Send it again as a new message.",
                )
            limits = self.limits.workflow
            if reserved.ai_unavailable is not None:
                limits = replace(
                    limits,
                    max_generative_calls=0,
                    max_embedding_requests=0,
                    max_provider_fallbacks=0,
                )
            budget = WorkflowBudget(limits, quota=_DailyQuota(self), clock=self._monotonic)
            admission = Admission(budget=budget, ai_unavailable=reserved.ai_unavailable)
            try:
                yield admission
            except BaseException as exc:
                await self._finish(reserved.row_id, budget, None, _error_code(exc))
                raise
            if admission.result is None:
                await self._finish(reserved.row_id, budget, None, "not_completed")
            else:
                await self._finish(reserved.row_id, budget, admission.result, None)
        finally:
            self._release_slot()

    def messages_used(self, token: str | None) -> int:
        """Charged messages of the caller's session, including one in progress."""
        with self._sessions.active(token) as active:
            return self._charged(active.db, active.session_id)

    # Internals. The ``_``-prefixed sync methods run in a worker thread.

    def _check_message(self, message: str) -> str:
        if not isinstance(message, str) or not message.strip():
            raise MessageRejected("Please type a message for the assistant.")
        if len(message) > self.limits.max_message_length:
            raise MessageRejected(
                f"Messages to the assistant can be up to {self.limits.max_message_length} "
                "characters."
            )
        return message.strip()

    def _take_slot(self) -> bool:
        with self._active_lock:
            if self._active >= self.limits.max_concurrent_requests:
                return False
            self._active += 1
            return True

    def _release_slot(self) -> None:
        with self._active_lock:
            self._active -= 1

    def _reserve(
        self,
        token: str | None,
        client_ip: str | None,
        request_key: str,
        request_hash: str,
        deterministic_fallback: bool = False,
    ) -> _Reserved:
        with self._sessions.active(token) as active:
            db, session_id, now = active.db, active.session_id, active.now
            stale_before = now - timedelta(
                seconds=self.limits.workflow.max_seconds + STALE_GRACE_SECONDS
            )
            existing = db.scalar(
                select(AIRequest).where(
                    AIRequest.session_id == session_id, AIRequest.request_key == request_key
                )
            )
            if existing is not None:
                return self._repeat(existing, request_hash, stale_before, now)
            self._close_abandoned(db, session_id, stale_before, now)
            busy = db.scalar(
                select(func.count())
                .select_from(AIRequest)
                .where(AIRequest.session_id == session_id, AIRequest.status == "in_progress")
            )
            if busy:
                raise AIRequestConflict(
                    "ai_request_in_progress",
                    "Your previous message is still being answered.",
                    retry_after_seconds=BUSY_RETRY_SECONDS,
                )
            unavailable: str | None = None
            if self._charged(db, session_id) >= self.limits.max_messages_per_session:
                if not deterministic_fallback:
                    raise UsageLimitExceeded("session_messages")
                unavailable = "session_messages"
            daily = db.get(AIDailyUsage, _day(now))
            if daily is not None and daily.provider_calls >= self.limits.max_calls_per_day:
                if not deterministic_fallback:
                    raise UsageLimitExceeded(
                        "daily_calls", retry_after_seconds=_until_tomorrow(now)
                    )
                unavailable = unavailable or "daily_calls"
            wait = self._ip_limiter.hit(client_ip)
            if wait is not None:
                raise UsageLimitExceeded("ip_rate", retry_after_seconds=wait)
            row = AIRequest(
                session_id=session_id,
                request_key=request_key,
                request_hash=request_hash,
                status="in_progress",
                # Reserved: counts against the session until it ends. A message that
                # cannot call a provider is never charged.
                charged=unavailable is None,
                provider_calls=0,
                created_at=now,
            )
            db.add(row)
            db.flush()
            return _Reserved("new", row_id=row.id, ai_unavailable=unavailable)

    def _repeat(
        self, existing: AIRequest, request_hash: str, stale_before: datetime, now: datetime
    ) -> _Reserved:
        if existing.request_hash != request_hash:
            raise AIRequestConflict(
                "ai_request_key_conflict",
                "This request key was already used for a different message.",
            )
        if existing.status == "in_progress" and existing.created_at > stale_before:
            raise AIRequestConflict(
                "ai_request_in_progress",
                "Your previous message is still being answered.",
                retry_after_seconds=BUSY_RETRY_SECONDS,
            )
        if existing.status == "completed":
            return _Reserved("replay", result=existing.result)
        if existing.status == "in_progress":  # abandoned by a crash: close it, keep the charge
            existing.status, existing.error_code, existing.finished_at = "failed", "abandoned", now
        return _Reserved("failed")

    @staticmethod
    def _close_abandoned(
        db: Session, session_id: int, stale_before: datetime, now: datetime
    ) -> None:
        db.execute(
            update(AIRequest)
            .where(
                AIRequest.session_id == session_id,
                AIRequest.status == "in_progress",
                AIRequest.created_at <= stale_before,
            )
            .values(status="failed", error_code="abandoned", finished_at=now)
        )

    @staticmethod
    def _charged(db: Session, session_id: int) -> int:
        return (
            db.scalar(
                select(func.count())
                .select_from(AIRequest)
                .where(AIRequest.session_id == session_id, AIRequest.charged.is_(True))
            )
            or 0
        )

    def _reserve_call(self) -> None:
        """Count one provider call for today, unless the daily cap is reached."""
        now = self._clock()
        day = _day(now)
        with self._database.write() as db:
            db.execute(
                sqlite_insert(AIDailyUsage)
                .values(day=day, provider_calls=0, input_tokens=0, output_tokens=0)
                .on_conflict_do_nothing()
            )
            counted = db.execute(
                update(AIDailyUsage)
                .where(
                    AIDailyUsage.day == day,
                    AIDailyUsage.provider_calls < self.limits.max_calls_per_day,
                )
                .values(provider_calls=AIDailyUsage.provider_calls + 1)
                .execution_options(synchronize_session=False)
            )
            if counted.rowcount != 1:
                raise UsageLimitExceeded("daily_calls", retry_after_seconds=_until_tomorrow(now))
            oldest_kept = _day(now - timedelta(days=DAILY_ROWS_KEPT))
            db.execute(delete(AIDailyUsage).where(AIDailyUsage.day < oldest_kept))

    async def _finish(
        self,
        row_id: int,
        budget: WorkflowBudget,
        result: dict[str, Any] | None,
        error_code: str | None,
    ) -> None:
        # Shielded: a cancelled request must still release its reservation.
        with anyio.CancelScope(shield=True):
            try:
                await run_in_threadpool(self._store_outcome, row_id, budget, result, error_code)
            except Exception as exc:
                # The reservation stays charged and is closed as abandoned later.
                logger.error("Storing an AI request outcome failed: %s", describe_exception(exc))

    def _store_outcome(
        self,
        row_id: int,
        budget: WorkflowBudget,
        result: dict[str, Any] | None,
        error_code: str | None,
    ) -> None:
        now = self._clock()
        calls = budget.provider_calls
        usage = budget.usage()
        with self._database.write() as db:
            row = db.get(AIRequest, row_id)
            if row is not None:
                if calls == 0 and result is None:
                    db.delete(row)  # never reached a provider: no charge, key reusable
                else:
                    row.status = "completed" if result is not None else "failed"
                    row.charged = calls > 0
                    row.provider_calls = calls
                    row.input_tokens = usage.input_tokens
                    row.output_tokens = usage.output_tokens
                    row.result = result
                    row.error_code = error_code
                    row.finished_at = now
                    self._prune(db, row.session_id)
            if usage.reported:
                db.execute(
                    sqlite_insert(AIDailyUsage)
                    .values(day=_day(now), provider_calls=0, input_tokens=0, output_tokens=0)
                    .on_conflict_do_nothing()
                )
                db.execute(
                    update(AIDailyUsage)
                    .where(AIDailyUsage.day == _day(now))
                    .values(
                        input_tokens=AIDailyUsage.input_tokens + (usage.input_tokens or 0),
                        output_tokens=AIDailyUsage.output_tokens + (usage.output_tokens or 0),
                    )
                    .execution_options(synchronize_session=False)
                )

    @staticmethod
    def _prune(db: Session, session_id: int) -> None:
        """Keep the newest uncharged finished rows; charged rows are the session's count."""
        keep = (
            select(AIRequest.id)
            .where(
                AIRequest.session_id == session_id,
                AIRequest.charged.is_(False),
                AIRequest.status != "in_progress",
            )
            .order_by(AIRequest.id.desc())
            .limit(MAX_UNCHARGED_ROWS_PER_SESSION)
        )
        db.execute(
            delete(AIRequest).where(
                AIRequest.session_id == session_id,
                AIRequest.charged.is_(False),
                AIRequest.status != "in_progress",
                AIRequest.id.not_in(keep),
            )
        )


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, AIError):
        return exc.code
    if isinstance(exc, ProviderError):
        return f"provider_{exc.kind.value}"
    return "internal_error"


def _day(now: datetime) -> str:
    return now.date().isoformat()


def _until_tomorrow(now: datetime) -> float:
    tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), now.tzinfo)
    return max(1.0, math.ceil((tomorrow - now).total_seconds()))
