"""The order review the customer is shown, and the decisions they can make on it. Pure.

``build_summary`` turns a kitchen review (``app.kitchen.review``: catalog prices,
the session's stock, waiting times and choices) into a JSON-safe ``ReviewSummary``,
the value the workflow pauses with. It also works out which decisions are still
open before the order can be confirmed:

- ``serving``: a partly ready dish needs "split" (ready pieces first) or
  "together" (wait and serve every piece at once);
- ``unavailable``: a dish that cannot be served as ordered must be reduced,
  replaced by an offered dish or removed;
- ``busy``: a busy kitchen's longer wait must be accepted ("continue").

The review is ``ready_to_confirm`` only when none is open. Every decision,
including edit and cancel, answers one version of the summary. Choices the customer
already made are kept when the review is recalculated only if the kitchen offers
exactly the same choice again (same pieces and minutes); otherwise the decision
opens again. Edit and cancel are always offered.

``check_decision`` validates one customer decision against the summary it answers,
and ``draft_ops`` gives the draft changes that reduce, replace and remove make.
Nothing here reads or writes the database, and no language model is involved.
"""

from collections.abc import Mapping
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from app.drafts import DraftOp
from app.kitchen import (
    ContinueBusy,
    KitchenReview,
    LineChoice,
    LineStatus,
    OrderChoice,
    ReduceServings,
    RemoveDish,
    ReplaceDish,
    ServeTogether,
    SplitServing,
)
from app.ordering.errors import DecisionRejected

# A review is recalculated after every decision; past this many versions only
# confirm, edit and cancel are accepted, so one review cannot loop for ever.
MAX_REVIEW_VERSIONS = 40

ReviewStatus = Literal["awaiting_customer", "ready_to_confirm", "confirmed", "cancelled", "editing"]
OPEN_STATUSES: frozenset[str] = frozenset({"awaiting_customer", "ready_to_confirm"})
Serving = Literal["standard", "split", "together"]
# A structured choice as plain data, e.g. {"kind": "split", "now_pieces": 5, ...}.
Option = dict[str, Any]


class LineRef(TypedDict):
    food_id: str
    servings: int


class SummaryLine(TypedDict):
    food_id: str
    name: str
    thumbnail: str
    food_type: str
    serving_unit: str
    pieces_per_serving: int
    piece_name: list[str]  # [one, many]
    servings: int
    pieces: int
    unit_price_paise: int
    subtotal_paise: int
    status: str  # app.kitchen.LineStatus
    from_ready_pieces: int
    fresh_pieces: int
    shortage_pieces: int
    uncovered_pieces: int
    max_servings: int
    ready_servings: int
    ready_minutes: int | None
    fresh_minutes: int | None
    minutes: int | None
    # "standard" for a servable dish, the customer's choice for a partly ready one
    # once made, None while that choice is open or the dish cannot be served.
    serving: Serving | None
    options: list[Option]
    # The dish's service hours when the review was made (app.service_hours.DishHours).
    # Absent in summaries from before service hours.
    service_hours: NotRequired[dict[str, Any] | None]
    # "outside_service_hours" when the line cannot be served because of the time.
    unavailable_reason: NotRequired[str | None]


class PendingDecision(TypedDict):
    kind: Literal["serving", "unavailable", "busy"]
    food_id: str | None


class ReviewSummary(TypedDict):
    review_id: str
    version: int
    status: ReviewStatus
    table_id: str
    guest_count: int
    draft_revision: int
    special_instructions: str  # the guest's note, as stored with the draft
    outcome: str  # app.kitchen.Outcome: available, partial, unavailable or busy
    lines: list[SummaryLine]
    total_servings: int
    total_paise: int
    estimated_minutes: int | None
    normal_minutes: int | None
    busy: bool
    busy_accepted: bool
    options: list[Option]  # order-wide choices: "continue" when the kitchen is busy
    pending: list[PendingDecision]
    actions: list[str]  # decision kinds the customer may send now
    fingerprint: str  # app.kitchen: identifies the plan shown
    simulated: bool
    # The server's clock and service when the review was made (app.service_hours.ClockData).
    service: NotRequired[dict[str, Any] | None]


def _option(choice: LineChoice | OrderChoice) -> Option | None:
    match choice:
        case SplitServing():
            return {
                "kind": "split",
                "now_pieces": choice.now_pieces,
                "now_minutes": choice.now_minutes,
                "later_pieces": choice.later_pieces,
                "later_minutes": choice.later_minutes,
            }
        case ServeTogether():
            return {"kind": "together", "minutes": choice.minutes}
        case ReduceServings():
            return {"kind": "reduce", "servings": choice.servings}
        case ReplaceDish():
            return {
                "kind": "replace",
                "replacements": [
                    {
                        "food_id": dish.food_id,
                        "name": dish.name,
                        "thumbnail": dish.thumbnail,
                        "food_type": dish.food_type,
                        "price_paise": dish.price_paise,
                        "servings": dish.servings,
                        "status": dish.status.value,
                        "minutes": dish.minutes,
                        "same_category": dish.same_category,
                        "shared_tags": list(dish.shared_tags),
                    }
                    for dish in choice.replacements
                ],
            }
        case RemoveDish():
            return {"kind": "remove"}
        case ContinueBusy():
            return {
                "kind": "continue",
                "minutes": choice.minutes,
                "normal_minutes": choice.normal_minutes,
            }
    return None  # EditOrder: edit is always offered


def _hours_of(
    dish_hours: Mapping[str, Mapping[str, Any]] | None, food_id: str
) -> dict[str, Any] | None:
    found = (dish_hours or {}).get(food_id)
    return dict(found) if found is not None else None


_LINE_ACTIONS = {"split": "serve", "together": "serve", "reduce": "reduce", "replace": "replace"}


def build_summary(
    *,
    review_id: str,
    version: int,
    table_id: str,
    guest_count: int,
    draft_revision: int,
    special_instructions: str,
    kitchen: KitchenReview,
    serving: Mapping[str, Option],
    busy_accepted: Option | None,
    service: Mapping[str, Any] | None = None,
    dish_hours: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[ReviewSummary, dict[str, Option], Option | None]:
    """The summary, and the serving choices and busy acceptance that still apply."""
    kept: dict[str, Option] = {}
    pending: list[PendingDecision] = []
    actions: set[str] = {"edit", "cancel"}
    lines: list[SummaryLine] = []
    for quoted, line in zip(kitchen.quote.lines, kitchen.lines, strict=True):
        options = [option for option in map(_option, line.choices) if option is not None]
        chosen: Serving | None = None
        if line.status is LineStatus.PARTIALLY_READY:
            previous = serving.get(line.food_id)
            if previous is not None and previous in options:
                kept[line.food_id] = previous
                chosen = previous["kind"]
            else:
                pending.append(PendingDecision(kind="serving", food_id=line.food_id))
        elif line.servable:
            chosen = "standard"
        else:
            pending.append(PendingDecision(kind="unavailable", food_id=line.food_id))
        for option in options:
            actions.add(_LINE_ACTIONS.get(option["kind"], option["kind"]))
        lines.append(
            SummaryLine(
                food_id=line.food_id,
                name=quoted.name,
                thumbnail=quoted.thumbnail,
                food_type=quoted.food_type,
                serving_unit=quoted.serving_unit,
                pieces_per_serving=quoted.pieces_per_serving,
                piece_name=list(quoted.piece_name),
                servings=quoted.servings,
                pieces=quoted.pieces,
                unit_price_paise=quoted.unit_price_paise,
                subtotal_paise=quoted.subtotal_paise,
                status=line.status.value,
                from_ready_pieces=line.from_ready_pieces,
                fresh_pieces=line.fresh_pieces,
                shortage_pieces=line.shortage_pieces,
                uncovered_pieces=line.uncovered_pieces,
                max_servings=line.max_servings,
                ready_servings=line.ready_servings,
                ready_minutes=line.ready_minutes,
                fresh_minutes=line.fresh_minutes,
                minutes=line.minutes,
                serving=chosen,
                options=options,
                service_hours=_hours_of(dish_hours, line.food_id),
                unavailable_reason="outside_service_hours" if line.out_of_service else None,
            )
        )

    order_options = [
        option
        for option in map(_option, kitchen.choices)
        if option is not None and option["kind"] == "continue"
    ]
    accepted = busy_accepted if busy_accepted in order_options else None
    if order_options and accepted is None:
        pending.append(PendingDecision(kind="busy", food_id=None))
        actions.add("continue")
    status: ReviewStatus = "awaiting_customer" if pending else "ready_to_confirm"
    if status == "ready_to_confirm":
        actions.add("confirm")
    summary = ReviewSummary(
        review_id=review_id,
        version=version,
        status=status,
        table_id=table_id,
        guest_count=guest_count,
        draft_revision=draft_revision,
        special_instructions=special_instructions,
        outcome=kitchen.outcome.value,
        lines=lines,
        total_servings=kitchen.quote.total_servings,
        total_paise=kitchen.quote.total_paise,
        estimated_minutes=kitchen.estimated_minutes,
        normal_minutes=kitchen.normal_minutes,
        busy=kitchen.workload.busy,
        busy_accepted=accepted is not None,
        options=order_options,
        pending=pending,
        actions=sorted(actions),
        fingerprint=kitchen.fingerprint,
        simulated=kitchen.simulated,
        service=dict(service) if service is not None else None,
    )
    return summary, kept, accepted


# Customer decisions, validated before the paused workflow is resumed.

FoodId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,64}$")]


class _Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ServeDecision(_Decision):
    kind: Literal["serve"]
    food_id: FoodId
    mode: Literal["split", "together"]


class ReduceDecision(_Decision):
    kind: Literal["reduce"]
    food_id: FoodId


class ReplaceDecision(_Decision):
    kind: Literal["replace"]
    food_id: FoodId
    replacement_id: FoodId


class RemoveDecision(_Decision):
    kind: Literal["remove"]
    food_id: FoodId


class ContinueDecision(_Decision):
    kind: Literal["continue"]


class EditDecision(_Decision):
    kind: Literal["edit"]


class CancelDecision(_Decision):
    kind: Literal["cancel"]


CustomerDecision = Annotated[
    ServeDecision
    | ReduceDecision
    | ReplaceDecision
    | RemoveDecision
    | ContinueDecision
    | EditDecision
    | CancelDecision,
    Field(discriminator="kind"),
]
DECISIONS: TypeAdapter[CustomerDecision] = TypeAdapter(CustomerDecision)
# Decisions that close a review: allowed even after ``MAX_REVIEW_VERSIONS``. Like every
# decision, they must name the version the customer saw.
CLOSING_KINDS = frozenset({"edit", "cancel"})


def _reject(reason: str, message: str) -> DecisionRejected:
    return DecisionRejected(reason, message)


def check_decision(summary: ReviewSummary, decision: Mapping[str, Any]) -> Option | None:
    """Raise ``DecisionRejected`` unless ``decision`` applies to ``summary`` now.

    Returns the offered option the decision picks (for "replace", the replacement).
    """
    kind = decision["kind"]
    if summary["status"] not in OPEN_STATUSES:
        raise _reject("closed", "This order review is already closed.")
    if kind in CLOSING_KINDS:
        return None
    if kind == "confirm":
        if summary["status"] != "ready_to_confirm":
            raise _reject("not_ready", "Please answer the open questions about your order first.")
        return None
    if summary["version"] >= MAX_REVIEW_VERSIONS:
        raise _reject("too_many_changes", "Please edit your order and review it again.")
    if kind == "continue":
        if summary["busy_accepted"] or not summary["options"]:
            raise _reject("not_applicable", "There is no longer wait to accept.")
        return summary["options"][0]
    line = next((line for line in summary["lines"] if line["food_id"] == decision["food_id"]), None)
    if line is None:
        raise _reject("not_in_order", "That dish is not in this order.")
    wanted = decision["mode"] if kind == "serve" else kind
    option = next((option for option in line["options"] if option["kind"] == wanted), None)
    if option is None:
        raise _reject("not_applicable", f"That choice is not offered for {line['name']}.")
    if kind == "replace":
        wanted_id = decision["replacement_id"]
        replacement = next(
            (dish for dish in option["replacements"] if dish["food_id"] == wanted_id), None
        )
        if replacement is None:
            raise _reject("not_offered", f"That dish is not offered in place of {line['name']}.")
        return replacement
    return option


def draft_ops(decision: Mapping[str, Any], option: Option) -> list[DraftOp]:
    """The draft change a reduce, replace or remove decision makes."""
    food_id = decision["food_id"]
    match decision["kind"]:
        case "reduce":
            return [DraftOp("set", food_id, servings=option["servings"])]
        case "remove":
            return [DraftOp("remove", food_id)]
        case "replace":
            return [
                DraftOp("remove", food_id),
                DraftOp("set", option["food_id"], servings=option["servings"]),
            ]
    raise ValueError("this decision does not change the draft")
