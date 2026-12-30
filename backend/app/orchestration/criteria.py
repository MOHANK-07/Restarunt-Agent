"""Structured recommendation constraints from a customer message, without a model call.

``extract`` reads one message (already folded by ``app.rag.text.fold``, so
"vegetarian" reads "veg" and "non-vegetarian" reads "nonveg") into ``Criteria``:

- **Budget** for the whole choice, in paise. "under", "below", "less than" and
  "cheaper than" are strict (``inclusive=False``: ₹100 itself is too much);
  "up to", "within", "at most", "max", "no more than", "or less", "I have ₹300"
  and a bare amount are inclusive. "over ₹200" and "at least" are lower bounds,
  which are not supported and are ignored. A number without a currency counts
  only after a budget word ("under 100"), and never when a time unit follows.
- **Time** until everything can be served, in minutes ("15 minutes", "half an
  hour", "an hour"), strict or inclusive by the same words ("in under 15
  minutes" is strict, "only 15 minutes" and "within 15 minutes" inclusive).
  "quick", "fast" or "in a hurry" sorts fastest first and, without a number,
  allows at most ``QUICK_MINUTES``.
- **Diet** ("veg", "nonveg", "no meat"), **spice** (not spicy, mild, medium,
  spicy, very spicy), **courses** (breakfast, snack, main, biryani, side, drink,
  dessert), **temperature** of drinks and desserts (hot or cold), **ingredients**
  wanted ("with chicken") or avoided ("without egg"), and **weather**: a named
  condition ("for rainy weather") or the current one ("for this weather").

Contradictions in one message ("vegetarian chicken", "spicy but not spicy")
are returned as a conflict for the guest to resolve; nothing is guessed.
"""

import re
from dataclasses import dataclass, field

from app.orchestration.state import (
    MAX_PRICE_FILTER_PAISE,
    MAX_TIME_FILTER_MINUTES,
    Criteria,
    Limit,
)
from app.rag.text import fold, raw_tokens

# "quick" without a number: dishes that can be served within this many minutes.
QUICK_MINUTES = 5

CONFLICT_DIET = (
    "You asked for vegetarian and non-vegetarian food at the same time. "
    "Which would you like me to suggest?"
)
CONFLICT_SPICE = (
    "You asked for spicy and not spicy food at the same time. How spicy would you like it?"
)


def folded(text: str) -> str:
    return fold(text).replace("\u2019", "'")


# --- Amounts ------------------------------------------------------------------------------

_NUMBER = r"\d{1,3}(?:,\d{3})+|\d{1,6}"
_MONEY = re.compile(
    rf"(?:₹|\brs\.?|\binr)\s*(?P<a>{_NUMBER})"
    rf"|\b(?P<b>{_NUMBER})\s*(?:rupees?\b|rs\b\.?|inr\b|/-|bucks\b)"
)
_BUDGET_WORDS = (
    r"under|below|less than|cheaper than|lower than|within|up ?to|at most|max(?:imum)?|"
    r"no more than|not more than|budget(?: of| is)?"
)
_BARE_PRICE = re.compile(
    rf"\b(?:{_BUDGET_WORDS})\s+(?P<n>\d{{1,6}})\b(?!\s*(?:-\s*)?(?:minutes?|mins?|min\b|hours?|hrs?))"
)
_MINUTES = re.compile(r"\b(?P<n>\d{1,3})\s*(?:-\s*)?(?:minutes?|mins?|min\b)")
_HOURS = re.compile(r"\b(?P<n>an|one|1|2|two)\s+hours?\b|\b(?P<half>half (?:an )?hour)\b")
_QUARTER_HOUR = re.compile(r"\bquarter (?:of an )?hour\b")
_INCLUSIVE_BEFORE = re.compile(r"\b(?:no|not) more than\s*$|\bat most\s*$|\bup ?to\s*$")
_LOWER_BOUND_BEFORE = re.compile(
    r"\b(?:more than|over|above|at least|minimum|min|starting at|from)\s*$"
)
_STRICT_BEFORE = re.compile(
    r"\b(?:under|below|less than|fewer than|lower than|cheaper than|sooner than|before)\s*$"
)
_INCLUSIVE_AFTER = re.compile(r"^\s*(?:or (?:less|under|below|fewer)|max(?:imum)?\b|at most|tops)")
_QUICK = re.compile(
    r"\b(quick|quickly|quickest|fast|fastest|hurry|rush|rushed|asap|right away|"
    r"immediately|no wait|without waiting|ready now|soon as possible)\b"
)


def _limit(text: str, start: int, end: int, value: int) -> Limit | None:
    before = text[max(0, start - 24) : start]
    after = text[end : end + 16]
    if _INCLUSIVE_BEFORE.search(before) or _INCLUSIVE_AFTER.search(after):
        return Limit(value=value, inclusive=True)
    if _LOWER_BOUND_BEFORE.search(before):
        return None  # a lower bound ("over ₹200"): not supported
    return Limit(value=value, inclusive=not _STRICT_BEFORE.search(before))


def _smallest(limits: list[Limit]) -> Limit | None:
    if not limits:
        return None
    # The tightest limit: the smallest value, strict before inclusive at the same value.
    return min(limits, key=lambda limit: (limit["value"], limit["inclusive"]))


def price_limit(text: str) -> Limit | None:
    limits = []
    taken: list[tuple[int, int]] = []
    for match in _MONEY.finditer(text):
        rupees = int((match.group("a") or match.group("b")).replace(",", ""))
        taken.append(match.span())
        if 1 <= rupees * 100 <= MAX_PRICE_FILTER_PAISE and (
            limit := _limit(text, match.start(), match.end(), rupees * 100)
        ):
            limits.append(limit)
    for match in _BARE_PRICE.finditer(text):
        start = match.start("n")
        if any(a <= start < b for a, b in taken):
            continue
        rupees = int(match.group("n"))
        if 1 <= rupees * 100 <= MAX_PRICE_FILTER_PAISE and (
            limit := _limit(text, start, match.end("n"), rupees * 100)
        ):
            limits.append(limit)
    return _smallest(limits)


def time_limit(text: str) -> Limit | None:
    limits = []
    for match in _MINUTES.finditer(text):
        minutes = int(match.group("n"))
        if 1 <= minutes <= MAX_TIME_FILTER_MINUTES and (
            limit := _limit(text, match.start(), match.end(), minutes)
        ):
            limits.append(limit)
    for match in _HOURS.finditer(text):
        minutes = 30 if match.group("half") else (120 if match.group("n") in ("2", "two") else 60)
        if limit := _limit(text, match.start(), match.end(), minutes):
            limits.append(limit)
    for match in _QUARTER_HOUR.finditer(text):
        if limit := _limit(text, match.start(), match.end(), 15):
            limits.append(limit)
    return _smallest(limits)


# --- Diet, spice, courses, ingredients ----------------------------------------------------

_NO_MEAT = re.compile(r"\b(no|without|not)\s+(meat|nonveg)\b|\bmeat[\s-]?free\b")
_EITHER_DIET = re.compile(r"\b(veg\s+or\s+nonveg|nonveg\s+or\s+veg|either\s+veg)\b")
# Diets and "free from" claims Baratie does not verify: never filtered as if it did.
UNVERIFIED_DIET = re.compile(
    r"\b(vegan|jain|halal|kosher|gluten[\s-]?free|dairy[\s-]?free|lactose[\s-]?free|"
    r"nut[\s-]?free|egg[\s-]?free|allergen[\s-]?free|no onion|no garlic)\b"
)
_NEGATION_BEFORE = re.compile(
    r"\b(no|not|without|allerg\w*|avoid|avoiding|except|free of|nothing with|"
    r"can'?t (eat|have)|cannot (eat|have)|don'?t (eat|have|want)|do not (eat|have|want))"
    r"(\s+\w+){0,2}\s*$"
)
INGREDIENT_WORDS: dict[str, tuple[str, ...]] = {
    "chicken": ("chicken",),
    "mutton": ("mutton", "goat", "lamb"),
    "fish": ("fish",),
    "prawn": ("prawn", "prawns", "shrimp"),
    "seafood": ("seafood", "fish", "prawn", "prawns", "shrimp"),
    "egg": ("egg", "eggs"),
    "paneer": ("paneer",),
    "mushroom": ("mushroom", "mushrooms"),
    "gobi": ("gobi", "cauliflower"),
    "potato": ("potato", "potatoes"),
}
_INGREDIENT_ALIASES = {
    "chicken": "chicken",
    "mutton": "mutton",
    "goat": "mutton",
    "lamb": "mutton",
    "fish": "fish",
    "prawn": "prawn",
    "prawns": "prawn",
    "shrimp": "prawn",
    "shrimps": "prawn",
    "seafood": "seafood",
    "egg": "egg",
    "eggs": "egg",
    "paneer": "paneer",
    "mushroom": "mushroom",
    "mushrooms": "mushroom",
    "gobi": "gobi",
    "cauliflower": "gobi",
    "potato": "potato",
    "potatoes": "potato",
}
NONVEG_INGREDIENTS = frozenset({"chicken", "mutton", "fish", "prawn", "seafood", "egg"})
_INGREDIENT = re.compile(
    r"\b(" + "|".join(sorted(_INGREDIENT_ALIASES, key=len, reverse=True)) + r")\b"
)
_FREE_AFTER = re.compile(r"^[\s-]*(free|allerg\w*)\b")


def _ingredients(text: str) -> tuple[list[str], list[str]]:
    """(wanted, avoided) ingredient names."""
    wanted: list[str] = []
    avoided: list[str] = []
    for match in _INGREDIENT.finditer(text):
        name = _INGREDIENT_ALIASES[match.group(1)]
        before = text[max(0, match.start() - 40) : match.start()]
        after = text[match.end() : match.end() + 12]
        target = avoided if _NEGATION_BEFORE.search(before) or _FREE_AFTER.search(after) else wanted
        if name not in target:
            target.append(name)
    return wanted, [name for name in avoided if name not in wanted]


_SPICE_NONE = re.compile(
    r"\b(not|non|no|zero|without|nothing)[\s-]+(spicy|spice|spiced|chill?i)\b(\s+at all)?"
)
_SPICE_MILD = re.compile(
    r"\b(mild|mildly|not (too|very|that|so|overly) spicy|less spicy|little spicy|"
    r"bit spicy|slightly spicy|light on (the )?spice|less spice|low spice)\b"
)
_SPICE_VERY = re.compile(
    r"\b((very|extra|really|super|most)[\s-]+spicy|spiciest|fiery|hot and spicy|spicy and hot)\b"
)
_SPICE_MEDIUM = re.compile(r"\bmedium[\s-]+(spicy|spice|spiced)\b")
_SPICE_SOME = re.compile(r"\b(spicy|spice|spiced|chill?i|peppery)\b")


def spice_range(text: str) -> tuple[int | None, int | None, bool]:
    """(minimum, maximum, conflict) spice level asked for."""
    lows: list[int] = []
    rest = text
    for pattern, ceiling in ((_SPICE_NONE, 0), (_SPICE_MILD, 1)):
        if pattern.search(rest):
            lows.append(ceiling)
            rest = pattern.sub(" ", rest)
    highs: list[tuple[int, int | None]] = []
    for pattern, floor, ceiling in ((_SPICE_VERY, 3, None), (_SPICE_MEDIUM, 2, 2)):
        if pattern.search(rest):
            highs.append((floor, ceiling))
            rest = pattern.sub(" ", rest)
    if not highs and _SPICE_SOME.search(rest):
        highs.append((2, None))
    if lows and highs:
        return None, None, True
    if lows:
        return None, min(lows), False
    if highs:
        floor, ceiling = max(highs)
        return floor, ceiling, False
    return None, None, False


_COURSES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("breakfast", re.compile(r"\b(breakfast|tiffin)\b")),
    ("snack", re.compile(r"\b(snacks?|starters?|appeti[sz]ers?|bites?|nibbles?)\b")),
    ("main", re.compile(r"\b(main courses?|mains?|lunch|dinner|meal|meals|thali|full meal)\b")),
    ("biryani", re.compile(r"\bbiryanis?\b")),
    ("side", re.compile(r"\b(side dish(es)?|sides?|curry|curries|gravy)\b")),
    (
        "drink",
        re.compile(
            r"\b(drinks?|beverages?|something to drink|coffee|tea|juice|milkshake|thirsty)\b"
        ),
    ),
    ("dessert", re.compile(r"\b(desserts?|sweets?|something sweet|sweet tooth)\b")),
)
_COMBO = re.compile(
    r"\b(meal|full meal|combo|combination|combinations|with an? (drink|dessert|beverage)|"
    r"and an? (drink|dessert|beverage)|something to drink with|plus an? (drink|dessert))\b"
)

# --- Weather ------------------------------------------------------------------------------

_WEATHER_NAMED: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "rainy",
        re.compile(
            r"\b(rain|rainy|raining|rains|monsoon|drizzle|drizzling|wet weather|stormy|"
            r"thunderstorms?)\b"
        ),
    ),
    (
        "sunny",
        re.compile(
            r"\b(sunny|hot (day|weather|afternoon|evening)|heatwave|heat wave|summer|scorching|"
            r"it'?s (so |very |really )?hot( outside| today)?)\b"
        ),
    ),
    ("cloudy", re.compile(r"\b(cloudy|overcast|gloomy)\b")),
    (
        "cool",
        re.compile(
            r"\b(cool|cold|chilly)\s+(weather|day|evening|morning|night)\b|\bchilly\b|\bwinter\b"
        ),
    ),
)
_WEATHER_WORD = re.compile(r"\b(weather|climate|forecast)\b")
WEATHER_QUESTION = re.compile(
    r"\b((what|how)('?s| is) the (weather|temperature)|weather (today|now|outside|like)|"
    r"is it (raining|sunny|cloudy|cold|hot|chilly)( outside| today| now)?\s*$|forecast)\b"
)

_TEMPERATURE: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "hot",
        re.compile(
            r"\b(hot|warm)\s+(drinks?|beverages?|something)\b|\bsomething (hot|warm)\b|\bwarm\b"
        ),
    ),
    (
        "cold",
        re.compile(
            r"\b(cold|chilled|cool|iced|refreshing)\s*(drinks?|beverages?|something)?\b|"
            r"\bsomething (cold|cool|chilled|refreshing)\b"
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class Extracted:
    criteria: Criteria
    conflict: str | None = None
    # Which kinds of constraint the message itself set (not preferences or memory).
    mentioned: frozenset[str] = field(default_factory=frozenset)

    @property
    def any(self) -> bool:
        return bool(self.mentioned)


def empty_criteria() -> Criteria:
    return Criteria(
        courses=[],
        food_type=None,
        spice_min=None,
        spice_max=None,
        price=None,
        time=None,
        quick=False,
        temperature=None,
        ingredients=[],
        avoid=[],
        weather=None,
        use_current_weather=False,
        combos=False,
        exclude=[],
        preferences=[],
    )


def extract(text: str) -> Extracted:
    """Criteria in one message. ``text`` is the raw message; it is folded here."""
    folded_text = folded(text)
    criteria = empty_criteria()
    mentioned: set[str] = set()

    # Weather first: "cool weather" is weather, "cool drink" a temperature.
    rest = folded_text
    for condition, pattern in _WEATHER_NAMED:
        if pattern.search(rest):
            criteria["weather"] = condition
            rest = pattern.sub(" ", rest)
            mentioned.add("weather")
            break
    if criteria["weather"] is None and _WEATHER_WORD.search(rest):
        criteria["use_current_weather"] = True
        mentioned.add("weather")

    for temperature, pattern in _TEMPERATURE:
        if pattern.search(rest):
            criteria["temperature"] = temperature
            mentioned.add("temperature")
            break

    if (price := price_limit(folded_text)) is not None:
        criteria["price"] = price
        mentioned.add("price")
    if (time := time_limit(folded_text)) is not None:
        criteria["time"] = time
        mentioned.add("time")
    if _QUICK.search(folded_text):
        criteria["quick"] = True
        mentioned.add("quick")

    wanted, avoided = _ingredients(folded_text)
    criteria["ingredients"], criteria["avoid"] = wanted, avoided
    if wanted:
        mentioned.add("ingredients")
    if avoided:
        mentioned.add("avoid")

    conflict = None
    either = _EITHER_DIET.search(folded_text)
    no_meat = _NO_MEAT.search(folded_text)
    diet_text = _EITHER_DIET.sub(" ", _NO_MEAT.sub(" ", folded_text))
    tokens = set(raw_tokens(diet_text))
    veg = "veg" in tokens or bool(no_meat)
    nonveg = "nonveg" in tokens or bool(set(wanted) & NONVEG_INGREDIENTS)
    if veg and nonveg:
        conflict = CONFLICT_DIET
    elif veg or nonveg:
        criteria["food_type"] = "veg" if veg else "non-veg"
        mentioned.add("food_type")
    elif either:
        mentioned.add("food_type")  # "veg or non-veg": either is fine

    spice_min, spice_max, spice_conflict = spice_range(rest)
    if spice_conflict:
        conflict = conflict or CONFLICT_SPICE
    elif spice_min is not None or spice_max is not None:
        criteria["spice_min"], criteria["spice_max"] = spice_min, spice_max
        mentioned.add("spice")

    courses = [name for name, pattern in _COURSES if pattern.search(rest)]
    if courses:
        criteria["courses"] = courses
        mentioned.add("courses")
    weather = criteria["weather"] is not None or criteria["use_current_weather"]
    if _COMBO.search(folded_text) or criteria["price"] is not None or weather:
        criteria["combos"] = True
    return Extracted(criteria=criteria, conflict=conflict, mentioned=frozenset(mentioned))
