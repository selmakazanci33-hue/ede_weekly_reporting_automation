"""Plan-year configuration for multi-year reporting.

``EDE_REPORT_PLAN_YEARS`` (for example ``2027`` or ``2027,2026``) is read by
``load_settings``. Each plan year is extracted and stored independently after
the operator selects that year in the Sisense session. Years are never combined.

Terms kept distinct: plan year (the coverage year selected by the Benefit
Effective Date year filter), benefit effective date (the coverage start date),
enrollment activity date (not available from this widget; no activity month is
inferred), and snapshot timestamp (when the aggregate was observed).
"""

from __future__ import annotations

import re

REPORT_PLAN_YEARS_ENV = "EDE_REPORT_PLAN_YEARS"
MIN_PLAN_YEAR = 2014
MAX_PLAN_YEAR = 2100

_YEAR = re.compile(r"^\d{4}$")


class PlanYearError(ValueError):
    pass


def parse_plan_year(text: str | int) -> int:
    value = str(text).strip()
    if not _YEAR.match(value):
        raise PlanYearError(f"plan year must be four digits, got {value!r}")
    year = int(value)
    if not MIN_PLAN_YEAR <= year <= MAX_PLAN_YEAR:
        raise PlanYearError(f"plan year {year} is outside {MIN_PLAN_YEAR}-{MAX_PLAN_YEAR}")
    return year


def parse_plan_years(text: str | None) -> tuple[int, ...]:
    """Comma-separated plan years in the configured order; duplicates and blanks are rejected."""
    if text is None or not text.strip():
        return ()
    parts = [part.strip() for part in text.split(",")]
    if any(not part for part in parts):
        raise PlanYearError("empty entry in the plan-year list")
    years = tuple(parse_plan_year(part) for part in parts)
    if len(set(years)) != len(years):
        raise PlanYearError("duplicate plan year in the list")
    return years
