"""Kitchen seed: one consistent row per dish, the specification's examples, every scenario."""

import dataclasses

import pytest

from app.seed import KITCHEN_SEED, MENU_SEED, KitchenSeed, SeedDataError, validate_seed

SEED = {row.menu_item_id: row for row in KITCHEN_SEED}
MENU = {item.id: item for item in MENU_SEED}


def test_seed_is_consistent() -> None:
    validate_seed()

    assert set(SEED) == set(MENU)
    assert len(KITCHEN_SEED) == 36


@pytest.mark.parametrize(
    ("dish", "ready", "makeable", "batch_minutes", "queue"),
    [
        ("idli", 5, 24, 12, 5),
        ("plain-dosa", 0, 20, 5, None),
        ("parotta", 10, 0, None, None),
        ("medu-vada", 0, 0, None, None),
        ("chicken-biryani", 8, 0, None, None),
    ],
)
def test_specification_examples_are_used_as_given(
    dish: str, ready: int, makeable: int, batch_minutes: int | None, queue: int | None
) -> None:
    row = SEED[dish]

    assert (row.ready, row.makeable) == (ready, makeable)
    if batch_minutes is not None:
        assert row.batch_minutes == batch_minutes
    if queue is not None:
        assert row.queue_delay_minutes == queue


def test_idli_quantities_are_pieces_not_plates() -> None:
    idli, row = MENU["idli"], SEED["idli"]

    assert idli.pieces_per_serving == 2
    assert idli.price_paise == 3000
    # 5 ready idlis are two full plates and one idli; 24 makeable are two batches.
    assert divmod(row.ready, idli.pieces_per_serving) == (2, 1)
    assert row.makeable // row.batch_pieces == 2
    assert row.batch_minutes + row.queue_delay_minutes == 17


def test_every_availability_scenario_is_present() -> None:
    sold_out = {dish for dish, row in SEED.items() if row.ready == 0 and row.makeable == 0}
    paused = {dish for dish, row in SEED.items() if row.availability == "temporarily_unavailable"}
    limited = {dish for dish, row in SEED.items() if row.ready > 0 and row.makeable == 0}
    partly_ready = {dish for dish, row in SEED.items() if row.ready > 0 and row.makeable > 0}

    assert sold_out == {"medu-vada"}
    assert paused == {"prawn-pepper-fry"}
    assert {"parotta", "chicken-biryani", "mutton-biryani"} <= limited
    assert {"idli", "veg-meals"} <= partly_ready
    assert SEED["veg-meals"].ready >= 20  # a full order is ready at once


def test_quantities_are_realistic_and_whole() -> None:
    for dish, row in SEED.items():
        pieces_per_serving = MENU[dish].pieces_per_serving
        assert 0 <= row.ready <= 50, dish
        assert 0 <= row.makeable <= 50, dish
        assert row.batch_pieces % pieces_per_serving == 0, dish
        assert row.makeable % row.batch_pieces == 0, dish
        assert 1 <= row.batch_minutes <= 60, dish
        assert 0 <= row.min_prep_minutes <= row.batch_minutes, dish
        assert 0 <= row.queue_delay_minutes <= 10, dish


def replace_row(dish: str, **changes: object) -> tuple[KitchenSeed, ...]:
    return tuple(
        dataclasses.replace(row, **changes) if row.menu_item_id == dish else row
        for row in KITCHEN_SEED
    )


@pytest.mark.parametrize(
    ("kitchen", "problem"),
    [
        (replace_row("idli", ready=-1), "cannot be negative"),
        (replace_row("idli", batch_pieces=0), "must be positive"),
        (replace_row("idli", batch_pieces=5), "whole servings"),
        (replace_row("idli", makeable=13), "whole batches"),
        (replace_row("idli", availability="closed"), "unknown availability"),
        (KITCHEN_SEED[1:], "one row per menu item"),
    ],
)
def test_inconsistent_seed_data_is_rejected(kitchen: tuple[KitchenSeed, ...], problem: str) -> None:
    with pytest.raises(SeedDataError, match=problem):
        validate_seed(kitchen=kitchen)


def test_inconsistent_menu_data_is_rejected() -> None:
    cheap = tuple(
        dataclasses.replace(item, price_paise=0) if item.id == "tea" else item for item in MENU_SEED
    )

    with pytest.raises(SeedDataError, match="must be positive"):
        validate_seed(menu=cheap)
    with pytest.raises(SeedDataError, match="expected 36 menu items"):
        validate_seed(menu=MENU_SEED[:-1])
