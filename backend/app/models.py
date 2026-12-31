"""Database tables.

- ``app_metadata``: facts about the database itself, such as its schema version.
- ``menu_items`` and ``kitchen_seed``: the shared catalog and each dish's starting
  kitchen stock. Written only from ``app.seed`` at startup; requests never change them.
- ``demo_sessions`` and ``session_inventory``: one row per visitor session and
  that session's own mutable stock. Deleting a session deletes its stock.
- ``kitchen_commits``: one row per successful stock deduction, keyed by the
  session and the caller's idempotency key, so a repeated confirmation never
  deducts twice. Deleting a session deletes its commits.
- ``ai_requests``: one row per customer message sent to the AI assistant, keyed
  by the session and the caller's request key. It holds the outcome and usage,
  never the message text. Deleting a session deletes its rows.
- ``ai_daily_usage``: provider calls and tokens per UTC day across all visitors,
  for the daily spending cap. Not tied to sessions.
- ``session_preferences``: what the guest explicitly stated during one session
  (allergies, vegetarian and spice preferences), so it survives a restart that
  loses the conversation memory. Deleting a session (expiry or reset) deletes it.
- ``order_drafts``: one session's editable draft order, from the assistant or the
  order review (dishes, servings and the guest's special instructions; prices are
  always quoted from the catalog). Never confirmed or deducted here. Deleting a
  session deletes it.
- ``service_requests``: simulated table service requests (water, tissues,
  cleaning, cutlery, bill), keyed by the session and the caller's request key.
  Deleting a session deletes them.
- ``orders`` and ``order_items``: orders the customer explicitly confirmed, written
  by ``app.ordering`` in the same transaction as their stock deduction. One order
  per reviewed draft and per idempotency key in a session. Orders keep the special
  instructions confirmed, and items the name, price and serving choice confirmed
  (split or together), so a later catalog change does not rewrite a placed order.
  Deleting a session deletes them.

Money is integer paise. Stock quantities are integer pieces (see ``app.seed.kitchen``).
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Dialect,
    ForeignKey,
    Index,
    String,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# The CHECK constraints below use the same value lists as the seed data.
from app.seed.kitchen import AVAILABILITY_VALUES
from app.seed.menu import CATEGORIES, FOOD_TYPES

TABLE_IDS = tuple(f"T{number}" for number in range(1, 8))
MIN_GUESTS = 1
MAX_GUESTS = 4
# Matches the frontend's limit (src/store/restaurantStore.ts, setSpecialInstructions).
MAX_INSTRUCTIONS_CHARS = 300


def _sql_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


class UtcDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes, stored as naive UTC (SQLite has no time zones)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> Any:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetimes are not stored; pass an aware UTC datetime")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    """Declarative base for every table."""


class AppMetadata(Base):
    """Facts about the database itself, such as its schema version. Not business data."""

    __tablename__ = "app_metadata"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255))


class MenuItem(Base):
    """One dish of the shared catalog, with the frontend's presentation fields."""

    __tablename__ = "menu_items"
    __table_args__ = (
        CheckConstraint("price_paise > 0", name="price_positive"),
        CheckConstraint("pieces_per_serving > 0", name="pieces_per_serving_positive"),
        CheckConstraint("preparation_minutes > 0", name="preparation_positive"),
        CheckConstraint("spice_level BETWEEN 0 AND 3", name="spice_level_range"),
        CheckConstraint(f"category IN ({_sql_list(CATEGORIES)})", name="category_known"),
        CheckConstraint(f"food_type IN ({_sql_list(FOOD_TYPES)})", name="food_type_known"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Menu order, as in the frontend.
    position: Mapped[int] = mapped_column(unique=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(300))
    price_paise: Mapped[int]
    category: Mapped[str] = mapped_column(String(32))
    food_type: Mapped[str] = mapped_column(String(16))
    image: Mapped[str] = mapped_column(String(200))
    thumbnail: Mapped[str] = mapped_column(String(200))
    preparation_minutes: Mapped[int]
    serving_unit: Mapped[str] = mapped_column(String(50))
    pieces_per_serving: Mapped[int]
    piece_name_one: Mapped[str] = mapped_column(String(50))
    piece_name_many: Mapped[str] = mapped_column(String(50))
    is_best_seller: Mapped[bool]
    is_available: Mapped[bool]
    tags: Mapped[list[str]] = mapped_column(JSON)
    spice_level: Mapped[int]


class KitchenSeed(Base):
    """Starting stock for one dish, copied into every new session."""

    __tablename__ = "kitchen_seed"
    __table_args__ = (
        CheckConstraint("ready_pieces >= 0", name="seed_ready_not_negative"),
        CheckConstraint("makeable_pieces >= 0", name="seed_makeable_not_negative"),
        CheckConstraint("batch_pieces > 0", name="batch_pieces_positive"),
        CheckConstraint("batch_minutes > 0", name="batch_minutes_positive"),
        CheckConstraint("min_prep_minutes >= 0", name="min_prep_not_negative"),
        CheckConstraint("queue_delay_minutes >= 0", name="seed_queue_not_negative"),
        CheckConstraint(
            f"availability IN ({_sql_list(AVAILABILITY_VALUES)})", name="seed_availability_known"
        ),
    )

    menu_item_id: Mapped[str] = mapped_column(
        ForeignKey("menu_items.id", ondelete="CASCADE"), primary_key=True
    )
    ready_pieces: Mapped[int]
    makeable_pieces: Mapped[int]
    batch_pieces: Mapped[int]
    batch_minutes: Mapped[int]
    min_prep_minutes: Mapped[int]
    queue_delay_minutes: Mapped[int]
    availability: Mapped[str] = mapped_column(String(32))


class DemoSession(Base):
    """One visitor's demo session. The cookie token is stored only as a SHA-256 hash."""

    __tablename__ = "demo_sessions"
    __table_args__ = (
        CheckConstraint(
            f"table_id IS NULL OR table_id IN ({_sql_list(TABLE_IDS)})", name="table_known"
        ),
        CheckConstraint(
            f"guest_count BETWEEN {MIN_GUESTS} AND {MAX_GUESTS}", name="guest_count_range"
        ),
        Index("ix_demo_sessions_last_seen_at", "last_seen_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Non-secret identifier for the API and logs. It grants no access.
    public_id: Mapped[str] = mapped_column(String(32), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # Many sessions may pick the same table: there is no occupancy.
    table_id: Mapped[str | None] = mapped_column(String(4))
    guest_count: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)


class SessionInventory(Base):
    """One session's mutable stock for one dish. Static kitchen facts stay in ``kitchen_seed``."""

    __tablename__ = "session_inventory"
    __table_args__ = (
        CheckConstraint("ready_pieces >= 0", name="ready_not_negative"),
        CheckConstraint("makeable_pieces >= 0", name="makeable_not_negative"),
        CheckConstraint("queue_delay_minutes >= 0", name="queue_not_negative"),
        CheckConstraint(
            f"availability IN ({_sql_list(AVAILABILITY_VALUES)})", name="availability_known"
        ),
    )

    session_id: Mapped[int] = mapped_column(
        ForeignKey("demo_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    menu_item_id: Mapped[str] = mapped_column(
        ForeignKey("menu_items.id", ondelete="CASCADE"), primary_key=True
    )
    ready_pieces: Mapped[int]
    makeable_pieces: Mapped[int]
    queue_delay_minutes: Mapped[int]
    availability: Mapped[str] = mapped_column(String(32))


class KitchenCommit(Base):
    """One successful stock deduction for a session, written by ``app.kitchen_service``.

    ``request_hash`` identifies what was asked (dishes, servings and the reviewed
    plan), so reusing a key for a different request is refused. ``result`` holds
    the deduction as returned to the caller, so a repeat returns it unchanged.
    """

    __tablename__ = "kitchen_commits"
    __table_args__ = (UniqueConstraint("session_id", "idempotency_key", name="commit_key_unique"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("demo_sessions.id", ondelete="CASCADE"), index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    review_fingerprint: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)


AI_REQUEST_STATUSES = ("in_progress", "completed", "failed")


class AIRequest(Base):
    """One customer message to the AI assistant, written by ``app.llm.usage``.

    ``request_hash`` is a SHA-256 of the message, so reusing a key for another
    message is refused; the text itself is not stored. ``charged`` is true while
    the request is in progress (a reserved message) and afterwards only if a
    provider was actually called.
    """

    __tablename__ = "ai_requests"
    __table_args__ = (
        UniqueConstraint("session_id", "request_key", name="ai_request_key_unique"),
        CheckConstraint(
            f"status IN ({_sql_list(AI_REQUEST_STATUSES)})", name="ai_request_status_known"
        ),
        CheckConstraint("provider_calls >= 0", name="ai_request_calls_not_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("demo_sessions.id", ondelete="CASCADE"))
    request_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    charged: Mapped[bool]
    provider_calls: Mapped[int]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class AIDailyUsage(Base):
    """Provider calls and reported tokens for one UTC day, across every visitor."""

    __tablename__ = "ai_daily_usage"
    __table_args__ = (
        CheckConstraint("provider_calls >= 0", name="daily_calls_not_negative"),
        CheckConstraint("input_tokens >= 0", name="daily_input_not_negative"),
        CheckConstraint("output_tokens >= 0", name="daily_output_not_negative"),
    )

    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD, UTC
    provider_calls: Mapped[int]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]


SPICE_PREFERENCES = ("not_spicy", "mild", "spicy", "very_spicy")


class SessionPreference(Base):
    """Constraints the guest stated in one session, written by ``app.orchestration.preferences``.

    ``allergies`` holds canonical allergen names only, never free text; ``diets`` the
    unverified diets the guest said they follow (``UnverifiedDiet`` names), NULL in rows
    from before schema 9. Only the caller's own session row is ever read or written.
    """

    __tablename__ = "session_preferences"
    __table_args__ = (
        CheckConstraint("food_type IS NULL OR food_type = 'veg'", name="preference_food_type"),
        CheckConstraint(
            f"spice IS NULL OR spice IN ({_sql_list(SPICE_PREFERENCES)})", name="preference_spice"
        ),
    )

    session_id: Mapped[int] = mapped_column(
        ForeignKey("demo_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    allergies: Mapped[list[str]] = mapped_column(JSON)
    allergy_mentioned: Mapped[bool]
    food_type: Mapped[str | None] = mapped_column(String(8))
    spice: Mapped[str | None] = mapped_column(String(16))
    diets: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)


class OrderDraft(Base):
    """One session's editable draft, written by ``app.drafts``. Prices are never stored.

    ``lines`` is a list of ``{"food_id", "servings"}``. ``request_keys`` holds the
    most recent request keys already applied, so a repeated change is not applied twice.
    ``special_instructions`` is the guest's note for the kitchen, normalized by
    ``app.drafts.normalize_instructions``; changing it is a new revision too.
    """

    __tablename__ = "order_drafts"
    __table_args__ = (CheckConstraint("revision >= 0", name="draft_revision_not_negative"),)

    session_id: Mapped[int] = mapped_column(
        ForeignKey("demo_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    lines: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    revision: Mapped[int]
    request_keys: Mapped[list[str]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)
    special_instructions: Mapped[str] = mapped_column(
        String(MAX_INSTRUCTIONS_CHARS), default="", server_default=""
    )


SERVICE_KINDS = ("water", "tissues", "cleaning", "cutlery", "bill")
SERVICE_SOURCES = ("button", "assistant")


class ServiceRequest(Base):
    """One simulated table service request, written by ``app.table_service``."""

    __tablename__ = "service_requests"
    __table_args__ = (
        UniqueConstraint("session_id", "request_key", name="service_request_key_unique"),
        CheckConstraint(f"kind IN ({_sql_list(SERVICE_KINDS)})", name="service_kind_known"),
        CheckConstraint(f"source IN ({_sql_list(SERVICE_SOURCES)})", name="service_source_known"),
        CheckConstraint(f"table_id IN ({_sql_list(TABLE_IDS)})", name="service_table_known"),
        Index("ix_service_requests_session_kind", "session_id", "kind", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("demo_sessions.id", ondelete="CASCADE"))
    request_key: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))
    table_id: Mapped[str] = mapped_column(String(4))
    source: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)


SERVING_CHOICES = ("standard", "split", "together")


class Order(Base):
    """One confirmed order, written by ``app.ordering`` with its stock deduction.

    ``review_id`` and ``review_version`` name the review the customer confirmed;
    ``idempotency_key`` is the caller's key for the confirmation. Both are unique
    within the session, so a repeated or competing confirmation never stores a
    second order.
    """

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("session_id", "idempotency_key", name="order_key_unique"),
        UniqueConstraint("session_id", "review_id", name="order_review_unique"),
        CheckConstraint(f"table_id IN ({_sql_list(TABLE_IDS)})", name="order_table_known"),
        CheckConstraint(
            f"guest_count BETWEEN {MIN_GUESTS} AND {MAX_GUESTS}", name="order_guest_count_range"
        ),
        CheckConstraint("total_servings > 0", name="order_servings_positive"),
        CheckConstraint("total_paise >= 0", name="order_total_not_negative"),
        CheckConstraint("estimated_minutes >= 0", name="order_minutes_not_negative"),
        CheckConstraint("review_version > 0", name="order_review_version_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Shown to the customer and used to ask for status. It grants no access.
    public_id: Mapped[str] = mapped_column(String(32), unique=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("demo_sessions.id", ondelete="CASCADE"), index=True
    )
    review_id: Mapped[str] = mapped_column(String(32))
    review_version: Mapped[int]
    idempotency_key: Mapped[str] = mapped_column(String(128))
    kitchen_commit_id: Mapped[int] = mapped_column(
        ForeignKey("kitchen_commits.id", ondelete="CASCADE"), unique=True
    )
    table_id: Mapped[str] = mapped_column(String(4))
    guest_count: Mapped[int]
    total_servings: Mapped[int]
    total_paise: Mapped[int]
    estimated_minutes: Mapped[int]
    review_fingerprint: Mapped[str] = mapped_column(String(64))
    placed_at: Mapped[datetime] = mapped_column(UtcDateTime)
    special_instructions: Mapped[str] = mapped_column(
        String(MAX_INSTRUCTIONS_CHARS), default="", server_default=""
    )


class OrderItem(Base):
    """One dish of a confirmed order, as confirmed. Not linked to the live catalog."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("servings > 0", name="item_servings_positive"),
        CheckConstraint("pieces > 0", name="item_pieces_positive"),
        CheckConstraint("unit_price_paise >= 0", name="item_price_not_negative"),
        CheckConstraint("subtotal_paise >= 0", name="item_subtotal_not_negative"),
        CheckConstraint("from_ready_pieces >= 0", name="item_ready_not_negative"),
        CheckConstraint("fresh_pieces >= 0", name="item_fresh_not_negative"),
        CheckConstraint("from_ready_pieces + fresh_pieces = pieces", name="item_pieces_planned"),
        CheckConstraint(f"serving IN ({_sql_list(SERVING_CHOICES)})", name="item_serving_known"),
    )

    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    food_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(100))
    servings: Mapped[int]
    pieces: Mapped[int]
    unit_price_paise: Mapped[int]
    subtotal_paise: Mapped[int]
    from_ready_pieces: Mapped[int]
    fresh_pieces: Mapped[int]
    # "split": ready pieces after ``ready_minutes``, the rest after ``minutes``.
    serving: Mapped[str] = mapped_column(String(16))
    ready_minutes: Mapped[int | None]
    minutes: Mapped[int]
