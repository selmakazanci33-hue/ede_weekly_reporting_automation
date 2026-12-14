"""Reporting-layer checks against persisted HTML and Excel files.

These checks read the files back. They do not trust the in-memory grid that
the writer just built, and they do not repeat extraction-gate results.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from openpyxl.worksheet.worksheet import Worksheet

from ede.reporting.excel_report import excel_text
from ede.reporting.matrix import PLAN_YEAR_PREFIX, TOTAL_LABEL, observed_sum, year_of
from ede.reporting.model import DATASET_FIELDS, DATASET_LABELS

REPORTING = "reporting"


def _check(name: str, ok: bool, detail: str) -> dict[str, str]:
    return {"layer": REPORTING, "check": name, "status": "PASS" if ok else "FAIL", "detail": detail}


def _stored(value: Any) -> Any:
    """Normalize a persisted Excel cell. The text ``missing`` is a source null, not zero."""
    if value == "missing":
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _pairs(ws: Worksheet, row: int) -> dict[Any, Any]:
    found: dict[Any, Any] = {}
    column = 1
    while column <= (ws.max_column or 0):
        key = ws.cell(row, column).value
        if key is None:
            break
        found[key] = _stored(ws.cell(row, column + 1).value)
        column += 2
    return found


def read_matrix_blocks(ws: Worksheet) -> list[dict[str, Any]]:
    """Persisted matrix blocks, one per plan-year heading."""
    blocks = []
    row = 1
    last = ws.max_row or 0
    while row <= last:
        label = ws.cell(row, 1).value
        if not (isinstance(label, str) and label.startswith(PLAN_YEAR_PREFIX)):
            row += 1
            continue
        year = year_of(label[len(PLAN_YEAR_PREFIX):])
        meta = _pairs(ws, row + 1)
        header_row = row + 2
        headers = []
        column = 1
        while column <= (ws.max_column or 0):
            header = ws.cell(header_row, column).value
            if header is None:
                break
            headers.append(header)
            column += 1
        cells: dict[tuple[Any, Any], Any] = {}
        row_totals: dict[Any, Any] = {}
        cursor = header_row + 1
        while cursor <= last:
            row_label = ws.cell(cursor, 1).value
            if row_label is None or row_label == TOTAL_LABEL:
                break
            for offset, column_label in enumerate(headers[1:-1], start=2):
                cells[(row_label, column_label)] = _stored(ws.cell(cursor, offset).value)
            row_totals[row_label] = _stored(ws.cell(cursor, len(headers)).value)
            cursor += 1
        column_totals = {}
        grand = None
        if ws.cell(cursor, 1).value == TOTAL_LABEL:
            for offset, column_label in enumerate(headers[1:-1], start=2):
                column_totals[column_label] = _stored(ws.cell(cursor, offset).value)
            grand = _stored(ws.cell(cursor, len(headers)).value)
        blocks.append({
            "plan_year": year,
            "row_header": headers[0] if headers else None,
            "column_labels": list(headers[1:-1]),
            "meta": meta,
            "cells": cells,
            "row_totals": row_totals,
            "column_totals": column_totals,
            "grand_total": grand,
        })
        row = cursor + 1
    return blocks


def _html_rows(path: Any) -> list[dict[str, Any]] | None:
    text = path.read_text(encoding="utf-8")
    marker = "const DATA = "
    start = text.find(marker)
    if start < 0:
        return None
    payload, _ = json.JSONDecoder().raw_decode(text[start + len(marker):])
    rows = payload.get("rows") if isinstance(payload, dict) else None
    return rows if isinstance(rows, list) else None


def _source_rows(ws: Worksheet) -> list[dict[str, Any]]:
    labels = {label: field for field, label in DATASET_LABELS.items()}
    headers = [ws.cell(1, column).value for column in range(1, len(DATASET_FIELDS) + 1)]
    fields = [labels.get(header) for header in headers]
    rows = []
    for index in range(2, (ws.max_row or 1) + 1):
        if all(ws.cell(index, column).value is None for column in range(1, len(DATASET_FIELDS) + 1)):
            continue
        row = {}
        for column, field in enumerate(fields, start=1):
            if field is None:
                continue
            value = _stored(ws.cell(index, column).value)
            row[field] = value
        rows.append(row)
    return rows


def _same_row(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    for field in DATASET_FIELDS:
        if field == "plan_year":
            try:
                if year_of(left.get(field)) != year_of(right.get(field)):
                    return False
            except ValueError:
                return False
            continue
        if left.get(field) != right.get(field):
            return False
    return True


def _grouped(rows: Sequence[Mapping[str, Any]], field: str) -> dict[Any, int | None]:
    from ede.reporting.matrix import observed_sum

    grouped: dict[Any, list[Any]] = {}
    for row in rows:
        grouped.setdefault(row[field], []).append(row["enrollment_count"])
    return {key: observed_sum(values) for key, values in grouped.items()}


def reporting_validation(document: Mapping[str, Any], workbook_path: Any, html_path: Any) -> list[dict[str, str]]:
    """Compare canonical rows with the HTML embed and the reopened workbook."""
    from openpyxl import load_workbook

    rows = list(document["rows"])
    checks: list[dict[str, str]] = []

    duplicate_detail = "0 duplicate snapshot, plan year, issuer, and platform keys"
    try:
        from ede.reporting.matrix import index_cells

        index_cells(rows)
        duplicate_ok = True
    except ValueError as exc:
        duplicate_ok = False
        duplicate_detail = str(exc)
    checks.append(_check("REPORTING_DUPLICATE_KEYS", duplicate_ok, duplicate_detail))

    html_rows = _html_rows(html_path)
    html_ok = html_rows is not None and len(html_rows) == len(rows) and all(_same_row(left, right)
                                                                              for left, right in zip(rows, html_rows))
    html_mismatches = 0 if html_rows is None else sum(not _same_row(left, right)
                                                       for left, right in zip(rows, html_rows))
    if html_rows is not None and len(html_rows) != len(rows):
        html_mismatches += abs(len(html_rows) - len(rows))
    checks.append(_check(
        "REPORTING_JSON_HTML_ROWS", html_ok,
        "HTML embedded rows could not be read" if html_rows is None else f"{html_mismatches} JSON/HTML row mismatches",
    ))

    workbook = load_workbook(workbook_path)
    source = _source_rows(workbook["Source Data"])
    source_mismatches = 0
    if len(source) != len(rows):
        source_mismatches += abs(len(source) - len(rows))
    source_mismatches += sum(not _same_row(left, right) for left, right in zip(rows, source))
    checks.append(_check("REPORTING_JSON_EXCEL_SOURCE", source_mismatches == 0,
                         f"{source_mismatches} JSON/Excel Source Data mismatches"))

    orientations = {
        "Issuer x Origination Platform": ("issuer_name", "origination_platform", DATASET_LABELS["issuer_name"]),
        "Platform x Issuer": ("origination_platform", "issuer_name", DATASET_LABELS["origination_platform"]),
    }
    matrix_mismatches = {"Issuer x Origination Platform": 0, "Platform x Issuer": 0}
    orientation_ok = True
    orientation_notes = []
    total_notes = []
    platform_total_ok = True
    issuer_total_ok = True
    sum_ok = True
    count_ok = True
    year_ok = True
    for sheet_name, (row_field, column_field, row_header) in orientations.items():
        blocks = read_matrix_blocks(workbook[sheet_name])
        if len(blocks) != len(document["snapshots"]):
            year_ok = False
        for snapshot, block in zip(document["snapshots"], blocks):
            expected_rows = [row for row in rows if str(row["snapshot_id"]) == str(snapshot["snapshot_id"])
                             and year_of(row["plan_year"]) == year_of(snapshot["plan_year"])]
            if block["plan_year"] != year_of(snapshot["plan_year"]) or block["row_header"] != row_header:
                orientation_ok = False
                orientation_notes.append(f"{sheet_name} header {block['row_header']!r} for plan year {block['plan_year']}")
            if str(block["meta"].get("Snapshot id")) != str(snapshot["snapshot_id"]):
                year_ok = False
            other_years = {year_of(row["plan_year"]) for row in rows} - {year_of(snapshot["plan_year"])}
            if other_years and block["plan_year"] in other_years and block["plan_year"] != year_of(snapshot["plan_year"]):
                year_ok = False
            expected_keys = {(excel_text(row[row_field]), excel_text(row[column_field])) for row in expected_rows}
            if set(block["cells"]) != expected_keys:
                year_ok = False
                matrix_mismatches[sheet_name] += abs(len(expected_keys) - len(block["cells"]))
            for row in expected_rows:
                key = (excel_text(row[row_field]), excel_text(row[column_field]))
                if block["cells"].get(key) != row["enrollment_count"]:
                    matrix_mismatches[sheet_name] += 1
            numeric = sum(isinstance(row["enrollment_count"], int) for row in expected_rows)
            missing = sum(row["enrollment_count"] is None for row in expected_rows)
            zeros = sum(row["enrollment_count"] == 0 for row in expected_rows)
            meta = block["meta"]
            if (meta.get("Numeric cells"), meta.get("Source missing cells"), meta.get("Zero cells")) != (numeric, missing, zeros):
                count_ok = False
            grand = observed_sum([row["enrollment_count"] for row in expected_rows])
            if block["grand_total"] != grand or meta.get(TOTAL_LABEL) != grand:
                sum_ok = False
            by_row = {excel_text(label): total for label, total in _grouped(expected_rows, row_field).items()}
            by_column = {excel_text(label): total for label, total in _grouped(expected_rows, column_field).items()}
            for label, total in by_row.items():
                if block["row_totals"].get(label) != total:
                    if row_field == "issuer_name":
                        issuer_total_ok = False
                    else:
                        platform_total_ok = False
                    total_notes.append(f"{sheet_name} row {label}")
            for label, total in by_column.items():
                if block["column_totals"].get(label) != total:
                    if column_field == "origination_platform":
                        platform_total_ok = False
                    else:
                        issuer_total_ok = False
                    total_notes.append(f"{sheet_name} column {label}")
        checks.append(_check(
            "REPORTING_MATRIX_" + ("ISSUER_PLATFORM" if row_field == "issuer_name" else "PLATFORM_ISSUER"),
            matrix_mismatches[sheet_name] == 0,
            f"{matrix_mismatches[sheet_name]} mismatches against canonical source rows",
        ))
    checks.append(_check("REPORTING_MATRIX_ORIENTATION", orientation_ok,
                         "row headers match the worksheet names" if orientation_ok else "; ".join(orientation_notes)))
    checks.append(_check("REPORTING_PLATFORM_TOTALS", platform_total_ok,
                         "platform observed-cell sums match the source rows" if platform_total_ok else "; ".join(total_notes)))
    checks.append(_check("REPORTING_ISSUER_TOTALS", issuer_total_ok,
                         "issuer observed-cell sums match the source rows" if issuer_total_ok else "; ".join(total_notes)))
    checks.append(_check("REPORTING_OBSERVED_SUM", sum_ok,
                         "observed cell sum adds numeric cells only and is not a verified distinct-enrollment count"))
    checks.append(_check("REPORTING_NUMERIC_MISSING_ZERO", count_ok,
                         "numeric, missing, and zero cell counts match the source rows"))
    checks.append(_check("REPORTING_PLAN_YEARS_SEPARATE", year_ok,
                         "each matrix contains only its snapshot and plan year"))
    return checks


def reporting_failed(checks: Sequence[Mapping[str, str]]) -> bool:
    return any(check.get("layer") == REPORTING and check.get("status") == "FAIL" for check in checks)
