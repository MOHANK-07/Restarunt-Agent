"""Versioned seed data: the shared menu catalog and each dish's starting kitchen stock.

The data lives in code so every start can rebuild it on an empty disk. The
catalog version is a hash of the menu data, so it changes exactly when a
price or presentation field changes.
"""

import hashlib
import json
from dataclasses import asdict

from app.redaction import SafeMessageError
from app.seed.kitchen import AVAILABILITY_VALUES, KITCHEN_SEED, KitchenSeed
from app.seed.menu import CATEGORIES, FOOD_TYPES, MENU_SEED, MenuSeed

__all__ = [
    "CATALOG_VERSION",
    "KITCHEN_SEED",
    "MENU_SEED",
    "KitchenSeed",
    "MenuSeed",
    "SeedDataError",
    "validate_seed",
]

EXPECTED_MENU_SIZE = 36


class SeedDataError(SafeMessageError):
    """The seed data in code is inconsistent. A programming error, caught at startup."""


def _catalog_version(menu: tuple[MenuSeed, ...]) -> str:
    canonical = json.dumps([asdict(item) for item in menu], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def validate_seed(
    menu: tuple[MenuSeed, ...] = MENU_SEED, kitchen: tuple[KitchenSeed, ...] = KITCHEN_SEED
) -> None:
    """Raise ``SeedDataError`` naming the first dish whose data is inconsistent."""
    if len(menu) != EXPECTED_MENU_SIZE:
        raise SeedDataError(f"expected {EXPECTED_MENU_SIZE} menu items, found {len(menu)}")
    ids = [item.id for item in menu]
    if len(set(ids)) != len(ids):
        raise SeedDataError("menu item ids are not unique")
    by_id = {item.id: item for item in menu}
    for item in menu:
        if item.price_paise <= 0 or item.pieces_per_serving <= 0 or item.preparation_minutes <= 0:
            raise SeedDataError(f"menu item {item.id}: price, pieces and time must be positive")
        if item.category not in CATEGORIES or item.food_type not in FOOD_TYPES:
            raise SeedDataError(f"menu item {item.id}: unknown category or food type")
        if not 0 <= item.spice_level <= 3:
            raise SeedDataError(f"menu item {item.id}: spice level must be 0 to 3")

    kitchen_ids = [row.menu_item_id for row in kitchen]
    if sorted(kitchen_ids) != sorted(ids):
        raise SeedDataError("kitchen seed must have exactly one row per menu item")
    for row in kitchen:
        pieces_per_serving = by_id[row.menu_item_id].pieces_per_serving
        if min(row.ready, row.makeable, row.min_prep_minutes, row.queue_delay_minutes) < 0:
            raise SeedDataError(f"kitchen seed {row.menu_item_id}: quantities cannot be negative")
        if row.batch_pieces <= 0 or row.batch_minutes <= 0:
            raise SeedDataError(f"kitchen seed {row.menu_item_id}: batches must be positive")
        if row.batch_pieces % pieces_per_serving or row.makeable % row.batch_pieces:
            raise SeedDataError(
                f"kitchen seed {row.menu_item_id}: a batch must be whole servings and "
                "makeable stock whole batches"
            )
        if row.availability not in AVAILABILITY_VALUES:
            raise SeedDataError(f"kitchen seed {row.menu_item_id}: unknown availability")


CATALOG_VERSION = _catalog_version(MENU_SEED)
