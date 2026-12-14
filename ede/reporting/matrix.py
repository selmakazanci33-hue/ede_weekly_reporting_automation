"""Canonical enrollment matrix built from report rows.

Both Excel orientations use this lookup. The key is the snapshot, plan year,
issuer, and origination platform. A missing count stays missing. A total is
omitted when every component cell is missing, so it is not shown as zero.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ede.reporting.model import DATASET_LABELS, first_seen

TOTAL_LABEL = "Observed cell sum"
PLAN_YEAR_PREFIX = "Plan year "
ISSUER_BY_PLATFORM = "Issuer x Origination Platform"
PLATFORM_BY_ISSUER = "Platform x Issuer"


class DuplicateCellKey(ValueError):
    """Two source rows claim the same snapshot, year, issuer, and platform."""


def year_of(value: Any) -> int:
    """Plan year as an integer. ``2027`` and ``\"2027\"`` are the same year."""
    if isinstance(value, bool) or isinstance(value, float) or value is None:
        raise ValueError(f"plan year is not a four-digit year: {value!r}")
    if isinstance(value, int):
        year = value
    else:
        text = str(value).strip()
        if not text.isdigit():
            raise ValueError(f"plan year is not a four-digit year: {value!r}")
        year = int(text)
    if year < 1000 or year > 9999:
        raise ValueError(f"plan year is not a four-digit year: {value!r}")
    return year


def cell_key(row: Mapping[str, Any]) -> tuple[str, int, Any, Any]:
    return (str(row["snapshot_id"]), year_of(row["plan_year"]), row["issuer_name"], row["origination_platform"])


def index_cells(rows: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int, Any, Any], Any]:
    """Map each combination to its enrollment count. Duplicate keys raise."""
    index: dict[tuple[str, int, Any, Any], Any] = {}
    for row in rows:
        key = cell_key(row)
        if key in index:
            raise DuplicateCellKey(
                "duplicate enrollment cell for snapshot "
                f"{key[0]}, plan year {key[1]}, issuer {key[2]!r}, platform {key[3]!r}"
            )
        count = row["enrollment_count"]
        if count is not None and not isinstance(count, int):
            raise ValueError("enrollment_count must be an integer or missing")
        index[key] = count
    return index


def observed_sum(values: Sequence[Any]) -> int | None:
    """Sum of numeric cells. ``None`` when every cell is missing, never a substitute zero."""
    known = [value for value in values if isinstance(value, int)]
    if not known:
        return None
    return sum(known)


def rows_for_snapshot(rows: Sequence[Mapping[str, Any]], snapshot_id: str, plan_year: Any) -> list[Mapping[str, Any]]:
    year = year_of(plan_year)
    identity = str(snapshot_id)
    return [row for row in rows if str(row["snapshot_id"]) == identity and year_of(row["plan_year"]) == year]


def build_matrix(rows: Sequence[Mapping[str, Any]], *, snapshot_id: str, plan_year: Any,
                 issuers_as_rows: bool) -> dict[str, Any]:
    """One plan-year matrix. Rows are issuers or platforms, matching the worksheet name."""
    subset = rows_for_snapshot(rows, snapshot_id, plan_year)
    lookup = {(key[2], key[3]): count for key, count in index_cells(subset).items()}
    issuers = first_seen([row["issuer_name"] for row in subset])
    platforms = first_seen([row["origination_platform"] for row in subset])
    row_labels = issuers if issuers_as_rows else platforms
    column_labels = platforms if issuers_as_rows else issuers
    grid: list[list[Any]] = []
    for label in row_labels:
        line = []
        for column in column_labels:
            issuer = label if issuers_as_rows else column
            platform = column if issuers_as_rows else label
            line.append(lookup[(issuer, platform)])
        grid.append(line)
    row_totals = [observed_sum(line) for line in grid]
    column_totals = [observed_sum(line[index] for line in grid) for index in range(len(column_labels))]
    dates = first_seen([row["snapshot_date"] for row in subset])
    return {
        "plan_year": year_of(plan_year),
        "snapshot_id": str(snapshot_id),
        "snapshot_date": dates[0] if len(dates) == 1 else ", ".join(str(item) for item in dates),
        "issuers_as_rows": issuers_as_rows,
        "row_header": DATASET_LABELS["issuer_name"] if issuers_as_rows else DATASET_LABELS["origination_platform"],
        "row_labels": row_labels,
        "column_labels": column_labels,
        "grid": grid,
        "row_totals": row_totals,
        "column_totals": column_totals,
        "grand_total": observed_sum([value for line in grid for value in line]),
        "numeric_cells": sum(isinstance(value, int) for line in grid for value in line),
        "missing_cells": sum(value is None for line in grid for value in line),
        "zero_cells": sum(value == 0 for line in grid for value in line),
        "combinations": sum(len(line) for line in grid),
    }
