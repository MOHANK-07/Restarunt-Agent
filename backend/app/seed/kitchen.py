"""Starting kitchen stock for every dish, copied into each new demo session.

Quantities are in stock units ("pieces"): the menu item's ``piece_name``, such
as idlis, pooris or bowls. One serving holds ``pieces_per_serving`` of them.
The kitchen tracks cooked portions and cooking capacity, not raw ingredients.

- ``ready``: pieces cooked and ready to serve now.
- ``makeable``: further pieces the kitchen can still cook this session. The seed
  values are whole batches; a confirmed order then uses exactly the pieces it
  needs. Ready plus makeable is everything the session can ever serve.
- ``batch_pieces`` / ``batch_minutes``: one fresh batch yields at most this many
  pieces (always whole servings) and takes this long to cook, however full it is.
- ``min_prep_minutes``: least time to plate and serve pieces that are ready.
- ``queue_delay_minutes``: simulated wait before the station starts a fresh batch.
- ``availability``: ``temporarily_unavailable`` means the kitchen has paused the
  dish. Sold out is not a flag: it is ready plus makeable below one serving.

Examples from the project specification are used as given: Idli (5 ready,
24 makeable, 12-minute batch, 5-minute queue), Plain Dosa (0 ready, 20 makeable,
5 minutes), Parotta (10 ready, none makeable), Medu Vada (sold out) and Chicken
Biryani (8 ready, none makeable). The other values are plausible demo numbers.

The seed covers every availability scenario: fully available (Veg Meals),
partly ready with enough capacity (Idli), not enough in total (Parotta,
Chicken and Mutton Biryani), sold out (Medu Vada) and temporarily unavailable
(Prawn Pepper Fry). The rules that use this data are in ``app.kitchen``.
"""

from dataclasses import dataclass
from typing import Literal

Availability = Literal["available", "temporarily_unavailable"]
AVAILABILITY_VALUES: tuple[Availability, ...] = ("available", "temporarily_unavailable")


@dataclass(frozen=True, slots=True)
class KitchenSeed:
    menu_item_id: str
    ready: int
    makeable: int
    batch_pieces: int
    batch_minutes: int
    min_prep_minutes: int
    queue_delay_minutes: int
    availability: Availability = "available"


K = KitchenSeed

# fmt: off
KITCHEN_SEED: tuple[KitchenSeed, ...] = (
    # dish                  ready makeable batch batch_min min_prep queue
    # Breakfast
    K("idli",                   5,  24,  12, 12, 2, 5),
    K("plain-dosa",             0,  20,   4,  5, 2, 3),
    K("masala-dosa",            0,  16,   4,  7, 2, 3),
    K("ghee-roast",             0,  12,   3,  8, 2, 3),
    K("pongal",                 8,  12,  12, 20, 2, 2),
    K("poori-masala",           0,  36,   9,  6, 2, 4),
    K("medu-vada",              0,   0,  10, 10, 2, 4),
    K("onion-uttapam",          0,  12,   3,  8, 2, 3),
    # Starters
    K("gobi-65",                0,  12,   3, 10, 2, 4),
    K("fish-fry",               0,  18,   6, 12, 2, 5),
    K("prawn-pepper-fry",       0,   9,   3, 12, 2, 5, "temporarily_unavailable"),
    # Main course
    K("parotta",               10,   0,  10,  8, 2, 3),
    K("chapati",               12,  30,  10,  6, 1, 2),
    K("veg-meals",             20,  20,  10, 15, 3, 2),
    K("chicken-meals",         10,  10,   5, 15, 3, 3),
    K("fish-curry-meals",       6,   6,   3, 15, 3, 4),
    K("veg-fried-rice",         0,  15,   3,  8, 2, 4),
    K("chicken-fried-rice",     0,  15,   3,  9, 2, 4),
    # Biryani
    K("veg-biryani",           10,  10,  10, 35, 2, 2),
    K("chicken-biryani",        8,   0,  15, 45, 2, 2),
    K("mutton-biryani",         4,   0,  10, 60, 2, 2),
    K("egg-biryani",            6,  10,   5, 20, 2, 3),
    # Side dishes
    K("chicken-65",             0,  15,   3, 10, 2, 4),
    K("chilli-chicken",         0,  12,   3, 10, 2, 4),
    K("pepper-chicken",         4,   8,   4, 15, 2, 4),
    K("gobi-manchurian",        0,  12,   3, 10, 2, 4),
    K("paneer-butter-masala",   8,  12,   4, 12, 2, 3),
    K("mushroom-masala",        5,   8,   4, 12, 2, 3),
    # Beverages
    K("filter-coffee",          0,  36,   6,  3, 1, 1),
    K("tea",                    0,  36,   6,  4, 1, 1),
    K("fresh-lime-juice",       0,  24,   2,  3, 1, 1),
    K("rose-milk",             10,  15,   5,  3, 1, 1),
    K("badam-milk",             8,  10,   5,  5, 1, 1),
    # Desserts
    K("gulab-jamun",           24,  20,  20, 30, 1, 2),
    K("payasam",               12,  10,  10, 25, 1, 2),
    K("ice-cream",              0,  32,   4,  2, 1, 1),
)
# fmt: on
