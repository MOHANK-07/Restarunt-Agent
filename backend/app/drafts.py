"""The session's editable draft order, one per session. Never confirmed or deducted here.

The assistant changes it by explicit request, and the order review
(``app.ordering``) replaces it with the order the guest submits. A draft holds
dishes and servings only. Every read prices it again from the
catalog (``app.pricing.quote_cart``), so a total is never stored or taken from a
client. Changes are explicit operations, validated here on the server:

- ``add``: servings of a dish, added to any already in the draft;
- ``set``: a dish's servings (the dish is added if it is not there yet);
- ``remove``: a dish;
- ``clear``: every dish.

Each dish is 1 to ``MAX_SERVINGS_PER_ITEM`` servings, a draft holds at most
``MAX_CART_LINES`` dishes, and only dishes shown on the menu can be added. A change
that breaks a rule changes nothing and raises ``DraftRejected`` with a reason a
guest can read. Several operations from one request apply together or not at all.

Changes carry the caller's request key. The last ``REMEMBERED_KEYS`` keys are kept
with the draft, so a repeated request returns the current draft without applying
again (``replayed=True``).

The draft also holds the guest's special instructions for the kitchen (at most
``MAX_INSTRUCTIONS_CHARS`` characters, see ``normalize_instructions``). The order
review sets them; ``clear`` removes them with the dishes.

Service hours (``app.service_hours``) are checked for the guest's own changes (the
chat and ``PUT /api/assistant/draft``): a change that adds a dish, or more servings
of one, that the current service does not serve is refused (``not_served_now``) and
changes nothing. Removing dishes, fewer servings, clearing and repeating an applied
request always work. The order review (``app.ordering``) does not check them here:
it shows such a dish as unavailable and can never confirm it.

Stock is not checked, reserved or deducted, and nothing is ordered here. The
order review (``app.ordering``) starts from this draft and its revision: any
change, from chat or the review itself, gives a new revision, so a review of an
older revision cannot be confirmed. ``apply_in_session`` lets the review change
the draft only if it is still at the reviewed revision, in the caller's transaction.
"""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.kitchen_service import check_idempotency_key
from app.models import MAX_INSTRUCTIONS_CHARS, MenuItem, OrderDraft
from app.pricing import MAX_CART_LINES, MAX_SERVINGS_PER_ITEM, CartRequestLine, Quote, quote_cart
from app.service_hours import ServiceHours, ServiceMoment, not_served_text, resolve
from app.sessions import ActiveSession, SessionService

REMEMBERED_KEYS = 20

OpKind = Literal["add", "set", "remove", "clear"]


def normalize_instructions(text: str) -> str:
    """The note as stored: whitespace runs become one space, ends trimmed.

    Raises ``ValueError`` for control or format characters (other than whitespace)
    and for more than ``MAX_INSTRUCTIONS_CHARS`` characters after normalizing.
    """
    if not isinstance(text, str):
        raise TypeError("special instructions must be a str")
    if any(
        unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co", "Cn") and not char.isspace()
        for char in text
    ):
        raise ValueError("special instructions may not contain control characters")
    normalized = " ".join(text.split())
    if len(normalized) > MAX_INSTRUCTIONS_CHARS:
        raise ValueError(f"special instructions are at most {MAX_INSTRUCTIONS_CHARS} characters")
    return normalized


@dataclass(frozen=True, slots=True)
class DraftOp:
    kind: OpKind
    food_id: str | None = None
    servings: int = 1

    def __post_init__(self) -> None:
        if self.kind == "clear":
            if self.food_id is not None:
                raise ValueError("clear takes no dish")
            return
        if not isinstance(self.food_id, str) or not self.food_id:
            raise ValueError("this operation needs a dish")
        if isinstance(self.servings, bool) or not isinstance(self.servings, int):
            raise TypeError("servings must be an int")
        if self.kind in ("add", "set") and not 1 <= self.servings <= MAX_SERVINGS_PER_ITEM:
            raise ValueError(f"servings must be 1 to {MAX_SERVINGS_PER_ITEM}")


class DraftRejected(Exception):
    """A change that would break a draft rule. ``reason`` is a stable code."""

    def __init__(self, reason: str, message: str, food_id: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.message = message
        self.food_id = food_id


class DraftRevisionChanged(Exception):
    """The draft is no longer at the revision the caller expected. Nothing was changed."""

    def __init__(self) -> None:
        super().__init__("draft revision changed")


@dataclass(frozen=True, slots=True)
class DraftView:
    revision: int  # 0 for a draft that was never changed
    quote: Quote | None  # None when the draft is empty
    updated_at: datetime | None
    special_instructions: str = ""

    @property
    def empty(self) -> bool:
        return self.quote is None


@dataclass(frozen=True, slots=True)
class DraftChange:
    draft: DraftView
    replayed: bool  # the request key was already applied: nothing changed now
    changed: bool


def _lines(row: OrderDraft | None) -> list[CartRequestLine]:
    if row is None:
        return []
    return [
        CartRequestLine(food_id=line["food_id"], servings=line["servings"]) for line in row.lines
    ]


def _view(db: Session, row: OrderDraft | None) -> DraftView:
    lines = _lines(row)
    return DraftView(
        revision=row.revision if row is not None else 0,
        quote=quote_cart(db, lines) if lines else None,
        updated_at=row.updated_at if row is not None else None,
        special_instructions=row.special_instructions if row is not None else "",
    )


def apply_ops(
    current: Sequence[CartRequestLine], ops: Sequence[DraftOp], menu: dict[str, MenuItem]
) -> list[CartRequestLine]:
    """The draft after ``ops``, in order. Pure; raises ``DraftRejected``."""
    servings: dict[str, int] = {line.food_id: line.servings for line in current}
    for op in ops:
        if op.kind == "clear":
            servings.clear()
            continue
        assert op.food_id is not None
        item = menu.get(op.food_id)
        if item is None:
            raise DraftRejected("unknown_dish", "That dish is not on the menu.", op.food_id)
        if op.kind == "remove":
            if op.food_id not in servings:
                raise DraftRejected(
                    "not_in_draft", f"{item.name} is not in your draft.", op.food_id
                )
            del servings[op.food_id]
            continue
        if not item.is_available and op.food_id not in servings:
            raise DraftRejected(
                "not_on_menu", f"{item.name} is not on the menu right now.", op.food_id
            )
        total = servings.get(op.food_id, 0) + op.servings if op.kind == "add" else op.servings
        if total > MAX_SERVINGS_PER_ITEM:
            raise DraftRejected(
                "too_many_servings",
                f"A draft can hold at most {MAX_SERVINGS_PER_ITEM} servings of {item.name}.",
                op.food_id,
            )
        servings[op.food_id] = total
        if len(servings) > MAX_CART_LINES:
            raise DraftRejected(
                "too_many_dishes", f"A draft can hold at most {MAX_CART_LINES} dishes."
            )
    return [CartRequestLine(food_id=food_id, servings=count) for food_id, count in servings.items()]


def _check_hours(
    before: Sequence[CartRequestLine],
    after: Sequence[CartRequestLine],
    menu: dict[str, MenuItem],
    service: ServiceMoment,
) -> None:
    """Refuse a change that adds a dish or servings the service at ``service`` does not
    serve. Fewer servings or removing a dish are always allowed."""
    had = {line.food_id: line.servings for line in before}
    for line in after:
        if line.servings > had.get(line.food_id, 0) and not service.served(line.food_id):
            item = menu.get(line.food_id)
            name = item.name if item is not None else line.food_id
            text = not_served_text(service, line.food_id, name)
            raise DraftRejected("not_served_now", text, line.food_id)


class DraftService:
    """Drafts of the caller's own session, found only through the session token."""

    def __init__(self, sessions: SessionService, *, hours: ServiceHours | None = None) -> None:
        self._sessions = sessions
        self._hours = resolve(hours)

    def _moment(self, at: datetime | None) -> ServiceMoment:
        return self._hours.at(at) if at is not None else self._hours.now()

    def get(self, token: str | None) -> DraftView:
        with self._sessions.active(token) as active:
            return _view(active.db, active.db.get(OrderDraft, active.session_id))

    def applied(self, token: str | None, request_key: str) -> bool:
        """Whether the caller's draft already took a change with this request key."""
        with self._sessions.active(token) as active:
            row = active.db.get(OrderDraft, active.session_id)
            return row is not None and request_key in row.request_keys

    def apply(
        self,
        token: str | None,
        ops: Sequence[DraftOp],
        *,
        request_key: str,
        at: datetime | None = None,
    ) -> DraftChange:
        """Apply ``ops`` together in one transaction, or raise ``DraftRejected``.

        Additions are checked against the service hours at ``at``, a time the server
        read (the assistant turn's clock reading), or the clock now."""
        check_idempotency_key(request_key)
        if not ops:
            raise ValueError("no draft operations")
        with self._sessions.active(token) as active:
            return apply_in_session(active, ops, request_key=request_key, service=self._moment(at))

    def replace(
        self,
        token: str | None,
        lines: Sequence[CartRequestLine],
        *,
        special_instructions: str,
        request_key: str,
    ) -> DraftChange:
        """Make the draft exactly ``lines`` and the note: the order the guest sees in the app.

        The client sends it before a chat turn, so the assistant changes the order the
        guest sees. The same dishes and servings in another order, with the same note,
        change nothing (no new revision), so an open review that shows them stays valid.
        Raises ``DraftRejected`` like any change.
        """
        check_idempotency_key(request_key)
        wanted = {line.food_id: line.servings for line in lines}
        if len(wanted) != len(lines):
            raise ValueError("each dish may appear only once")
        with self._sessions.active(token) as active:
            row = active.db.get(OrderDraft, active.session_id)
            current = {line.food_id: line.servings for line in _lines(row)}
            ops = (
                []
                if current == wanted
                else [
                    DraftOp("clear"),
                    *(DraftOp("set", food_id, servings=count) for food_id, count in wanted.items()),
                ]
            )
            return apply_in_session(
                active,
                ops,
                request_key=request_key,
                special_instructions=special_instructions,
                service=self._hours.now(),
            )


def apply_in_session(
    active: ActiveSession,
    ops: Sequence[DraftOp],
    *,
    request_key: str,
    expected_revision: int | None = None,
    special_instructions: str | None = None,
    service: ServiceMoment | None = None,
) -> DraftChange:
    """Apply ``ops`` to the session's draft in the caller's transaction (only flushes).

    With ``expected_revision``, raises ``DraftRevisionChanged`` unless the draft is
    at that revision, so a change based on an older draft is never applied.
    ``special_instructions`` (normalized here) replaces the note; otherwise a
    ``clear`` removes it and other operations keep it. With ``service``, a change
    that adds a dish or servings the service does not serve raises ``DraftRejected``
    (``not_served_now``); a repeat of an applied request is answered first.
    """
    check_idempotency_key(request_key)
    if not ops and special_instructions is None:
        raise ValueError("no draft operations")
    note = (
        normalize_instructions(special_instructions) if special_instructions is not None else None
    )
    db = active.db
    row = db.get(OrderDraft, active.session_id)
    if row is not None and request_key in row.request_keys:
        return DraftChange(draft=_view(db, row), replayed=True, changed=False)
    if expected_revision is not None and (row.revision if row else 0) != expected_revision:
        raise DraftRevisionChanged()
    wanted = {op.food_id for op in ops if op.food_id is not None}
    menu = {item.id: item for item in db.scalars(select(MenuItem).where(MenuItem.id.in_(wanted)))}
    before = _lines(row)
    after = apply_ops(before, ops, menu)
    if service is not None:
        _check_hours(before, after, menu, service)
    note_before = row.special_instructions if row is not None else ""
    if note is None:
        note = "" if any(op.kind == "clear" for op in ops) else note_before
    changed = after != before or note != note_before
    stored = [{"food_id": line.food_id, "servings": line.servings} for line in after]
    if row is None:
        row = OrderDraft(
            session_id=active.session_id,
            lines=stored,
            revision=1 if changed else 0,
            request_keys=[request_key],
            updated_at=active.now,
            special_instructions=note,
        )
        db.add(row)
    else:
        row.lines = stored
        row.special_instructions = note
        row.revision += 1 if changed else 0
        row.request_keys = [*row.request_keys, request_key][-REMEMBERED_KEYS:]
        row.updated_at = active.now
    db.flush()
    return DraftChange(draft=_view(db, row), replayed=False, changed=changed)
