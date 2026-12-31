"""SQLite engine, versioned schema bootstrap, seed data and readiness check.

The database holds temporary demo data on an ephemeral disk, so every start
must be able to create it from nothing, and upgrade a file left by an older
version of the app without losing its rows.

Schema changes are numbered steps in ``MIGRATIONS``. To change the schema:
bump ``SCHEMA_VERSION``, add a step from the previous version that creates or
alters exactly what changed, and add a test that upgrades a file of the old shape.
"""

import logging
import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import (
    URL,
    Connection,
    Engine,
    create_engine,
    delete,
    event,
    inspect,
    select,
    true,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from sqlalchemy.pool import ConnectionPoolEntry

from app.models import (
    MAX_INSTRUCTIONS_CHARS,
    AIDailyUsage,
    AIRequest,
    AppMetadata,
    Base,
    DemoSession,
    KitchenCommit,
    KitchenSeed,
    MenuItem,
    Order,
    OrderDraft,
    OrderItem,
    ServiceRequest,
    SessionInventory,
    SessionPreference,
)
from app.redaction import SafeMessageError
from app.seed import CATALOG_VERSION, KITCHEN_SEED, MENU_SEED, validate_seed

__all__ = [
    "SCHEMA_VERSION",
    "AppMetadata",
    "Database",
    "DatabaseInitError",
    "InitResult",
]

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "9"
SCHEMA_VERSION_KEY = "schema_version"
BUSY_TIMEOUT_SECONDS = 5
_BEGIN_MODE = "baratie_begin_mode"

SCHEMA_VERSION_QUERY = select(AppMetadata.value).where(AppMetadata.key == SCHEMA_VERSION_KEY)


class DatabaseInitError(SafeMessageError, RuntimeError):
    """The database exists but cannot be used by this version of the app."""


@dataclass(frozen=True, slots=True)
class InitResult:
    previous_version: str | None  # None when the schema was created from nothing
    schema_version: str
    catalog_version: str
    menu_items: int


def _upgrade_1_to_2(connection: Connection) -> None:
    """Phase 2: menu catalog, kitchen seed, demo sessions and per-session stock."""
    tables = [MenuItem, KitchenSeed, DemoSession, SessionInventory]
    Base.metadata.create_all(connection, tables=[table.__table__ for table in tables])


def _upgrade_2_to_3(connection: Connection) -> None:
    """Phase 3: idempotency records for kitchen stock deductions. Existing rows are kept."""
    Base.metadata.create_all(connection, tables=[KitchenCommit.__table__])


def _upgrade_3_to_4(connection: Connection) -> None:
    """Phase 4: AI request records and daily provider usage. Existing rows are kept."""
    Base.metadata.create_all(connection, tables=[AIRequest.__table__, AIDailyUsage.__table__])


def _upgrade_4_to_5(connection: Connection) -> None:
    """Phase 6: constraints each session's guest stated. Existing rows are kept."""
    Base.metadata.create_all(connection, tables=[SessionPreference.__table__])


def _upgrade_5_to_6(connection: Connection) -> None:
    """Phase 6: assistant draft orders and simulated service requests. Rows are kept."""
    Base.metadata.create_all(connection, tables=[OrderDraft.__table__, ServiceRequest.__table__])


def _upgrade_6_to_7(connection: Connection) -> None:
    """Phase 7: confirmed orders and their items. Existing rows are kept."""
    Base.metadata.create_all(connection, tables=[Order.__table__, OrderItem.__table__])


def _upgrade_7_to_8(connection: Connection) -> None:
    """Phase 7: special instructions on drafts and orders. Existing rows get none.

    Earlier steps create tables from the current models, which already have the
    column, so it is only added where it is missing.
    """
    for table in (OrderDraft.__tablename__, Order.__tablename__):
        present = {column["name"] for column in inspect(connection).get_columns(table)}
        if "special_instructions" in present:
            continue
        connection.exec_driver_sql(
            f"ALTER TABLE {table} ADD COLUMN special_instructions "
            f"VARCHAR({MAX_INSTRUCTIONS_CHARS}) DEFAULT '' NOT NULL"
        )


def _upgrade_8_to_9(connection: Connection) -> None:
    """Phase 11: the unverified diets a guest stated, with their other constraints.

    Existing rows get NULL (no diet stated). Added only where missing, as in 7 to 8.
    """
    table = SessionPreference.__tablename__
    present = {column["name"] for column in inspect(connection).get_columns(table)}
    if "diets" not in present:
        connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN diets JSON")


# Stored version -> (next version, step). Each step runs inside the startup transaction.
MIGRATIONS: dict[str, tuple[str, Callable[[Connection], None]]] = {
    "1": ("2", _upgrade_1_to_2),
    "2": ("3", _upgrade_2_to_3),
    "3": ("4", _upgrade_3_to_4),
    "4": ("5", _upgrade_4_to_5),
    "5": ("6", _upgrade_5_to_6),
    "6": ("7", _upgrade_6_to_7),
    "7": ("8", _upgrade_7_to_8),
    "8": ("9", _upgrade_8_to_9),
}


def _configure_connection(
    dbapi_connection: sqlite3.Connection, _record: ConnectionPoolEntry
) -> None:
    # SQLAlchemy emits BEGIN itself (see `_begin`): sqlite3's legacy mode would run
    # DDL outside transactions and could not take the write lock up front.
    dbapi_connection.isolation_level = None
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL lets readers continue while a request writes; NORMAL sync is enough for demo data.
        _enable_wal(cursor)
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


def _enable_wal(cursor: sqlite3.Cursor) -> None:
    # Switching a new file to WAL needs a brief exclusive lock, and SQLite reports
    # "database is locked" at once instead of waiting. That happens when two
    # processes create the same file together, so retry within the busy timeout.
    deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
    while True:
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            busy = exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY
            if not busy or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _begin(connection: Connection) -> None:
    immediate = connection.get_execution_options().get(_BEGIN_MODE) == "IMMEDIATE"
    connection.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")


def _file_identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_dev, stat.st_ino


class Database:
    """Owns the SQLAlchemy engine for one SQLite file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.engine: Engine = create_engine(
            URL.create("sqlite+pysqlite", database=str(path)),
            connect_args={"timeout": BUSY_TIMEOUT_SECONDS},
            # Keeps bound values (session token hashes, request data) out of exception text.
            hide_parameters=True,
        )
        event.listen(self.engine, "connect", _configure_connection)
        event.listen(self.engine, "begin", _begin)
        self._writer = self.engine.execution_options(**{_BEGIN_MODE: "IMMEDIATE"})
        self._file_identity: tuple[int, int] | None = None

    @contextmanager
    def read(self) -> Iterator[Session]:
        """A read transaction. Commits on success, rolls back on error."""
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            yield session

    @contextmanager
    def write(self) -> Iterator[Session]:
        """A write transaction holding SQLite's write lock from its first statement.

        Writers queue for the lock (up to ``BUSY_TIMEOUT_SECONDS``) instead of
        failing midway, so read-then-write checks such as the session limit are
        atomic across concurrent requests.
        """
        with Session(self._writer, expire_on_commit=False) as session, session.begin():
            yield session

    def initialize(self) -> InitResult:
        """Create or upgrade the schema and load the seed data. Safe on every start.

        Runs in one transaction: a failed upgrade leaves the file as it was.
        """
        validate_seed()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._writer.begin() as connection:
            stored = _stored_schema_version(connection)
            if stored is None:
                Base.metadata.create_all(connection)
            else:
                _upgrade(connection, stored)
            connection.execute(
                sqlite_insert(AppMetadata)
                .values(key=SCHEMA_VERSION_KEY, value=SCHEMA_VERSION)
                .on_conflict_do_update(
                    index_elements=[AppMetadata.key], set_={"value": SCHEMA_VERSION}
                )
            )
            menu_items = _sync_seed(connection)
        self._file_identity = _file_identity(self.path)
        return InitResult(
            previous_version=stored,
            schema_version=SCHEMA_VERSION,
            catalog_version=CATALOG_VERSION,
            menu_items=menu_items,
        )

    def is_ready(self) -> bool:
        """True when the file opened at startup is still there and answers a query."""
        if self._file_identity is not None and _file_identity(self.path) != self._file_identity:
            # Pooled connections may still read the deleted file; only a restart recovers.
            logger.warning(
                "Database readiness check failed: the database file is missing or was replaced"
            )
            return False
        try:
            with self.engine.connect() as connection:
                stored = connection.scalar(SCHEMA_VERSION_QUERY)
        except Exception as exc:  # any failure means "not ready"; never let a probe crash
            logger.warning("Database readiness check failed: %s", type(exc).__name__)
            return False
        if stored != SCHEMA_VERSION:
            logger.warning("Database readiness check failed: schema version missing or unexpected")
            return False
        return True

    def dispose(self) -> None:
        """Close every pooled connection."""
        self.engine.dispose()


def _stored_schema_version(connection: Connection) -> str | None:
    if not inspect(connection).has_table(AppMetadata.__tablename__):
        return None
    return connection.scalar(SCHEMA_VERSION_QUERY)


def _upgrade(connection: Connection, stored: str) -> None:
    version = stored
    while version != SCHEMA_VERSION:
        if version not in MIGRATIONS:
            shown = stored if len(stored) <= 20 and stored.isprintable() else "(unreadable)"
            raise DatabaseInitError(
                f"Database schema version {shown!r} cannot be used or upgraded by this "
                f"version of the app (expected {SCHEMA_VERSION!r}). The file only holds "
                "temporary demo data; remove it to start fresh."
            )
        version, step = MIGRATIONS[version]
        step(connection)
        logger.info("Database schema upgraded to version %s", version)


def _sync_seed(connection: Connection) -> int:
    """Make the catalog and kitchen seed tables match ``app.seed`` exactly.

    Existing sessions keep their own stock; they only gain rows for new dishes.
    """
    ids = [item.id for item in MENU_SEED]
    # Cascades to the kitchen seed and session stock of dishes no longer on the menu.
    connection.execute(delete(MenuItem).where(MenuItem.id.not_in(ids)))
    # Move positions out of the way so reordering cannot clash with the unique index.
    connection.execute(update(MenuItem).values(position=-MenuItem.position - 1))

    menu_rows = [
        {
            "id": item.id,
            "position": position,
            "name": item.name,
            "description": item.description,
            "price_paise": item.price_paise,
            "category": item.category,
            "food_type": item.food_type,
            "image": item.image,
            "thumbnail": item.thumbnail,
            "preparation_minutes": item.preparation_minutes,
            "serving_unit": item.serving_unit,
            "pieces_per_serving": item.pieces_per_serving,
            "piece_name_one": item.piece_name[0],
            "piece_name_many": item.piece_name[1],
            "is_best_seller": item.is_best_seller,
            "is_available": item.is_available,
            "tags": list(item.tags),
            "spice_level": item.spice_level,
        }
        for position, item in enumerate(MENU_SEED)
    ]
    _upsert(connection, MenuItem, menu_rows, key="id")

    kitchen_rows = [
        {
            "menu_item_id": row.menu_item_id,
            "ready_pieces": row.ready,
            "makeable_pieces": row.makeable,
            "batch_pieces": row.batch_pieces,
            "batch_minutes": row.batch_minutes,
            "min_prep_minutes": row.min_prep_minutes,
            "queue_delay_minutes": row.queue_delay_minutes,
            "availability": row.availability,
        }
        for row in KITCHEN_SEED
    ]
    _upsert(connection, KitchenSeed, kitchen_rows, key="menu_item_id")

    connection.execute(
        sqlite_insert(SessionInventory)
        .from_select(
            [
                "session_id",
                "menu_item_id",
                "ready_pieces",
                "makeable_pieces",
                "queue_delay_minutes",
                "availability",
            ],
            select(
                DemoSession.id,
                KitchenSeed.menu_item_id,
                KitchenSeed.ready_pieces,
                KitchenSeed.makeable_pieces,
                KitchenSeed.queue_delay_minutes,
                KitchenSeed.availability,
            )
            .join(KitchenSeed, true())  # every session x every dish
            # SQLite needs a WHERE here to tell ON CONFLICT apart from a join's ON.
            .where(true()),
        )
        .on_conflict_do_nothing()
    )
    return len(menu_rows)


def _upsert(
    connection: Connection, model: type[Base], rows: list[dict[str, object]], key: str
) -> None:
    statement = sqlite_insert(model).values(rows)
    columns = [column for column in rows[0] if column != key]
    connection.execute(
        statement.on_conflict_do_update(
            index_elements=[key], set_={column: statement.excluded[column] for column in columns}
        )
    )
