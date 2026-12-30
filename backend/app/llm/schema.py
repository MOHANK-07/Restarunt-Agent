"""JSON Schemas for tool arguments and structured output, in the subset both providers accept.

Cerebras strict mode (``strict: true``) requires ``additionalProperties: false``
on every object and rejects ``pattern``, ``format``, ``minItems``, ``maxItems``,
``oneOf`` and ``allOf``; string lengths are model-dependent. Its API version 2
also asks for every property to be listed in ``required``. Gemini ignores
keywords it does not support. So the schema sent to both:

- lists every property as required (optional fields stay nullable in the model),
- sets ``additionalProperties: false`` on every object,
- turns ``oneOf`` into ``anyOf`` and drops unsupported keywords, titles and defaults.

The dropped constraints are not lost: every reply is validated again with the
full Pydantic model. Recursive models are not supported by Cerebras strict mode.
"""

import copy
import re
from functools import lru_cache
from typing import Any

from pydantic import BaseModel

_DROPPED_KEYWORDS = frozenset(
    {
        "title",
        "default",
        "examples",
        "pattern",
        "format",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
        "patternProperties",
        "unevaluatedProperties",
        "dependentRequired",
        "dependentSchemas",
        "if",
        "then",
        "else",
        "not",
        "discriminator",
        "$schema",
        "$id",
    }
)
_SCHEMA_NAME = re.compile(r"[^A-Za-z0-9_-]")


@lru_cache(maxsize=64)  # one entry per model class; bounded
def _cached_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = _clean(model.model_json_schema(mode="validation"))
    if schema.get("type") != "object" or "properties" not in schema:
        raise ValueError("tool arguments and structured outputs must be JSON objects")
    return schema


def provider_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The provider-ready schema for ``model``. A copy: callers may change it."""
    return copy.deepcopy(_cached_schema(model))


def schema_name(model: type[BaseModel]) -> str:
    return _SCHEMA_NAME.sub("_", model.__name__)[:64] or "output"


def _clean(node: Any) -> Any:
    if isinstance(node, list):
        return [_clean(item) for item in node]
    if not isinstance(node, dict):
        return node
    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED_KEYWORDS:
            continue
        if key in ("properties", "$defs") and isinstance(value, dict):
            # Property and definition names are data, not keywords: keep every one.
            cleaned[key] = {name: _clean(item) for name, item in value.items()}
        elif key == "oneOf":
            cleaned["anyOf"] = _clean(value)
        elif key == "allOf" and isinstance(value, list) and len(value) == 1:
            cleaned.update(_clean(value[0]))
        else:
            cleaned[key] = _clean(value)
    if cleaned.get("type") == "object" or "properties" in cleaned:
        properties = cleaned.setdefault("properties", {})
        cleaned["required"] = list(properties)
        cleaned["additionalProperties"] = False
    return cleaned
