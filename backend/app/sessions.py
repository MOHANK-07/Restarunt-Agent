"""Demo sessions: one per visitor, isolated from each other, ending after inactivity.

The browser holds a random 256-bit token in an HttpOnly cookie. The database
stores only the token's SHA-256 hash. Session data is only ever looked up
through the presented token, never through an identifier the client chooses,
so one visitor cannot read or change another visitor's session. Many sessions
may sit at the same table.

Every operation runs in one write transaction (``Database.write``), so the
expiry check, the session limit and the change they guard are atomic.
"""

import asyncio
import hashlib
import logging
import math
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Final

from sqlalchemy import delete, func, insert, literal, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.database import Database
from app.models import (
    MAX_GUESTS,
    MIN_GUESTS,
    TABLE_IDS,
    DemoSession,
    KitchenSeed,
    MenuItem,
    SessionInventory,
)
from app.redaction import describe_exception

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "baratie_session"
# The cookie is only sent to the API, never to page or asset requests.
SESSION_COOKIE_PATH = "/api"
TOKEN_BYTES = 32
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")  # secrets.token_urlsafe(32)
CLEANUP_INTERVAL_SECONDS = 60.0
DEFAULT_GUEST_COUNT = 1

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def is_well_formed_token(value: str | None) -> bool:
    return value is not None and _TOKEN_PATTERN.fullmatch(value) is not None


class _Unset(Enum):
    UNSET = "unset"


UNSET: Final = _Unset.UNSET


class SessionError(Exception):
    """Base for outcomes the API turns into error responses."""


class SessionRequired(SessionError):
    """No usable session cookie was sent. ``malformed`` when one was sent but is not a token."""

    def __init__(self, *, malformed: bool) -> None:
        super().__init__("session required")
        self.malformed = malformed


class SessionExpired(SessionError):
    """The token matches no active session: it expired, was reset, or the database was lost."""

    def __init__(self) -> None:
        super().__init__("session expired")


class SessionLimitReached(SessionError):
    """``max_active`` sessions are active. ``retry_after_seconds`` is when the oldest expires."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("session limit reached")
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class SessionView:
    public_id: str
    table_id: str | None
    guest_count: int
    created_at: datetime
    last_active_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class IssuedSession:
    """A new session and its token. The token goes into the cookie and nowhere else."""

    token: str
    session: SessionView
    # The public ID of the caller's session this one replaced (create or reset), if any.
    replaced_public_id: str | None = None


@dataclass(frozen=True, slots=True)
class ActiveSession:
    """The caller's resolved session inside an open write transaction (``SessionService.active``).

    ``session_id`` is the internal row id: never sent to clients or taken from them.
    """

    db: Session
    session_id: int
    now: datetime


@dataclass(frozen=True, slots=True)
class InventoryLine:
    food_id: str
    pieces_per_serving: int
    piece_name: tuple[str, str]
    ready_pieces: int
    makeable_pieces: int
    batch_pieces: int
    batch_minutes: int
    min_prep_minutes: int
    queue_delay_minutes: int
    availability: str


def _check_seating(table_id: str | _Unset | None, guest_count: int | _Unset) -> None:
    if table_id is not UNSET and table_id is not None and table_id not in TABLE_IDS:
        raise ValueError("unknown table")
    if guest_count is not UNSET and (
        isinstance(guest_count, bool)
        or not isinstance(guest_count, int)
        or not MIN_GUESTS <= guest_count <= MAX_GUESTS
    ):
        raise ValueError(f"guest count must be {MIN_GUESTS} to {MAX_GUESTS}")


class SessionService:
    def __init__(
        self,
        database: Database,
        *,
        idle_timeout: timedelta,
        max_active: int,
        clock: Clock = utc_now,
    ) -> None:
        if idle_timeout <= timedelta(0) or max_active < 1:
            raise ValueError("idle timeout and session limit must be positive")
        self._database = database
        self.idle_timeout = idle_timeout
        self.max_active = max_active
        self._clock = clock

    def create(
        self,
        presented_token: str | None = None,
        *,
        table_id: str | None = None,
        guest_count: int = DEFAULT_GUEST_COUNT,
    ) -> IssuedSession:
        """Start a session with fresh stock. A session the caller already holds is ended.

        Raises ``SessionLimitReached`` when ``max_active`` other sessions are active;
        the caller's old session is then kept.
        """
        _check_seating(table_id, guest_count)
        now = self._clock()
        with self._database.write() as db:
            self._delete_expired(db, now)
            replaced: str | None = None
            if presented_token is not None and is_well_formed_token(presented_token):
                presented_hash = hash_token(presented_token)
                replaced = db.scalar(
                    select(DemoSession.public_id).where(DemoSession.token_hash == presented_hash)
                )
                db.execute(delete(DemoSession).where(DemoSession.token_hash == presented_hash))
            active = db.scalar(select(func.count()).select_from(DemoSession)) or 0
            if active >= self.max_active:
                oldest = db.scalar(select(func.min(DemoSession.last_seen_at)))
                raise SessionLimitReached(self._seconds_until_expiry(oldest, now))
            issued = self._insert(db, now, table_id, guest_count)
        return replace(issued, replaced_public_id=replaced)

    def current(self, token: str | None) -> SessionView:
        """The caller's session. Counts as activity, so it extends the idle timeout."""
        token_hash = self._token_hash(token)
        now = self._clock()
        with self._database.write() as db:
            row = self._resolve(db, token_hash, now)
            if row is not None:
                row.last_seen_at = now
                view = self._view(row)
        if row is None:
            raise SessionExpired()
        return view

    def update_seating(
        self,
        token: str | None,
        *,
        table_id: str | _Unset | None = UNSET,
        guest_count: int | _Unset = UNSET,
    ) -> SessionView:
        """Change the caller's table and/or guest count. Other sessions may share the table."""
        _check_seating(table_id, guest_count)
        token_hash = self._token_hash(token)
        now = self._clock()
        with self._database.write() as db:
            row = self._resolve(db, token_hash, now)
            if row is not None:
                if table_id is not UNSET:
                    row.table_id = table_id
                if guest_count is not UNSET:
                    row.guest_count = guest_count
                row.last_seen_at = now
                view = self._view(row)
        if row is None:
            raise SessionExpired()
        return view

    def reset(self, token: str | None) -> IssuedSession:
        """Replace the caller's session with a new one: new token, fresh stock, same seating.

        The old token stops working at once. Does not count against the session
        limit, because one session replaces another in the same transaction.
        """
        token_hash = self._token_hash(token)
        now = self._clock()
        with self._database.write() as db:
            row = self._resolve(db, token_hash, now)
            if row is not None:
                table_id, guest_count, replaced = row.table_id, row.guest_count, row.public_id
                db.execute(delete(DemoSession).where(DemoSession.id == row.id))
                issued = self._insert(db, now, table_id, guest_count)
        if row is None:
            raise SessionExpired()
        return replace(issued, replaced_public_id=replaced)

    def peek(self, token: str | None) -> SessionView:
        """The caller's session, read only: not counted as activity, so the idle timeout
        is not extended (the workflow history and its live stream use it). Raises
        ``SessionRequired`` or ``SessionExpired`` like the other operations."""
        token_hash = self._token_hash(token)
        now = self._clock()
        with self._database.read() as db:
            row = db.scalar(select(DemoSession).where(DemoSession.token_hash == token_hash))
            view = self._view(row) if row is not None else None
        if view is None or now >= view.expires_at:
            raise SessionExpired()
        return view

    def is_active(self, public_id: str) -> bool:
        """Whether the session has not ended. Reads only; extends nothing."""
        cutoff = self._clock() - self.idle_timeout
        with self._database.read() as db:
            found = db.scalar(
                select(DemoSession.id).where(
                    DemoSession.public_id == public_id, DemoSession.last_seen_at > cutoff
                )
            )
        return found is not None

    @contextmanager
    def active(self, token: str | None) -> Iterator[ActiveSession]:
        """A write transaction on the caller's active session, for services built on sessions.

        Counts as activity. Everything the block writes commits together, and anything
        it raises rolls the whole transaction back. Raises ``SessionRequired`` or
        ``SessionExpired`` like the other operations.
        """
        token_hash = self._token_hash(token)
        now = self._clock()
        with self._database.write() as db:
            row = self._resolve(db, token_hash, now)
            if row is not None:
                row.last_seen_at = now
                yield ActiveSession(db=db, session_id=row.id, now=now)
                return
        raise SessionExpired()

    def inventory(self, token: str | None) -> tuple[InventoryLine, ...]:
        """The caller's own kitchen stock for every dish, in menu order."""
        token_hash = self._token_hash(token)
        now = self._clock()
        with self._database.write() as db:
            row = self._resolve(db, token_hash, now)
            if row is not None:
                row.last_seen_at = now
                result = db.execute(
                    select(SessionInventory, KitchenSeed, MenuItem)
                    .join(KitchenSeed, KitchenSeed.menu_item_id == SessionInventory.menu_item_id)
                    .join(MenuItem, MenuItem.id == SessionInventory.menu_item_id)
                    .where(SessionInventory.session_id == row.id)
                    .order_by(MenuItem.position)
                )
                lines = tuple(
                    InventoryLine(
                        food_id=item.id,
                        pieces_per_serving=item.pieces_per_serving,
                        piece_name=(item.piece_name_one, item.piece_name_many),
                        ready_pieces=stock.ready_pieces,
                        makeable_pieces=stock.makeable_pieces,
                        batch_pieces=seed.batch_pieces,
                        batch_minutes=seed.batch_minutes,
                        min_prep_minutes=seed.min_prep_minutes,
                        queue_delay_minutes=stock.queue_delay_minutes,
                        availability=stock.availability,
                    )
                    for stock, seed, item in result
                )
        if row is None:
            raise SessionExpired()
        return lines

    def cleanup_expired(self) -> int:
        """Delete expired sessions and their data. Returns how many were removed."""
        now = self._clock()
        with self._database.write() as db:
            return self._delete_expired(db, now)

    def active_public_ids(self) -> frozenset[str]:
        """Public IDs of the sessions that have not expired. Reads only; extends nothing."""
        cutoff = self._clock() - self.idle_timeout
        with self._database.read() as db:
            ids = db.scalars(select(DemoSession.public_id).where(DemoSession.last_seen_at > cutoff))
            return frozenset(ids)

    def active_count(self) -> int:
        cutoff = self._clock() - self.idle_timeout
        with self._database.read() as db:
            count = db.scalar(
                select(func.count())
                .select_from(DemoSession)
                .where(DemoSession.last_seen_at > cutoff)
            )
        return count or 0

    # Internals. Each runs inside the caller's transaction.

    @staticmethod
    def _token_hash(token: str | None) -> str:
        if token is None or token == "":
            raise SessionRequired(malformed=False)
        if not is_well_formed_token(token):
            raise SessionRequired(malformed=True)
        return hash_token(token)

    def _resolve(self, db: Session, token_hash: str, now: datetime) -> DemoSession | None:
        """The active session for ``token_hash``. An expired one is deleted on the spot."""
        row = db.scalar(select(DemoSession).where(DemoSession.token_hash == token_hash))
        if row is None:
            return None
        if now >= row.last_seen_at + self.idle_timeout:
            db.execute(delete(DemoSession).where(DemoSession.id == row.id))
            return None
        return row

    def _delete_expired(self, db: Session, now: datetime) -> int:
        cutoff = now - self.idle_timeout
        result = db.execute(delete(DemoSession).where(DemoSession.last_seen_at <= cutoff))
        return result.rowcount or 0

    def _insert(
        self, db: Session, now: datetime, table_id: str | None, guest_count: int
    ) -> IssuedSession:
        token = new_token()
        row = DemoSession(
            public_id=uuid.uuid4().hex,
            token_hash=hash_token(token),
            table_id=table_id,
            guest_count=guest_count,
            created_at=now,
            last_seen_at=now,
        )
        db.add(row)
        db.flush()
        db.execute(
            insert(SessionInventory).from_select(
                [
                    "session_id",
                    "menu_item_id",
                    "ready_pieces",
                    "makeable_pieces",
                    "queue_delay_minutes",
                    "availability",
                ],
                select(
                    literal(row.id),
                    KitchenSeed.menu_item_id,
                    KitchenSeed.ready_pieces,
                    KitchenSeed.makeable_pieces,
                    KitchenSeed.queue_delay_minutes,
                    KitchenSeed.availability,
                ),
            )
        )
        return IssuedSession(token=token, session=self._view(row))

    def _view(self, row: DemoSession) -> SessionView:
        return SessionView(
            public_id=row.public_id,
            table_id=row.table_id,
            guest_count=row.guest_count,
            created_at=row.created_at,
            last_active_at=row.last_seen_at,
            expires_at=row.last_seen_at + self.idle_timeout,
        )

    def _seconds_until_expiry(self, oldest: datetime | None, now: datetime) -> int:
        if oldest is None:
            return 1
        return max(1, math.ceil((oldest + self.idle_timeout - now).total_seconds()))


async def run_cleanup_loop(
    service: SessionService,
    interval_seconds: float = CLEANUP_INTERVAL_SECONDS,
    *,
    after_cleanup: Callable[[], Awaitable[object]] | None = None,
) -> None:
    """Delete expired sessions every ``interval_seconds`` until cancelled.

    ``after_cleanup`` runs after each pass, on the event loop; the app uses it to
    drop the conversation memory of sessions that ended.
    """
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            removed = await run_in_threadpool(service.cleanup_expired)
        except Exception as exc:
            logger.warning("Expired session cleanup failed: %s", describe_exception(exc))
            continue
        if removed:
            logger.info("Removed %d expired demo sessions", removed)
        if after_cleanup is not None:
            try:
                await after_cleanup()
            except Exception as exc:
                logger.warning("Session memory cleanup failed: %s", describe_exception(exc))
