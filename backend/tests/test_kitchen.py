"""Kitchen engine: availability states, boundaries, timing, workload, choices, replacements."""

import dataclasses

import pytest

from app.kitchen import (
    BUSY_EXTRA_QUEUE_MINUTES,
    KITCHEN_STATIONS,
    MAX_REPLACEMENTS,
    ContinueBusy,
    DishStock,
    EditOrder,
    LineStatus,
    Outcome,
    ReduceServings,
    RemoveDish,
    ReplaceDish,
    ServeTogether,
    SplitServing,
    batches_needed,
    classify,
    review,
    suggest_replacements,
)

from .support import quote_for, seed_kitchen

SEED = seed_kitchen()


def kitchen_with(**changes: dict[str, object]) -> dict[str, DishStock]:
    """The seed kitchen with some dishes changed. Keys use ``_`` for ``-`` in dish ids."""
    kitchen = dict(SEED)
    for key, fields in changes.items():
        dish = key.replace("_", "-")
        kitchen[dish] = dataclasses.replace(kitchen[dish], **fields)
    return kitchen


def check(order: dict[str, int], kitchen: dict[str, DishStock] = SEED):
    return review(quote_for(kitchen, order), kitchen)


# The specification's example


def test_three_plates_of_idli_are_six_idlis_five_ready_one_short_17_minutes() -> None:
    result = check({"idli": 3})
    idli = result.line("idli")

    assert (idli.servings, idli.pieces, idli.ready_pieces, idli.makeable_pieces) == (3, 6, 5, 24)
    assert idli.status is LineStatus.PARTIALLY_READY
    assert (idli.shortage_pieces, idli.uncovered_pieces) == (1, 0)
    assert (idli.from_ready_pieces, idli.fresh_pieces, idli.fresh_batches) == (5, 1, 1)
    assert (idli.ready_minutes, idli.fresh_minutes, idli.minutes) == (2, 17, 17)
    assert (idli.ready_servings, idli.max_servings) == (2, 14)
    assert idli.choices == (
        SplitServing(food_id="idli", now_pieces=5, now_minutes=2, later_pieces=1, later_minutes=17),
        ServeTogether(food_id="idli", minutes=17),
    )
    assert result.outcome is Outcome.PARTIAL
    assert (result.estimated_minutes, result.normal_minutes) == (17, 17)
    assert result.choices == (EditOrder(),)
    assert result.can_commit
    assert result.simulated is True
    assert result.quote.total_paise == 9000


# Every availability state, on the seed data


@pytest.mark.parametrize(
    ("dish", "servings", "status", "minutes"),
    [
        ("veg-meals", 20, LineStatus.AVAILABLE, 3),  # all 20 ready: plating only
        ("idli", 2, LineStatus.AVAILABLE, 2),  # 4 of 5 ready idlis
        ("plain-dosa", 4, LineStatus.AVAILABLE, 8),  # none ready, one fresh batch: 3 + 5
        ("idli", 3, LineStatus.PARTIALLY_READY, 17),
        ("parotta", 11, LineStatus.INSUFFICIENT, None),  # 10 ready, none makeable
        ("chicken-biryani", 9, LineStatus.INSUFFICIENT, None),  # 8 ready, none makeable
        ("medu-vada", 1, LineStatus.SOLD_OUT, None),
        ("prawn-pepper-fry", 1, LineStatus.TEMPORARILY_UNAVAILABLE, None),
    ],
)
def test_every_availability_state(
    dish: str, servings: int, status: LineStatus, minutes: int | None
) -> None:
    line = check({dish: servings}).line(dish)

    assert line.status is status
    assert line.minutes == minutes
    assert line.servable is (minutes is not None)


def test_unservable_lines_plan_nothing() -> None:
    for dish, servings in [("parotta", 11), ("medu-vada", 2), ("prawn-pepper-fry", 1)]:
        line = check({dish: servings}).line(dish)
        assert (line.from_ready_pieces, line.fresh_pieces, line.fresh_batches) == (0, 0, 0)
        assert (line.ready_minutes, line.fresh_minutes, line.minutes) == (None, None, None)


def test_insufficient_lines_report_the_shortfall() -> None:
    parotta = check({"parotta": 11}).line("parotta")
    biryani = check({"chicken-biryani": 9}).line("chicken-biryani")

    assert (parotta.shortage_pieces, parotta.uncovered_pieces, parotta.max_servings) == (1, 1, 10)
    assert (biryani.shortage_pieces, biryani.uncovered_pieces, biryani.max_servings) == (1, 1, 8)


# Exact boundaries


@pytest.mark.parametrize(
    ("servings", "status", "from_ready", "fresh", "batches", "minutes"),
    [
        (2, LineStatus.AVAILABLE, 4, 0, 0, 2),
        (3, LineStatus.PARTIALLY_READY, 5, 1, 1, 17),
        (8, LineStatus.PARTIALLY_READY, 5, 11, 1, 17),  # 11 fresh still fit one batch of 12
        (9, LineStatus.PARTIALLY_READY, 5, 13, 2, 29),  # 13 fresh need two: 5 + 2 * 12
        (14, LineStatus.PARTIALLY_READY, 5, 23, 2, 29),  # 28 of 29 idlis
        (15, LineStatus.INSUFFICIENT, 0, 0, 0, None),  # 30 > 5 ready + 24 makeable
    ],
)
def test_idli_boundaries(
    servings: int,
    status: LineStatus,
    from_ready: int,
    fresh: int,
    batches: int,
    minutes: int | None,
) -> None:
    line = check({"idli": servings}).line("idli")

    assert line.status is status
    assert (line.from_ready_pieces, line.fresh_pieces, line.fresh_batches) == (
        from_ready,
        fresh,
        batches,
    )
    assert line.minutes == minutes


@pytest.mark.parametrize(
    ("servings", "status", "batches", "minutes"),
    [
        (4, LineStatus.AVAILABLE, 1, 8),  # exactly one batch of 4
        (5, LineStatus.AVAILABLE, 2, 13),  # one more dosa: a second batch
        (8, LineStatus.AVAILABLE, 2, 13),  # exactly the cooking capacity left
        (9, LineStatus.INSUFFICIENT, 0, None),
    ],
)
def test_batch_and_capacity_boundaries(
    servings: int, status: LineStatus, batches: int, minutes: int | None
) -> None:
    kitchen = kitchen_with(plain_dosa={"makeable_pieces": 8})

    line = check({"plain-dosa": servings}, kitchen).line("plain-dosa")

    assert (line.status, line.fresh_batches, line.minutes) == (status, batches, minutes)


def test_ready_stock_boundary() -> None:
    # 12 chapatis ready: 6 plates are all ready, 7 plates need 2 cooked.
    assert check({"chapati": 6}).line("chapati").status is LineStatus.AVAILABLE
    seven = check({"chapati": 7}).line("chapati")
    assert seven.status is LineStatus.PARTIALLY_READY
    assert (seven.from_ready_pieces, seven.fresh_pieces, seven.minutes) == (12, 2, 8)


def test_less_than_one_serving_left_is_sold_out() -> None:
    one_idli = kitchen_with(idli={"ready_pieces": 1, "makeable_pieces": 0})
    two_idlis = kitchen_with(idli={"ready_pieces": 2, "makeable_pieces": 0})

    assert check({"idli": 1}, one_idli).line("idli").status is LineStatus.SOLD_OUT
    assert check({"idli": 1}, two_idlis).line("idli").status is LineStatus.AVAILABLE
    two_plates = check({"idli": 2}, two_idlis).line("idli")
    assert (two_plates.status, two_plates.max_servings) == (LineStatus.INSUFFICIENT, 1)


def test_a_paused_dish_is_unavailable_whatever_its_stock() -> None:
    paused = kitchen_with(veg_meals={"availability": "temporarily_unavailable"})
    hidden = kitchen_with(veg_meals={"on_menu": False})

    for kitchen in (paused, hidden):
        line = check({"veg-meals": 1}, kitchen).line("veg-meals")
        assert line.status is LineStatus.TEMPORARILY_UNAVAILABLE
        assert (line.ready_servings, line.max_servings, line.shortage_pieces) == (0, 0, 1)


# Combined orders and workload


def test_a_combined_order_takes_its_slowest_dish_not_the_sum() -> None:
    result = check({"idli": 3, "plain-dosa": 4, "veg-meals": 2})

    assert [line.minutes for line in result.lines] == [17, 8, 3]
    assert result.estimated_minutes == 17
    assert result.workload.fresh_dishes == 2
    assert result.workload.fresh_batches == 2
    assert not result.workload.busy
    assert result.outcome is Outcome.PARTIAL


FRESH_FOUR = {"plain-dosa": 4, "masala-dosa": 4, "gobi-65": 3, "tea": 6}


def test_more_fresh_dishes_than_stations_make_the_kitchen_busy() -> None:
    normal = check(dict(list(FRESH_FOUR.items())[:KITCHEN_STATIONS]))
    busy = check({**FRESH_FOUR, "veg-meals": 2})

    assert not normal.workload.busy
    assert normal.outcome is Outcome.AVAILABLE
    assert normal.estimated_minutes == 14  # gobi 65: 4 + 10

    assert busy.workload.fresh_dishes == KITCHEN_STATIONS + 1
    assert busy.workload.busy
    assert busy.workload.extra_queue_minutes == BUSY_EXTRA_QUEUE_MINUTES
    assert busy.outcome is Outcome.BUSY
    # Each fresh dish waits 10 minutes longer; the ready meals are plated as usual.
    assert [line.minutes for line in busy.lines] == [18, 20, 24, 15, 3]
    assert (busy.estimated_minutes, busy.normal_minutes) == (24, 14)
    assert busy.choices == (ContinueBusy(minutes=24, normal_minutes=14), EditOrder())


def test_ready_dishes_do_not_load_the_kitchen() -> None:
    result = check(
        {
            "plain-dosa": 4,
            "masala-dosa": 4,
            "gobi-65": 3,
            "veg-meals": 2,
            "gulab-jamun": 2,
            "payasam": 2,
            "rose-milk": 2,
        }
    )

    assert result.workload.fresh_dishes == 3
    assert result.outcome is Outcome.AVAILABLE


def test_the_sessions_queue_delay_is_its_workload() -> None:
    rushed = kitchen_with(idli={"queue_delay_minutes": 9})

    assert check({"idli": 3}, rushed).estimated_minutes == 21
    assert check({"idli": 2}, rushed).estimated_minutes == 2  # ready idlis do not queue


def test_unservable_dishes_are_left_out_of_estimate_and_workload() -> None:
    result = check({"idli": 3, "medu-vada": 2, "prawn-pepper-fry": 1, "parotta": 11})

    assert result.outcome is Outcome.UNAVAILABLE
    assert not result.can_commit
    assert result.estimated_minutes == 17
    assert result.workload.fresh_dishes == 1
    assert result.choices == (EditOrder(),)


def test_nothing_servable_has_no_estimate() -> None:
    result = check({"medu-vada": 2, "prawn-pepper-fry": 1})

    assert result.outcome is Outcome.UNAVAILABLE
    assert (result.estimated_minutes, result.normal_minutes) == (None, None)


def test_decisions_come_most_urgent_first() -> None:
    partial_and_busy = check({**FRESH_FOUR, "idli": 3})
    with_unavailable = check({**FRESH_FOUR, "idli": 3, "medu-vada": 1})

    assert partial_and_busy.outcome is Outcome.PARTIAL
    assert partial_and_busy.workload.busy
    assert partial_and_busy.line("idli").minutes == 27  # 17 plus the busy delay
    assert ContinueBusy(minutes=27, normal_minutes=17) in partial_and_busy.choices
    assert with_unavailable.outcome is Outcome.UNAVAILABLE
    assert with_unavailable.choices == (EditOrder(),)


def test_a_fully_available_order_needs_no_decision() -> None:
    result = check({"veg-meals": 2, "idli": 2})

    assert result.outcome is Outcome.AVAILABLE
    assert result.choices == ()
    assert all(line.choices == () for line in result.lines)


# Choices


def test_insufficient_dishes_can_be_reduced_replaced_or_removed() -> None:
    choices = check({"parotta": 11}).line("parotta").choices

    assert [choice.kind for choice in choices] == ["reduce", "replace", "remove"]
    assert choices[0] == ReduceServings(food_id="parotta", servings=10)
    assert choices[-1] == RemoveDish(food_id="parotta")


@pytest.mark.parametrize("dish", ["medu-vada", "prawn-pepper-fry"])
def test_sold_out_and_paused_dishes_can_be_replaced_or_removed(dish: str) -> None:
    choices = check({dish: 1}).line(dish).choices

    assert [choice.kind for choice in choices] == ["replace", "remove"]


def test_remove_is_offered_even_without_replacements() -> None:
    nothing_else = {
        dish: dataclasses.replace(stock, ready_pieces=0, makeable_pieces=0)
        for dish, stock in SEED.items()
    }

    assert check({"idli": 1}, nothing_else).line("idli").choices == (RemoveDish(food_id="idli"),)


# Replacements


def replacements_for(order: dict[str, int], dish: str, kitchen=SEED) -> list[str]:
    [replace] = [c for c in check(order, kitchen).line(dish).choices if isinstance(c, ReplaceDish)]
    return [replacement.food_id for replacement in replace.replacements]


def test_replacements_are_ranked_deterministically() -> None:
    # Same category first, then same food type, shared tags, closest price.
    assert replacements_for({"prawn-pepper-fry": 1}, "prawn-pepper-fry") == [
        "fish-fry",
        "gobi-65",
        "fish-curry-meals",
    ]
    # Mutton biryani has too little for 9 plates; chicken meals shares "rice" at the same price.
    assert replacements_for({"chicken-biryani": 9}, "chicken-biryani") == [
        "egg-biryani",
        "veg-biryani",
        "chicken-meals",
    ]
    assert replacements_for({"medu-vada": 2}, "medu-vada") == ["idli", "plain-dosa", "pongal"]


def test_replacements_skip_dishes_already_in_the_order() -> None:
    assert replacements_for({"medu-vada": 2, "idli": 1}, "medu-vada") == [
        "plain-dosa",
        "pongal",
        "poori-masala",
    ]


def test_vegetarian_dishes_are_only_replaced_by_vegetarian_dishes() -> None:
    for dish in (stock for stock in SEED.values() if stock.food_type == "veg"):
        gone = kitchen_with(
            **{dish.food_id.replace("-", "_"): {"makeable_pieces": 0, "ready_pieces": 0}}
        )
        for replacement in suggest_replacements(gone[dish.food_id], 2, gone):
            assert gone[replacement.food_id].food_type == "veg", (dish.food_id, replacement)


def test_replacements_must_serve_the_same_servings_now() -> None:
    paused = kitchen_with(chicken_biryani={"availability": "temporarily_unavailable"})

    # 4 mutton biryanis are ready and none can be cooked: enough for 4 plates, not 5.
    assert replacements_for({"chicken-biryani": 4}, "chicken-biryani", paused) == [
        "egg-biryani",
        "mutton-biryani",
        "veg-biryani",
    ]
    five = replacements_for({"chicken-biryani": 5}, "chicken-biryani", paused)
    assert "mutton-biryani" not in five
    for food_id in five:
        stock = paused[food_id]
        assert stock.orderable
        assert stock.ready_pieces + stock.makeable_pieces >= 5 * stock.pieces_per_serving


def test_paused_and_sold_out_dishes_are_never_suggested() -> None:
    for order, dish in [({"medu-vada": 1}, "medu-vada"), ({"fish-fry": 1}, "fish-fry")]:
        suggested = replacements_for(
            order, dish, kitchen_with(fish_fry={"ready_pieces": 0, "makeable_pieces": 0})
        )
        assert not {"medu-vada", "prawn-pepper-fry", "fish-fry"} & set(suggested)


def test_replacements_carry_only_catalog_facts() -> None:
    for order, dish in [
        ({"prawn-pepper-fry": 2}, "prawn-pepper-fry"),
        ({"medu-vada": 3}, "medu-vada"),
    ]:
        [replace] = [c for c in check(order).line(dish).choices if isinstance(c, ReplaceDish)]
        assert 1 <= len(replace.replacements) <= MAX_REPLACEMENTS
        for replacement in replace.replacements:
            stock = SEED[replacement.food_id]
            assert (replacement.name, replacement.price_paise, replacement.food_type) == (
                stock.name,
                stock.price_paise,
                stock.food_type,
            )
            assert set(replacement.shared_tags) <= set(stock.tags) & set(SEED[dish].tags)
            assert replacement.same_category == (stock.category == SEED[dish].category)
            alone = check({replacement.food_id: replacement.servings})
            assert replacement.minutes == alone.estimated_minutes


# Fingerprint


def test_the_fingerprint_is_deterministic_and_ignores_line_order() -> None:
    first = check({"idli": 3, "plain-dosa": 4})
    again = check({"plain-dosa": 4, "idli": 3})

    assert first.fingerprint == again.fingerprint
    assert len(first.fingerprint) == 64


def test_the_fingerprint_follows_the_plan_not_unrelated_stock() -> None:
    base = check({"idli": 3}).fingerprint

    # Fewer makeable idlis and less tea change nothing the customer sees.
    unrelated = kitchen_with(idli={"makeable_pieces": 12}, tea={"ready_pieces": 3})
    assert check({"idli": 3}, unrelated).fingerprint == base
    # One more ready idli makes the order fully ready: a different plan.
    six_ready = kitchen_with(idli={"ready_pieces": 6})
    assert check({"idli": 3}, six_ready).fingerprint != base
    # Fewer ready idlis keep the time but change what is served from stock.
    three_ready = kitchen_with(idli={"ready_pieces": 3})
    assert check({"idli": 3}, three_ready).estimated_minutes == 17
    assert check({"idli": 3}, three_ready).fingerprint != base
    # A longer queue, a different price or more servings change it too.
    assert check({"idli": 3}, kitchen_with(idli={"queue_delay_minutes": 6})).fingerprint != base
    assert check({"idli": 3}, kitchen_with(idli={"price_paise": 3100})).fingerprint != base
    assert check({"idli": 4}).fingerprint != base


# Invalid inputs


def test_the_engine_rejects_inconsistent_input() -> None:
    quote = quote_for(SEED, {"idli": 3})

    with pytest.raises(ValueError, match="no stock row"):
        review(quote, {dish: stock for dish, stock in SEED.items() if dish != "idli"})
    with pytest.raises(ValueError, match="disagree on pieces"):
        review(quote, kitchen_with(idli={"pieces_per_serving": 3, "batch_pieces": 12}))
    with pytest.raises(ValueError, match="at least one line"):
        review(dataclasses.replace(quote, lines=()), SEED)
    with pytest.raises(ValueError, match="at least one piece"):
        classify(SEED["idli"], 0)
    with pytest.raises(ValueError):
        batches_needed(-1, 12)


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("ready_pieces", -1, ValueError),
        ("makeable_pieces", -1, ValueError),
        ("queue_delay_minutes", -1, ValueError),
        ("batch_pieces", 0, ValueError),
        ("batch_minutes", 0, ValueError),
        ("pieces_per_serving", 0, ValueError),
        ("ready_pieces", 1.5, TypeError),
        ("ready_pieces", True, TypeError),
    ],
)
def test_stock_values_are_checked(field: str, value: object, error: type[Exception]) -> None:
    with pytest.raises(error, match=field):
        dataclasses.replace(SEED["idli"], **{field: value})
