"""Text handling shared by indexing and queries: normalisation, tokens, private data.

Documents and queries go through the same ``terms`` function, so keyword
matching is symmetric. The stemmer is a small suffix stripper written for this
English corpus (plurals, -ing, -ed, final -e); it is not a linguistic stemmer.
"""

import re
import unicodedata
from functools import lru_cache

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")
_SPACES = re.compile(r"\s+")
_TOKEN = re.compile(r"[a-z0-9]+")
# Spelling variants folded before tokenising, so "non-veg" never matches "veg".
_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bnon[\s-]*veg(?:etarian)?s?\b"), " nonveg "),
    (re.compile(r"\bveg(?:etarian|gie)?s?\b"), " veg "),
    (re.compile(r"\bwi[\s-]?fi\b"), " wifi "),
    (re.compile(r"\be[\s-]mail\b"), " email "),
    (re.compile(r"\bhigh[\s-]chairs?\b"), " highchair "),
    (re.compile(r"\bg[\s-]?pay\b|\bgoogle pay\b|\bphone[\s-]?pe\b|\bpaytm\b"), " upi "),
)

STOPWORDS = frozenset(
    """
    a about above after again all also am an and any anything are aren as at be because
    been before being below between both but by can cannot could couldn did didn do does
    doesn doing don down during each either else even ever every few for from further get
    gets getting give go going got had has hasn have haven having he her here hers him his
    how i if in into is isn it its itself just kindly know let like ll may me might mine
    more most much must my myself need needs no nor not now of off ok okay on once one only
    or other our ours out over own please pls plz re really s same say shall she should so
    some something t tell than thank thanks that the their them then there these they this
    those through to too u under until up us ve very want wanna was wasn way we were weren
    what whats when where whether which while who whom why will with won would wouldn yeah
    yes yet you your yours yourself
    """.split()  # noqa: SIM905 - one long word list reads better than a literal
)


def clean_text(text: str, *, max_chars: int | None = None) -> str:
    """NFKC, no control or invisible characters, single spaces, trimmed."""
    text = unicodedata.normalize("NFKC", text)
    text = _CONTROL.sub(" ", text)
    text = _SPACES.sub(" ", text).strip()
    return text if max_chars is None else text[:max_chars]


def fold(text: str) -> str:
    """Lower case without accents (crêpe -> crepe), with spelling variants folded."""
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    for pattern, replacement in _PHRASES:
        text = pattern.sub(replacement, text)
    return text


_CANONICAL = {
    "spicy": "spic",
    "spicier": "spic",
    "spiciness": "spic",
    "allergic": "allergy",
    "allergen": "allergy",
    "chilly": "chilli",
    "chili": "chilli",
    "children": "child",
    "paid": "pay",
    "din": "dine",
    "accessibl": "accessibility",
}


@lru_cache(maxsize=8192)
def stem(token: str) -> str:
    if len(token) <= 3 or not token.isalpha():
        return token
    if token.endswith("ies") and len(token) > 4:
        token = token[:-3] + "y"
        return _CANONICAL.get(token, token)
    if token.endswith(("sses", "shes", "ches", "xes")):
        token = token[:-2]
    elif token.endswith("s") and not token.endswith(("ss", "us", "is")):
        token = token[:-1]
    if token.endswith("ing") and len(token) > 5:
        token = token[:-3]
    elif token.endswith("ed") and len(token) > 4:
        token = token[:-2]
    if token.endswith("e") and len(token) > 4:
        token = token[:-1]
    return _CANONICAL.get(token, token)


def raw_tokens(text: str) -> list[str]:
    """Folded word tokens, before stemming and without removing stopwords."""
    return _TOKEN.findall(fold(text))


def terms(text: str) -> list[str]:
    """Stemmed content terms in order, stopwords removed. Used for documents and queries."""
    return [stem(token) for token in raw_tokens(text) if token not in STOPWORDS]


def all_terms(text: str) -> list[str]:
    """Stemmed tokens in order, stopwords kept (for phrase matching)."""
    return [stem(token) for token in raw_tokens(text)]


def stems(words: str) -> frozenset[str]:
    """The stems of a space-separated word list, for lexicons."""
    return frozenset(stem(token) for token in raw_tokens(words))


# --- Private data ------------------------------------------------------------------------

_EMAIL = re.compile(r"\b[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+\b")
_HANDLE = re.compile(r"\b[\w.-]{2,64}@[A-Za-z]{2,32}\b")  # UPI IDs such as name@okbank
_LONG_NUMBER = re.compile(r"(?<![\w])\+?\d(?:[\s-]?\d){6,}(?![\w])")


def scrub_private(text: str) -> str:
    """Replace email addresses, UPI IDs and long digit runs (phone, card, account numbers).

    Retrieval never needs them, so they are removed before a query is embedded,
    cached or sent to a model.
    """
    text = _EMAIL.sub("[email]", text)
    text = _HANDLE.sub("[upi id]", text)
    return _LONG_NUMBER.sub("[number]", text)
