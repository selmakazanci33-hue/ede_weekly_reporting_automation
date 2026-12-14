"""Reconcile a parsed plan-year aggregate against the widget's manual CSV export.

The export must come from the same Breakdown widget, with the same filters and
plan year, taken by an operator through the Sisense UI. Two layouts are read:

* long: columns ``ede_partner_name, issuer_name, enrollment_count``;
* wide (pivot export): the first header cell names the row field, the other
  header cells are issuers; each row starts with the partner. A column or row
  whose label is in ``total_labels`` is read as source totals.

The exact Sisense CSV layout is confirmed during live validation; unrecognized
layouts, duplicate labels or combinations and non-numeric cells are rejected.
A blank cell is missing, not zero. No snapshot is approved for production use
until reconciliation passes.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ede.extraction.parser import ParsedAggregate

PASS = "RECONCILIATION_PASSED"
FAIL = "RECONCILIATION_FAILED"
NOT_COMPARED = "NOT_COMPARED"
DEFAULT_TOTAL_LABELS = ("Grand Total", "Total")
LONG_HEADER = ("ede_partner_name", "issuer_name", "enrollment_count")
MAX_LISTED = 50

_NUMBER = re.compile(r"^\d{1,3}(,\d{3})+$|^\d+$")


class ExportFormatError(ValueError):
    pass


@dataclass
class ManualExport:
    plan_year: int
    cells: dict[tuple[str, str], int | None]
    partners: list[str]
    issuers: list[str]
    row_totals: dict[str, int | None] = field(default_factory=dict)
    column_totals: dict[str, int | None] = field(default_factory=dict)
    grand_total: int | None = None


def _number(text: str, where: str) -> int | None:
    value = text.strip()
    if not value:
        return None
    if not _NUMBER.match(value):
        raise ExportFormatError(f"non-numeric count at {where}")
    return int(value.replace(",", ""))


def _read_rows(path: Path) -> list[list[str]]:
    text = path.read_text(encoding="utf-8-sig")
    rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        raise ExportFormatError("export has no data rows")
    return rows


def _unique(labels: list[str], what: str) -> None:
    if any(not label for label in labels):
        raise ExportFormatError(f"empty {what} label")
    if len(set(labels)) != len(labels):
        raise ExportFormatError(f"duplicate {what} label")


def load_manual_export(path: Path, plan_year: int,
                       total_labels: tuple[str, ...] = DEFAULT_TOTAL_LABELS) -> ManualExport:
    rows = _read_rows(path)
    header = [cell.strip() for cell in rows[0]]
    if tuple(h.lower() for h in header) == LONG_HEADER:
        return _long(rows[1:], plan_year)
    return _wide(header, rows[1:], plan_year, {label.lower() for label in total_labels})


def _long(rows: list[list[str]], plan_year: int) -> ManualExport:
    cells: dict[tuple[str, str], int | None] = {}
    for n, row in enumerate(rows, start=2):
        if len(row) != 3:
            raise ExportFormatError(f"line {n} does not have three columns")
        key = (row[0].strip(), row[1].strip())
        if not all(key):
            raise ExportFormatError(f"line {n} has an empty label")
        if key in cells:
            raise ExportFormatError("duplicate partner-issuer combination")
        cells[key] = _number(row[2], f"line {n}")
    partners = list(dict.fromkeys(k[0] for k in cells))
    issuers = list(dict.fromkeys(k[1] for k in cells))
    return ManualExport(plan_year, cells, partners, issuers)


def _wide(header: list[str], rows: list[list[str]], plan_year: int, totals: set[str]) -> ManualExport:
    if len(header) < 2:
        raise ExportFormatError("export layout not recognized")
    columns = header[1:]
    total_col = next((i for i, label in enumerate(columns) if label.lower() in totals), None)
    issuers = [label for i, label in enumerate(columns) if i != total_col]
    _unique(issuers, "issuer")
    export = ManualExport(plan_year, {}, [], issuers)
    for n, row in enumerate(rows, start=2):
        if len(row) != len(header):
            raise ExportFormatError(f"line {n} has {len(row)} columns, header has {len(header)}")
        label = row[0].strip()
        values = [_number(v, f"line {n}") for v in row[1:]]
        issuer_values = [v for i, v in enumerate(values) if i != total_col]
        total = values[total_col] if total_col is not None else None
        if label.lower() in totals:
            if export.column_totals:
                raise ExportFormatError("more than one total row")
            export.column_totals = dict(zip(issuers, issuer_values))
            export.grand_total = total
            continue
        if not label:
            raise ExportFormatError(f"line {n} has an empty partner label")
        if label in export.partners:
            raise ExportFormatError("duplicate partner label")
        export.partners.append(label)
        for issuer, value in zip(issuers, issuer_values):
            export.cells[(label, issuer)] = value
        if total_col is not None:
            export.row_totals[label] = total
    return export


@dataclass
class ReconciliationResult:
    status: str
    plan_year: int
    checks: list[dict[str, Any]]

    @property
    def passed(self) -> bool:
        return self.status == PASS


def _compare(expected: dict[Any, int | None], observed: dict[Any, Any]) -> list[Any]:
    return [key for key in expected if key in observed and expected[key] != observed[key]]


def reconcile(parsed: ParsedAggregate, export: ManualExport, plan_year: int) -> ReconciliationResult:
    checks: list[dict[str, Any]] = []

    def check(name: str, status: str, **details: Any) -> None:
        checks.append({"check": name, "status": status, **details})

    def verdict(failures: list[Any]) -> str:
        return PASS if not failures else FAIL

    check("PLAN_YEAR", verdict([] if export.plan_year == plan_year else [1]),
          detail=f"export {export.plan_year}, snapshot {plan_year}")
    missing_partners = sorted(set(parsed.partners) - set(export.partners))
    extra_partners = sorted(set(export.partners) - set(parsed.partners))
    check("PARTNER_COVERAGE", verdict(missing_partners + extra_partners),
          missing_in_export=missing_partners[:MAX_LISTED], missing_in_snapshot=extra_partners[:MAX_LISTED])
    missing_issuers = sorted(set(parsed.issuers) - set(export.issuers))
    extra_issuers = sorted(set(export.issuers) - set(parsed.issuers))
    check("ISSUER_COVERAGE", verdict(missing_issuers + extra_issuers),
          missing_in_export=missing_issuers[:MAX_LISTED], missing_in_snapshot=extra_issuers[:MAX_LISTED])

    snapshot_cells = {(c.ede_partner_name, c.issuer_name): c.enrollment_count for c in parsed.cells}
    if len(snapshot_cells) != len(parsed.cells):
        check("DUPLICATE_COMBINATIONS", FAIL, detail="duplicate partner-issuer combination in the snapshot")
    else:
        check("DUPLICATE_COMBINATIONS", PASS)
    missing_combos = sorted(set(snapshot_cells) ^ set(export.cells))
    check("COMBINATION_COVERAGE", verdict(missing_combos), differing=[list(k) for k in missing_combos[:MAX_LISTED]])
    mismatched = _compare(snapshot_cells, export.cells)
    missing_vs_zero = [k for k in mismatched if {snapshot_cells[k], export.cells[k]} == {None, 0}]
    check("CELL_VALUES", verdict(mismatched), mismatched=len(mismatched),
          missing_versus_zero=len(missing_vs_zero), cells=[list(k) for k in sorted(mismatched)[:MAX_LISTED]])

    for name, ours, theirs in (("ROW_TOTALS", parsed.row_totals, export.row_totals),
                               ("COLUMN_TOTALS", parsed.column_totals, export.column_totals)):
        if not theirs:
            check(name, NOT_COMPARED, detail="the export has no totals at this level")
            continue
        values = {key: total.value for key, total in ours.items()}
        differing = _compare(values, theirs)
        check(name, verdict(differing), mismatched=len(differing), snapshot_source=sorted(
            {t.source for t in ours.values()}), labels=sorted(differing)[:MAX_LISTED])
    if export.grand_total is None:
        check("GRAND_TOTAL", NOT_COMPARED, detail="the export has no grand total")
    else:
        check("GRAND_TOTAL", verdict([] if parsed.grand_total.value == export.grand_total else [1]),
              snapshot_source=parsed.grand_total.source)
    status = FAIL if any(c["status"] == FAIL for c in checks) else PASS
    return ReconciliationResult(status, plan_year, checks)
