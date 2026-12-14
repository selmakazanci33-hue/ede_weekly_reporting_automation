"""Count-cell classification shared by the schema profiler and the aggregate parser.

The Sisense pivot client does not parse or normalize cell values: it wraps each
raw value as ``{value}`` and leaves formatting to the widget's format handlers
(``DataService.postProcessData``). The client source therefore does not fix how
the server serializes a measure. The live response carries strings, so their
format is established from the value-free category counts, not assumed.

Accepted, by full-string match only:

* JSON integers and integral floats from 0 to ``MAX_COUNT``;
* canonical ASCII integer strings (``"0"``, or ``1-9`` followed by ASCII digits,
  no sign, no leading zero, no whitespace, no separators) up to ``MAX_COUNT``;
* ``null`` (a missing cell; never turned into zero).

Every other category is rejected until its format is verified and explicitly
approved. Characters are never stripped or replaced.
"""

from __future__ import annotations

import math
import re
from typing import Any

MAX_COUNT = 999_999_999
MAX_COUNT_DIGITS = len(str(MAX_COUNT))

MISSING = "null"
INTEGER = "integer"
INTEGRAL_FLOAT = "integral_float"
ASCII_UNSIGNED_INTEGER = "string_ascii_unsigned_integer"

CATEGORIES = (
    MISSING, INTEGER, INTEGRAL_FLOAT, ASCII_UNSIGNED_INTEGER,
    "integer_out_of_range", "fractional", "negative", "non_finite_number", "boolean", "object",
    "string_integer_out_of_range", "string_leading_zero_integer", "string_formatted_integer",
    "string_integral_decimal", "string_fractional_numeric", "string_negative_numeric", "string_signed_positive",
    "string_scientific_notation", "string_non_finite", "string_empty", "string_whitespace_only",
    "string_surrounding_whitespace", "string_non_ascii_digits", "string_non_numeric",
    "string_unsupported_numeric_format",
)
ACCEPTED = frozenset({MISSING, INTEGER, INTEGRAL_FLOAT, ASCII_UNSIGNED_INTEGER})

_CANONICAL = re.compile(r"(?:0|[1-9][0-9]*)", re.ASCII)
_DIGITS = re.compile(r"[0-9]+", re.ASCII)
_GROUPED = re.compile(r"[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]{0,2}(?:\.[0-9]{3})+|[1-9][0-9]{0,2}(?: [0-9]{3})+",
                      re.ASCII)
_INTEGRAL_DECIMAL = re.compile(r"[0-9]+\.0+", re.ASCII)
_DECIMAL = re.compile(r"[0-9]*\.[0-9]+|[0-9]+\.", re.ASCII)
_SCIENTIFIC = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)[eE][+-]?[0-9]+", re.ASCII)
_NEGATIVE = re.compile(r"-(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)", re.ASCII)
_NON_FINITE = frozenset({"nan", "+nan", "-nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"})
_MAX_INSPECTED = 64


def _string_category(text: str) -> str:
    if text == "":
        return "string_empty"
    if not text.strip():
        return "string_whitespace_only"
    if text != text.strip():
        return "string_surrounding_whitespace"
    if len(text) > _MAX_INSPECTED:
        return "string_integer_out_of_range" if _DIGITS.fullmatch(text) else "string_non_numeric"
    if _CANONICAL.fullmatch(text):
        return ASCII_UNSIGNED_INTEGER if len(text) <= MAX_COUNT_DIGITS and int(text) <= MAX_COUNT \
            else "string_integer_out_of_range"
    if _DIGITS.fullmatch(text):
        return "string_leading_zero_integer"
    if any(ch.isdigit() and not ("0" <= ch <= "9") for ch in text):
        return "string_non_ascii_digits"
    if text.lower() in _NON_FINITE:
        return "string_non_finite"
    if _GROUPED.fullmatch(text):
        return "string_formatted_integer"
    if _INTEGRAL_DECIMAL.fullmatch(text):
        return "string_integral_decimal"
    if _SCIENTIFIC.fullmatch(text):
        return "string_scientific_notation"
    if _NEGATIVE.fullmatch(text):
        return "string_negative_numeric"
    if _DECIMAL.fullmatch(text):
        return "string_fractional_numeric"
    if text.startswith("+") and _DIGITS.fullmatch(text[1:]):
        return "string_signed_positive"
    if any("0" <= ch <= "9" for ch in text):
        return "string_unsupported_numeric_format"
    return "string_non_numeric"


def classify(value: Any) -> str:
    """One fixed category per cell; the value itself is never returned or kept."""
    if value is None:
        return MISSING
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        if value < 0:
            return "negative"
        return INTEGER if value <= MAX_COUNT else "integer_out_of_range"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "non_finite_number"
        if value < 0:
            return "negative"
        if not value.is_integer():
            return "fractional"
        return INTEGRAL_FLOAT if value <= MAX_COUNT else "integer_out_of_range"
    if isinstance(value, str):
        return _string_category(value)
    return "object"


def to_count(value: Any) -> tuple[str, int | None]:
    """(category, count); count is None for a missing cell and for every rejected category."""
    category = classify(value)
    if category == MISSING or category not in ACCEPTED:
        return category, None
    return category, int(value)
