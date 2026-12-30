"""Explicit requests that change state: draft changes and table service, read by rules.

Only clear, affirmative requests become operations. Anything negated ("no water,
thanks", "don't add the idli"), deferred ("the bill later") or merely asked about
("is water free?") changes nothing; the reply acknowledges it instead. The model
never produces these operations: a message only the model can place gets a
suggested action for the guest to confirm (``app.orchestration.interpret``).

Service requests (``service_requests``): an item (water, tissues, cutlery, table
cleaning, the bill) together with request wording ("can I get", "please",
"bring", "we need", "more ...").

Draft changes (``draft_changes``), on the dishes a clause names (menu names, as
``app.rag.analysis`` finds them) or refers to ("it", "the second one"):

- **add**: "add", "order", "I'll have", "I'd like", "can I get", "one more",
  "another"; a number before the dish is its servings ("2 idli", "three plates of
  idli"), otherwise 1. An ordinal ("I'll take the second one") selects that choice
  of the latest recommendation, one serving of each of its dishes.
- **set**: "change / make / update the idli to 3", "make it 3", "just 2 idli".
- **remove**: "remove", "delete", "take off", "drop", "cancel" a dish.
- **clear**: "clear / empty my draft or order", "remove everything".
- **place**: "place / confirm / submit my order", "check out": never done from the
  chat. Orders are placed only by the guest's confirmation of an order review
  (``/api/orders/confirm``), so the reply says so and nothing is ordered.
"""

import re
from dataclasses import dataclass, field

from app.orchestration.criteria import folded
from app.orchestration.state import MAX_LOOKUP_DISHES, DraftOpData
from app.pricing import MAX_SERVINGS_PER_ITEM
from app.rag.analysis import QueryAnalyzer
from app.rag.text import stem

# --- Service requests ---------------------------------------------------------------------

_SERVICE_ITEMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("water", re.compile(r"\b(water|refill)\b")),
    ("tissues", re.compile(r"\b(tissues?|napkins?|serviettes?)\b")),
    ("cutlery", re.compile(r"\b(cutlery|spoons?|forks?|knife|knives|utensils?)\b")),
    (
        "cleaning",
        re.compile(
            r"\b(clean(ing)?( up)?( (the|our|my))? table|table clean(ing)?|clean up|wipe|"
            r"spill(ed|t)?|clear (the|our|my) table|cleaning)\b"
        ),
    ),
    ("bill", re.compile(r"\b(the bill|bill|the check|cheque)\b")),
)
_ASK = re.compile(
    r"\b((can|could|may) (i|we|you) (get|have|bring|send|ask for)|please|pls|bring|send|"
    r"we need|i need|need (some|more|a|an|the)|get (me|us)|i('d| would) like|we('d| would) "
    r"like|more|another|request|call (a|the) waiter)\b|^\s*\w+( \w+)? please\b"
)
_NOT_NOW = re.compile(r"\b(later|afterwards|after (we|i)|when (we|i)|not yet|in a (bit|while))\b")
_NEGATION = re.compile(
    r"\b(no|not|don'?t|do not|dont|never|no need|without|cancel|stop|never ?mind|nothing)\b"
)


@dataclass(frozen=True, slots=True)
class ServiceParse:
    kinds: tuple[str, ...] = ()  # to request now
    negated: tuple[str, ...] = ()  # asked not to ("no water, thanks")
    later: tuple[str, ...] = ()  # asked for later ("the bill later")


def _negated_before(text: str, start: int) -> bool:
    """A negation shortly before ``start`` in the same clause."""
    window = text[max(0, start - 40) : start]
    return bool(_NEGATION.search(window))


def service_requests(text: str) -> ServiceParse:
    """The service requests one clause makes. Items without request wording ask nothing."""
    folded_text = folded(text)
    found = [
        (kind, match.start())
        for kind, pattern in _SERVICE_ITEMS
        if (match := pattern.search(folded_text))
    ]
    if not found:
        return ServiceParse()
    negated = tuple(kind for kind, start in found if _negated_before(folded_text, start))
    rest = [kind for kind, _ in found if kind not in negated]
    if not rest or not _ASK.search(folded_text):
        return ServiceParse(negated=negated)
    if _NOT_NOW.search(folded_text):
        return ServiceParse(negated=negated, later=tuple(rest))
    return ServiceParse(kinds=tuple(rest), negated=negated)


# --- Draft changes ------------------------------------------------------------------------
#
# A draft changes only on a positively authorised request, and only with quantities
# that are whole servings from 1 to MAX_SERVINGS_PER_ITEM. The text is read with its
# signs and decimal points intact ("-2", "1.5", "100" are never turned into 2, 5 or 1),
# and every check runs before any operation is returned:
#
# 1. Negation directly before the verb ("don't remove", "please do not change") is a
#    refusal: nothing changes (``negated``). A negation elsewhere in the clause, or a
#    deferral ("later"), makes the request uncertain: confirm first (``confirm``).
# 2. Advice, information and hypothetical questions ("should I add idli?", "can I
#    remove it?", "is it ok to change...", "how do I add...") and bare questions
#    ("add idli?") never change anything: the guest is asked to confirm (``confirm``).
# 3. Authorised forms: an imperative ("add 2 idli", "please remove the idli"), a
#    request to the assistant ("can you add...", "could you change..."), a stated
#    choice ("I'd like", "I want", "I'll have", "give me", "let's go with") and the
#    polite order idiom "can I get / have / order".
# 4. Every explicit quantity must be valid ("invalid" otherwise: the request is
#    refused as a whole, so nothing is written in part). A quantity that cannot be
#    tied to one dish, or a vague one ("a few"), asks how many (``unclear``).
#    Without any number, an addition is one serving.

_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'", "\u2032": "'", "`": "'",
                         "\u2212": "-", "\u2013": "-", "\u00d7": " x "})  # fmt: skip

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}  # fmt: skip
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}  # fmt: skip
_SCALES = {"hundred": 100, "thousand": 1000, "dozen": 12}
_FRACTIONS = frozenset({"half", "quarter", "third", "halves"})
_VAGUE = frozenset({"few", "several", "many", "lots", "lot", "bunch", "couple"})
# Words between a quantity and its dish: "3 plates of idli", "2 more idli".
_UNIT_WORDS = frozenset(
    {
        "plate", "plates", "serving", "servings", "portion", "portions", "order", "orders",
        "bowl", "bowls", "glass", "glasses", "cup", "cups", "tumbler", "tumblers", "scoop",
        "scoops", "of", "more", "extra", "the", "my", "our", "x",
    }
)  # fmt: skip
# A number followed by one of these is not a count of servings ("for 2 people").
_NOT_SERVINGS_AFTER = frozenset(
    {
        "people", "persons", "person", "guests", "guest", "of", "minutes", "minute", "mins",
        "min", "hours", "hour", "hrs", "hr", "pm", "am", "rupees", "rupee", "rs", "inr",
        "percent",
    }
)  # fmt: skip
_NOT_SERVINGS_BEFORE = frozenset({"rs", "inr", "table", "t", "under", "below", "within"})
# Words that are numbers only when a dish follows them ("a masala dosa", "one more").
_SOFT_NUMBERS = frozenset({"a", "an", "one", "another"})

_TOKEN = re.compile(r"(?:(?<![a-z0-9])[-+])?\d+(?:[.,]\d+)*(?![a-z0-9])|[a-z0-9]+")
_NUMERIC = re.compile(r"[-+]?\d+(?:[.,]\d+)*")
_TIMES = re.compile(r"^(?:x(\d+)|(\d+)x)$")

_FILLER = (
    r"(?:(?:ok|okay|yes|yeah|yep|sure|alright|great|cool|then|and|also|now|so|hi|hey|aaru|"
    r"please|pls|kindly|just|right|fine)\b[\s,.!]*)*"
)
_VERBS = (
    r"add|order|remove|delete|drop|take|change|make|update|set|adjust|clear|empty|reset|"
    r"wipe|include|put|get rid of|cancel|give|get"
)
_IMPERATIVE = re.compile(rf"^\s*{_FILLER}(?:{_VERBS})\b")
_YOU_REQUEST = re.compile(
    rf"\b(can|could|would|will) you (please |kindly |just )?(?:{_VERBS})\b"
    rf"|\b(would you mind|please) (?:{_VERBS})"
)
_STATED_CHOICE = re.compile(
    r"\b(i('d| would) like|we('d| would) like|i want|we want|i('ll| will) (have|take|go with|try)|"
    r"we('ll| will) (have|take|go with|try)|give me|get me|get us|let'?s (go with|get|have|add|"
    r"remove|change|drop|clear|make|update|order)|one more|another)\b"
)
_POLITE_ORDER = re.compile(r"\b(can|could|may) (i|we) (please )?(have|get|order|take)\b")
# "I'd like to know...", "I want to check...": a question, not a change.
_TENTATIVE_TO = re.compile(
    r"\b(i('d| would) like|we('d| would) like|i want|we want) to (?!(add|order|have|get|take|"
    r"try|remove|delete|drop|change|make|update|set|clear|include|put|go with)\b)"
)
_ADD_WORD = re.compile(r"\b(add|include|put|one more|another)\b")
# "Can I add idli?" asks whether it is possible; "can I get idli?" orders it.
_PERMISSION_QUESTION = re.compile(
    r"\b(can|could|may) (i|we) (please )?(add|remove|delete|drop|change|make|update|set|"
    r"adjust|clear|empty|reset|include|put|cancel|still)\b"
)
_ADVICE = re.compile(
    r"\b(should|shall|ought|do (i|we) (need|have) to|is it (ok|okay|fine|alright|possible|"
    r"worth|better|wise|a good idea|too late|allowed)|would it|what if|how (do|can|could|would|"
    r"should|to|much)|why|whether|if|wonder|do you think|think (i|we) should|recommend\w*|"
    r"suggest\w*|advi[cs]e|good idea|better to|what happens|is there a|am i able|are we able|"
    r"any point|know|tell me|check)\b"
)
_TENTATIVE = re.compile(r"\b(i('d| would) like|we('d| would) like|i want|we want)\b")
_INFO_AFTER_TENTATIVE = re.compile(
    r"\b(available|availability|price|cost|spicy|veg|nonveg|recommend\w*|suggest\w*|"
    r"something|anything|try (it|this))\b"
)
_NEGATION_WORDS = (
    r"(?:don'?\s?t|do not|dont|never|not|no need to|no longer|won'?\s?t|will not|stop|"
    r"rather not)"
)
_NEGATED_BEFORE = re.compile(rf"\b{_NEGATION_WORDS}(?:\s+[a-z']+){{0,3}}\s*$")
_STRAY_NEGATION = re.compile(
    rf"\b(?:{_NEGATION_WORDS}|no|nothing|none|never ?mind|forget (it|that)|later|not now|not yet|"
    r"wait)\b"
)
# A dish right after these is left out of the change: "add idli but not the vada",
# "add idli and don't add tea". Matched on tokens, where "don't" reads "don t".
_EXCLUDE_BEFORE = re.compile(
    r"\b(?:but not|not|no|except( for)?|without|other than|apart from|excluding|"
    r"(?:don t|do not|dont|never)(?: (?:add|want|include|order|need|remove|change|drop))?)\s+"
    r"(?:the |any |my |our )?$"
)
_ADD = re.compile(
    r"\b(add|(?<!my )(?<!our )(?<!the )(?<!your )(?<!an )(?<!this )order|include|put|"
    r"i('ll| will) (have|take|try|go with)|we('ll| will) (have|take|try|go with)|give me|"
    r"get me|get us|let'?s (go with|get|have|add)|one more|another|"
    r"i('d| would) like|we('d| would) like|i want|we want|(can|could|may) (i|we) "
    r"(please )?(have|get|order|take))\b"
)
_SET = re.compile(r"\b(change|make|update|set|adjust)\b")
# "just 2 idli": a set, but "only 15 minutes" and "only 2 of us" are not.
_SET_JUST = re.compile(
    r"\b(just|only)\s+([-+]?\d+(?:[.,]\d+)*|zero|one|two|three|four|five|six|seven|eight|"
    r"nine|ten)\b(?!\s*(minutes?|mins?|rupees?|rs|hours?|people|persons|guests|of us))"
)
_REMOVE = re.compile(
    r"\b(remove|removed|delete|deleted|take (it |that |them |those )?(off|out)|taken (off|out)|"
    r"drop|dropped|get rid of|no more)\b"
)
_CANCEL = re.compile(r"\bcancel\b")
_CLEAR = re.compile(
    r"\b(clear|empty|reset|start over|wipe)\b[^.?!]*\b(draft|order|selection|everything|all)\b|"
    r"\b(remove|delete|cancel|drop) (everything|all( of it| dishes)?)\b"
)
_WHOLE_ORDER = re.compile(r"\b(my|our|the|this) order\b")
_PLACE = re.compile(
    r"\b(place|confirm|submit|send|finali[sz]e|complete)\b[^.?!]*\border\b|\bcheck ?out\b|"
    r"\b(that'?s|that is) (all|it) for (now|me|us)\b"
)
_REFERENCE_WORDS = frozenset({"it", "that", "them", "those", "this", "these"})


@dataclass(frozen=True, slots=True)
class DraftParse:
    ops: tuple[DraftOpData, ...] = ()
    kind: str | None = None  # add, set, remove, clear or place
    negated: tuple[str, ...] = ()  # dishes the guest said not to change; nothing changes
    negated_all: bool = False  # a negated change with no dish ("don't clear my draft")
    choice: int | None = None  # 0-based ordinal of a selected recommendation choice
    needs_dish: bool = False  # a change without a dish to apply it to
    invalid: tuple[str, ...] = ()  # dishes with a quantity that is not 1 to 20 servings
    invalid_any: bool = False  # an invalid quantity, with or without a dish
    confirm: tuple[DraftOpData, ...] = ()  # asked about, not asked for: confirm first
    unclear: tuple[str, ...] = ()  # dishes whose quantity cannot be read safely
    unclear_any: bool = False

    @property
    def changes_nothing(self) -> bool:
        return not self.ops and self.choice is None


@dataclass(slots=True)
class _Mention:
    food_id: str
    start: int  # token index
    end: int
    excluded: bool = False  # "but not the vada", "except idli"


@dataclass(frozen=True, slots=True)
class _Number:
    start: int
    end: int
    value: int | None  # None when invalid or vague
    invalid: bool  # negative, zero, fractional, or above the limit
    vague: bool = False  # "a few"
    soft: bool = False  # "a", "one": a number only right before a dish


def normalize(text: str) -> str:
    """Folded, with curly quotes, minus signs and the multiplication sign made plain."""
    return folded(text.translate(_QUOTES))


def _fraction_at(tokens: list[str], index: int) -> bool:
    """A fraction right after a whole number: "2 half", "2 and a half"."""
    if index < len(tokens) and tokens[index] in _FRACTIONS:
        return True
    return tokens[index : index + 2] in (["and", "a"], ["and", "an"]) and (
        index + 2 < len(tokens) and tokens[index + 2] in _FRACTIONS
    )


def _read_number(tokens: list[str], i: int) -> _Number | None:
    token = tokens[i]
    if _NUMERIC.fullmatch(token):
        end = i + 1
        if token.startswith("-") or "." in token or "," in token or _fraction_at(tokens, end):
            return _Number(i, end, None, invalid=True)
        value = int(token.lstrip("+"))
        return _Number(i, end, value, invalid=not 1 <= value <= MAX_SERVINGS_PER_ITEM)
    if (times := _TIMES.fullmatch(token)) is not None:
        value = int(times.group(1) or times.group(2))
        return _Number(i, i + 1, value, invalid=not 1 <= value <= MAX_SERVINGS_PER_ITEM)
    if token in _FRACTIONS:
        return _Number(i, i + 1, None, invalid=True)
    if token in _VAGUE:
        if token == "couple":
            end = i + 1
            return _Number(i, end, 2, invalid=False)
        return _Number(i, i + 1, None, invalid=False, vague=True)
    words = {*_UNITS, *_TENS, *_SCALES, "a", "an", "another"}
    if token not in words:
        return None
    value, total, j, used_scale = 0, 0, i, False
    while j < len(tokens) and tokens[j] in words | {"and"}:
        word = tokens[j]
        if word in ("a", "an", "another"):
            if j > i and word != "a":
                break
            value = max(value, 1)
        elif word == "and":
            if (
                j + 1 < len(tokens)
                and tokens[j + 1] in ("a", "an")
                and j + 2 < len(tokens)
                and (tokens[j + 2] in _FRACTIONS)
            ):
                return _Number(i, j + 3, None, invalid=True)  # "one and a half"
            break
        elif word in _UNITS:
            value = (value if value > 1 or j == i else 0) + _UNITS[word]
        elif word in _TENS:
            value = (value if value > 1 else 0) + _TENS[word]
        else:
            value = (value or 1) * _SCALES[word]
            used_scale = True
        j += 1
        if word == "another" or (
            word in ("a", "an")
            and (j >= len(tokens) or tokens[j] not in {*_SCALES, *_FRACTIONS, "couple"})
        ):
            break
    if j < len(tokens) and tokens[j] in _FRACTIONS:
        return _Number(i, j + 1, None, invalid=True)  # "half a plate", "a half"
    if j < len(tokens) and tokens[j] == "couple":
        return _Number(i, j + 1, 2, invalid=False)
    soft = j - i == 1 and token in _SOFT_NUMBERS
    total = value
    invalid = not 1 <= total <= MAX_SERVINGS_PER_ITEM or (used_scale and total > 20)
    return _Number(i, j, total if not invalid else None, invalid=invalid, soft=soft)


def _mentions(tokens: list[str], analyzer: QueryAnalyzer) -> list[_Mention]:
    stems = [stem(token) for token in tokens]
    used = [False] * len(tokens)
    found: list[_Mention] = []
    for alias, food_id in analyzer._dish_aliases:  # longest first, as the analyzer matches
        size = len(alias)
        for start in range(len(tokens) - size + 1):
            window = range(start, start + size)
            if any(used[i] for i in window) or tuple(stems[start : start + size]) != alias:
                continue
            for i in window:
                used[i] = True
            found.append(_Mention(food_id, start, start + size))
    found.sort(key=lambda mention: mention.start)
    return found


def _numbers(tokens: list[str], mentions: list[_Mention]) -> list[_Number]:
    inside = {i for mention in mentions for i in range(mention.start, mention.end)}
    found: list[_Number] = []
    i = 0
    while i < len(tokens):
        if i in inside:
            i += 1
            continue
        number = _read_number(tokens, i)
        if number is None or any(k in inside for k in range(number.start, number.end)):
            i += 1
            continue
        found.append(number)
        i = number.end
    return found


def _serving_count(tokens: list[str], number: _Number) -> bool:
    """Whether a number in the text could be a count of servings."""
    after = tokens[number.end] if number.end < len(tokens) else ""
    before = tokens[number.start - 1] if number.start > 0 else ""
    if after in _NOT_SERVINGS_AFTER or before in _NOT_SERVINGS_BEFORE:
        return False
    return not number.soft


def _skip_units(tokens: list[str], index: int, step: int, stop: int) -> int:
    while (index > stop if step < 0 else index < stop) and tokens[index] in _UNIT_WORDS:
        index += step
    return index


@dataclass(slots=True)
class _Quantities:
    servings: dict[str, int] = field(default_factory=dict)
    invalid: list[str] = field(default_factory=list)
    unclear: list[str] = field(default_factory=list)
    stray: bool = False  # a count of servings that belongs to no dish
    stray_invalid: bool = False


def _dish_quantities(
    tokens: list[str], mentions: list[_Mention], numbers: list[_Number]
) -> _Quantities:
    """Servings per dish: a number right before the dish ("2 plates of idli") or right
    after it ("idli x 2"). Without one, a dish is one serving."""
    result = _Quantities()
    assigned: set[int] = set()
    by_end = {number.end: n for n, number in enumerate(numbers)}
    by_start = {number.start: n for n, number in enumerate(numbers)}
    previous_end = 0
    for mention in mentions:
        if mention.excluded:
            previous_end = mention.end
            continue
        before = by_end.get(_skip_units(tokens, mention.start - 1, -1, previous_end - 1) + 1)
        nxt = _skip_units(tokens, mention.end, 1, len(tokens))
        after = by_start.get(nxt)
        if after is not None and (
            numbers[after].soft or not _serving_count(tokens, numbers[after])
        ):
            after = None
        # A number right before the next dish belongs to that dish, not to this one.
        if after is not None and any(
            m.start == _skip_units(tokens, numbers[after].end, 1, len(tokens)) for m in mentions
        ):
            after = None
        if before is not None and after is not None:
            result.unclear.append(mention.food_id)
            assigned.update((before, after))
            previous_end = mention.end
            continue
        chosen = before if before is not None else after
        if chosen is None:
            count: int | None = 1
        else:
            assigned.add(chosen)
            number = numbers[chosen]
            if number.invalid:
                result.invalid.append(mention.food_id)
                count = None
            elif number.vague or number.value is None:
                result.unclear.append(mention.food_id)
                count = None
            else:
                count = number.value
        if count is not None:
            total = result.servings.get(mention.food_id, 0) + count
            if total > MAX_SERVINGS_PER_ITEM:
                result.invalid.append(mention.food_id)
            result.servings[mention.food_id] = total
        previous_end = mention.end
    for n, number in enumerate(numbers):
        if n in assigned or not _serving_count(tokens, number):
            continue
        if number.invalid:
            result.stray_invalid = True
        result.stray = True
    return result


def _mark_exclusions(text_tokens: list[str], mentions: list[_Mention]) -> None:
    for mention in mentions:
        before = " ".join(text_tokens[max(0, mention.start - 4) : mention.start])
        mention.excluded = bool(_EXCLUDE_BEFORE.search(before + " " if before else ""))


def _authorised(text: str, asked: bool, kind: str) -> tuple[bool, bool]:
    """(authorised, uncertain) for a clause that asks for a draft change."""
    if _ADVICE.search(text) or _PERMISSION_QUESTION.search(text):
        return False, True
    you = bool(_YOU_REQUEST.search(text))
    polite = kind == "add" and bool(_POLITE_ORDER.search(text))
    if asked and not (you or polite):
        return False, True  # "add idli?": a question, not a request
    tentative = _TENTATIVE.search(text)
    if tentative and not you and _INFO_AFTER_TENTATIVE.search(text[tentative.end() :]):
        return False, False  # "I'd like something spicy": suggestions, not a change
    if _IMPERATIVE.search(text) or you or polite or _STATED_CHOICE.search(text):
        return True, False
    if _SET_JUST.search(text):
        return True, False
    return False, False


def _verb(text: str) -> tuple[str, re.Match[str], bool] | None:
    """The kind of change the clause names, where its verb is, and whether the clause
    also names another kind of change ("add idli, remove the vada")."""
    found: list[tuple[str, re.Match[str]]] = []
    for kind, pattern in (("clear", _CLEAR), ("remove", _REMOVE), ("set", _SET), ("add", _ADD)):
        if match := pattern.search(text):
            found.append((kind, match))
    kinds = {kind for kind, _ in found}
    if "clear" in kinds:
        kinds.discard("remove")  # "remove everything" is a clear
    if "add" in kinds and len(kinds) > 1 and not _ADD_WORD.search(text):
        kinds.discard("add")  # "I want to remove...": the wish is not an addition
    mixed = len(kinds) > 1
    for kind, match in found:
        if kind in kinds:
            return kind, match, mixed
    if match := _CANCEL.search(text):
        return "remove", match, False
    if match := _SET_JUST.search(text):
        return "set", match, False
    return None


def _set_values(tokens: list[str], verb_index: int, numbers: list[_Number]) -> list[_Number]:
    """The numbers a set names: after "to" ("change idli to 3"), after "make it" ("make
    it 3"), or after "just" / "only" ("just 2 idli")."""
    values = []
    for number in numbers:
        before = tokens[number.start - 1] if number.start > 0 else ""
        if number.start < verb_index:
            continue
        if before == "to" or before in _REFERENCE_WORDS or before in ("just", "only"):
            values.append(number)
    return values


def draft_changes(
    text: str,
    analyzer: QueryAnalyzer,
    *,
    referenced: tuple[str, ...],
    choice: int | None,
    asked: bool = False,
) -> DraftParse:
    """The draft change one clause asks for. ``referenced`` are the dishes "it" or
    "that" points to; ``choice`` is the ordinal the clause names, if any; ``asked`` is
    true when the clause ended with a question mark."""
    folded_text = normalize(text)
    if _PLACE.search(folded_text):
        return DraftParse(kind="place")
    if _TENTATIVE_TO.search(folded_text):
        return DraftParse()
    found = _verb(folded_text)
    if found is None:
        return DraftParse()
    kind, verb, mixed = found
    tokens = _TOKEN.findall(folded_text)
    mentions = _mentions(tokens, analyzer)
    _mark_exclusions(tokens, mentions)
    numbers = _numbers(tokens, mentions)
    named = list(dict.fromkeys(m.food_id for m in mentions if not m.excluded))
    targets = named or list(referenced)
    if kind == "remove" and verb.group(0) == "cancel" and not named:
        if _WHOLE_ORDER.search(folded_text) or not referenced:
            return DraftParse()  # "cancel my order": the placed order, not a dish
        return DraftParse(kind="remove", confirm=tuple(
            DraftOpData(kind="remove", food_id=d, servings=1) for d in targets
        ))  # fmt: skip
    if kind == "remove" and not named and _WHOLE_ORDER.search(folded_text) and not referenced:
        return DraftParse()

    # 1. Negation: directly before the verb it refuses the change.
    if _NEGATED_BEFORE.search(folded_text[: verb.start()]):
        # The dishes right after a negated verb are the ones refused ("don't add idli").
        refused = tuple(dict.fromkeys(m.food_id for m in mentions if m.excluded)) or tuple(targets)
        return DraftParse(kind=kind, negated=refused, negated_all=not refused)
    if mixed:  # two kinds of change in one sentence: ask for one at a time
        return DraftParse(kind=kind, unclear=tuple(targets), unclear_any=True)
    authorised, uncertain = _authorised(folded_text, asked, kind)
    # Negation words that only exclude a dish ("but not the vada") are not a refusal.
    kept = [
        token
        for i, token in enumerate(tokens)
        if not any(m.excluded and m.start - 3 <= i < m.end for m in mentions)
    ]
    if _STRAY_NEGATION.search(" ".join(kept)):
        authorised, uncertain = False, True
    if any(mention.excluded for mention in mentions) and kind == "clear":
        # "Clear everything except the idli": not one change this draft can make safely.
        return DraftParse(kind=kind, unclear_any=True)
    if not authorised and not uncertain:
        return DraftParse()

    # 2. The operations, with every quantity checked.
    ops: tuple[DraftOpData, ...]
    if kind == "clear":
        ops = (DraftOpData(kind="clear", food_id=None, servings=1),)
    elif kind == "add" and not named and choice is not None:
        # "I'll take the second one": that choice of the latest recommendation.
        if any(_serving_count(tokens, n) for n in numbers):
            return DraftParse(kind="add", unclear_any=True)
        return DraftParse(kind="add", choice=choice) if authorised else DraftParse()
    elif not targets:
        if kind == "set" and verb.re is _SET_JUST:
            return DraftParse()  # "only 2" without a dish: not a draft change
        if kind == "add":
            return DraftParse()  # "I'd like something spicy": a request for suggestions
        return DraftParse(kind=kind, needs_dish=True)
    elif kind == "remove":
        quantities = _dish_quantities(tokens, mentions, numbers) if named else _Quantities()
        if quantities.invalid or quantities.stray_invalid:
            return DraftParse(kind=kind, invalid=tuple(quantities.invalid), invalid_any=True)
        explicit = [n for n in numbers if _serving_count(tokens, n)]
        if explicit:
            return DraftParse(kind=kind, unclear=tuple(targets), unclear_any=True)
        ops = tuple(DraftOpData(kind="remove", food_id=d, servings=1) for d in targets)
    elif kind == "set":
        verb_index = len(_TOKEN.findall(folded_text[: verb.start()]))
        values = _set_values(tokens, verb_index, numbers)
        if not values:
            if any(_serving_count(tokens, n) for n in numbers):
                return DraftParse(kind=kind, unclear=tuple(targets), unclear_any=True)
            return DraftParse()  # "make it spicy", "change idli to dosa": not a quantity
        if any(value.invalid for value in values):
            return DraftParse(kind=kind, invalid=tuple(targets), invalid_any=True)
        if any(value.vague or value.value is None for value in values):
            return DraftParse(kind=kind, unclear=tuple(targets), unclear_any=True)
        assigned = _assign_set_values(mentions, values, targets)
        if assigned is None:
            return DraftParse(kind=kind, unclear=tuple(targets), unclear_any=True)
        others = [n for n in numbers if n not in values and _serving_count(tokens, n)]
        if others:
            return DraftParse(kind=kind, unclear=tuple(targets), unclear_any=True)
        ops = tuple(DraftOpData(kind="set", food_id=d, servings=v) for d, v in assigned.items())
    else:
        if named:
            quantities = _dish_quantities(tokens, mentions, numbers)
            if quantities.invalid or quantities.stray_invalid:
                return DraftParse(kind=kind, invalid=tuple(quantities.invalid), invalid_any=True)
            if quantities.unclear or quantities.stray:
                return DraftParse(kind=kind, unclear=tuple(quantities.unclear or named),
                                  unclear_any=True)  # fmt: skip
            servings = quantities.servings
        else:
            explicit = [n for n in numbers if _serving_count(tokens, n)]
            if any(n.invalid for n in explicit):
                return DraftParse(kind=kind, invalid_any=True)
            if len(explicit) > 1 or any(n.vague or n.value is None for n in explicit):
                return DraftParse(kind=kind, unclear=tuple(targets), unclear_any=True)
            count = explicit[0].value if explicit else 1
            assert count is not None
            servings = dict.fromkeys(targets[:1], count)
        ops = tuple(DraftOpData(kind="add", food_id=d, servings=n) for d, n in servings.items())
    ops = ops[:MAX_LOOKUP_DISHES]
    if not authorised:
        return DraftParse(kind=kind, confirm=ops)
    return DraftParse(ops=ops, kind=kind)


def _assign_set_values(
    mentions: list[_Mention], values: list[_Number], targets: list[str]
) -> dict[str, int] | None:
    """Each value applies to the dishes named before it ("change idli to 3 and masala dosa
    to 2"), or to every target when there is one value."""
    active = [m for m in mentions if not m.excluded]
    if len(values) == 1:
        value = values[0].value
        assert value is not None
        return dict.fromkeys(targets, value)
    if not active:
        return None
    assigned: dict[str, int] = {}
    previous = -1
    for number in values:
        owners = [m for m in active if previous < m.start < number.start]
        if not owners:
            return None
        for mention in owners:
            if mention.food_id in assigned:
                return None
            assert number.value is not None
            assigned[mention.food_id] = number.value
        previous = number.start
    if any(m.food_id not in assigned for m in active):
        return None
    return assigned
