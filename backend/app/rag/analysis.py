"""Query analysis: what a question asks for, decided before anything is retrieved.

Deterministic and model-free, so it costs no provider call and gives the same
result every time. For one question it finds:

- the content terms (``app.rag.text.terms``, the same function the index uses),
- dishes named by their menu name or ID, and a menu section or vegetarian mark,
- topics (policy, service, allergen, ...) from small hand-written word lists,
- whether it touches allergies (``safety``), which always gets the allergen notice,
- live data it needs from database tools (prices, availability, waiting times,
  order or service request status, weather). Knowledge never answers those.

From these it makes the retrieval decision: ``not_needed`` for greetings and
thanks, ``tools_only`` when only live data is asked for, otherwise ``retrieve``.

The query is rewritten only when that is useful: when it uses a word that the
knowledge base says differently ("GPay" for UPI, "dog" for pets), the canonical
words are added for keyword search. The original question is kept for semantic
search, and the rewrite is recorded.

Hard metadata filters are applied only when no dish is named: a menu section
("desserts") or vegetarian mark ("veg") removes chunks whose own section or mark
contradicts it. Chunks without that metadata (policies, FAQ) always stay.

The generated lists of allergens named in menu descriptions are only relevant to
an allergen question that names that allergen (``allergen_groups``): "nuts" opens
the tree-nut list, "peanuts" none, because no menu description names peanuts.

A "why" question about live data ("Why is the biryani sold out?") is answered by
the general explanation in the knowledge base (``explains``): the live-data words
become the key terms, with the knowledge base's own words for them, and the named
dish is context for the database tools rather than the subject.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from app.rag.corpus import Chunk, Corpus
from app.rag.embeddings import MAX_QUERY_CHARS
from app.rag.menu_knowledge import ALLERGEN_TERMS
from app.rag.text import all_terms, clean_text, fold, raw_tokens, scrub_private, stems, terms

Decision = Literal["retrieve", "tools_only", "not_needed"]
ToolNeed = Literal[
    "menu_price", "availability", "wait_time", "order_status", "service_status", "weather"
]

TOPIC_WORDS: dict[str, frozenset[str]] = {
    "policy": stems(
        "open opens opening close closes closing closed hour hours timing timings holiday "
        "holidays sunday weekend delivery deliver takeaway takeout parcel collection reservation "
        "reservations reserve book booking table tables seat seats group groups party guests "
        "cancel cancellation change modify confirm pay paying payment bill cash card upi split "
        "tip tipping charge charges outside alcohol beer wine liquor smoking smoke vape pet pets "
        "dog dogs cat cats animal animals leftovers pack note notes policy policies rule rules "
        "guideline guidelines regulation regulations photo photos picture pictures camera social "
        "media consent quality complaint complaints complain conduct misconduct rude discipline "
        "disciplinary disciplined assistance"
    ),
    "service": stems(
        "water tissue tissues napkin napkins cutlery spoon spoons fork forks clean cleaning "
        "spill waiter staff request requests wifi internet password network child children "
        "kid kids baby babies highchair family wheelchair accessible accessibility disabled "
        "step ramp assistant aaru"
    ),
    "allergen": stems(
        "allergy allergies allergic allergen allergens intolerance intolerant anaphylaxis "
        "celiac coeliac cross contact contamination epipen nut nuts peanut peanuts cashew "
        "cashews almond almonds sesame shellfish lactose"
    ),
    "dietary": stems(
        "veg nonveg vegan plant jain onion garlic root gluten wheat halal egg eggs eggless "
        "diet dietary meat beef pork"
    ),
    "ingredient": stems(
        "ingredient ingredients recipe recipes made contain contains containing cooked "
        "prepared preparation substitute substitution dum"
    ),
    "offers": stems(
        "offer offers discount discounts coupon coupons deal deals combo promo promotion "
        "code happy loyalty"
    ),
    "history": stems(
        "history story owner owners founded location address located visit real fictional "
        "kitchen stations"
    ),
    "faq": stems(
        "account login signup register privacy private data personal phone email session "
        "cuisine breakfast"
    ),
    "menu": stems(
        "menu dish dishes item items spicy spice mild best seller sellers popular recommend "
        "signature starter starters dessert desserts beverage beverages coffee tea juice "
        "biryani section"
    ),
}

# Words the knowledge base says differently: (triggers, canonical words added for search).
SYNONYMS: tuple[tuple[frozenset[str], str], ...] = tuple(
    (stems(triggers), canonical)
    for triggers, canonical in (
        ("upi card cards cash credit debit split gpay", "payment pay bill"),
        ("parcel parcels takeaway takeout delivery deliver swiggy zomato", "takeaway delivery"),
        ("book booking bookings reserve", "reservation"),
        ("dog dogs cat cats pet pets puppy animal animals", "pets animals"),
        ("beer wine liquor alcohol alcoholic cigarette cigarettes smoke vape vaping", "alcohol"),
        ("internet password network", "wifi"),
        ("time timing timings open opening close closing closed", "opening hours"),
        ("allergic allergies intolerant intolerance nut nuts peanut peanuts", "allergen allergy"),
        ("kid kids baby babies toddler toddlers infant", "children highchair"),
        ("wheelchair disabled disability ramp stairs accessible", "accessibility"),
        ("discount discounts coupon coupons promo promotion deal deals loyalty", "offers"),
        ("tip tips tipping gst tax taxes", "charges"),
        ("spicy spiciness hot mild", "spice level"),
        ("napkin napkins serviette", "tissues"),
        ("spoon spoons fork forks", "cutlery"),
        ("spill spilled wipe dirty", "cleaning"),
        ("leftover leftovers", "pack leftovers"),
        ("cake cakes", "outside food"),
        ("address directions", "location"),
        ("owner owners founded story", "about"),
        ("cancellation cancellations cancelling canceling cancelled canceled", "cancel change"),
        ("photo photos picture pictures selfie selfies camera instagram video videos", "photos"),
        ("confidentiality confidential privacy private", "confidential privacy"),
        (
            "complaint complaints complain unhappy dissatisfied undercooked overcooked burnt "
            "remake refund disappointing bad awful terrible",
            "quality replace",
        ),
        ("rude impolite misconduct discipline disciplinary disciplined", "conduct discipline"),
    )
)

# A complaint about the food served, or a question about what happens then ("What if my
# food is not good?", "The dosa is cold", "I don't like my meal"): the food quality
# policy answers it, and a named dish is only context. Preferences ("I don't like spicy
# food", "something not too heavy") and menu questions ("Is the food good here?",
# "a cold drink") are not complaints: the subject must be the guest's food, or "it",
# followed by how it is, tastes or came out.
# Whether the subject is food is checked after the match (``_food_words``).
_COMPLAINT_SUBJECT = r"(?:(?:my|our|the|this|that) (?:\w+ ){0,2}?\w+|it|they)"
_COMPLAINT_VERB = (
    r"(?:is|was|are|were|tastes?|tasted|looks?|looked|smells?|smelled|seems?|came|comes|"
    r"arrived)"
)
_QUALITY_WORDS = r"(?:good|tasty|nice|fresh|hot|warm|cooked|right|okay|ok|edible|great|fine)"
_BAD_WORDS = (
    r"(?:bad|awful|terrible|horrible|disgusting|stale|cold|undercooked|overcooked|burnt|"
    r"burned|raw|soggy|spoiled|spoilt|rotten|inedible|tasteless|wrong|salty|oily|off|sour|"
    r"bitter|rancid|lukewarm|tepid|dry|hard|chewy|smelly)"
)
_DEGREE = r"(?:(?:a bit|a little|very|too|so|really|quite|completely|totally|all) )?"
_COMPLAINT = re.compile(
    rf"\b{_COMPLAINT_SUBJECT} {_COMPLAINT_VERB} (?:(?:not|never) {_DEGREE}{_QUALITY_WORDS}|"
    rf"{_DEGREE}{_BAD_WORDS})\b"
    rf"|\b{_COMPLAINT_SUBJECT} (?:isnt|isn't|wasnt|wasn't|arent|aren't|werent|weren't|"
    rf"doesnt|doesn't|didnt|didn't|dont|don't) (?:taste |look |smell |seem )?{_DEGREE}"
    rf"{_QUALITY_WORDS}\b"
    r"|\b(?:do not|dont|don't|did not|didnt|didn't|does not|doesnt|doesn't) (?:like|enjoy|want) "
    r"(?:my|our|the|this|that) (?:\w+ ){0,2}?(?:food|dish|meal|plate)\b"
    r"|\b(?:not |un)happy with (?:my|our|the|this|that) (?:\w+ ){0,2}?(?:food|dish|meal|plate)\b"
    # Something that should not be there: "I found a hair in my food".
    r"|\b(?:found|find|there is|theres|there's|there was|got) (?:a|an|some|two|small|tiny|long| )*"
    r"(?:hair|hairs|insect|insects|bug|bugs|fly|flies|stone|stones|plastic|glass|worm|worms|"
    r"cockroach|ant|ants|thread|foreign object|something) in (?:my|our|the|this|that) "
    r"(?:\w+ ){0,2}?\w+\b"
)
# "Does the rasam taste sour?": the verb comes first, so this asks about a dish (a
# complaint reads "the rasam tastes sour", also after "what if" or "what should I do if").
_COMPLAINT_ASKED = re.compile(r"\b(?:does|do|did|is|are|will|would|should|could|can|might) $")
_COMPLAINT_FOOD = frozenset(
    raw_tokens(
        "food dish dishes meal meals plate soup sambar rasam chutney gravy curd bread drink "
        "drinks starter dessert sweet snack"
    )
)
_COMPLAINT_KEY_TERMS = ("quality",)
_COMPLAINT_SEARCH = tuple(terms("quality expectations replace bill server"))

# A broad question about the restaurant's policies as a whole ("What are your restaurant
# policies?", "What are the house rules?"): answered by the policy overview section,
# not by whichever single rule happens to rank first. Only these words may appear.
_OVERVIEW_WORDS = stems("policy policies rule rules guideline guidelines regulation regulations")
_OVERVIEW_BROAD = stems(
    "restaurant restaurants baratie house main key general all every list summary summarise "
    "summarize overview basic basics important guest guests dining follow need must should "
    "here brief short quick apply applies"
)

GENERIC_WORDS = stems("baratie restaurant aaru please")
# Words that carry no information about which document answers; kept for keyword
# search but not counted when judging whether evidence covers the question.
FILLER_WORDS = stems(
    "good nice great best better tasty delicious like love want wish get got give tell know "
    "think try option options thing things kind type sort today now tonight eat bring take "
    "come help accept accepts accepted allow allows allowed permit permitted provide provides "
    "serve serves served inside explain explains describe"
)


def _words(text: str) -> frozenset[str]:
    """Folded tokens, not stemmed: for matching whole words."""
    return frozenset(raw_tokens(text))


_SMALL_TALK = _words(
    "hi hii hiya hello hey hola namaste vanakkam good morning afternoon evening night thanks "
    "thank you thx ty ok okay k cool great nice awesome bye goodbye see ya yes no sure fine "
    "lol wow welcome again so much very alright hmm please"
)
# Words that make availability or waiting time a question about food.
_FOOD_WORDS = _words("dish dishes food item items order menu something anything")
_EXPLAIN_WORDS = _words("why explain explains reason reasons")
# How the knowledge base words the explanation of each kind of live data.
_EXPLANATIONS: dict[str, frozenset[str]] = {
    "availability": frozenset(terms("unavailable sold ready portions")),
    "wait_time": frozenset(terms("waiting times estimated")),
    "menu_price": frozenset(terms("prices charges")),
    "order_status": frozenset(terms("ordering confirm")),
    "service_status": frozenset(terms("service requests")),
}
# Words that name an allergen group, beyond each group's own words and label.
_GROUP_EXTRA = {
    "tree-nuts": "nut nuts treenut treenuts pistachio walnut walnuts",
    "milk": "dairy lactose cream cheese",
    "wheat": "gluten",
    "shellfish": "seafood shrimp shrimps crab crabs lobster",
    "soy": "soya",
    "egg": "eggs",
}


def _group_terms(words: tuple[str, ...], label: str, extra: str) -> frozenset[str]:
    return frozenset(terms(" ".join((*words, label, extra)))) - {"tree"}


ALLERGEN_GROUP_TERMS: dict[str, frozenset[str]] = {
    group.id: _group_terms(group.words, group.label, _GROUP_EXTRA.get(group.id, ""))
    for group in ALLERGEN_TERMS
}
# What app.rag.text.scrub_private puts in place of private data.
_PLACEHOLDERS = re.compile(r"\[(email|upi id|number)\]")

_ALLERGY_WORDS = stems(
    "allergy allergies allergic allergen allergens intolerance intolerant anaphylaxis "
    "anaphylactic celiac coeliac epipen contamination"
)
_ALLERGENS = stems(
    "nut nuts peanut peanuts cashew cashews almond almonds walnut walnuts pistachio sesame "
    "gluten wheat dairy milk lactose egg eggs soy soya shellfish prawn prawns shrimp crab "
    "fish mustard coconut"
)
_SAFETY_PHRASE = re.compile(
    r"\b(contains?|containing|free|safe|includes?|ingredients?|made (with|of|from)|"
    r"cooked (with|in)|any|traces?|cross[\s-]*contact)\b"
)
_ALLERGEN_FREE = re.compile(r"\b[a-z]+[\s-]free\b")

_TOOL_PATTERNS: tuple[tuple[ToolNeed, re.Pattern[str], frozenset[str]], ...] = (
    (
        "menu_price",
        re.compile(
            r"\b(prices?|costs?|costing|how much|rupees?|rs|inr|cheap(er|est)?|expensive|"
            r"costly|budget|afford(able)?)\b|₹"
        ),
        stems(
            "price prices cost costs costing rupee rupees rs inr cheap cheaper cheapest "
            "expensive costly budget afford affordable"
        ),
    ),
    (
        "availability",
        re.compile(
            r"\b(available|unavailable|availability|in stock|out of stock|sold[\s-]*out|"
            r"sell(s|ing)? out|any left|left|remaining|run(ning)? out|ran out|finished|paused)\b"
        ),
        stems(
            "available unavailable availability stock sold sell sells selling left remaining "
            "run running ran finished paused"
        ),
    ),
    (
        "wait_time",
        re.compile(
            r"\b(how long|so long|too long|take(s)? long|taking long|wait(ing)?|minutes?|mins?|"
            r"ready|quick(ly)?|fast(er)?|slow|delay(ed)?|eta)\b"
        ),
        stems(
            "long wait waiting minute minutes min mins ready quick quickly fast faster slow "
            "delay delayed eta take takes taking"
        ),
    ),
    (
        "order_status",
        re.compile(
            r"\b(my order|order status|status of my order|where is my (food|order)|"
            r"wheres my (food|order)|has my (food|order)|track(ing)? my)\b"
        ),
        stems("order status track tracking food come coming arrive"),
    ),
    (
        "service_status",
        re.compile(
            r"\b(my|the) (water|tissues?|cutlery|cleaning|bill) request\b|\brequest status\b|"
            r"\bstatus of my request\b"
        ),
        stems("request status water tissue tissues cutlery cleaning bill"),
    ),
    (
        "weather",
        re.compile(r"\b(weather|rain(ing|y)?|sunny|temperature|humid(ity)?|forecast)\b"),
        stems("weather rain raining rainy sunny temperature humid humidity forecast outside"),
    ),
)

_CATEGORIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("breakfast", re.compile(r"\b(breakfast|tiffin)s?\b")),
    ("starters", re.compile(r"\b(starters?|appeti[sz]ers?|snacks?)\b")),
    ("main-course", re.compile(r"\b(main course|main courses|mains)\b")),
    ("biryani", re.compile(r"\b(biryani|biriyani|briyani)s?\b")),
    ("side-dishes", re.compile(r"\b(side dish(es)?|sides)\b")),
    ("beverages", re.compile(r"\b(beverages?|drinks?)\b")),
    ("desserts", re.compile(r"\b(desserts?|sweets)\b")),
)
# Name words that are ingredients or too common to identify one dish on their own.
_NOT_A_DISH_ALONE = stems(
    "masala chicken fish fry fried rice meal meals milk egg veg plain fresh juice curry roast "
    "ghee pepper butter chilli filter rose dosa gobi biryani"
)


@dataclass(frozen=True, slots=True)
class MetadataFilter:
    """Hard filters: a chunk passes unless its own metadata contradicts one."""

    category: str | None = None
    food_type: str | None = None

    @property
    def active(self) -> bool:
        return self.category is not None or self.food_type is not None

    def allows(self, chunk: Chunk) -> bool:
        if self.category is not None and chunk.category not in (None, self.category):
            return False
        return self.food_type is None or chunk.food_type in (None, self.food_type)

    def describe(self) -> dict[str, str]:
        described = {"category": self.category, "food_type": self.food_type}
        return {key: value for key, value in described.items() if value is not None}


@dataclass(frozen=True)
class QueryAnalysis:
    text: str  # cleaned, private data removed, at most MAX_QUERY_CHARS
    terms: tuple[str, ...]
    key_terms: tuple[str, ...]  # what retrieved evidence should cover
    search_terms: tuple[str, ...]  # terms plus rewrite expansions, for keyword search
    expansions: tuple[str, ...]  # terms the rewrite added (empty: not rewritten)
    synonyms: Mapping[str, frozenset[str]]  # key term -> canonical terms that also cover it
    dish_ids: tuple[str, ...]
    category: str | None
    food_type: str | None
    filters: MetadataFilter
    topics: frozenset[str]
    safety: bool
    tool_needs: tuple[ToolNeed, ...]
    decision: Decision
    reason: str
    dish_terms: frozenset[str] = field(default=frozenset())
    # Allergen lists this question may use: the groups it names, for allergen questions.
    allergen_groups: frozenset[str] = field(default=frozenset())
    # A "why" question about live data: the explanation is the subject, not the dish.
    explains: bool = False
    # A broad question about the policies as a whole: the overview section answers it.
    overview: bool = False
    # A complaint about the food served: the food quality policy answers it.
    complaint: bool = False

    @property
    def rewritten(self) -> bool:
        return bool(self.expansions)

    def summary(self) -> dict[str, object]:
        """Sanitized for traces: no query text."""
        return {
            "decision": self.decision,
            "reason": self.reason,
            "topics": sorted(self.topics),
            "dishes": list(self.dish_ids),
            "filters": self.filters.describe(),
            "safety": self.safety,
            "tool_needs": list(self.tool_needs),
            "explains": self.explains,
            "overview": self.overview,
            "complaint": self.complaint,
            "allergen_groups": sorted(self.allergen_groups),
            "rewritten": self.rewritten,
        }


class QueryAnalyzer:
    """Analyses questions against one corpus (dish names come from its menu)."""

    def __init__(self, corpus: Corpus) -> None:
        self.corpus = corpus
        self._dish_aliases = _dish_aliases(corpus)
        # Words that make a complaint about food: food words and every word of a dish name
        # ("the dosa is cold" names no single dish, but it is about food).
        self._food_words = _COMPLAINT_FOOD | frozenset(
            token for item in corpus.menu for token in raw_tokens(item.name)
        )

    def analyze(self, question: str) -> QueryAnalysis:
        """Raises ``ValueError`` when nothing is left to analyse."""
        if not isinstance(question, str):
            raise ValueError("the question must be text")
        text = scrub_private(clean_text(question))[:MAX_QUERY_CHARS].strip()
        if not text:
            raise ValueError("the question is empty")
        words = _PLACEHOLDERS.sub(" ", text)  # "[email]" is not something to search for
        folded = fold(words)
        tokens = raw_tokens(words)
        # Single letters are left over from contractions ("I'm"), not content.
        query_terms = tuple(dict.fromkeys(t for t in terms(words) if len(t) > 1 or t.isdigit()))
        dish_ids, dish_terms = self._dishes(words)
        category = _category(folded) if not dish_ids else None
        food_type = _food_type(tokens) if not dish_ids else None
        filters = MetadataFilter(category=category, food_type=food_type)
        token_set = frozenset(tokens)
        term_set = frozenset(query_terms)
        topics = frozenset(name for name, words in TOPIC_WORDS.items() if term_set & words)
        if dish_ids or category:
            topics |= {"menu"}
        safety = _is_safety(folded, term_set)
        if safety:
            topics |= {"allergen"}
        mentions_food = bool(dish_ids or category or token_set & _FOOD_WORDS)
        needs: list[ToolNeed] = []
        dynamic: set[str] = set()
        for need, pattern, words in _TOOL_PATTERNS:
            if not pattern.search(folded):
                continue
            if need == "menu_price" and not (mentions_food or "how much" in folded):
                continue  # "are prices inclusive of tax?" is a policy question
            if need == "availability" and not mentions_food:
                continue  # "is Wi-Fi available?" is not about stock
            if need == "wait_time" and not (mentions_food or "wait" in token_set):
                continue
            needs.append(need)
            dynamic |= words
        explains = bool(needs and _EXPLAIN_WORDS & token_set)
        found = _COMPLAINT.search(folded)
        complaint = bool(
            found
            and not _COMPLAINT_ASKED.search(folded[: found.start()])
            and not (safety or needs)
            # About food: a dish, a food word, or how it tastes ("the Wi-Fi is bad" is not).
            and (dish_ids or token_set & self._food_words or "tast" in found.group(0))
        )
        if complaint:
            topics |= {"policy"}
        knowledge_terms = [
            term for term in query_terms if term not in dynamic and term not in dish_terms
        ]
        if explains:
            # The live-data words are the subject; the dish is context for the tools.
            key_terms = (
                tuple(t for t in query_terms if t not in dish_terms and t not in FILLER_WORDS)
                or query_terms
            )
            topics |= {"faq"}
        else:
            key_terms = tuple(
                term for term in query_terms if term not in dynamic and term not in FILLER_WORDS
            ) or tuple(term for term in query_terms if term not in dynamic)
        # Numbers the guest mentions ("2 AM", "500 tables") are not what a section is about.
        key_terms = tuple(t for t in key_terms if not t.isdigit() or t in dish_terms) or key_terms
        key_set = frozenset(key_terms)
        overview = bool(
            key_set & _OVERVIEW_WORDS
            and key_set <= _OVERVIEW_WORDS | _OVERVIEW_BROAD | GENERIC_WORDS
            and not (dish_ids or category or safety or needs)
        )
        # "policy" and "rules" say what kind of answer is wanted, not what it is about:
        # "the cancellation policy" is about cancelling, "the rules for dogs" about pets.
        if not overview:
            key_terms = tuple(t for t in key_terms if t not in _OVERVIEW_WORDS) or key_terms
        if complaint:
            # What the food is or which dish it was is context: the policy is the subject.
            key_terms = _COMPLAINT_KEY_TERMS
        expansions, synonyms = _rewrite(key_terms)
        if complaint:
            expansions = tuple(dict.fromkeys((*expansions, *_COMPLAINT_SEARCH)))
        if explains:
            expansions, synonyms = _explain(key_terms, needs, expansions, synonyms)
        search_terms = tuple(dict.fromkeys((*query_terms, *expansions)))
        allergen_groups: frozenset[str] = frozenset()
        if safety or "allergen" in topics:
            allergen_groups = frozenset(
                group for group, words in ALLERGEN_GROUP_TERMS.items() if term_set & words
            )
        decision, reason = _decide(tokens, knowledge_terms, needs, dish_ids, topics)
        overview = overview and decision == "retrieve"
        return QueryAnalysis(
            text=text,
            terms=query_terms,
            key_terms=key_terms,
            search_terms=search_terms,
            expansions=expansions,
            synonyms=synonyms,
            dish_ids=dish_ids,
            category=category,
            food_type=food_type,
            filters=filters,
            topics=topics,
            safety=safety,
            tool_needs=tuple(needs),
            decision=decision,
            reason=reason,
            dish_terms=dish_terms,
            allergen_groups=allergen_groups,
            explains=explains,
            overview=overview,
            complaint=complaint,
        )

    def _dishes(self, text: str) -> tuple[tuple[str, ...], frozenset[str]]:
        tokens = all_terms(text)
        used = [False] * len(tokens)
        found: list[tuple[int, str]] = []
        matched: set[str] = set()
        for alias, dish_id in self._dish_aliases:  # longest first
            size = len(alias)
            for start in range(len(tokens) - size + 1):
                window = range(start, start + size)
                if any(used[i] for i in window) or tuple(tokens[start : start + size]) != alias:
                    continue
                for i in window:
                    used[i] = True
                found.append((start, dish_id))
                matched.update(alias)
        ordered = tuple(dict.fromkeys(dish_id for _, dish_id in sorted(found)))
        return ordered, frozenset(matched)


def _dish_aliases(corpus: Corpus) -> tuple[tuple[tuple[str, ...], str], ...]:
    """Dish names and IDs, plus name words that belong to exactly one dish. Not search tags:
    tags such as "milk" or "dessert" describe many dishes."""
    candidates: dict[tuple[str, ...], set[str]] = {}
    word_owners: dict[str, set[str]] = {}
    for item in corpus.menu:
        for phrase in (item.name, item.id.replace("-", " ")):
            tokens = tuple(all_terms(phrase))
            if tokens:
                candidates.setdefault(tokens, set()).add(item.id)
            for token in tokens:
                word_owners.setdefault(token, set()).add(item.id)
    for word, owners in word_owners.items():
        if len(owners) == 1 and len(word) >= 4 and word.isalpha() and word not in _NOT_A_DISH_ALONE:
            candidates.setdefault((word,), set()).update(owners)
    unique = [(tokens, next(iter(ids))) for tokens, ids in candidates.items() if len(ids) == 1]
    unique.sort(key=lambda entry: (-len(entry[0]), entry[0]))
    return tuple(unique)


def _category(folded: str) -> str | None:
    found = [name for name, pattern in _CATEGORIES if pattern.search(folded)]
    return found[0] if len(found) == 1 else None


def _food_type(tokens: list[str]) -> str | None:
    veg, non_veg = "veg" in tokens, "nonveg" in tokens
    if veg == non_veg:
        return None
    return "veg" if veg else "non-veg"


def _is_safety(folded: str, term_set: frozenset[str]) -> bool:
    if term_set & _ALLERGY_WORDS:
        return True
    if not term_set & _ALLERGENS:
        return False
    return bool(_SAFETY_PHRASE.search(folded) or _ALLERGEN_FREE.search(folded))


def synonyms_for(term: str) -> frozenset[str]:
    """The knowledge base's words for a term ("dog" -> pet, animal), or nothing."""
    found: set[str] = set()
    for triggers, canonical in SYNONYMS:
        if term in triggers:
            found.update(terms(canonical))
    return frozenset(found)


def _explain(
    key_terms: tuple[str, ...],
    needs: list[ToolNeed],
    expansions: tuple[str, ...],
    synonyms: dict[str, frozenset[str]],
) -> tuple[tuple[str, ...], dict[str, frozenset[str]]]:
    """Add the knowledge base's words for the live data a "why" question is about."""
    added = list(expansions)
    for need, _pattern, words in _TOOL_PATTERNS:
        explanation = _EXPLANATIONS.get(need)
        if need not in needs or explanation is None:
            continue
        for term in key_terms:
            if term in words:
                synonyms[term] = synonyms.get(term, frozenset()) | explanation
        added.extend(word for word in sorted(explanation) if word not in key_terms)
    return tuple(dict.fromkeys(added)), synonyms


def _rewrite(key_terms: tuple[str, ...]) -> tuple[tuple[str, ...], dict[str, frozenset[str]]]:
    present = set(key_terms)
    added: list[str] = []
    synonyms: dict[str, frozenset[str]] = {}
    for term in key_terms:
        for triggers, canonical in SYNONYMS:
            if term in triggers:
                words = frozenset(terms(canonical))
                synonyms[term] = synonyms.get(term, frozenset()) | words
                added.extend(word for word in terms(canonical) if word not in present)
                present.update(words)
    return tuple(dict.fromkeys(added)), synonyms


def _decide(
    tokens: list[str],
    knowledge_terms: list[str],
    needs: list[ToolNeed],
    dish_ids: tuple[str, ...],
    topics: frozenset[str],
) -> tuple[Decision, str]:
    if all(token in _SMALL_TALK for token in tokens) and not dish_ids:
        return "not_needed", "small talk"
    explains = bool(_EXPLAIN_WORDS & set(tokens))  # "why is it sold out?" has an answer here
    if needs and not explains and not [t for t in knowledge_terms if t not in GENERIC_WORDS]:
        return "tools_only", "live data only"
    if not knowledge_terms and not dish_ids and not topics:
        return "not_needed", "no content words"
    return "retrieve", "knowledge question"
