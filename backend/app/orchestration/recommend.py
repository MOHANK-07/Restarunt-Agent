"""Ranked, validated recommendations from one session's kitchen. Pure: no database or model.

``recommend`` takes the session's kitchen snapshot (``app.orchestration.tools``:
catalog facts and this session's stock for every dish), the request's
``Criteria``, the session's stated constraints and, when relevant, the weather.

1. **Filters.** Every dish is checked, in this order: not suggested before
   ("something else"), course, diet, spice, wanted and avoided ingredients,
   drink or dessert temperature, allergies, the weather's picks, can be served
   now (one serving, reviewed by ``app.kitchen.review`` on the session's stock),
   price and waiting time. A dish passes only with no failed check.
2. **Allergies.** A dish whose name, description or tags name a stated
   allergen (``app.rag.menu_knowledge.ALLERGEN_TERMS``) is left out. The rest are
   not called safe: descriptions are not complete ingredient lists, and the reply
   always adds the knowledge base's "not verified" notice.
3. **Ranking**, deterministic: the weather's picks first when weather is in play,
   then spicier first for a spicy request, fastest first for a quick one, best
   sellers, shorter waits, menu order. At most ``MAX_SINGLE_CHOICES`` dishes.
4. **Combinations** (with a budget, or when asked for "a meal" or "with a
   drink"): a top dish plus a drink or dessert (or a dish of another course the
   guest named). Each pair is priced from the catalog and reviewed together by
   the kitchen engine, so its total and its combined wait (the slowest dish,
   plus the busy-kitchen delay) are the real ones; pairs over the budget or the
   time, or that cannot be served, are dropped. At most ``MAX_COMBINATIONS``.
5. **No match.** Dishes that fit except that they are sold out or paused, dishes
   that miss only the budget or only the time (closest first), and dishes left
   out for an allergy are reported, so the reply can say why nothing fits.

One serving of each dish. Nothing is reserved or ordered.
"""

from collections.abc import Callable, Sequence
from typing import Any, NotRequired, TypedDict

from app.kitchen import DishStock, KitchenReview, review
from app.orchestration.criteria import QUICK_MINUTES
from app.orchestration.state import Choice, ChoiceLine, Criteria, Limit
from app.pricing import Quote, QuoteLine
from app.rag.menu_knowledge import SPICE_LABELS

MAX_SINGLE_CHOICES = 3
MAX_COMBINATIONS = 2
# Bounds the work: mains tried for combinations, and complements tried per main.
MAX_COMBO_MAINS = 6
MAX_COMPLEMENTS = 8
MAX_REPORTED = 3


class DishSnapshot(TypedDict):
    """Catalog facts and one session's stock for one dish, as plain data."""

    food_id: str
    name: str
    thumbnail: str
    category: str
    food_type: str
    tags: list[str]
    spice_level: int
    price_paise: int
    position: int
    serving_unit: str
    pieces_per_serving: int
    piece_name: list[str]  # singular, plural
    is_best_seller: bool
    on_menu: bool
    availability: str
    ready_pieces: int
    makeable_pieces: int
    batch_pieces: int
    batch_minutes: int
    min_prep_minutes: int
    queue_delay_minutes: int
    allergens: list[str]  # allergen groups its name, description or tags name
    ingredients: list[str]  # criteria ingredient names its name, description or tags name
    # Served at the service the kitchen tool read the clock at (app.service_hours), and
    # its hours then (DishHours). Absent: served (snapshots from before service hours).
    in_service: NotRequired[bool]
    hours: NotRequired[dict[str, Any]]


class NotServable(TypedDict):
    food_id: str
    name: str
    status: str  # sold_out, temporarily_unavailable or insufficient
    # Not served at the current service: its hours (DishHours) say when it is.
    hours: NotRequired[dict[str, Any]]


class NearMiss(TypedDict):
    food_id: str
    name: str
    total_paise: int
    minutes: int
    misses: str  # "price" or "time": the only check it fails


class WeatherUse(TypedDict):
    condition: str
    source: str  # request, live, scripted or fallback
    label: str  # how the reply names it


class RecommendationData(TypedDict):
    simulated: bool
    criteria: Criteria
    weather: WeatherUse | None
    weather_relaxed: bool  # none of the weather's picks fit, so it only ranked
    choices: list[Choice]
    considered: int  # dishes checked
    on_menu: int  # dishes of the kind asked for (course, diet, spice...), available or not
    unavailable: list[NotServable]  # fit, but cannot be served now
    near_misses: list[NearMiss]
    allergy_excluded: list[str]  # names of dishes left out for a stated allergy


# --- Dish properties ----------------------------------------------------------------------


def _tag_words(dish: DishSnapshot) -> frozenset[str]:
    return frozenset(word for tag in dish["tags"] for word in tag.split())


def _is_drink_or_dessert(dish: DishSnapshot) -> bool:
    return dish["category"] in ("beverages", "desserts")


def _snack(dish: DishSnapshot) -> bool:
    words = _tag_words(dish)
    if dish["category"] == "starters":
        return True
    return bool(words & {"fried", "starter"}) and not words & {"bread", "flatbread"}


def _main(dish: DishSnapshot) -> bool:
    return dish["category"] in ("main-course", "biryani") and not (
        _tag_words(dish) & {"bread", "flatbread"}
    )


COURSES: dict[str, Callable[[DishSnapshot], bool]] = {
    "breakfast": lambda dish: dish["category"] == "breakfast",
    "snack": _snack,
    "main": _main,
    "biryani": lambda dish: dish["category"] == "biryani",
    "side": lambda dish: dish["category"] == "side-dishes",
    "drink": lambda dish: dish["category"] == "beverages",
    "dessert": lambda dish: dish["category"] == "desserts",
}


def _hot_drink(dish: DishSnapshot) -> bool:
    return dish["category"] == "beverages" and "hot drink" in dish["tags"]


def _cold(dish: DishSnapshot) -> bool:
    return _is_drink_or_dessert(dish) and "cold" in _tag_words(dish)


def _temperature_fits(dish: DishSnapshot, temperature: str) -> bool:
    if temperature == "hot":
        return _hot_drink(dish) or (_is_drink_or_dessert(dish) and not _cold(dish))
    return _cold(dish)


def weather_reason(dish: DishSnapshot, condition: str) -> str | None:
    """Why the dish suits the weather, from its catalog tags and section, or None."""
    if condition in ("rainy", "cool", "cloudy") and _hot_drink(dish):
        return f"a hot drink for {condition} weather"
    if condition in ("rainy", "cloudy") and _snack(dish):
        return f"a snack for {condition} weather"
    if condition in ("cool", "cloudy") and "comfort" in _tag_words(dish):
        return f"comfort food for {condition} weather"
    if condition == "sunny" and _cold(dish):
        kind = "drink" if dish["category"] == "beverages" else "dessert"
        return f"a cold {kind} for sunny weather"
    if condition == "sunny" and "light" in _tag_words(dish):
        return "a light dish for sunny weather"
    return None


def _fits(limit: Limit | None, value: int) -> bool:
    if limit is None:
        return True
    return value <= limit["value"] if limit["inclusive"] else value < limit["value"]


def _stock(dish: DishSnapshot) -> DishStock:
    return DishStock(
        food_id=dish["food_id"],
        name=dish["name"],
        thumbnail=dish["thumbnail"],
        category=dish["category"],
        food_type=dish["food_type"],
        tags=tuple(dish["tags"]),
        spice_level=dish["spice_level"],
        price_paise=dish["price_paise"],
        position=dish["position"],
        pieces_per_serving=dish["pieces_per_serving"],
        on_menu=dish["on_menu"],
        availability=dish["availability"],
        ready_pieces=dish["ready_pieces"],
        makeable_pieces=dish["makeable_pieces"],
        batch_pieces=dish["batch_pieces"],
        batch_minutes=dish["batch_minutes"],
        min_prep_minutes=dish["min_prep_minutes"],
        queue_delay_minutes=dish["queue_delay_minutes"],
        in_service=dish.get("in_service", True),
    )


def _quote(dishes: Sequence[DishSnapshot]) -> Quote:
    """One serving of each dish, priced from the snapshot (the catalog's prices)."""
    lines = tuple(
        QuoteLine(
            food_id=dish["food_id"],
            name=dish["name"],
            thumbnail=dish["thumbnail"],
            food_type=dish["food_type"],
            serving_unit=dish["serving_unit"],
            pieces_per_serving=dish["pieces_per_serving"],
            piece_name=(dish["piece_name"][0], dish["piece_name"][1]),
            servings=1,
            pieces=dish["pieces_per_serving"],
            unit_price_paise=dish["price_paise"],
            subtotal_paise=dish["price_paise"],
        )
        for dish in dishes
    )
    return Quote(
        lines=lines, total_servings=len(lines), total_paise=sum(d["price_paise"] for d in dishes)
    )


# --- Evaluation ---------------------------------------------------------------------------


class _Kitchen:
    def __init__(self, snapshot: Sequence[DishSnapshot]) -> None:
        self.dishes = sorted(snapshot, key=lambda dish: dish["position"])
        self.stock = {dish["food_id"]: _stock(dish) for dish in self.dishes}
        self._single: dict[str, KitchenReview] = {}

    def review(self, dishes: Sequence[DishSnapshot]) -> KitchenReview:
        if len(dishes) == 1:
            food_id = dishes[0]["food_id"]
            if food_id not in self._single:
                self._single[food_id] = review(_quote(dishes), self.stock)
            return self._single[food_id]
        return review(_quote(dishes), self.stock)


def _checks(
    dish: DishSnapshot,
    criteria: Criteria,
    allergies: frozenset[str],
    weather: str | None,
    *,
    role: str,
) -> list[str]:
    """The checks ``dish`` fails, before availability, price and time. ``role`` is
    "main" (the request applies in full) or "complement" (a drink or dessert with it)."""
    failed = []
    if dish["food_id"] in criteria["exclude"]:
        failed.append("excluded")
    if role == "main":
        courses = criteria["courses"] or (["drink", "dessert"] if criteria["temperature"] else [])
        if courses and not any(COURSES[course](dish) for course in courses):
            failed.append("course")
        if criteria["food_type"] and dish["food_type"] != criteria["food_type"]:
            failed.append("diet")
        if criteria["spice_min"] is not None and dish["spice_level"] < criteria["spice_min"]:
            failed.append("spice")
        if criteria["ingredients"] and not set(criteria["ingredients"]) & set(dish["ingredients"]):
            failed.append("ingredient")
        if weather is not None and weather_reason(dish, weather) is None:
            failed.append("weather")
    elif criteria["food_type"] == "veg" and dish["food_type"] != "veg":
        failed.append("diet")
    if criteria["spice_max"] is not None and dish["spice_level"] > criteria["spice_max"]:
        failed.append("spice")
    if set(criteria["avoid"]) & set(dish["ingredients"]):
        failed.append("avoid")
    temperature = criteria["temperature"]
    if temperature and _is_drink_or_dessert(dish) and not _temperature_fits(dish, temperature):
        failed.append("temperature")
    if allergies & set(dish["allergens"]):
        failed.append("allergy")
    return failed


def _choice_lines(dishes: Sequence[DishSnapshot]) -> list[ChoiceLine]:
    return [
        ChoiceLine(
            food_id=dish["food_id"],
            name=dish["name"],
            servings=1,
            unit_price_paise=dish["price_paise"],
        )
        for dish in dishes
    ]


def _reasons(
    dishes: Sequence[DishSnapshot], criteria: Criteria, weather: str | None, outcome: str
) -> list[str]:
    reasons: list[str] = []
    main = dishes[0]
    if criteria["spice_min"] is not None or criteria["spice_max"] is not None:
        level = max(dish["spice_level"] for dish in dishes)
        reasons.append(f"spice level {level} of 3 ({SPICE_LABELS[level]})")
    if weather is not None:
        for dish in dishes:
            if reason := weather_reason(dish, weather):
                reasons.append(f"{dish['name']}: {reason}" if len(dishes) > 1 else reason)
    if main["is_best_seller"]:
        reasons.append(f"{main['name']} is a best seller" if len(dishes) > 1 else "a best seller")
    if outcome == "partial":
        reasons.append("part of it is ready now")
    elif outcome == "busy":
        reasons.append("the kitchen is busy, so it takes longer")
    return reasons


def recommend(
    snapshot: Sequence[DishSnapshot],
    criteria: Criteria,
    allergies: Sequence[str],
    weather: WeatherUse | None,
) -> RecommendationData:
    kitchen = _Kitchen(snapshot)
    allergy_set = frozenset(allergies)
    condition = weather["condition"] if weather is not None else None
    # The weather picks dishes only when the guest asked for nothing more specific.
    weather_filter = condition if condition and not _specific(criteria) else None
    time_limit = criteria["time"]
    if criteria["quick"] and time_limit is None:
        time_limit = Limit(value=QUICK_MINUTES, inclusive=True)

    Matches = list[tuple[DishSnapshot, int, str]]  # dish, minutes, outcome
    Rejected = list[tuple[DishSnapshot, list[str], int | None]]  # dish, failed checks, minutes

    def evaluate(weather_pick: str | None) -> tuple[Matches, Rejected]:
        matches: Matches = []
        rejected: Rejected = []
        for dish in kitchen.dishes:
            failed = _checks(dish, criteria, allergy_set, weather_pick, role="main")
            result = kitchen.review([dish])
            line = result.lines[0]
            minutes = line.minutes if line.servable else None
            if not line.servable:
                failed.append("unavailable")
            else:
                assert minutes is not None
                if not _fits(criteria["price"], dish["price_paise"]):
                    failed.append("price")
                if not _fits(time_limit, minutes):
                    failed.append("time")
            if failed:
                rejected.append((dish, failed, minutes))
            else:
                assert minutes is not None
                matches.append((dish, minutes, result.outcome.value))
        return matches, rejected

    matches, rejected = evaluate(weather_filter)
    weather_relaxed = False
    if weather_filter is not None and not matches:
        matches, rejected = evaluate(None)
        weather_relaxed = True

    # Without a course, weather or temperature, dishes come before drinks and desserts.
    plain = not (_specific(criteria) or condition)

    def rank(item: tuple[DishSnapshot, int, str]) -> tuple[int, ...]:
        dish, minutes, _ = item
        return (
            0 if condition and weather_reason(dish, condition) else 1,
            1 if plain and _is_drink_or_dessert(dish) else 0,
            -dish["spice_level"] if criteria["spice_min"] is not None else 0,
            minutes if criteria["quick"] else 0,
            0 if dish["is_best_seller"] else 1,
            minutes,
            dish["position"],
        )

    matches.sort(key=rank)
    choices: list[Choice] = []
    for dish, minutes, outcome in matches[:MAX_SINGLE_CHOICES]:
        choices.append(
            Choice(
                id=str(len(choices) + 1),
                kind="dish",
                lines=_choice_lines([dish]),
                total_paise=dish["price_paise"],
                minutes=minutes,
                outcome=outcome,
                spice_level=dish["spice_level"],
                reasons=_reasons([dish], criteria, condition, outcome),
            )
        )
    if criteria["combos"]:
        for combo in _combinations(kitchen, matches, criteria, allergy_set, condition, time_limit):
            combo["id"] = str(len(choices) + 1)
            choices.append(combo)

    unavailable = [
        _not_servable(kitchen, dish) for dish, failed, _ in rejected if failed == ["unavailable"]
    ]

    def overshoot(item: tuple[DishSnapshot, str, int]) -> tuple[int, int]:
        dish, misses, minutes = item
        if misses == "price":
            assert criteria["price"] is not None
            return (dish["price_paise"] - criteria["price"]["value"], dish["position"])
        assert time_limit is not None
        return (100 * (minutes - time_limit["value"]), dish["position"])  # a minute ~ ₹1

    near = sorted(
        (
            (dish, failed[0], minutes)
            for dish, failed, minutes in rejected
            if minutes is not None and len(failed) == 1 and failed[0] in ("price", "time")
        ),
        key=overshoot,
    )
    # Dishes that fit what was asked for, whatever their stock, price or wait.
    on_menu = len(matches) + sum(
        1
        for _, failed, _ in rejected
        if set(failed) <= {"unavailable", "price", "time", "excluded", "allergy"}
    )
    return RecommendationData(
        simulated=True,
        criteria=criteria,
        weather=weather,
        weather_relaxed=weather_relaxed,
        choices=choices,
        considered=len(kitchen.dishes),
        on_menu=on_menu,
        unavailable=unavailable[:MAX_REPORTED],
        near_misses=[
            NearMiss(
                food_id=dish["food_id"],
                name=dish["name"],
                total_paise=dish["price_paise"],
                minutes=minutes,
                misses=misses,
            )
            for dish, misses, minutes in near[:2]
        ],
        allergy_excluded=[dish["name"] for dish, failed, _ in rejected if failed == ["allergy"]][
            :MAX_REPORTED
        ],
    )


def _specific(criteria: Criteria) -> bool:
    return bool(criteria["courses"] or criteria["ingredients"] or criteria["temperature"])


def _status(kitchen: _Kitchen, dish: DishSnapshot) -> str:
    return kitchen.review([dish]).lines[0].status.value


def _not_servable(kitchen: _Kitchen, dish: DishSnapshot) -> NotServable:
    found = NotServable(food_id=dish["food_id"], name=dish["name"], status=_status(kitchen, dish))
    if not dish.get("in_service", True) and "hours" in dish:
        found["hours"] = dict(dish["hours"])
    return found


def _complement_sections(criteria: Criteria, main: DishSnapshot) -> list[str]:
    if len(criteria["courses"]) >= 2:
        own = [course for course in criteria["courses"] if COURSES[course](main)]
        return [course for course in criteria["courses"] if course not in own]
    return [course for course in ("drink", "dessert") if not COURSES[course](main)]


def _combinations(
    kitchen: _Kitchen,
    matches: Sequence[tuple[DishSnapshot, int, str]],
    criteria: Criteria,
    allergies: frozenset[str],
    condition: str | None,
    time_limit: Limit | None,
) -> list[Choice]:
    found: list[Choice] = []
    used: set[str] = set()
    for main, _minutes, _outcome in matches[:MAX_COMBO_MAINS]:
        sections = _complement_sections(criteria, main)
        if not sections:
            continue
        complements = [
            dish
            for dish in kitchen.dishes
            if dish["food_id"] != main["food_id"]
            and dish["food_id"] not in used
            and any(COURSES[section](dish) for section in sections)
            and not _checks(dish, criteria, allergies, None, role="complement")
            and kitchen.review([dish]).lines[0].servable
            and (
                condition is None
                or not _is_drink_or_dessert(dish)
                or weather_reason(dish, condition) is not None
            )
        ]
        complements.sort(
            key=lambda dish: (
                0 if condition and weather_reason(dish, condition) else 1,
                0 if dish["is_best_seller"] else 1,
                kitchen.review([dish]).lines[0].minutes or 0,
                dish["position"],
            )
        )
        for complement in complements[:MAX_COMPLEMENTS]:
            pair = [main, complement]
            total = main["price_paise"] + complement["price_paise"]
            if not _fits(criteria["price"], total):
                continue
            result = kitchen.review(pair)
            if not result.can_commit or result.estimated_minutes is None:
                continue
            if not _fits(time_limit, result.estimated_minutes):
                continue
            found.append(
                Choice(
                    id="",
                    kind="combination",
                    lines=_choice_lines(pair),
                    total_paise=total,
                    minutes=result.estimated_minutes,
                    outcome=result.outcome.value,
                    spice_level=max(main["spice_level"], complement["spice_level"]),
                    reasons=_reasons(pair, criteria, condition, result.outcome.value),
                )
            )
            used.update((main["food_id"], complement["food_id"]))
            break
        if len(found) >= MAX_COMBINATIONS:
            break
    return found
