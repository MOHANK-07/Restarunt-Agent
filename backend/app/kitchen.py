"""Kitchen availability, waiting times and replacement suggestions.

Pure, deterministic integer rules over one session's stock. No database, clock,
randomness or language model: the same order and stock always give the same
review. ``app.kitchen_service`` loads the trusted quote and the session's stock
and calls ``review``. Nothing here changes stock.

Quantities are pieces (one idli), the menu sells servings (a plate of 2 idlis),
and times are whole minutes. ``app.seed.kitchen`` describes the stock fields.

Availability of one line, checked in this order:

1. ``temporarily_unavailable``: the kitchen paused the dish, the menu hides it, or it
   is outside its service hours (``DishStock.in_service``, set from
   ``app.service_hours`` by the caller for the instant it read the server's clock).
2. ``sold_out``: ready plus makeable pieces are less than one serving.
3. ``insufficient``: the line wants more pieces than ready plus makeable.
4. ``available``: every piece is ready, or none is and the kitchen cooks them all.
5. ``partially_ready``: some pieces are ready and the kitchen can cook the rest.

Ready pieces are always used before cooking fresh ones. The shortage is the
requested pieces that are not ready; the uncovered pieces are those the kitchen
cannot supply at all.

Waiting time (the server owns every estimate):

- Ready pieces are served after ``min_prep_minutes`` (plating). They do not queue.
- Fresh pieces wait for the dish's queue, then cook in batches of at most
  ``batch_pieces``, one batch after another:
  ``queue_delay_minutes + ceil(fresh_pieces / batch_pieces) * batch_minutes``.
  Plating is part of the batch time. Example: 3 plates of idli are 6 idlis; 5 are
  ready and 1 is short, so one 12-minute batch after a 5-minute queue: 17 minutes.
  13 fresh idlis need two batches: 5 + 2 * 12 = 29 minutes.
- A line served together is ready when its fresh pieces are, or after plating if
  it needs no cooking. Serving split sends the ready pieces after plating and the
  rest when cooked.
- Several dishes cook at separate stations in parallel, so an order is ready when
  its slowest servable line is. Times are never summed.
- Busy kitchen: there are ``KITCHEN_STATIONS`` stations. When an order needs more
  dishes than that cooked fresh, the queue of every dish it cooks fresh grows by
  ``BUSY_EXTRA_QUEUE_MINUTES``. ``normal_minutes`` is the estimate without it.
  Each session's ``queue_delay_minutes`` is its own simulated workload.
- Lines that cannot be served as ordered (insufficient, sold out, paused) are left
  out of the estimate and the workload. After the customer reduces, replaces or
  removes them, the order is reviewed again from current stock.

Estimates are informational. Nothing waits for them and no timer runs.

Replacements for a line that cannot be served: other dishes not already in the
order that can serve the same number of servings now. A vegetarian dish is only
ever replaced by a vegetarian one. They are ranked by same category, same food
type, more shared catalog tags, closer price, closer spice level, then menu
order, and at most ``MAX_REPLACEMENTS`` are offered. Only catalog facts are used;
no ingredient is assumed.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from app.pricing import Quote, QuoteLine, servings_to_pieces

# Part of every fingerprint: bump it when a rule changes, so a plan reviewed under
# the old rules is not confirmed under the new ones.
RULES_VERSION = 2  # 2: dishes outside their service hours cannot be served
KITCHEN_STATIONS = 3
BUSY_EXTRA_QUEUE_MINUTES = 10
MAX_REPLACEMENTS = 3
VEG = "veg"


class LineStatus(StrEnum):
    AVAILABLE = "available"
    PARTIALLY_READY = "partially_ready"
    INSUFFICIENT = "insufficient"
    SOLD_OUT = "sold_out"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"


SERVABLE = frozenset({LineStatus.AVAILABLE, LineStatus.PARTIALLY_READY})


class Outcome(StrEnum):
    """The decision an order needs, most urgent first when several apply."""

    # A dish cannot be served as ordered: reduce, replace or remove it.
    UNAVAILABLE = "unavailable"
    # A dish is partly ready: serve the ready pieces first, or wait and serve together.
    PARTIAL = "partial"
    # Everything can be served, but the kitchen is busy: accept the longer wait.
    BUSY = "busy"
    # Everything can be served at the normal pace.
    AVAILABLE = "available"


@dataclass(frozen=True, slots=True, kw_only=True)
class DishStock:
    """Catalog facts and one session's stock for one dish."""

    food_id: str
    name: str
    thumbnail: str
    category: str
    food_type: str
    tags: tuple[str, ...]
    spice_level: int
    price_paise: int
    position: int
    pieces_per_serving: int
    on_menu: bool
    availability: str
    ready_pieces: int
    makeable_pieces: int
    batch_pieces: int
    batch_minutes: int
    min_prep_minutes: int
    queue_delay_minutes: int
    # Served at the service running when the caller read the clock (app.service_hours).
    in_service: bool = True

    def __post_init__(self) -> None:
        counts = {
            "ready_pieces": (self.ready_pieces, 0),
            "makeable_pieces": (self.makeable_pieces, 0),
            "min_prep_minutes": (self.min_prep_minutes, 0),
            "queue_delay_minutes": (self.queue_delay_minutes, 0),
            "pieces_per_serving": (self.pieces_per_serving, 1),
            "batch_pieces": (self.batch_pieces, 1),
            "batch_minutes": (self.batch_minutes, 1),
        }
        for name, (value, minimum) in counts.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{self.food_id}: {name} must be an int")
            if value < minimum:
                raise ValueError(f"{self.food_id}: {name} must be at least {minimum}")

    @property
    def orderable(self) -> bool:
        return self.on_menu and self.availability == "available" and self.in_service


# Customer choices. Each names the dish it applies to; ``kind`` tells them apart.


@dataclass(frozen=True, slots=True)
class SplitServing:
    """Serve the ready pieces first and the rest when cooked."""

    food_id: str
    now_pieces: int
    now_minutes: int
    later_pieces: int
    later_minutes: int
    kind: Literal["split"] = "split"


@dataclass(frozen=True, slots=True)
class ServeTogether:
    """Wait and serve every piece of the dish at once."""

    food_id: str
    minutes: int
    kind: Literal["together"] = "together"


@dataclass(frozen=True, slots=True)
class ReduceServings:
    """Change the line to the most servings the kitchen can still serve."""

    food_id: str
    servings: int
    kind: Literal["reduce"] = "reduce"


@dataclass(frozen=True, slots=True)
class Replacement:
    """A dish that can take a line's place with the same number of servings."""

    food_id: str
    name: str
    thumbnail: str
    food_type: str
    price_paise: int
    servings: int
    status: LineStatus
    # This dish alone, served together, at the normal pace.
    minutes: int
    same_category: bool
    # Catalog tags both dishes have, in the original dish's order.
    shared_tags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReplaceDish:
    food_id: str
    replacements: tuple[Replacement, ...]
    kind: Literal["replace"] = "replace"


@dataclass(frozen=True, slots=True)
class RemoveDish:
    food_id: str
    kind: Literal["remove"] = "remove"


@dataclass(frozen=True, slots=True)
class ContinueBusy:
    """Accept the busy kitchen's longer estimate."""

    minutes: int
    normal_minutes: int
    kind: Literal["continue"] = "continue"


@dataclass(frozen=True, slots=True)
class EditOrder:
    """Go back and change the order freely; it is reviewed again afterwards."""

    kind: Literal["edit"] = "edit"


LineChoice = SplitServing | ServeTogether | ReduceServings | ReplaceDish | RemoveDish
OrderChoice = ContinueBusy | EditOrder


@dataclass(frozen=True, slots=True)
class LineReview:
    food_id: str
    name: str
    piece_name: tuple[str, str]
    pieces_per_serving: int
    servings: int
    pieces: int
    # The session's stock now.
    ready_pieces: int
    makeable_pieces: int
    status: LineStatus
    # Requested pieces not ready now, and those the kitchen cannot supply at all.
    shortage_pieces: int
    uncovered_pieces: int
    # Most servings the kitchen can serve in total, and whole servings ready now.
    max_servings: int
    ready_servings: int
    # The plan. All zero or None when the line cannot be served as ordered.
    from_ready_pieces: int
    fresh_pieces: int
    fresh_batches: int
    ready_minutes: int | None
    fresh_minutes: int | None
    # When the whole line can be served together.
    minutes: int | None
    choices: tuple[LineChoice, ...]
    # Not served at the current service (it may also be sold out or paused).
    out_of_service: bool = False

    @property
    def servable(self) -> bool:
        return self.status in SERVABLE


@dataclass(frozen=True, slots=True)
class Workload:
    """The fresh cooking a review's servable lines need."""

    fresh_dishes: int
    fresh_batches: int
    stations: int
    busy: bool
    extra_queue_minutes: int


@dataclass(frozen=True, slots=True)
class KitchenReview:
    quote: Quote
    lines: tuple[LineReview, ...]
    outcome: Outcome
    # When every servable line has been served; None when no line can be served.
    estimated_minutes: int | None
    # The same at the normal pace, without the busy delay.
    normal_minutes: int | None
    workload: Workload
    choices: tuple[OrderChoice, ...]
    # Identifies the plan the customer is shown: dishes, prices, statuses, pieces
    # and minutes. A confirmation must present it (see ``app.kitchen_service``).
    fingerprint: str
    simulated: bool = True

    @property
    def can_commit(self) -> bool:
        return all(line.servable for line in self.lines)

    def line(self, food_id: str) -> LineReview:
        for line in self.lines:
            if line.food_id == food_id:
                return line
        raise KeyError(food_id)


def batches_needed(fresh_pieces: int, batch_pieces: int) -> int:
    """Batches that cook ``fresh_pieces``: 13 idlis in batches of 12 take 2."""
    if fresh_pieces < 0 or batch_pieces < 1:
        raise ValueError("fresh pieces cannot be negative and batches must hold a piece")
    return -(-fresh_pieces // batch_pieces)


def fresh_minutes(dish: DishStock, fresh_pieces: int, extra_queue_minutes: int = 0) -> int:
    """Queue plus every batch: 1 fresh idli takes 5 + 12 = 17 minutes."""
    batches = batches_needed(fresh_pieces, dish.batch_pieces)
    return dish.queue_delay_minutes + extra_queue_minutes + batches * dish.batch_minutes


def classify(dish: DishStock, pieces: int) -> tuple[LineStatus, int, int]:
    """Status of ``pieces`` of ``dish``, with the pieces taken from ready stock and cooked."""
    if pieces < 1:
        raise ValueError("a line needs at least one piece")
    total = dish.ready_pieces + dish.makeable_pieces
    if not dish.orderable:
        return LineStatus.TEMPORARILY_UNAVAILABLE, 0, 0
    if total < dish.pieces_per_serving:
        return LineStatus.SOLD_OUT, 0, 0
    if pieces > total:
        return LineStatus.INSUFFICIENT, 0, 0
    from_ready = min(pieces, dish.ready_pieces)
    fresh = pieces - from_ready
    if from_ready and fresh:
        return LineStatus.PARTIALLY_READY, from_ready, fresh
    return LineStatus.AVAILABLE, from_ready, fresh


def _line_minutes(dish: DishStock, from_ready: int, fresh: int, extra_queue: int) -> int:
    if fresh:
        return fresh_minutes(dish, fresh, extra_queue)
    if from_ready:
        return dish.min_prep_minutes
    raise ValueError("a servable line takes at least one piece")


def suggest_replacements(
    original: DishStock,
    servings: int,
    kitchen: Mapping[str, DishStock],
    exclude: frozenset[str] = frozenset(),
) -> tuple[Replacement, ...]:
    """Dishes that can serve ``servings`` servings now in place of ``original``."""
    ranked: list[tuple[tuple[int, ...], Replacement]] = []
    for dish in kitchen.values():
        if dish.food_id == original.food_id or dish.food_id in exclude:
            continue
        if original.food_type == VEG and dish.food_type != VEG:
            continue
        status, from_ready, fresh = classify(
            dish, servings_to_pieces(servings, dish.pieces_per_serving)
        )
        if status not in SERVABLE:
            continue
        shared = tuple(tag for tag in original.tags if tag in dish.tags)
        same_category = dish.category == original.category
        key = (
            int(not same_category),
            int(dish.food_type != original.food_type),
            -len(shared),
            abs(dish.price_paise - original.price_paise),
            abs(dish.spice_level - original.spice_level),
            dish.position,
        )
        replacement = Replacement(
            food_id=dish.food_id,
            name=dish.name,
            thumbnail=dish.thumbnail,
            food_type=dish.food_type,
            price_paise=dish.price_paise,
            servings=servings,
            status=status,
            minutes=_line_minutes(dish, from_ready, fresh, 0),
            same_category=same_category,
            shared_tags=shared,
        )
        ranked.append((key, replacement))
    ranked.sort(key=lambda entry: entry[0])
    return tuple(replacement for _, replacement in ranked[:MAX_REPLACEMENTS])


@dataclass(frozen=True, slots=True)
class _Planned:
    line: QuoteLine
    dish: DishStock
    status: LineStatus
    from_ready: int
    fresh: int


def review(quote: Quote, kitchen: Mapping[str, DishStock]) -> KitchenReview:
    """Availability, timing and choices for every line of ``quote`` against ``kitchen``.

    ``quote`` comes from ``app.pricing.quote_cart``; ``kitchen`` holds every dish of
    the menu for one session, so replacements can be suggested.
    """
    if not quote.lines:
        raise ValueError("an order has at least one line")
    planned: list[_Planned] = []
    for line in quote.lines:
        dish = kitchen.get(line.food_id)
        if dish is None:
            raise ValueError("the kitchen has no stock row for a dish in the quote")
        if line.pieces_per_serving != dish.pieces_per_serving or line.pieces != (
            servings_to_pieces(line.servings, dish.pieces_per_serving)
        ):
            raise ValueError("the quote and the kitchen disagree on pieces per serving")
        status, from_ready, fresh = classify(dish, line.pieces)
        planned.append(_Planned(line, dish, status, from_ready, fresh))

    cooking = [plan for plan in planned if plan.status in SERVABLE and plan.fresh]
    busy = len(cooking) > KITCHEN_STATIONS
    workload = Workload(
        fresh_dishes=len(cooking),
        fresh_batches=sum(batches_needed(plan.fresh, plan.dish.batch_pieces) for plan in cooking),
        stations=KITCHEN_STATIONS,
        busy=busy,
        extra_queue_minutes=BUSY_EXTRA_QUEUE_MINUTES if busy else 0,
    )
    in_order = frozenset(line.food_id for line in quote.lines)
    lines = tuple(_line_review(plan, workload, kitchen, in_order) for plan in planned)

    servable = [plan for plan in planned if plan.status in SERVABLE]
    estimated = max((line.minutes for line in lines if line.minutes is not None), default=None)
    normal = max(
        (_line_minutes(plan.dish, plan.from_ready, plan.fresh, 0) for plan in servable),
        default=None,
    )

    if len(servable) < len(planned):
        outcome = Outcome.UNAVAILABLE
    elif any(line.status is LineStatus.PARTIALLY_READY for line in lines):
        outcome = Outcome.PARTIAL
    elif busy:
        outcome = Outcome.BUSY
    else:
        outcome = Outcome.AVAILABLE

    choices: list[OrderChoice] = []
    if busy and outcome is not Outcome.UNAVAILABLE and estimated is not None and normal is not None:
        choices.append(ContinueBusy(minutes=estimated, normal_minutes=normal))
    if outcome is not Outcome.AVAILABLE:
        choices.append(EditOrder())

    return KitchenReview(
        quote=quote,
        lines=lines,
        outcome=outcome,
        estimated_minutes=estimated,
        normal_minutes=normal,
        workload=workload,
        choices=tuple(choices),
        fingerprint=_fingerprint(quote, lines, estimated, busy),
    )


def _line_review(
    plan: _Planned, workload: Workload, kitchen: Mapping[str, DishStock], in_order: frozenset[str]
) -> LineReview:
    line, dish, status = plan.line, plan.dish, plan.status
    usable_ready = dish.ready_pieces if dish.orderable else 0
    usable_total = usable_ready + (dish.makeable_pieces if dish.orderable else 0)
    servable = status in SERVABLE

    ready_minutes = dish.min_prep_minutes if servable and plan.from_ready else None
    cooked_minutes = (
        fresh_minutes(dish, plan.fresh, workload.extra_queue_minutes)
        if servable and plan.fresh
        else None
    )
    minutes = cooked_minutes if cooked_minutes is not None else ready_minutes
    max_servings = usable_total // dish.pieces_per_serving

    choices: list[LineChoice] = []
    if status is LineStatus.PARTIALLY_READY:
        assert ready_minutes is not None and cooked_minutes is not None
        choices.append(
            SplitServing(
                food_id=dish.food_id,
                now_pieces=plan.from_ready,
                now_minutes=ready_minutes,
                later_pieces=plan.fresh,
                later_minutes=cooked_minutes,
            )
        )
        choices.append(ServeTogether(food_id=dish.food_id, minutes=cooked_minutes))
    elif not servable:
        if status is LineStatus.INSUFFICIENT:
            choices.append(ReduceServings(food_id=dish.food_id, servings=max_servings))
        replacements = suggest_replacements(dish, line.servings, kitchen, in_order)
        if replacements:
            choices.append(ReplaceDish(food_id=dish.food_id, replacements=replacements))
        choices.append(RemoveDish(food_id=dish.food_id))

    return LineReview(
        food_id=dish.food_id,
        name=line.name,
        piece_name=line.piece_name,
        pieces_per_serving=dish.pieces_per_serving,
        servings=line.servings,
        pieces=line.pieces,
        ready_pieces=dish.ready_pieces,
        makeable_pieces=dish.makeable_pieces,
        status=status,
        shortage_pieces=max(0, line.pieces - usable_ready),
        uncovered_pieces=max(0, line.pieces - usable_total),
        max_servings=max_servings,
        ready_servings=usable_ready // dish.pieces_per_serving,
        from_ready_pieces=plan.from_ready,
        fresh_pieces=plan.fresh,
        fresh_batches=batches_needed(plan.fresh, dish.batch_pieces),
        ready_minutes=ready_minutes,
        fresh_minutes=cooked_minutes,
        minutes=minutes,
        choices=tuple(choices),
        out_of_service=not dish.in_service,
    )


def _fingerprint(
    quote: Quote, lines: tuple[LineReview, ...], estimated: int | None, busy: bool
) -> str:
    """SHA-256 of what the customer is shown. Stock changes that leave it unchanged keep it."""
    prices = {line.food_id: line.unit_price_paise for line in quote.lines}
    payload = {
        "rules": RULES_VERSION,
        "lines": {
            line.food_id: [
                line.servings,
                prices[line.food_id],
                line.status.value,
                line.from_ready_pieces,
                line.fresh_pieces,
                line.ready_minutes,
                line.minutes,
            ]
            for line in lines
        },
        "estimatedMinutes": estimated,
        "busy": busy,
        "totalPaise": quote.total_paise,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()
