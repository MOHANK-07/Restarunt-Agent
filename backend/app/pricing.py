"""Serving and piece conversion and cart prices. Integer arithmetic only.

A serving is what the menu sells ("Plate of 2" idli for ₹30). A piece is the
stock unit the kitchen counts (one idli). Three plates of idli are six idlis
and cost 9000 paise. Prices always come from the catalog in the database,
never from the client.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MenuItem

# Matches the frontend cart limit (MAX_QUANTITY_PER_ITEM in src/utils/cartCalculations.ts).
MAX_SERVINGS_PER_ITEM = 20
# One line per dish, so a cart never needs more lines than the menu has dishes.
MAX_CART_LINES = 36


def _check_count(value: int, name: str, *, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")


def servings_to_pieces(servings: int, pieces_per_serving: int) -> int:
    """Pieces in ``servings`` servings: 3 servings of a plate of 2 are 6 pieces."""
    _check_count(servings, "servings", minimum=0)
    _check_count(pieces_per_serving, "pieces_per_serving", minimum=1)
    return servings * pieces_per_serving


def pieces_to_servings(pieces: int, pieces_per_serving: int) -> tuple[int, int]:
    """Whole servings in ``pieces`` pieces and the pieces left over: 5 idlis are (2, 1)."""
    _check_count(pieces, "pieces", minimum=0)
    _check_count(pieces_per_serving, "pieces_per_serving", minimum=1)
    return divmod(pieces, pieces_per_serving)


def line_total_paise(unit_price_paise: int, servings: int) -> int:
    """Price of ``servings`` servings at ``unit_price_paise`` each."""
    _check_count(unit_price_paise, "unit_price_paise", minimum=0)
    _check_count(servings, "servings", minimum=0)
    return unit_price_paise * servings


@dataclass(frozen=True, slots=True)
class CartRequestLine:
    food_id: str
    servings: int


@dataclass(frozen=True, slots=True)
class QuoteLine:
    food_id: str
    name: str
    thumbnail: str
    food_type: str
    serving_unit: str
    pieces_per_serving: int
    piece_name: tuple[str, str]
    servings: int
    pieces: int
    unit_price_paise: int
    subtotal_paise: int


@dataclass(frozen=True, slots=True)
class Quote:
    lines: tuple[QuoteLine, ...]
    total_servings: int
    total_paise: int


class UnknownMenuItems(Exception):
    """Some requested dishes are not on the menu. Holds their positions in the request."""

    def __init__(self, positions: Sequence[int]) -> None:
        super().__init__("unknown menu items")
        self.positions = tuple(positions)


def validate_cart_lines(lines: Sequence[CartRequestLine]) -> None:
    """Raise ``ValueError`` or ``TypeError`` unless ``lines`` is a cart this app accepts.

    1 to ``MAX_CART_LINES`` lines, each dish once, 1 to ``MAX_SERVINGS_PER_ITEM``
    servings each. Whether the dishes exist is checked against the catalog later.
    """
    if not 1 <= len(lines) <= MAX_CART_LINES:
        raise ValueError(f"a cart has 1 to {MAX_CART_LINES} lines")
    for line in lines:
        if not isinstance(line.food_id, str):
            raise TypeError("food_id must be a str")
    if len({line.food_id for line in lines}) != len(lines):
        raise ValueError("each dish may appear only once")
    for line in lines:
        _check_count(line.servings, "servings", minimum=1)
        if line.servings > MAX_SERVINGS_PER_ITEM:
            raise ValueError(f"servings must be at most {MAX_SERVINGS_PER_ITEM}")


def quote_cart(session: Session, lines: Sequence[CartRequestLine]) -> Quote:
    """Price ``lines`` from the catalog, in request order.

    Callers validate shape and bounds first (see ``app.schemas.CartQuoteRequest``);
    this re-checks the bounds so no other caller can bypass them.
    """
    validate_cart_lines(lines)

    ids = [line.food_id for line in lines]
    items = {
        item.id: item for item in session.scalars(select(MenuItem).where(MenuItem.id.in_(ids)))
    }
    missing = [position for position, line in enumerate(lines) if line.food_id not in items]
    if missing:
        raise UnknownMenuItems(missing)

    quoted = []
    for line in lines:
        item = items[line.food_id]
        quoted.append(
            QuoteLine(
                food_id=item.id,
                name=item.name,
                thumbnail=item.thumbnail,
                food_type=item.food_type,
                serving_unit=item.serving_unit,
                pieces_per_serving=item.pieces_per_serving,
                piece_name=(item.piece_name_one, item.piece_name_many),
                servings=line.servings,
                pieces=servings_to_pieces(line.servings, item.pieces_per_serving),
                unit_price_paise=item.price_paise,
                subtotal_paise=line_total_paise(item.price_paise, line.servings),
            )
        )
    return Quote(
        lines=tuple(quoted),
        total_servings=sum(line.servings for line in quoted),
        total_paise=sum(line.subtotal_paise for line in quoted),
    )
