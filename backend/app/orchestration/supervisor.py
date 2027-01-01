"""The supervisor: intent, constraints and the operations a turn needs, without a model call.

Explicit app actions (buttons) already name their intent: they bypass
classification entirely (``source="action"``). Customer messages are classified
by deterministic rules (``source="rules"``) on top of the knowledge layer's query
analysis (``app.rag.analysis``: named dishes, menu section, vegetarian mark,
topics, allergy questions and live data needed):

1. The message is split into clauses at sentence ends and at "and"/"also" before
   a new question ("Is the dosa available and can I pay by UPI?"), so each part
   goes to the operation that answers it.
2. Each clause is checked for, in order: order changes and placing orders (never
   done from the chat: answered with where to do it), order status (read-only, the
   ``orders`` branch), service requests; weather questions;
   recommendations; a follow-up about one fact of a dish ("is it spicy?");
   availability and waiting time (kitchen tool); prices and menu listings (menu
   tool); restaurant knowledge (cited answers); small talk.
3. A clause that names no dish but refers to one ("it", "that one", "the second
   one") is about the session's ``focus``: the dishes the previous answer was
   about. Without a focus the guest is asked which dish they mean.
4. Recommendation constraints come from every clause no other operation claims
   (``app.orchestration.criteria``), with dish names removed, so "I have ₹300
   and only 15 minutes. Suggest something spicy" is one request. A follow-up
   ("something cheaper", "what about vegetarian?", "anything else?") refines the
   remembered request: named constraints replace their old values, comparatives
   are relative to the top choice, and "else" leaves out what was shown.
5. Stated preferences (vegetarian, spice) apply when the request does not say
   otherwise. A request for non-vegetarian food from a guest who said they are
   vegetarian, or a contradiction within one message, gets a question back.
6. Clauses are merged into one ``Plan``: the intents in order (the first is the
   primary one), the branches to run in parallel, and what each branch needs.

Explicitly stated constraints are recorded from messages and actions: allergies
("I'm allergic to peanuts", "I can't eat dairy") as canonical allergen names,
"allergy mentioned" when none is named, a vegetarian preference and a spice
preference ("I can't handle spicy food"). Allergies are only added during a
session, never dropped. Requests for diets the restaurant does not verify
(vegan, Jain, gluten-free, "nut-free") are answered from the knowledge base and
never filtered as if the menu said so.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from pydantic import TypeAdapter

from app.orchestration.criteria import (
    UNVERIFIED_DIET,
    WEATHER_QUESTION,
    Extracted,
    extract,
    folded,
)
from app.orchestration.interpret import (
    ChangeDraft,
    Conversation,
    DishQuestion,
    RequestService,
    RestaurantQuestion,
    Route,
    SuggestDishes,
)
from app.orchestration.requests import DraftParse, draft_changes, service_requests
from app.orchestration.state import (
    BRANCHES,
    MAX_FOCUS_DISHES,
    MAX_LOOKUP_DISHES,
    MAX_MESSAGE_CHARS,
    SPICE_RANGES,
    Action,
    AddToDraft,
    BrowseMenu,
    CartLine,
    CheckAvailability,
    Choice,
    ClearDraft,
    Constraints,
    Criteria,
    DraftOpData,
    Intent,
    Limit,
    MenuFilter,
    OrderStatusAction,
    Plan,
    PlanSource,
    Recommend,
    RecommendationMemory,
    RemoveFromDraft,
    SelectChoice,
    ServiceRequestAction,
    SetConstraints,
    SuggestedAction,
    TurnInput,
    UpdateDraftItem,
    diets_of,
    no_constraints,
)
from app.rag.analysis import QueryAnalysis, QueryAnalyzer
from app.rag.text import raw_tokens

# --- Stated constraints -------------------------------------------------------------------

_ALLERGENS: dict[str, tuple[str, ...]] = {}
for _names, _allergens in (
    ("peanut peanuts groundnut groundnuts", ("peanut",)),
    ("nut nuts", ("peanut", "tree-nuts")),  # unspecified nuts: both, to be safe
    ("cashew cashews almond almonds walnut walnuts pistachio pistachios hazelnut hazelnuts "
     "pecan pecans", ("tree-nuts",)),
    ("milk dairy lactose ghee curd paneer butter cream cheese yogurt yoghurt", ("milk",)),
    ("gluten wheat", ("wheat",)),
    ("egg eggs", ("egg",)),
    ("fish", ("fish",)),
    ("shellfish prawn prawns shrimp shrimps crab crabs lobster lobsters", ("shellfish",)),
    ("soy soya", ("soy",)),
    ("sesame", ("sesame",)),
    ("mustard", ("mustard",)),
    ("coconut", ("coconut",)),
):  # fmt: skip
    for _name in _names.split():
        _ALLERGENS[_name] = _allergens

_TREE_NUTS = re.compile(r"\btree[\s-]*nuts?\b")
_ALLERGY_ADJECTIVE = re.compile(r"\b(allergic|intolerant|anaphylactic|c(o)?eliac)\b")
_ALLERGY_NOUN = re.compile(r"\b(allerg(y|ies)|intoleran(ce|ces)|anaphylaxis|epipen)\b")
_RESTRICTION = re.compile(
    r"\b(can ?not|can't|cant|don't|dont|do not|must not|shouldn't|never) (eat|have|take)\b"
)
# "I have an allergy", "my son is allergic": someone at the table has one. A general
# question ("Do you handle allergies?") is not a statement.
_SOMEONE_ALLERGIC = re.compile(
    r"\b(i|we|i'm|im|we're|my|our|me|us|he|she|he's|she's|they're|son|daughter|child|kid|"
    r"friend|wife|husband|partner)\b[^.?!]{0,40}\b(allerg\w*|intoleran\w*|c(o)?eliac|anaphyla\w*)"
    r"|\ballergic to\b"
)
# Where the allergens of one statement end: "I'm allergic to nuts, suggest fish".
_STATEMENT_END = re.compile(
    r"[.?!;]|\b(but|so|suggest\w*|recommend\w*|what|which|show|can|could|would|is|are|do|does|"
    r"please|give|want|need|also|how)\b"
)
# On folded text, where "vegetarian" reads "veg".
_VEGETARIAN = re.compile(
    r"\b(i am|i'm|im|we are|we're|were|i eat|we eat)\s+((a|all|strictly|pure|only)\s+)?veg\b"
    r"|\bveg\s+only\b|\bonly\s+veg\b|\bno meat\b"
)
_I = r"\b(i|we|i'm|im|we're)\s+(really\s+|do\s+|just\s+)?"
_SPICE_STATEMENTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("not_spicy", re.compile(_I + r"(can'?t|cannot|don'?t|do not|never)\s+(eat|have|take|handle|"
                             r"tolerate)\s+any\s+(spice|spicy|chill?i)")),
    ("mild", re.compile(_I + r"(can'?t|cannot|don'?t|do not|never|not)\s+(eat|have|take|handle|"
                        r"tolerate|like|good with|into)\s+(much\s+|too much\s+)?(spice|spicy|"
                        r"chill?i|hot food)")),
    ("very_spicy", re.compile(_I + r"(like|love|prefer|enjoy)\s+(it\s+|my food\s+|food\s+)?"
                              r"(very|extra|really)\s+spicy")),
    ("spicy", re.compile(_I + r"(like|love|prefer|enjoy)\s+(it\s+|my food\s+|food\s+|things\s+)?"
                         r"(spicy|spice|hot)\b")),
)  # fmt: skip


# Unverified diets in folded text, by their stored name (``UnverifiedDiet``).
_DIET_NAMES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern))
    for name, pattern in (
        ("vegan", r"\bvegans?\b"),
        ("jain", r"\bjains?\b"),
        ("halal", r"\bhalal\b"),
        ("kosher", r"\bkosher\b"),
        ("gluten_free", r"\bgluten[\s-]?free\b"),
        ("dairy_free", r"\bdairy[\s-]?free\b"),
        ("lactose_free", r"\blactose[\s-]?free\b"),
        ("nut_free", r"\bnut[\s-]?free\b"),
        ("egg_free", r"\begg[\s-]?free\b"),
        ("allergen_free", r"\ballergen[\s-]?free\b"),
        ("no_onion_garlic", r"\bno (onions?|garlic)\b"),
    )
)
# Who the statement is about: the guest, their table, or someone at it.
_DIET_SUBJECT = re.compile(
    r"\b(i'm|i'd|i've|we're|we've|im|i|we|my \w+(?: \w+)? (?:is|are|has|follows|eats)|"
    r"(?:he|she|they)(?:'s|'re| is| are| has| follows| eats))\b"
)
# The only words allowed between the subject and the diet in a statement: "I'm a strict
# vegan", "I follow a Jain diet", "we only eat halal", "I'm on a gluten-free diet". Any
# other word ("I love vegan food", "can I get vegan food?") is not a statement about oneself.
_DIET_FILLER = frozenset(
    [
        "a",
        "an",
        "am",
        "are",
        "is",
        "be",
        "been",
        "also",
        "only",
        "strictly",
        "strict",
        "fully",
        "completely",
        "now",
        "currently",
        "mostly",
        "follow",
        "follows",
        "following",
        "eat",
        "eats",
        "eating",
        "keep",
        "keeps",
        "keeping",
        "observe",
        "need",
        "needs",
        "must",
        "have",
        "has",
        "to",
        "can",
        "on",
        "diet",
    ]
)
_DIET_NEGATION = frozenset(
    ["not", "n't", "no", "never", "longer", "aren't", "isn't", "don't", "doesn't", "dont"]
)
# "I have no dietary restrictions", "I eat everything": no unverified diet any more.
_NO_DIET = re.compile(
    r"\b(i|we)\b[^.?!]{0,20}\b(no (dietary |diet )?restrictions?|eat (everything|anything))\b"
)


def diet_statements(folded_text: str) -> list[tuple[str, str, tuple[int, int]]]:
    """(diet, "stated" or "negated", span) for every diet a sentence of ``folded_text`` says
    the guest (or someone at the table) follows or no longer follows. Questions and
    mentions about the menu ("Do you have vegan dishes?") are not statements."""
    found = []
    for name, pattern in _DIET_NAMES:
        for match in pattern.finditer(folded_text):
            start = max(folded_text.rfind(mark, 0, match.start()) for mark in ".?!;,") + 1
            subjects = list(_DIET_SUBJECT.finditer(folded_text, start, match.start()))
            if not subjects:
                continue
            subject = subjects[-1]
            between = re.findall(r"[a-z']+", folded_text[subject.end() : match.start()])
            words = [w.removeprefix("'") for w in between]
            contracted = [w for w in words if w.endswith("n't")]
            plain = [w for w in words if not w.endswith("n't")]
            if len(words) > 5 or any(
                w not in _DIET_FILLER and w not in _DIET_NEGATION for w in plain
            ):
                continue
            negated = bool(contracted) or any(w in _DIET_NEGATION for w in plain)
            found.append((name, "negated" if negated else "stated", (subject.start(), match.end())))
    return found


@dataclass(frozen=True, slots=True)
class Stated:
    allergies: frozenset[str] = frozenset()
    allergy_mentioned: bool = False
    food_type: str | None = None
    spice: str | None = None
    diets: frozenset[str] = frozenset()  # unverified diets the guest says they follow
    diets_removed: frozenset[str] = frozenset()  # "I'm not vegan any more"
    no_diets: bool = False  # "I have no dietary restrictions"


def _allergen_windows(text: str) -> Iterable[str]:
    """The words of each allergy statement: after "allergic to" or "can't eat", and
    also the few words before "allergy" ("a peanut allergy"), within one sentence."""
    for pattern, back in (
        (_ALLERGY_ADJECTIVE, False),
        (_ALLERGY_NOUN, True),
        (_RESTRICTION, False),
    ):
        for match in pattern.finditer(text):
            start = match.start()
            if back:
                prefix = text[max(0, start - 30) : start]
                cut = max(prefix.rfind(mark) for mark in ".?!;,")
                start -= len(prefix) - (cut + 1)
            end_match = _STATEMENT_END.search(text, match.end())
            yield text[start : end_match.start() if end_match else len(text)]


def stated_constraints(text: str) -> Stated:
    """What the guest states about themselves in ``text``.

    Questions about an allergen ("Does the payasam contain nuts?", "Do you handle
    allergies?") state nothing; "I'm allergic to nuts", "I have a peanut allergy" and
    "I can't eat dairy" do. A question naming an allergy ("Is it safe for a peanut
    allergy?") is recorded too: someone at the table may have it.
    """
    folded_text = folded(text)
    allergy = bool(_SOMEONE_ALLERGIC.search(folded_text))
    found: set[str] = set()
    for window in _allergen_windows(folded_text):
        if _TREE_NUTS.search(window):
            found.add("tree-nuts")
            window = _TREE_NUTS.sub(" ", window)
        for token in raw_tokens(window):
            found.update(_ALLERGENS.get(token, ()))
    spice = next((name for name, pattern in _SPICE_STATEMENTS if pattern.search(folded_text)), None)
    diets = diet_statements(folded_text)
    return Stated(
        allergies=frozenset(found),
        allergy_mentioned=allergy or bool(found),
        food_type="veg" if _VEGETARIAN.search(folded_text) else None,
        spice=spice,
        diets=frozenset(name for name, kind, _ in diets if kind == "stated"),
        diets_removed=frozenset(name for name, kind, _ in diets if kind == "negated"),
        no_diets=bool(_NO_DIET.search(folded_text)),
    )


def merge_constraints(
    current: Constraints,
    stated: Stated = Stated(),
    *,
    clear_food_type: bool = False,
    clear_spice: bool = False,
) -> Constraints:
    """Allergies are only added; preferences and unverified diets may be set or cleared."""
    merged = sorted(set(current["allergies"]) | stated.allergies)
    diets = set() if stated.no_diets else set(diets_of(current))
    diets = (diets - stated.diets_removed) | stated.diets
    return Constraints(
        allergies=merged,
        allergy_mentioned=current["allergy_mentioned"] or stated.allergy_mentioned or bool(merged),
        food_type=None if clear_food_type else (stated.food_type or current["food_type"]),
        spice=None if clear_spice else (stated.spice or current["spice"]),
        diets=sorted(diets),
    )


def session_constraints(remembered: Constraints | None, stored: Constraints | None) -> Constraints:
    """The checkpoint's constraints, with every allergy stored for the session added.

    After a restart the checkpoint is gone and the stored constraints are all there is.
    """
    if remembered is None:
        return stored or no_constraints()
    if stored is None:
        return remembered
    allergies = sorted(set(remembered["allergies"]) | set(stored["allergies"]))
    return Constraints(
        allergies=allergies,
        allergy_mentioned=remembered["allergy_mentioned"] or stored["allergy_mentioned"],
        food_type=remembered["food_type"],
        spice=remembered["spice"],
        # The checkpoint's diets are the latest; a checkpoint from before diets were kept
        # has none recorded, so the stored ones hold.
        diets=diets_of(remembered) if "diets" in remembered else diets_of(stored),
    )


# --- Classification -----------------------------------------------------------------------

_CLAUSE_BREAK = re.compile(
    r"([?!;]+|\.(?=\s|$)"
    r"|,?\s+(?:and|also|plus|then)\s+(?=(?:is|are|can|could|do|does|did|what|where|when|how|"
    r"which|who|why|will|would|may|please|tell|show|suggest|recommend|add|remove|delete|drop|"
    r"change|update|set|clear)\b))",
    re.IGNORECASE,
)
_ORDER_STATUS = re.compile(
    r"\b(where('s| is)|status of|track|when will) (my|our) (order|food)\b|\border status\b"
)
# Changing a placed order (never done from the chat), as opposed to a dish in the draft.
_PLACED_ORDER_CHANGE = re.compile(
    r"\b(cancel|change|modify|edit|update)\b[^.?!]*\b(my|our|the) order\b"
)
# Tables, seats and bookings: never a dish ("How long does it take to get a table?").
_TABLE = re.compile(
    r"\b(tables?|seats?|seating|seated|reservations?|reserve|booking|book (a|the))\b"
)
# "for 4 people", "for all of us": suggestions are one serving each.
_GROUP = re.compile(
    r"\bfor (?P<n>\d{1,2}|two|three|four|five|six|seven|eight|nine|ten) (people|persons|"
    r"guests|of us|adults|kids|children)\b|\bfor (all of us|everyone|the (whole )?(table|"
    r"group|family)|my family|the kids)\b"
)
_GROUP_SIZES = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10}  # fmt: skip
_RECOMMEND = re.compile(
    r"\b(recommend\w*|suggest\w*|what should (i|we) (eat|order|try|have|get|drink)|"
    r"what (can|could) (i|we) (eat|have|get|order|try|drink)|what('s| is) good|"
    r"best (dish|thing|option)|your favou?rite|(i'?m|we'?re) (hungry|starving|thirsty)|"
    r"in the mood for|craving|ideas?)\b"
)
_SOMETHING = re.compile(r"\b(something|anything|options?)\b")
_REFINE = re.compile(
    r"\b(cheaper|less expensive|more affordable|lower price|quicker|faster|sooner|"
    r"less spicy|milder|not as spicy|spicier|more spicy|hotter|something else|anything else|"
    r"other options?|another|different|more options|what else|instead|what about|how about|"
    r"any other)\b"
)
_CHEAPER = re.compile(r"\b(cheaper|less expensive|more affordable|lower price)\b")
_QUICKER = re.compile(r"\b(quicker|faster|sooner)\b")
_MILDER = re.compile(r"\b(less spicy|milder|not as spicy)\b")
_SPICIER = re.compile(r"\b(spicier|more spicy|hotter)\b")
_OTHER = re.compile(
    r"\b(something else|anything else|other options?|another|different|more options|what else|"
    r"any other)\b"
)
_COMPARATIVE = re.compile(
    r"\b(cheaper|less expensive|more affordable|quicker|faster|sooner|less spicy|milder|"
    r"spicier|more spicy|something else|anything else|other options?|more options)\b"
)
# "Is it available?", "How long does it take?": the kitchen, for a dish referred to.
_STOCK = re.compile(r"\b(available|in stock|sold out|any left|ready|how long|wait|take|minutes?)\b")
_CART = re.compile(r"\b(my|our|the) cart\b|\beverything in\b")
_CART_AVAILABILITY = re.compile(r"\b(available|availability|in stock|sold out|left|ready)\b")
_LISTING = re.compile(
    r"\b(what|which|show|list|any|do you have|do you serve|have you got|options)\b"
)
_MENU_WORD = re.compile(r"\bmenu\b")

# Time and service-hours questions, answered from the turn's server clock reading.
_GREETING_TIME = re.compile(r"\bgood (?:morning|afternoon|evening|night)\b")
_TIME_QUESTION = re.compile(
    r"\bwhat(?:'s| is) the (?:current )?time\b|\bwhat time is it\b|\bcurrent time\b"
    r"|\btime (?:is it )?(?:right )?now\b|\bwhat time do you have\b"
)
_OPEN_QUESTION = re.compile(
    r"\b(?:are|is) (?:you|baratie|the (?:restaurant|kitchen|dining room))(?: still)? open\b"
    r"|\b(?:are|is) (?:you|baratie|the (?:restaurant|kitchen)) closed\b"
    r"|\bopen (?:right )?now\b|\bstill (?:taking|accepting) orders\b"
    r"|\b(?:are|is) (?:you|baratie|the kitchen) (?:still )?(?:taking|accepting) orders\b"
    r"|\bcan (?:i|we) still order\b|\bis it too late to order\b"
)
_NOW = re.compile(r"\b(?:now|right now|at the moment|currently|at this hour|this time)\b")
_NOW_MENU = re.compile(
    r"\b(?:available|serving|served|on the menu|menu|can (?:i|we) (?:order|get|have|eat)"
    r"|do you have|is there|what(?:'s| is) there|dishes|food)\b"
)
_PERIOD_WORDS = {
    "overnight": "overnight",
    "late night": "overnight",
    "morning": "morning",
    "afternoon": "afternoon",
    "lunch": "afternoon",
    "evening": "evening",
    "night": "night",
    "dinner": "night",
    "tonight": "night",
}
_PERIOD_MENU = re.compile(
    r"\b(?:(?P<a>overnight|late[- ]night|morning|afternoon|lunch|evening|night|dinner|tonight)\s+"
    r"(?:menu|food|foods|dishes|items|options|specials)"
    r"|(?:menu|food|foods|dishes|serve|served|have|eat|get|order|options)\b[^?.!]*?"
    r"\b(?:in the |at |for |this |the )?(?P<b>overnight|late[- ]night|morning|afternoon|lunch"
    r"|evening|night|dinner|tonight)"
    r"|what(?:'s| is) for (?P<c>lunch|dinner))\b"
)
# "When can I get pongal?" asks about the hours: checked before draft requests ("can I get").
_WHEN_QUESTION = re.compile(
    r"^\W*(?:when (?:is|are|can (?:i|we) (?:get|have|order)|do you (?:serve|make|have))"
    r"|what times? (?:is|are|do you serve|can (?:i|we) (?:get|have|order))"
    r"|(?:at )?which (?:time|service|menu))\b"
)
_WHEN_SERVED = re.compile(
    r"\b(?:served|available|serve)\b[^?.!]*\b(?:all day|in the (?:morning|afternoon|evening)"
    r"|at night|for (?:breakfast|lunch|dinner)|in the night)\b"
)


# A suggestion for a named meal: "something for dinner", "what should I have for lunch?".
_MEAL_REQUEST = re.compile(
    r"\b(?:for|at) (?P<a>lunch|dinner|supper)\b|\b(?P<b>tonight|overnight)\b"
    r"|\b(?:this|in the|for the) (?P<c>morning|afternoon|evening|night)\b"
    r"|\b(?P<d>late[- ]night)\b"
)
_MEAL_PERIODS = {
    "overnight": "overnight",
    "late night": "overnight",
    "lunch": "afternoon",
    "dinner": "night",
    "supper": "night",
    "tonight": "night",
    "morning": "morning",
    "afternoon": "afternoon",
    "evening": "evening",
    "night": "night",
}


def meal_request(folded_text: str) -> str | None:
    """The service a suggestion request names ("for dinner" is the night menu), if any."""
    match = _MEAL_REQUEST.search(_GREETING_TIME.sub(" ", folded_text))
    if match is None:
        return None
    word = match.group("a") or match.group("b") or match.group("c") or match.group("d")
    return _MEAL_PERIODS[word.replace("-", " ")]


def hours_question(folded_text: str, has_dish: bool) -> tuple[str | None, str | None]:
    """(HoursQuestion or None, service filter or None) for one clause. A dish named or
    referred to makes it a question about that dish's hours."""
    text = _GREETING_TIME.sub(" ", folded_text)
    if has_dish:
        asked = _WHEN_QUESTION.search(text) or _WHEN_SERVED.search(text)
        return ("dish", None) if asked else (None, None)
    if _TIME_QUESTION.search(text):
        return "time", None
    if _OPEN_QUESTION.search(text):
        return "open", None
    if (match := _PERIOD_MENU.search(text)) is not None:
        word = match.group("a") or match.group("b") or match.group("c")
        return None, _PERIOD_WORDS[word.replace("-", " ")]
    if _NOW.search(text) and _NOW_MENU.search(text):
        return None, "now"
    return None, None


_REFERENCE = re.compile(
    r"\b(it|its|it's|that|this|these|those|they|them|both|the (first|second|third|last) "
    r"(one|option|choice|dish)?|that one|this one|option \d|number \d|#\d)\b"
)
_ORDINAL = re.compile(
    r"\b(?:the )?(first|second|third|fourth|fifth|sixth|last)\b"
    r"|\b(?:option|number|choice|#)\s*(\d)\b"
)
_ORDINALS = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "sixth": 5}
_QUESTION = re.compile(r"\?|(^|,)\s*(is|are|how|does|do|will|would|can|could|what|which|tell me)\b")
_SPICE_ASPECT = re.compile(r"\b(spicy|spice|spiced|how hot|too hot|chill?i|mild)\b")
_DIET_ASPECT = re.compile(r"\b(veg|nonveg)\b")
# Topics that make a clause a restaurant question even when a tool answers part of it.
_RESTAURANT_TOPICS = frozenset({"policy", "service", "offers", "history"})
_MENU_TOPICS = frozenset({"menu", "ingredient"})
_DISH_KNOWLEDGE_TOPICS = frozenset({"menu", "ingredient", "allergen", "dietary"})

_ACTION_INTENTS = {
    "check_availability": Intent.AVAILABILITY_QUERY,
    "browse_menu": Intent.MENU_QUERY,
    "set_constraints": Intent.GENERAL_CONVERSATION,
    "recommend": Intent.FOOD_RECOMMENDATION,
    "select_choice": Intent.FOOD_ORDER,
    "add_to_draft": Intent.FOOD_ORDER,
    "update_draft_item": Intent.ORDER_MODIFICATION,
    "remove_from_draft": Intent.ORDER_MODIFICATION,
    "clear_draft": Intent.ORDER_MODIFICATION,
    "service_request": Intent.SERVICE_REQUEST,
    "place_order": Intent.FOOD_ORDER,
    "order_status": Intent.ORDER_STATUS,
    "modify_order": Intent.ORDER_MODIFICATION,
}
# Buttons the chat answers without acting, and the operation each stands for.
_DEFERRED_ACTIONS = {
    "place_order": "order",
    "modify_order": "order_change",
}
SERVICE_LABELS = {
    "water": "water",
    "tissues": "tissues",
    "cleaning": "table cleaning",
    "cutlery": "cutlery",
    "bill": "the bill",
}

CLARIFY_DISH = "Which dish would you like me to check?"
CLARIFY_REFERENCE = "Which dish do you mean? Tell me its name and I'll check."
CLARIFY_UNCLEAR = (
    "Could you tell me a little more? I can suggest dishes, check whether a dish is available "
    "and how long it takes, show menu dishes and prices, or answer questions about Baratie."
)
CLARIFY_REFINE = (
    "Could you tell me what you'd like? For example a budget, how much time you have, "
    "vegetarian or not, or how spicy."
)
CLARIFY_VEG_PREFERENCE = (
    "Earlier you said you prefer vegetarian dishes. Should I suggest non-vegetarian "
    "dishes this time?"
)
GROUP_NOTE_START = "Each suggestion is one serving."
CLARIFY_GROUP_BUDGET = (
    "Suggestions are priced for one serving of each dish. Is that budget per person or for "
    "everyone together?"
)
CLARIFY_CANCEL = (
    "Placed orders can't be changed from the chat yet. If you meant your draft, I can clear "
    "it for you."
)
STALE_CHOICE = (
    "That suggestion is no longer current, so nothing was added. Ask me for suggestions again "
    "and choose from the new ones."
)
CLARIFY_UNVERIFIED_DIET = (
    "I can't suggest dishes for that diet, because Baratie doesn't verify it. "
    "I can suggest vegetarian dishes, and a staff member can check them for you."
)
CLARIFY_STORED_DIET = (
    "You told me you follow a {diets} diet. Baratie doesn't verify dishes for it, so I can't "
    "suggest any; a staff member can check dishes for you. If that has changed, just tell me."
)
DIET_LABELS: dict[str, str] = {
    "vegan": "vegan",
    "jain": "Jain",
    "halal": "halal",
    "kosher": "kosher",
    "gluten_free": "gluten-free",
    "dairy_free": "dairy-free",
    "lactose_free": "lactose-free",
    "nut_free": "nut-free",
    "egg_free": "egg-free",
    "allergen_free": "allergen-free",
    "no_onion_garlic": "no onion or garlic",
}


def diet_names(diets: Iterable[str]) -> str:
    names = [DIET_LABELS.get(diet, diet) for diet in diets]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def stored_diet_clarification(diets: Sequence[str]) -> str:
    return CLARIFY_STORED_DIET.format(diets=diet_names(diets))


def stored_diet_listing(diets: Sequence[str]) -> str:
    return (
        f"These are menu dishes, not dishes checked for a {diet_names(diets)} diet: please ask "
        "a staff member before you order."
    )


UNVERIFIED_DIET_LISTING = (
    "These are menu dishes, not dishes checked for that diet: please ask a staff member "
    "before you order."
)


@dataclass(frozen=True, slots=True)
class Memory:
    """What the supervisor reads from the session's memory."""

    constraints: Constraints
    cart: tuple[CartLine, ...] = ()
    focus: tuple[str, ...] = ()
    recommendation: RecommendationMemory | None = None


@dataclass
class _Clause:
    text: str
    analysis: QueryAnalysis
    intents: list[Intent] = field(default_factory=list)
    deferred: Intent | None = None
    subject: tuple[str, ...] = ()  # named dishes, or the focus it refers to
    referenced: bool = False  # refers to a dish without naming one
    availability: bool = False
    wants_cart: bool = False
    menu: MenuFilter | None = None
    aspect: str | None = None
    knowledge: bool = False
    question: str | None = None  # knowledge question, when it is not the clause itself
    recommend: bool = False
    refine: bool = False
    weather_question: bool = False
    unverified_diet: bool = False
    vague_refine: bool = False  # "something cheaper" with no recommendation to refine
    small_talk: bool = False
    needs_dish: bool = False
    table: bool = False  # about tables or seats, not a dish
    draft: DraftParse | None = None
    services: tuple[str, ...] = ()
    services_negated: tuple[str, ...] = ()
    services_later: tuple[str, ...] = ()
    cancel_order: bool = False  # "cancel my order" naming no dish
    vague: bool = False  # only a knowledge search would answer it, on no recognised subject
    hours: str | None = None  # HoursQuestion: answered from the turn's clock reading

    @property
    def claimed(self) -> bool:
        """Another operation answers it, so its words are not recommendation constraints."""
        if self.recommend or self.refine:
            return False
        return bool(
            self.deferred
            or self.draft is not None
            or self.services
            or self.services_negated
            or self.services_later
            or self.table
            or self.availability
            or self.menu is not None
            or self.aspect
            or self.weather_question
            or self.hours is not None
            or self.needs_dish
            or (self.knowledge and self.question is None and self._real_topic())
        )

    def _real_topic(self) -> bool:
        analysis = self.analysis
        return bool(analysis.safety or analysis.topics & (_RESTAURANT_TOPICS | {"dietary"}))


def split_questions(text: str) -> list[tuple[str, bool]]:
    """The clauses of a message, each with whether it ended with a question mark."""
    pieces = _CLAUSE_BREAK.split(text)
    clauses: list[tuple[str, bool]] = []
    for index in range(0, len(pieces), 2):
        part = pieces[index].strip(" ,")
        separator = pieces[index + 1] if index + 1 < len(pieces) else ""
        if part and any(char.isalnum() for char in part):
            clauses.append((part, "?" in separator))
    return clauses


def split_clauses(text: str) -> list[str]:
    return [part for part, _ in split_questions(text)]


def _knowledge_intent(analysis: QueryAnalysis, subject: Sequence[str] = ()) -> Intent:
    if analysis.complaint:  # about the food served: the food quality policy answers it
        return Intent.RESTAURANT_POLICY
    if analysis.dish_ids or analysis.category or subject:
        return Intent.MENU_QUERY
    if analysis.topics and analysis.topics <= _MENU_TOPICS:
        return Intent.MENU_QUERY
    return Intent.RESTAURANT_POLICY


_PLURAL_REFERENCE = re.compile(r"\b(these|those|they|them|both|all of them|either)\b")


def _ordinal(text: str, memory: Memory) -> int | None:
    """The 0-based choice of the latest recommendation an ordinal names, if any."""
    choices: list[Choice] = memory.recommendation["choices"] if memory.recommendation else []
    match = _ORDINAL.search(text)
    if match is None or not choices:
        return None
    if match.group(1) == "last":
        return len(choices) - 1
    if match.group(1):
        return _ORDINALS[match.group(1)]
    return int(match.group(2)) - 1


def _resolve(text: str, memory: Memory) -> tuple[str, ...]:
    """The dishes a reference without a dish name points to, or nothing.

    "the second one" is that choice of the last recommendation; "they" or "both" are
    all the focus dishes; "it" or "that" is the first of them (the top choice).
    """
    choices: list[Choice] = memory.recommendation["choices"] if memory.recommendation else []
    match = _ORDINAL.search(text)
    if match and choices:
        if match.group(1) == "last":
            index = len(choices) - 1
        elif match.group(1):
            index = _ORDINALS[match.group(1)]
        else:
            index = int(match.group(2)) - 1
        if 0 <= index < len(choices):
            return tuple(line["food_id"] for line in choices[index]["lines"])
        return ()
    if _PLURAL_REFERENCE.search(text):
        return memory.focus
    return memory.focus[:1]


def _classify(
    text: str, analyzer: QueryAnalyzer, memory: Memory, asked: bool = False
) -> _Clause | None:
    try:
        analysis = analyzer.analyze(text)
    except ValueError:
        return None
    folded_text = folded(text)
    clause = _Clause(text=text, analysis=analysis, subject=analysis.dish_ids)
    needs = set(analysis.tool_needs)
    clause.table = bool(_TABLE.search(folded_text)) and not analysis.dish_ids
    if not analysis.dish_ids and not clause.table and _REFERENCE.search(folded_text):
        clause.referenced = True
        clause.subject = _resolve(folded_text, memory)
    if clause.table:
        # Tables, seats and bookings are restaurant questions, answered from the policies.
        clause.knowledge = True
        clause.intents.append(Intent.RESTAURANT_POLICY)
        return clause
    hours, period = hours_question(folded_text, bool(clause.subject))
    if hours == "dish" and _WHEN_QUESTION.search(folded_text):
        # "When can I get pongal?" is a question, not a request to add it.
        clause.hours, clause.availability = hours, True
        clause.intents.append(Intent.AVAILABILITY_QUERY)
        return clause
    if hours in ("time", "open"):
        # "What time is it?", "Are you still open?": the clock reading answers it.
        clause.hours = hours
        clause.intents.append(Intent.RESTAURANT_POLICY)
        return clause

    service = service_requests(text)
    clause.services, clause.services_negated = service.kinds, service.negated
    clause.services_later = service.later
    if service.kinds:
        clause.intents.append(Intent.SERVICE_REQUEST)
    draft = draft_changes(
        text,
        analyzer,
        referenced=clause.subject if clause.referenced else (),
        choice=_ordinal(folded_text, memory),
        asked=asked,
    )
    if draft.kind == "place":
        clause.deferred = Intent.FOOD_ORDER
        clause.intents.append(Intent.FOOD_ORDER)
    elif (
        draft.ops
        or draft.choice is not None
        or draft.needs_dish
        or draft.negated
        or draft.negated_all
        or draft.invalid_any
        or draft.confirm
        or draft.unclear_any
    ):
        clause.draft = draft
        clause.intents.append(
            Intent.FOOD_ORDER if draft.kind in ("add", None) else Intent.ORDER_MODIFICATION
        )
    elif _PLACED_ORDER_CHANGE.search(folded_text):
        clause.cancel_order = True
        clause.intents.append(Intent.ORDER_MODIFICATION)
    elif "order_status" in needs or _ORDER_STATUS.search(folded_text):
        clause.deferred = Intent.ORDER_STATUS
        clause.intents.append(Intent.ORDER_STATUS)
    if (
        clause.deferred
        or clause.draft
        or clause.cancel_order
        or service.kinds
        or ((service.negated or service.later) and not analysis.dish_ids)
    ):
        # Only allergy questions are answered alongside an explicit request: "change the
        # idli to 3" is not a question about the changes policy.
        if analysis.decision == "retrieve" and analysis.safety:
            clause.knowledge = True
            clause.intents.append(_knowledge_intent(analysis))
        return clause
    if hours == "dish":
        # "When is pongal served?": the dish's hours and whether it is served now.
        clause.hours, clause.availability = hours, True
        clause.intents.append(Intent.AVAILABILITY_QUERY)
        return clause
    if period is not None and not _RECOMMEND.search(folded_text):
        # "What's on the morning menu?", "What can I order now?": one service's dishes.
        clause.menu = MenuFilter(
            food_ids=[],
            category=analysis.category,
            food_type=analysis.food_type,
            max_price_paise=None,
            period=period,
        )
        clause.hours = "menu"
        clause.intents.append(Intent.MENU_QUERY)
        return clause
    food_context = bool(clause.subject or analysis.category or analysis.food_type)

    if UNVERIFIED_DIET.search(folded_text) and not _only_negated_diets(folded_text):
        clause.unverified_diet = True
        clause.knowledge = True
        clause.intents.append(Intent.MENU_QUERY)
        return clause

    extracted = extract(text)
    recommend = bool(
        _RECOMMEND.search(folded_text)
        # "Anything vegetarian under ₹100?", "something spicy but not too spicy"
        or (_SOMETHING.search(folded_text) and (extracted.any or extracted.conflict))
        # "I have ₹300 and only 15 minutes."
        or (
            extracted.mentioned & {"price", "time"}
            and not clause.subject
            and not _LISTING.search(folded_text)
            and not _MENU_WORD.search(folded_text)
        )
    )
    refine = memory.recommendation is not None and bool(_REFINE.search(folded_text))
    if WEATHER_QUESTION.search(folded_text) and not recommend:
        clause.weather_question = True
        clause.intents.append(Intent.GENERAL_CONVERSATION)
        return clause
    if not recommend and not refine and not clause.subject and _COMPARATIVE.search(folded_text):
        clause.vague_refine = True
        clause.intents.append(Intent.CLARIFICATION_REQUIRED)
        return clause
    if recommend or refine:
        clause.recommend, clause.refine = recommend, refine
        clause.intents.append(Intent.FOOD_RECOMMENDATION)
        if analysis.decision == "retrieve" and (
            analysis.safety or analysis.topics & _RESTAURANT_TOPICS
        ):
            clause.knowledge = True
            clause.intents.append(_knowledge_intent(analysis))
        return clause

    question = bool(_QUESTION.search(folded_text))
    if clause.subject and question and not needs:
        if _SPICE_ASPECT.search(folded_text):
            clause.aspect = "spice"
        elif _DIET_ASPECT.search(folded_text) and not analysis.safety:
            clause.aspect = "diet"
        if clause.aspect:
            clause.intents.append(Intent.MENU_QUERY)
            return clause

    asks_stock = clause.referenced and bool(clause.subject) and bool(_STOCK.search(folded_text))
    if (
        needs & {"availability", "wait_time"}
        or asks_stock
        or (_CART.search(folded_text) and _CART_AVAILABILITY.search(folded_text))
    ):
        clause.availability = True
        clause.wants_cart = bool(_CART.search(folded_text))
        clause.intents.append(Intent.AVAILABILITY_QUERY)

    criteria = extracted.criteria
    max_price = criteria["price"]["value"] if criteria["price"] else None
    listing = not clause.subject and bool(_LISTING.search(folded_text) or max_price)
    menu_scope = food_context or bool(_MENU_WORD.search(folded_text))
    if ("menu_price" in needs and (food_context or _MENU_WORD.search(folded_text))) or (
        listing and menu_scope
    ):
        clause.menu = MenuFilter(
            food_ids=list(clause.subject[:MAX_LOOKUP_DISHES]),
            category=analysis.category,
            food_type=analysis.food_type,
            max_price_paise=max_price,
        )
        clause.intents.append(Intent.MENU_QUERY)
    elif "menu_price" in needs:
        clause.needs_dish = True  # "How much is it?" with nothing to refer to

    if analysis.decision == "retrieve":
        if clause.availability or clause.menu is not None:
            clause.knowledge = bool(
                analysis.safety or analysis.explains or analysis.topics & _RESTAURANT_TOPICS
            )
        else:
            clause.knowledge = True
        if clause.knowledge and clause.referenced:
            if not clause.subject:
                clause.knowledge = False
                clause.needs_dish = True  # "What's in it?" with nothing to refer to
            elif not analysis.topics or analysis.topics <= _DISH_KNOWLEDGE_TOPICS:
                clause.question = _about(clause.subject, analyzer, text)
        if clause.knowledge:
            clause.intents.append(_knowledge_intent(analysis, clause.subject))
            # Nothing the analysis recognised: no topic, dish, section or allergy.
            clause.vague = not (
                analysis.topics
                or analysis.dish_ids
                or analysis.category
                or analysis.safety
                or clause.subject
                or analysis.tool_needs
            )
    clause.small_talk = analysis.decision == "not_needed" and analysis.reason == "small talk"
    return clause


def _only_negated_diets(folded_text: str) -> bool:
    """Every diet the text names is one the guest says they no longer follow."""
    statements = diet_statements(folded_text)
    return (
        bool(statements)
        and all(kind == "negated" for _, kind, _ in statements)
        and len(statements) >= len(UNVERIFIED_DIET.findall(folded_text))
    )


def guard_unverified_diets(plan: Plan, constraints: Constraints) -> Plan:
    """No suggestions while the session has an unverified diet, whichever path planned the
    turn (rules, a button, the model's choice). Lookups, answers and explicit draft changes
    still run; a menu listing says it is not checked for the diet."""
    diets = diets_of(constraints)
    if not diets:
        return plan
    guarded = Plan(**plan)  # type: ignore[typeddict-item]
    notes = list(plan["notes"])
    criteria = plan["recommendation"]
    if criteria is not None:
        dropped = {"kitchen"} | ({"weather"} if criteria["use_current_weather"] else set())
        guarded["recommendation"] = None
        guarded["branches"] = [b for b in plan["branches"] if b not in dropped]
        intents = [i for i in plan["intents"] if i != Intent.FOOD_RECOMMENDATION.value]
        guarded["intents"] = intents or [Intent.CLARIFICATION_REQUIRED.value]
        guarded["intent"] = guarded["intents"][0]
        guarded["clarify"] = plan["clarify"] or stored_diet_clarification(diets)
    guarded["suggested"] = [
        item for item in plan["suggested"] if item["action"].get("type") != "recommend"
    ]
    menu = plan["menu"]
    listing = "menu" in guarded["branches"] and menu is not None and not menu["food_ids"]
    if listing and UNVERIFIED_DIET_LISTING not in notes:
        notes.append(stored_diet_listing(diets))
    guarded["notes"] = list(dict.fromkeys(notes))
    return guarded


def _about(subject: Sequence[str], analyzer: QueryAnalyzer, text: str) -> str:
    """A follow-up question with the dishes it refers to named: "Chicken 65: is it fried?"."""
    names = {item.id: item.name for item in analyzer.corpus.menu}
    return f"{', '.join(names[food_id] for food_id in subject)}: {text}"[:MAX_MESSAGE_CHARS]


def _without_dish_names(text: str, analyzer: QueryAnalyzer) -> str:
    """The text with menu dish names removed: "Veg Biryani" names a dish, not a diet."""
    result = text
    for item in sorted(analyzer.corpus.menu, key=lambda item: -len(item.name)):
        result = re.sub(rf"\b{re.escape(item.name)}\b", " ", result, flags=re.IGNORECASE)
    return result


def _unique(values: Iterable[Intent]) -> list[Intent]:
    return list(dict.fromkeys(values))


def _servings(cart: Sequence[CartLine]) -> dict[str, int]:
    return {line["food_id"]: line["servings"] for line in cart}


def _plan(
    *,
    intents: Sequence[Intent],
    source: PlanSource,
    reason: str,
    branches: Sequence[str] = (),
    dish_lines: Sequence[CartLine] = (),
    menu: MenuFilter | None = None,
    aspect: str | None = None,
    question: str | None = None,
    recommendation: Criteria | None = None,
    subject: Sequence[str] = (),
    clarify: str | None = None,
    constraints_changed: bool = False,
    deferred: Sequence[str] = (),
    draft_ops: Sequence[DraftOpData] = (),
    services: Sequence[str] = (),
    selection: dict[str, str] | None = None,
    rejection: str | None = None,
    notes: Sequence[str] = (),
    suggested: Sequence[SuggestedAction] = (),
    conversation: str | None = None,
    needs_model: bool = False,
    order_id: str | None = None,
    stale_selection: str | None = None,
    hours: str | None = None,
    meal_period: str | None = None,
) -> Plan:
    ordered = _unique(intents) or [Intent.CLARIFICATION_REQUIRED]
    if Intent.FOOD_RECOMMENDATION in ordered:  # what the guest asked for comes first
        ordered.remove(Intent.FOOD_RECOMMENDATION)
        ordered.insert(0, Intent.FOOD_RECOMMENDATION)
    branch_set = set(branches)
    if recommendation is not None:
        branch_set.add("kitchen")
        if recommendation["use_current_weather"]:
            branch_set.add("weather")
    if draft_ops:
        branch_set.add("draft")
    if services:
        branch_set.add("service")
    return Plan(
        intent=ordered[0].value,
        intents=[intent.value for intent in ordered],
        source=source,
        reason=reason,
        branches=[branch for branch in BRANCHES if branch in branch_set],
        deferred=list(dict.fromkeys(deferred)),
        dish_lines=list(dish_lines),
        menu=menu,
        aspect=aspect,
        question=question,
        recommendation=recommendation,
        subject=list(dict.fromkeys(subject))[:MAX_FOCUS_DISHES],
        clarify=clarify,
        constraints_changed=constraints_changed,
        draft_ops=list(draft_ops),
        services=list(dict.fromkeys(services)),
        order_id=order_id,
        selection=selection,
        rejection=rejection,
        notes=list(dict.fromkeys(notes)),
        suggested=list(suggested),
        conversation=conversation,
        needs_model=needs_model,
        stale_selection=stale_selection,
        hours=hours,
        meal_period=meal_period,
    )


def _apply_preference(menu: MenuFilter, constraints: Constraints) -> MenuFilter:
    """A remembered vegetarian preference applies when the guest names no dish or mark."""
    if constraints["food_type"] and menu["food_type"] is None and not menu["food_ids"]:
        return MenuFilter(**{**menu, "food_type": constraints["food_type"]})
    return menu


# --- Recommendation criteria --------------------------------------------------------------


def _with_preferences(
    extracted: Extracted, constraints: Constraints
) -> tuple[Criteria, str | None]:
    """Stated preferences fill what the request leaves open. A conflict is returned."""
    criteria = Criteria(**extracted.criteria)  # type: ignore[typeddict-item]
    applied: list[str] = []
    if constraints["food_type"] == "veg":
        if criteria["food_type"] == "non-veg":
            return criteria, CLARIFY_VEG_PREFERENCE
        if "food_type" not in extracted.mentioned:
            criteria["food_type"] = "veg"
            applied.append("veg")
    spice = constraints["spice"]
    if spice and "spice" not in extracted.mentioned:
        criteria["spice_min"], criteria["spice_max"] = SPICE_RANGES[spice]
        applied.append("spice")
    criteria["preferences"] = applied
    return criteria, None


_REPLACED_BY = {
    "courses": ("courses",),
    "food_type": ("food_type",),
    "spice": ("spice_min", "spice_max"),
    "price": ("price",),
    "time": ("time",),
    "quick": ("quick",),
    "temperature": ("temperature",),
    "ingredients": ("ingredients",),
    "avoid": ("avoid",),
    "weather": ("weather", "use_current_weather"),
}


def refine(
    previous: RecommendationMemory, extracted: Extracted, text: str
) -> tuple[Criteria, bool]:
    """The remembered request with this message's changes. False when nothing changed."""
    criteria = Criteria(**previous["criteria"])  # type: ignore[typeddict-item]
    new = extracted.criteria
    for kind in extracted.mentioned:
        for name in _REPLACED_BY[kind]:
            criteria[name] = new[name]  # type: ignore[literal-required]
    if extracted.mentioned & {"price", "courses"}:
        criteria["combos"] = new["combos"] or criteria["price"] is not None
    changed = bool(extracted.mentioned)
    top = previous["choices"][0] if previous["choices"] else None
    if top is not None:
        if _CHEAPER.search(text):
            limit = criteria["price"]
            if limit is None or top["total_paise"] <= limit["value"]:
                criteria["price"] = Limit(value=top["total_paise"], inclusive=False)
            changed = True
        if _QUICKER.search(text):
            criteria["time"] = Limit(value=top["minutes"], inclusive=False)
            changed = True
        if _MILDER.search(text):
            criteria["spice_min"], criteria["spice_max"] = None, max(0, top["spice_level"] - 1)
            changed = True
        elif _SPICIER.search(text):
            criteria["spice_min"], criteria["spice_max"] = min(3, top["spice_level"] + 1), None
            changed = True
    if _OTHER.search(text):
        shown = [line["food_id"] for choice in previous["choices"] for line in choice["lines"]]
        criteria["exclude"] = list(dict.fromkeys([*criteria["exclude"], *shown]))
        changed = True
    return criteria, changed


# --- Plans --------------------------------------------------------------------------------

_ACTION = TypeAdapter(Action)


def _criteria_from_action(
    action: Recommend, constraints: Constraints
) -> tuple[Criteria, str | None]:
    spice_min, spice_max = SPICE_RANGES[action.spice] if action.spice else (None, None)
    criteria = Criteria(
        courses=list(action.courses),
        food_type=action.food_type,
        spice_min=spice_min,
        spice_max=spice_max,
        price=Limit(value=action.max_price_paise, inclusive=action.price_inclusive)
        if action.max_price_paise is not None
        else None,
        time=Limit(value=action.max_minutes, inclusive=action.time_inclusive)
        if action.max_minutes is not None
        else None,
        quick=action.quick,
        temperature=None,
        ingredients=[],
        avoid=[],
        weather=None,
        use_current_weather=action.weather,
        combos=action.max_price_paise is not None,
        exclude=[],
        preferences=[],
    )
    mentioned = {
        kind
        for kind, given in (
            ("food_type", action.food_type is not None),
            ("spice", action.spice is not None),
        )
        if given
    }
    return _with_preferences(Extracted(criteria, None, frozenset(mentioned)), constraints)


def constraints_tightened(basis: Constraints | None, current: Constraints) -> list[str]:
    """What became stricter since ``basis``, in words for the guest: new allergies, an
    allergy mentioned, a vegetarian preference, new unverified diets. Empty: none did."""
    before = basis or no_constraints()
    changes = []
    allergies = sorted(set(current["allergies"]) - set(before["allergies"]))
    if allergies:
        names = [_ALLERGY_WORDS.get(name, name) for name in allergies]
        changes.append(f"your allergy to {_and(names)}")
    elif current["allergy_mentioned"] and not before["allergy_mentioned"]:
        changes.append("your allergy")
    if current["food_type"] == "veg" and before["food_type"] != "veg":
        changes.append("your vegetarian preference")
    diets = sorted(set(diets_of(current)) - set(diets_of(before)))
    if diets:
        changes.append(f"your {diet_names(diets)} diet")
    return changes


_ALLERGY_WORDS = {
    "peanut": "peanuts",
    "tree-nuts": "tree nuts",
    "milk": "milk and dairy",
    "wheat": "wheat (gluten)",
}


def _and(items: Sequence[str]) -> str:
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


STALE_FOR_CONSTRAINTS = (
    "Those suggestions were made before you told me about {changes}, so I haven't added "
    "that one: it may not suit you now. Ask me for suggestions again and I'll take it into "
    "account."
)


@dataclass(frozen=True, slots=True)
class Chosen:
    """Selecting a remembered choice under the session's current constraints."""

    ops: list[DraftOpData]
    selection: dict[str, str] | None
    rejection: str | None = None  # no such choice: nothing to apply
    # The choice exists but was made before the constraints became stricter. Its ops are
    # kept only so a retry of a request that already applied them is answered as a replay;
    # otherwise the draft tool refuses them with this text and changes nothing.
    stale: str | None = None


def choose(
    memory: Memory,
    constraints: Constraints,
    recommendation_id: str | None,
    *,
    index: int | None = None,
    choice_id: str = "",
) -> Chosen:
    ops, selection = select_choice(memory, recommendation_id, index=index, choice_id=choice_id)
    if not ops or memory.recommendation is None:
        return Chosen([], None, rejection=STALE_CHOICE)
    changes = constraints_tightened(memory.recommendation.get("basis"), constraints)
    if changes:
        return Chosen(ops, None, stale=STALE_FOR_CONSTRAINTS.format(changes=_and(changes)))
    return Chosen(ops, selection)


def select_choice(
    memory: Memory, recommendation_id: str | None, index: int | None = None, choice_id: str = ""
) -> tuple[list[DraftOpData], dict[str, str] | None]:
    """The draft lines of one choice of the session's latest recommendation, or nothing.

    Choices are only ever taken from this session's memory: an ID from another
    recommendation, another session or before a restart selects nothing.
    """
    remembered = memory.recommendation
    if remembered is None or (
        recommendation_id is not None and remembered["id"] != recommendation_id
    ):
        return [], None
    choices = remembered["choices"]
    choice = next((c for c in choices if c["id"] == choice_id), None) if choice_id else None
    if choice is None and index is not None and 0 <= index < len(choices):
        choice = choices[index]
    if choice is None:
        return [], None
    ops = [
        DraftOpData(kind="add", food_id=line["food_id"], servings=line["servings"])
        for line in choice["lines"]
    ]
    return ops, {"recommendation_id": remembered["id"], "choice_id": choice["id"]}


def _plan_action(payload: Mapping[str, object], memory: Memory) -> tuple[Plan, Constraints]:
    constraints = memory.constraints
    action = _ACTION.validate_python(payload)  # validated before the turn; checked again
    intent = _ACTION_INTENTS[action.type]
    if isinstance(action, CheckAvailability):
        lines = [CartLine(food_id=item.food_id, servings=item.servings) for item in action.items]
        plan = _plan(
            intents=[intent],
            source="action",
            reason=action.type,
            branches=["availability"],
            dish_lines=lines,
            subject=[line["food_id"] for line in lines],
        )
        return plan, constraints
    if isinstance(action, BrowseMenu):
        menu = _apply_preference(
            MenuFilter(
                food_ids=list(action.food_ids),
                category=action.category,
                food_type=action.food_type,
                max_price_paise=action.max_price_paise,
                period=action.period,
            ),
            constraints,
        )
        plan = _plan(
            intents=[intent],
            source="action",
            reason=action.type,
            branches=["menu"],
            menu=menu,
            subject=action.food_ids,
            hours="menu" if action.period is not None else None,
        )
        return plan, constraints
    if isinstance(action, Recommend):
        criteria, conflict = _criteria_from_action(action, constraints)
        if conflict is not None:
            plan = _plan(
                intents=[Intent.CLARIFICATION_REQUIRED],
                source="action",
                reason="conflict",
                clarify=conflict,
            )
            return plan, constraints
        plan = _plan(intents=[intent], source="action", reason=action.type, recommendation=criteria)
        return plan, constraints
    if isinstance(action, SetConstraints):
        updated = merge_constraints(
            constraints,
            Stated(
                allergies=frozenset(action.allergies),
                food_type="veg" if action.food_type == "veg" else None,
                spice=action.spice if action.spice not in (None, "any") else None,
            ),
            clear_food_type=action.food_type == "any",
            clear_spice=action.spice == "any",
        )
        plan = _plan(
            intents=[intent],
            source="action",
            reason=action.type,
            constraints_changed=updated != constraints,
        )
        return plan, updated
    if isinstance(action, SelectChoice):
        chosen = choose(memory, constraints, action.recommendation_id, choice_id=action.choice_id)
        plan = _plan(
            intents=[intent],
            source="action",
            reason=action.type,
            draft_ops=chosen.ops,
            selection=chosen.selection,
            subject=[op["food_id"] for op in chosen.ops if op["food_id"]],
            rejection=chosen.rejection,
            stale_selection=chosen.stale,
        )
        return plan, constraints
    if isinstance(action, AddToDraft | UpdateDraftItem | RemoveFromDraft | ClearDraft):
        ops = _draft_action_ops(action)
        plan = _plan(
            intents=[intent],
            source="action",
            reason=action.type,
            draft_ops=ops,
            subject=[op["food_id"] for op in ops if op["food_id"]],
        )
        return plan, constraints
    if isinstance(action, ServiceRequestAction):
        plan = _plan(
            intents=[intent], source="action", reason=action.type, services=[action.request]
        )
        return plan, constraints
    if isinstance(action, OrderStatusAction):
        plan = _plan(
            intents=[intent],
            source="action",
            reason=action.type,
            branches=["orders"],
            order_id=action.order_id,
        )
        return plan, constraints
    plan = _plan(
        intents=[intent],
        source="action",
        reason=action.type,
        deferred=[_DEFERRED_ACTIONS[action.type]],
    )
    return plan, constraints


def _draft_action_ops(
    action: AddToDraft | UpdateDraftItem | RemoveFromDraft | ClearDraft,
) -> list[DraftOpData]:
    if isinstance(action, AddToDraft):
        return [
            DraftOpData(kind="add", food_id=item.food_id, servings=item.servings)
            for item in action.items
        ]
    if isinstance(action, UpdateDraftItem):
        return [DraftOpData(kind="set", food_id=action.food_id, servings=action.servings)]
    if isinstance(action, RemoveFromDraft):
        return [DraftOpData(kind="remove", food_id=action.food_id, servings=1)]
    return [DraftOpData(kind="clear", food_id=None, servings=1)]


def _plan_message(text: str, analyzer: QueryAnalyzer, memory: Memory) -> tuple[Plan, Constraints]:
    constraints = memory.constraints
    updated = merge_constraints(constraints, stated_constraints(text))
    changed = updated != constraints

    clauses: list[_Clause] = []
    for part, asked in split_questions(text):
        if (clause := _classify(part, analyzer, memory, asked)) is None:
            continue
        clauses.append(clause)
        if clause.analysis.dish_ids:
            # "Is the chicken 65 available and is it spicy?": "it" is the dish just named.
            memory = replace(memory, focus=clause.analysis.dish_ids[:MAX_FOCUS_DISHES])
    # A diet Baratie does not verify (vegan, Jain, gluten-free...) named anywhere in the
    # message rules out suggestions for the whole message: "I'm vegan. What can I eat?"
    # must not get selectable dishes from the second clause. The diet is answered from
    # the knowledge base, with the referral to staff.
    unverified = any(clause.unverified_diet for clause in clauses)
    blocked_suggestion = False
    if unverified:
        for clause in clauses:
            if clause.recommend or clause.refine:
                blocked_suggestion = True
                clause.recommend = clause.refine = False
                clause.intents = [i for i in clause.intents if i != Intent.FOOD_RECOMMENDATION]
    intents = [intent for clause in clauses for intent in clause.intents]
    branches: list[str] = []
    clarify: str | None = CLARIFY_UNVERIFIED_DIET if blocked_suggestion else None
    subject = [d for clause in clauses for d in clause.subject]

    # Recommendations: constraints from every clause no other operation answers.
    recommendation: Criteria | None = None
    if any(clause.recommend or clause.refine for clause in clauses):
        for clause in clauses:
            if not clause.claimed and not (clause.recommend or clause.refine):
                # Its words are constraints ("I have ₹300 and only 15 minutes").
                clause.knowledge = False
                clause.intents = []
                clause.small_talk = False
        free = [clause.text for clause in clauses if not clause.claimed]
        criteria_text = _without_dish_names(" . ".join(free), analyzer)
        extracted = extract(criteria_text)
        if extracted.conflict is not None:
            clarify = extracted.conflict
        else:
            refined = False
            if memory.recommendation is not None and any(c.refine for c in clauses):
                criteria, refined = refine(memory.recommendation, extracted, folded(criteria_text))
                if refined:
                    recommendation = criteria
                    if updated["food_type"] == "veg" and criteria["food_type"] == "non-veg":
                        clarify = CLARIFY_VEG_PREFERENCE
            if not refined:
                recommendation, clarify = _with_preferences(extracted, updated)
        if clarify is not None:
            recommendation = None
            for clause in clauses:
                clause.intents = [i for i in clause.intents if i != Intent.FOOD_RECOMMENDATION]
        intents = [intent for clause in clauses for intent in clause.intents]
    if any(clause.vague_refine for clause in clauses):
        clarify = clarify or CLARIFY_REFINE
    notes: list[str] = []
    removed = sorted(set(diets_of(constraints)) - set(diets_of(updated)))
    if removed:
        notes.append(f"Okay, I won't treat this visit as {diet_names(removed)} any more.")
    group = _GROUP.search(folded(text))
    if recommendation is not None and group:
        if recommendation["price"] is not None:
            clarify = clarify or CLARIFY_GROUP_BUDGET
            recommendation = None
            intents = [i for i in intents if i != Intent.FOOD_RECOMMENDATION]
        else:
            notes.append(_group_note(group))

    # Explicit changes: the draft and table service. Nothing negated or deferred runs.
    draft_ops: list[DraftOpData] = []
    confirm: list[DraftOpData] = []  # asked about, not asked for: offered, never applied
    invalid_quantity: str | None = None
    selection: dict[str, str] | None = None
    rejection: str | None = None
    stale_selection: str | None = None
    suggested: list[SuggestedAction] = []
    deferred: list[str] = []
    for clause in clauses:
        if clause.deferred == Intent.ORDER_STATUS:
            branches.append("orders")  # read-only: the session's orders and open review
        elif clause.deferred == Intent.FOOD_ORDER:
            deferred.append("order")
        if clause.cancel_order:
            clarify = clarify or CLARIFY_CANCEL
            suggested.append(
                SuggestedAction(label="Clear my draft", action={"type": "clear_draft"})
            )
        draft = clause.draft
        if draft is None:
            continue
        if draft.negated or draft.negated_all:
            notes.append(_declined(draft, analyzer))
            continue
        if draft.invalid_any:
            invalid_quantity = invalid_quantity or _invalid_text(draft, analyzer)
            continue
        if draft.unclear_any:
            clarify = clarify or _unclear_text(draft, analyzer)
            continue
        if draft.confirm:
            confirm += list(draft.confirm)
            continue
        if draft.choice is not None:
            # Under the constraints after this message: "I'm allergic to cashews, add the
            # second one" must not add a choice made before the allergy was known.
            chosen = choose(memory, updated, None, index=draft.choice)
            if chosen.ops:
                draft_ops += chosen.ops
                selection = chosen.selection
                stale_selection = stale_selection or chosen.stale
                subject += [op["food_id"] for op in chosen.ops if op["food_id"]]
            else:
                rejection = rejection or chosen.rejection
        elif draft.needs_dish:
            clarify = clarify or _missing(clauses)
        draft_ops += list(draft.ops)
    if invalid_quantity is not None:
        # One invalid quantity refuses every draft change of the message: nothing in part.
        draft_ops, selection = [], None
        rejection = invalid_quantity
        confirm = []
    elif confirm and not draft_ops:
        clarify = clarify or CLARIFY_DRAFT_CONFIRM
        suggested += _op_suggestions(confirm, analyzer)
    elif confirm:
        notes.append(CONFIRM_SEPARATELY)
    services = [kind for clause in clauses for kind in clause.services]
    for clause in clauses:
        for kind in clause.services_negated:
            if kind not in services:
                notes.append(f"Okay, I won't ask for {SERVICE_LABELS[kind]}.")
        for kind in clause.services_later:
            notes.append(
                f"Okay. Ask me for {SERVICE_LABELS[kind]} whenever you're ready, or use the "
                "button in the app."
            )

    dish_lines: list[CartLine] = []
    if any(clause.availability for clause in clauses):
        servings = _servings(memory.cart)
        named = [d for c in clauses if c.availability for d in c.subject] or [
            d for c in clauses for d in c.subject
        ]
        if named:
            dish_ids = list(dict.fromkeys(named))[:MAX_LOOKUP_DISHES]
            dish_lines = [CartLine(food_id=d, servings=servings.get(d, 1)) for d in dish_ids]
        elif any(clause.wants_cart for clause in clauses) and memory.cart:
            dish_lines = list(memory.cart[:MAX_LOOKUP_DISHES])
        if dish_lines:
            branches.append("availability")
        else:
            intents = [i for i in intents if i != Intent.AVAILABILITY_QUERY]
            clarify = clarify or _missing(clauses)

    aspect = next((clause.aspect for clause in clauses if clause.aspect), None)
    menus = [clause.menu for clause in clauses if clause.menu is not None]
    menu: MenuFilter | None = None
    if menus or aspect:
        food_ids = list(dict.fromkeys(d for m in menus for d in m["food_ids"]))
        if aspect:
            food_ids = list(
                dict.fromkeys([*food_ids, *(d for c in clauses if c.aspect for d in c.subject)])
            )
        base = (
            menus[0]
            if menus
            else MenuFilter(food_ids=[], category=None, food_type=None, max_price_paise=None)
        )
        menu = MenuFilter(**{**base, "food_ids": food_ids[:MAX_LOOKUP_DISHES]})
        menu = _apply_preference(menu, updated) if not aspect else menu
        branches.append("menu")
        if unverified and not menu["food_ids"]:
            notes.append(UNVERIFIED_DIET_LISTING)
    elif any(clause.needs_dish for clause in clauses):
        clarify = clarify or _missing(clauses)

    knowledge = [clause for clause in clauses if clause.knowledge]
    question = None
    if knowledge:
        parts = [clause.question or clause.text for clause in knowledge]
        plain = len(knowledge) == len(clauses) and all(c.question is None for c in knowledge)
        question = (text if plain else ". ".join(parts))[:MAX_MESSAGE_CHARS]
        branches.append("knowledge")
    if any(clause.unverified_diet for clause in clauses) and any(
        _RECOMMEND.search(folded(clause.text)) for clause in clauses
    ):
        clarify = clarify or CLARIFY_UNVERIFIED_DIET
    if any(clause.weather_question for clause in clauses):
        branches.append("weather")

    substantive = [
        i for i in intents if i not in (Intent.GENERAL_CONVERSATION, Intent.CLARIFICATION_REQUIRED)
    ]
    weather_only = any(clause.weather_question for clause in clauses)
    acknowledged = bool(notes) and not substantive
    needs_model = False
    if substantive:
        intents = substantive
        reason = "rules"
        # Only an open knowledge search, on nothing the rules recognised: the model may
        # place it better; if it cannot be used, the search still runs.
        needs_model = (
            bool(clauses)
            and all(clause.vague for clause in clauses)
            and not (draft_ops or services or recommendation or deferred or notes)
            and "orders" not in branches
        )
        if needs_model:
            reason = "vague"
    elif rejection is not None:
        intents = [Intent.FOOD_ORDER]
        reason = "stale choice"
    elif clarify is not None:
        intents = [Intent.CLARIFICATION_REQUIRED]
        reason = "clarify"
    elif weather_only:
        intents = [Intent.GENERAL_CONVERSATION]
        reason = "weather"
    elif clauses and all(clause.small_talk for clause in clauses):
        intents = [Intent.GENERAL_CONVERSATION]
        reason = "small talk"
    elif changed or acknowledged:
        intents = [Intent.GENERAL_CONVERSATION]
        reason = "constraints only" if changed else "acknowledged"
    else:
        # No rule places the message: the model may interpret it (``interpret`` node).
        intents = [Intent.CLARIFICATION_REQUIRED]
        clarify = CLARIFY_UNCLEAR
        reason = "unclear"
        needs_model = True
    hours = next((clause.hours for clause in clauses if clause.hours), None)
    # A suggestion for a named meal: suggestions come from the menu served at the turn's
    # clock reading, so the named meal's own menu is listed too. The reply keeps the
    # suggestions only when that meal is the one being served (graph ``respond``).
    meal = meal_request(folded(text)) if recommendation is not None else None
    if meal is not None and menu is None:
        menu = MenuFilter(
            food_ids=[],
            category=None,
            food_type=recommendation["food_type"] if recommendation else None,
            max_price_paise=None,
            period=meal,
        )
        branches.append("menu")
    plan = _plan(
        intents=intents,
        source="rules",
        reason=reason,
        branches=branches,
        dish_lines=dish_lines,
        menu=menu,
        hours=hours,
        meal_period=meal if menu is not None and menu.get("period") == meal else None,
        aspect=aspect,
        question=question,
        recommendation=recommendation,
        subject=subject,
        clarify=clarify,
        constraints_changed=changed,
        deferred=deferred,
        draft_ops=draft_ops,
        services=services,
        selection=selection,
        rejection=rejection,
        stale_selection=stale_selection,
        notes=notes,
        suggested=suggested,
        needs_model=needs_model,
    )
    return plan, updated


INVALID_QUANTITY = (
    "Servings must be whole numbers from 1 to 20 per dish, so I didn't change your draft."
)
CONFIRM_SEPARATELY = (
    "I only made the changes you asked for directly. Ask again for anything else you'd like "
    "changed."
)


def _declined(draft: DraftParse, analyzer: QueryAnalyzer) -> str:
    names = _names(analyzer, draft.negated)
    if draft.kind == "add":
        return f"Okay, I haven't added {names} to your draft."
    if draft.kind == "remove" and draft.negated:
        return f"Okay, I haven't removed {names} from your draft."
    if draft.kind == "clear":
        return "Okay, I haven't cleared your draft."
    if draft.negated:
        return f"Okay, I haven't changed {names} in your draft."
    return "Okay, I haven't changed your draft."


def _invalid_text(draft: DraftParse, analyzer: QueryAnalyzer) -> str:
    if draft.invalid:
        return (
            f"Servings must be whole numbers from 1 to 20 per dish, so I didn't change your "
            f"draft ({_names(analyzer, draft.invalid)}). How many servings would you like?"
        )
    return f"{INVALID_QUANTITY} How many servings would you like?"


def _unclear_text(draft: DraftParse, analyzer: QueryAnalyzer) -> str:
    if draft.kind == "remove" and draft.unclear:
        return (
            f"Should I remove {_names(analyzer, draft.unclear)} from your draft, or change it "
            "to fewer servings? Nothing has changed yet."
        )
    which = f" of {_names(analyzer, draft.unclear)}" if draft.unclear else ""
    return (
        f"How many servings{which} would you like? Please give a whole number from 1 to 20, "
        "one change at a time. Nothing has changed yet."
    )


def _op_suggestions(ops: Sequence[DraftOpData], analyzer: QueryAnalyzer) -> list[SuggestedAction]:
    """Buttons for changes the guest asked about: each one runs only when sent back."""
    names = {item.id: item.name for item in analyzer.corpus.menu}
    suggestions: list[SuggestedAction] = []
    for op in ops:
        food_id = op["food_id"]
        if op["kind"] == "clear":
            suggestions.append(
                SuggestedAction(label="Clear my draft", action={"type": "clear_draft"})
            )
        elif food_id is None:
            continue
        elif op["kind"] == "add":
            suggestions.append(
                SuggestedAction(
                    label=f"Add {_servings_text(op['servings'])} of {names[food_id]}",
                    action={
                        "type": "add_to_draft",
                        "items": [{"food_id": food_id, "servings": op["servings"]}],
                    },
                )
            )
        elif op["kind"] == "remove":
            suggestions.append(
                SuggestedAction(
                    label=f"Remove {names[food_id]}",
                    action={"type": "remove_from_draft", "food_id": food_id},
                )
            )
        else:
            suggestions.append(
                SuggestedAction(
                    label=f"Change {names[food_id]} to {_servings_text(op['servings'])}",
                    action={
                        "type": "update_draft_item",
                        "food_id": food_id,
                        "servings": op["servings"],
                    },
                )
            )
    return suggestions


def _names(analyzer: QueryAnalyzer, food_ids: Sequence[str]) -> str:
    names = {item.id: item.name for item in analyzer.corpus.menu}
    listed = [names[food_id] for food_id in food_ids if food_id in names]
    if len(listed) <= 1:
        return "".join(listed) or "that"
    return f"{', '.join(listed[:-1])} and {listed[-1]}"


def _group_note(group: re.Match[str]) -> str:
    raw = group.group("n")
    size = _GROUP_SIZES.get(raw, int(raw)) if raw else None
    who = f"{size} people" if size else "your group"
    return (
        f"{GROUP_NOTE_START} For {who}, add the ones you like and tell me how many servings "
        "of each you'd like."
    )


def _missing(clauses: Sequence[_Clause]) -> str:
    return CLARIFY_REFERENCE if any(clause.referenced for clause in clauses) else CLARIFY_DISH


def supervise(turn: TurnInput, memory: Memory, analyzer: QueryAnalyzer) -> tuple[Plan, Constraints]:
    """The plan for one turn and the session's constraints after it. No model call."""
    if turn["action"] is not None:
        return _plan_action(turn["action"], memory)
    assert turn["text"] is not None
    return _plan_message(turn["text"], analyzer, memory)


# --- Plans from the model's tool choice ---------------------------------------------------

AI_UNAVAILABLE_NOTE = (
    "The AI assistant isn't available right now, so I can only follow clear requests, such as "
    "asking for suggestions, checking a dish, or asking about Baratie. Buttons still work."
)
CLARIFY_SERVICE_CONFIRM = "Would you like me to ask for {label} at your table?"
CLARIFY_DRAFT_CONFIRM = (
    "Should I make this change to your draft? Nothing changes until you confirm."
)
CLARIFY_DRAFT_DISH = "Which dish should I change in your draft?"
_ROUTE_ASPECTS = {"spice": "spice", "diet": "diet"}


def plan_from_route(
    route: Route, text: str, memory: Memory, analyzer: QueryAnalyzer, fallback: Plan
) -> Plan:
    """The plan for a validated model tool choice, built by the same rules as the rest.

    Read-only lookups are planned as usual. Service requests and draft changes are
    never executed from a model's choice: they become suggested actions to confirm.
    """
    args = route.arguments
    if route.tool is None or args is None:
        notes = list(fallback["notes"])
        unavailable = route.failure and route.failure.startswith(("ai_unavailable", "limit"))
        if unavailable and fallback["reason"] == "unclear":
            notes.append(AI_UNAVAILABLE_NOTE)
        return {**fallback, "notes": notes, "needs_model": False}  # type: ignore[typeddict-item]
    reason = f"model: {route.tool}"
    common = {"source": "model", "reason": reason}
    if isinstance(args, SuggestDishes):
        if UNVERIFIED_DIET.search(folded(text)):
            # The rules' guard holds for the model's choice too: no suggestions for a diet
            # Baratie does not verify, only the knowledge base's answer and the referral.
            return _plan(
                intents=[Intent.MENU_QUERY],
                branches=["knowledge"],
                question=text[:MAX_MESSAGE_CHARS],
                clarify=CLARIFY_UNVERIFIED_DIET,
                **common,
            )
        action = Recommend(
            type="recommend",
            courses=list(dict.fromkeys(args.courses)),
            food_type=args.food_type,
            spice=args.spice,
            max_price_paise=args.max_price_rupees * 100 if args.max_price_rupees else None,
            price_inclusive=args.price_inclusive,
            max_minutes=args.max_minutes,
            time_inclusive=args.time_inclusive,
            quick=args.quick,
            weather=args.current_weather,
        )
        criteria, conflict = _criteria_from_action(action, memory.constraints)
        if conflict is not None:
            return _plan(intents=[Intent.CLARIFICATION_REQUIRED], clarify=conflict, **common)
        return _plan(intents=[Intent.FOOD_RECOMMENDATION], recommendation=criteria, **common)
    if isinstance(args, DishQuestion):
        dishes = list(dict.fromkeys(args.dishes))[:MAX_LOOKUP_DISHES]
        if args.about in ("availability", "wait_time"):
            servings = _servings(memory.cart)
            lines = [CartLine(food_id=d, servings=servings.get(d, 1)) for d in dishes]
            return _plan(
                intents=[Intent.AVAILABILITY_QUERY],
                branches=["availability"],
                dish_lines=lines,
                subject=dishes,
                **common,
            )
        if args.about == "ingredients":
            return _plan(
                intents=[Intent.MENU_QUERY],
                branches=["knowledge"],
                question=_about(dishes, analyzer, text),
                subject=dishes,
                **common,
            )
        menu = MenuFilter(food_ids=dishes, category=None, food_type=None, max_price_paise=None)
        return _plan(
            intents=[Intent.MENU_QUERY],
            branches=["menu"],
            menu=menu,
            aspect=_ROUTE_ASPECTS.get(args.about),
            subject=dishes,
            **common,
        )
    if isinstance(args, RestaurantQuestion):
        return _plan(
            intents=[Intent.RESTAURANT_POLICY],
            branches=["knowledge"],
            question=text[:MAX_MESSAGE_CHARS],
            **common,
        )
    if isinstance(args, RequestService):
        label = SERVICE_LABELS[args.service]
        return _plan(
            intents=[Intent.SERVICE_REQUEST],
            clarify=CLARIFY_SERVICE_CONFIRM.format(label=label),
            suggested=[
                SuggestedAction(
                    label=f"Ask for {label}",
                    action={"type": "service_request", "request": args.service},
                )
            ],
            **common,
        )
    if isinstance(args, ChangeDraft):
        suggested = _draft_suggestions(args, analyzer)
        clarify = CLARIFY_DRAFT_CONFIRM if suggested else CLARIFY_DRAFT_DISH
        intent = Intent.FOOD_ORDER if args.change == "add" else Intent.ORDER_MODIFICATION
        return _plan(
            intents=[intent],
            clarify=clarify,
            suggested=suggested,
            subject=list(args.dishes),
            **common,
        )
    assert isinstance(args, Conversation)
    if args.kind == "unclear":
        return {**fallback, "source": "model", "reason": reason, "needs_model": False}  # type: ignore[typeddict-item]
    return _plan(intents=[Intent.GENERAL_CONVERSATION], conversation=args.kind, **common)


def _draft_suggestions(args: ChangeDraft, analyzer: QueryAnalyzer) -> list[SuggestedAction]:
    names = {item.id: item.name for item in analyzer.corpus.menu}
    dishes = list(dict.fromkeys(args.dishes))[:MAX_LOOKUP_DISHES]
    if args.change == "clear":
        return [SuggestedAction(label="Clear my draft", action={"type": "clear_draft"})]
    if not dishes:
        return []
    if args.change == "add":
        servings = args.servings or 1
        return [
            SuggestedAction(
                label=f"Add {_servings_text(servings)} of {names[d]}",
                action={"type": "add_to_draft", "items": [{"food_id": d, "servings": servings}]},
            )
            for d in dishes
        ]
    if args.change == "remove":
        return [
            SuggestedAction(
                label=f"Remove {names[d]}",
                action={"type": "remove_from_draft", "food_id": d},
            )
            for d in dishes
        ]
    if args.servings is None:
        return []
    return [
        SuggestedAction(
            label=f"Change {names[d]} to {_servings_text(args.servings)}",
            action={"type": "update_draft_item", "food_id": d, "servings": args.servings},
        )
        for d in dishes
    ]


def _servings_text(count: int) -> str:
    return f"{count} serving" if count == 1 else f"{count} servings"
