"""Allowlist checks for everything the workflow history keeps.

The history keeps fixed vocabularies (node names, statuses, codes), counts, model
IDs and short summaries written by the code. These helpers are a second line of
defence for the free-form parts: a value that does not look like what the code
writes is dropped, never trimmed or repaired, so no fragment of customer text,
model output, exception text or a credential can slip through.
"""

import re
from collections.abc import Mapping

from app.config import MODEL_ID_PATTERN
from app.schemas import MAX_SUMMARY_CHARS, SAFE_SUMMARY_PATTERN, WORKFLOW_CODE_PATTERN

_SUMMARY = re.compile(SAFE_SUMMARY_PATTERN)
_CODE = re.compile(WORKFLOW_CODE_PATTERN)
_MODEL = re.compile(MODEL_ID_PATTERN)
_HEX_ID = re.compile(r"[0-9a-f]{32}")
# Phone, card and account numbers; the code writes counts and minutes, never 7 digits.
_LONG_NUMBER = re.compile(r"\d{7,}")
# The same numbers written in groups, such as 555-123-4567 or +44 20 7946 0958.
_GROUPED_NUMBER = re.compile(r"\d(?:[ ().+-]*\d){6,}")
# Links: the summary pattern allows ``:``, ``/`` and ``.`` for codes and model IDs.
_LINK = re.compile(r"://|\bwww\.", re.IGNORECASE)
# Keys and tokens are long unbroken runs; code-written words are short.
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_-]{25,}")
# Model IDs can be long (``gemini-3.5-flash-lite-preview-09-2025``) but are split into
# short words; a long run of letters and digits alone is a key or a hash.
_LONG_WORD = re.compile(r"[A-Za-z0-9]{25,}")
_KEY_PREFIX = re.compile(r"\b(?:c?sk-[A-Za-z0-9]|AIza[A-Za-z0-9_-]|ghp_|xox[abpr]-|[Bb]earer )")


def _secret_like(text: str, long_run: re.Pattern[str]) -> bool:
    return long_run.search(text) is not None or _KEY_PREFIX.search(text) is not None


def safe_summary(value: object) -> str | None:
    """``value`` if it is short code-written text, otherwise None (the caller drops it)."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if len(text) > MAX_SUMMARY_CHARS or _SUMMARY.fullmatch(text) is None:
        return None
    for pattern in (_LONG_NUMBER, _GROUPED_NUMBER, _LINK, _LONG_TOKEN, _KEY_PREFIX):
        if pattern.search(text):
            return None
    return text


def safe_code(value: object) -> str | None:
    """A lower-case code such as ``tool_error`` or ``provider:timeout``, else None."""
    if (
        isinstance(value, str)
        and _CODE.fullmatch(value)
        and not _secret_like(value, _LONG_TOKEN)
        and not _LONG_NUMBER.search(value)
    ):
        return value
    return None


def failure_code(detail: object) -> str:
    """The error category of a failed step, from its code-written detail."""
    if isinstance(detail, str):
        if detail.startswith("budget: "):
            found = safe_code(f"budget_{detail.removeprefix('budget: ')}")
            if found:
                return found
        found = safe_code(detail)
        if found:
            return found
        if detail == "invalid tool input":
            return "invalid_input"
    return "step_failed"


def safe_model(value: object) -> str:
    """A model ID as configured or reported, or ``unknown``. Dates such as ``20250514``
    are allowed: providers put them in model versions."""
    if isinstance(value, str) and _MODEL.fullmatch(value) and not _secret_like(value, _LONG_WORD):
        return value
    return "unknown"


def safe_hex_id(value: object) -> str | None:
    return value if isinstance(value, str) and _HEX_ID.fullmatch(value) else None


def safe_details(
    details: Mapping[str, object] | None, allowed: frozenset[str]
) -> dict[str, int | bool] | None:
    """Only the allowed keys with integer or boolean values; None when nothing is left."""
    if not details:
        return None
    kept: dict[str, int | bool] = {}
    for key, value in details.items():
        if key in allowed and isinstance(value, bool | int) and -1 < value < 1_000_000:
            kept[key] = value
    return kept or None
