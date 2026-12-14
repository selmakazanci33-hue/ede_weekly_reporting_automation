"""Master workbook and one workbook per issuer.

Issuer workbooks are created from that issuer's rows only. They have no hidden
sheets and no other issuer's names or counts.

Matrix values come from the canonical rows. ``Issuer x Origination Platform``
has issuers down the rows and platforms across the columns. ``Platform x Issuer``
is the other orientation. Source nulls are the text ``missing``. A numeric zero
stays zero. Observed-cell totals skip missing values and stay missing when every
component cell is missing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from ede.reporting.matrix import (
    ISSUER_BY_PLATFORM,
    PLAN_YEAR_PREFIX,
    PLATFORM_BY_ISSUER,
    TOTAL_LABEL,
    build_matrix,
    observed_sum,
    rows_for_snapshot,
    year_of,
)
from ede.reporting.model import DATASET_FIELDS, DATASET_LABELS, first_seen

NAVY = "1A3A5C"
HEADER_FILL = PatternFill("solid", fgColor=NAVY)
HEADER_FONT = Font(color="FFFFFF", bold=True, name="Calibri", size=11)
TITLE_FONT = Font(bold=True, size=16, color=NAVY, name="Calibri")
SECTION_FONT = Font(bold=True, size=13, color=NAVY, name="Calibri")
BODY_FONT = Font(name="Calibri", size=11, color="1B2838")
TOTAL_FONT = Font(name="Calibri", size=11, color=NAVY, bold=True)
TOTAL_FILL = PatternFill("solid", fgColor="E8EEF4")
MISSING_FILL = PatternFill("solid", fgColor="EEF1F4")
MISSING_FONT = Font(name="Calibri", size=11, color="5C6B7A", italic=True)
NOTE_FONT = Font(name="Calibri", size=10, italic=True, color="5C6B7A")
THIN = Border(*(Side(style="thin", color="D5DEE7") for _ in range(4)))
WRAP = Alignment(wrap_text=True, vertical="center")
RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=True)

MASTER_SHEETS = (
    "Executive Summary",
    ISSUER_BY_PLATFORM,
    PLATFORM_BY_ISSUER,
    "Source Data",
    "Validation Summary",
)

MATRIX_NOTE = (
    "Source cells Sisense left empty are shown as missing, not zero. "
    "Observed cell sums add numeric cells only. They are not a verified distinct-enrollment count. "
    "Plan years are separate matrices."
)
BASELINE_COMPARISON = "Baseline snapshot — no previous snapshot available."


def excel_text(value: Any) -> Any:
    """Keep text out of Excel formulas. Counts pass through unchanged."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _prepare(ws: Worksheet, title: str) -> None:
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_setup.paperSize = 3
    ws.page_setup.horizontalCentered = True
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.paperSize = ws.PAPERSIZE_TABLOID
    ws.page_margins.left = 0.5
    ws.page_margins.right = 0.5
    ws.page_margins.top = 0.75
    ws.page_margins.bottom = 0.6
    ws.oddHeader.left.text = "Georgia Access"
    ws.oddHeader.right.text = "Internal use only"
    ws.oddFooter.left.text = title
    ws.oddFooter.right.text = "Source: Sisense"
    ws.sheet_properties.tabColor = NAVY
    ws.sheet_view.zoomScale = 110
    ws.page_setup.orientation = "landscape"
    ws.print_options.horizontalCentered = True


def _widths(ws: Worksheet, widths: Sequence[int]) -> None:
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width


def _apply(cell: Any, value: Any, *, header: bool = False, total: bool = False) -> None:
    shown = excel_text(value)
    cell.value = shown
    cell.border = THIN
    cell.alignment = WRAP
    if header:
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        return
    if total:
        cell.font = MISSING_FONT if shown == "missing" else TOTAL_FONT
        cell.fill = MISSING_FILL if shown == "missing" else TOTAL_FILL
    else:
        cell.font = MISSING_FONT if shown == "missing" else BODY_FONT
        if shown == "missing":
            cell.fill = MISSING_FILL
    if isinstance(shown, int):
        cell.number_format = "#,##0"
        cell.alignment = RIGHT


def _write_row(ws: Worksheet, row: int, values: Sequence[Any], *, header: bool = False, total: bool = False) -> None:
    for column, value in enumerate(values, start=1):
        _apply(ws.cell(row, column), value, header=header, total=total)
    ws.row_dimensions[row].height = 32 if header else 20


def _heading(ws: Worksheet, row: int, text: str, size: str = "section") -> None:
    cell = ws.cell(row, 1, text)
    cell.font = TITLE_FONT if size == "title" else SECTION_FONT
    cell.alignment = WRAP


def _count_text(value: Any) -> Any:
    return "missing" if value is None else value


def _matrix_widths(ws: Worksheet, column_labels: Sequence[Any]) -> None:
    ws.column_dimensions["A"].width = 36
    for index, label in enumerate(column_labels, start=2):
        ws.column_dimensions[get_column_letter(index)].width = min(28, max(14, int(len(str(label)) * 0.85) + 2))
    total_column = get_column_letter(len(column_labels) + 2)
    ws.column_dimensions[total_column].width = 20


def _write_matrix(ws: Worksheet, start: int, rows: Sequence[Mapping[str, Any]], snapshot: Mapping[str, Any], *,
                  issuers_as_rows: bool, freeze: bool) -> int:
    matrix = build_matrix(rows, snapshot_id=str(snapshot["snapshot_id"]), plan_year=snapshot["plan_year"],
                          issuers_as_rows=issuers_as_rows)
    _heading(ws, start, f"{PLAN_YEAR_PREFIX}{matrix['plan_year']}")
    meta = [
        "Snapshot date", matrix["snapshot_date"], "Snapshot id", matrix["snapshot_id"],
        "Numeric cells", matrix["numeric_cells"], "Source missing cells", matrix["missing_cells"],
        TOTAL_LABEL, _count_text(matrix["grand_total"]), "Zero cells", matrix["zero_cells"],
    ]
    for column, value in enumerate(meta, start=1):
        cell = ws.cell(start + 1, column, excel_text(value))
        cell.font = SECTION_FONT if column % 2 == 1 else BODY_FONT
        if isinstance(value, int):
            cell.number_format = "#,##0"
            cell.alignment = RIGHT
        if value == "missing":
            cell.font = MISSING_FONT
            cell.fill = MISSING_FILL
    header = [matrix["row_header"], *matrix["column_labels"], TOTAL_LABEL]
    _write_row(ws, start + 2, header, header=True)
    ws.row_dimensions[start + 2].height = 48
    _matrix_widths(ws, matrix["column_labels"])
    for offset, label in enumerate(matrix["row_labels"]):
        values = [excel_text(label), *[_count_text(value) for value in matrix["grid"][offset]],
                  _count_text(matrix["row_totals"][offset])]
        _write_row(ws, start + 3 + offset, values)
        ws.row_dimensions[start + 3 + offset].height = 30
        ws.cell(start + 3 + offset, 1).alignment = WRAP
    total_row = start + 3 + len(matrix["row_labels"])
    _write_row(ws, total_row, [TOTAL_LABEL, *[_count_text(value) for value in matrix["column_totals"]],
                               _count_text(matrix["grand_total"])], total=True)
    if matrix["numeric_cells"] and matrix["row_labels"] and matrix["column_labels"]:
        first = start + 3
        last = total_row - 1
        end = get_column_letter(1 + len(matrix["column_labels"]))
        ws.conditional_formatting.add(
            f"B{first}:{end}{last}",
            ColorScaleRule(start_type="min", start_color="F4F7FA",
                           mid_type="percentile", mid_value=50, mid_color="7FA3C4",
                           end_type="max", end_color="1A3A5C"))
    if freeze and matrix["row_labels"]:
        ws.freeze_panes = f"B{start + 3}"
        ws.auto_filter.ref = f"A{start + 2}:{get_column_letter(len(header))}{total_row - 1}"
        ws.print_title_rows = f"{start}:{start + 2}"
    return total_row + 2


def _platform_totals(rows: Sequence[Mapping[str, Any]], snapshot: Mapping[str, Any]) -> list[tuple[str, Any, int]]:
    subset = rows_for_snapshot(rows, str(snapshot["snapshot_id"]), snapshot["plan_year"])
    totals = []
    for platform in first_seen([row["origination_platform"] for row in subset]):
        cells = [row["enrollment_count"] for row in subset if row["origination_platform"] == platform]
        totals.append((platform, observed_sum(cells), sum(count is None for count in cells)))
    return totals


def _chart(ws: Worksheet, plan_year: int, totals: Sequence[tuple[str, Any, int]], anchor: str, origin_col: int,
           origin_row: int) -> None:
    charted = [(platform, total) for platform, total, _missing in totals if isinstance(total, int)]
    if not charted:
        return
    _apply(ws.cell(origin_row, origin_col), f"PY{plan_year} platform", header=True)
    _apply(ws.cell(origin_row, origin_col + 1), TOTAL_LABEL, header=True)
    for offset, (platform, total) in enumerate(charted, start=1):
        _apply(ws.cell(origin_row + offset, origin_col), platform)
        _apply(ws.cell(origin_row + offset, origin_col + 1), total)
    chart = BarChart()
    chart.type = "col"
    chart.title = f"Plan year {plan_year} observed cell sum by platform"
    chart.y_axis.title = "Observed cell sum"
    chart.style = 10
    data = Reference(ws, min_col=origin_col + 1, min_row=origin_row, max_row=origin_row + len(charted))
    cats = Reference(ws, min_col=origin_col, min_row=origin_row + 1, max_row=origin_row + len(charted))
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    chart.shape = 4
    chart.legend = None
    chart.y_axis.majorGridlines = None
    ws.add_chart(chart, anchor)


def _executive(ws: Worksheet, document: Mapping[str, Any]) -> None:
    _prepare(ws, "Executive Summary")
    _widths(ws, [36, 22, 42, 22, 22, 20, 16, 28])
    _heading(ws, 1, "Georgia Access — Weekly EDE Enrollment Origination Report", "title")
    ws.merge_cells("A2:H2")
    ws["A2"] = document["scope"]["statement"]
    ws["A2"].font = NOTE_FONT
    ws["A2"].alignment = WRAP
    ws.row_dimensions[2].height = 78
    _heading(ws, 4, "Georgia Access Direct")
    georgia = document["georgia_access_direct"]
    _write_row(ws, 5, ["Status", "Enrollment Count", "Note"], header=True)
    _write_row(ws, 6, [georgia["status"], "not reported", georgia["note"]])
    row = 8
    _heading(ws, row, "Plan years (not combined)")
    row += 1
    header_row = row
    _write_row(ws, row, ["Plan Year", "Snapshot Date", "Platforms", "Issuers", TOTAL_LABEL, "Missing cells",
                         "Zero cells", "Previous snapshot"], header=True)
    for snap in document["snapshots"]:
        subset = rows_for_snapshot(document["rows"], str(snap["snapshot_id"]), snap["plan_year"])
        comparison = next(item for item in document["comparisons"]
                          if year_of(item["plan_year"]) == year_of(snap["plan_year"]))
        row += 1
        _write_row(ws, row, [
            snap["plan_year"], subset[0]["snapshot_date"] if subset else "",
            len(first_seen([item["origination_platform"] for item in subset])),
            len(first_seen([item["issuer_name"] for item in subset])),
            _count_text(observed_sum([item["enrollment_count"] for item in subset])),
            sum(item["enrollment_count"] is None for item in subset),
            sum(item["enrollment_count"] == 0 for item in subset),
            comparison["prior_snapshot_id"] or "no previous snapshot",
        ])
    ws.auto_filter.ref = f"A{header_row}:H{row}"
    ws.freeze_panes = f"A{header_row + 1}"
    note = ws.cell(row + 1, 1, "Observed cell sum adds numeric cells only. It is not a verified distinct-enrollment count.")
    note.font = NOTE_FONT
    row += 3
    _heading(ws, row, "Platform distribution")
    chart_row = row + 1
    for snap in document["snapshots"]:
        totals = _platform_totals(document["rows"], snap)
        _write_row(ws, chart_row, [f"PY{snap['plan_year']} platform", TOTAL_LABEL, "Missing cells"], header=True)
        for offset, (platform, total, missing) in enumerate(totals, start=1):
            _write_row(ws, chart_row + offset, [platform, _count_text(total), missing])
        _chart(ws, snap["plan_year"], totals, f"E{chart_row}", 10, chart_row)
        chart_row += max(len(totals), 1) + 16


def _source(ws: Worksheet, rows: Sequence[Mapping[str, Any]]) -> None:
    _prepare(ws, "Source Data")
    _widths(ws, [16, 12, 42, 20, 32, 18, 16, 16])
    _write_row(ws, 1, [DATASET_LABELS[field] for field in DATASET_FIELDS], header=True)
    for index, row in enumerate(rows, start=2):
        _write_row(ws, index, [_count_text(row[field]) if field == "enrollment_count" else row[field]
                               for field in DATASET_FIELDS])
        ws.row_dimensions[index].height = 18
    last = max(2, len(rows) + 1)
    ws.auto_filter.ref = f"A1:{get_column_letter(len(DATASET_FIELDS))}{last}"
    ws.freeze_panes = "A2"
    ws.print_title_rows = "1:1"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(DATASET_FIELDS))}{last}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1


def _validation(ws: Worksheet, document: Mapping[str, Any]) -> None:
    _prepare(ws, "Validation Summary")
    _widths(ws, [16, 42, 16, 88])
    _heading(ws, 1, "Validation summary", "title")
    _write_row(ws, 3, ["Layer", "Check", "Status", "Detail"], header=True)
    for index, check in enumerate(document["validation"], start=4):
        _write_row(ws, index, [check.get("layer", "extraction"), check["check"], check["status"], check["detail"]])
    start = len(document["validation"]) + 6
    _heading(ws, start, "Observed Sisense filters")
    _write_row(ws, start + 1, ["Title", "Dimension", "Members", "Turned off", "Exclusion", "Plan-year filter"],
               header=True)
    for index, item in enumerate(document["scope"]["filters"], start=start + 2):
        members = "[identifier members not shown]" if item["identifier_field"] else ", ".join(item["members"] or [])
        _write_row(ws, index, [item.get("title"), item.get("dim"), members or "—",
                               "yes" if item["turned_off"] else "no", "yes" if item["exclusion"] else "no",
                               "yes" if item["plan_year_filter"] else "no"])
    compare_at = start + len(document["scope"]["filters"]) + 4
    _heading(ws, compare_at, "Changes from the previous snapshot")
    cursor = compare_at + 1
    _write_row(ws, cursor, ["Plan Year", "Issuer Name", "Origination Platform", "Current", "Prior", "Delta", "Change"],
               header=True)
    cursor += 1
    any_line = False
    for comparison in document["comparisons"]:
        if not comparison.get("compared"):
            _write_row(ws, cursor, [comparison["plan_year"], "—", BASELINE_COMPARISON, "—", "—", "—", "—"])
            cursor += 1
            any_line = True
            continue
        for line in comparison.get("lines", []):
            any_line = True
            _write_row(ws, cursor, [line["plan_year"], line["issuer_name"], line["origination_platform"],
                                    _count_text(line["current"]), _count_text(line["prior"]),
                                    _count_text(line["delta"]), line["change"]])
            cursor += 1
        if not comparison.get("lines"):
            _write_row(ws, cursor, [comparison["plan_year"], "—", "No cell changes from the previous snapshot.",
                                    "—", "—", "—", "—"])
            cursor += 1
            any_line = True
    if not any_line:
        _write_row(ws, cursor, ["—", "—", BASELINE_COMPARISON, "—", "—", "—", "—"])
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:D{3 + max(len(document['validation']), 1)}"


def _matrices(ws: Worksheet, document: Mapping[str, Any], *, issuers_as_rows: bool) -> None:
    _prepare(ws, ws.title)
    cursor = 1
    _heading(ws, cursor, ws.title, "title")
    ws.merge_cells("A1:F1")
    cursor += 2
    for index, snap in enumerate(document["snapshots"]):
        cursor = _write_matrix(ws, cursor, document["rows"], snap, issuers_as_rows=issuers_as_rows, freeze=index == 0)
    note = ws.cell(cursor, 1, MATRIX_NOTE)
    note.font = NOTE_FONT
    note.alignment = WRAP
    ws.row_dimensions[cursor].height = 32
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.paperSize = ws.PAPERSIZE_TABLOID
    ws.print_options.horizontalCentered = True


def build_workbook(document: Mapping[str, Any]) -> Workbook:
    from ede.reporting.matrix import index_cells

    index_cells(document["rows"])
    wb = Workbook()
    wb.properties.creator = "EDE weekly reporting"
    wb.properties.title = "Weekly EDE Enrollment Origination Report"
    wb.properties.subject = "Internal use only. Source: Sisense."
    sheets = {
        "Executive Summary": wb.active,
        ISSUER_BY_PLATFORM: wb.create_sheet(),
        PLATFORM_BY_ISSUER: wb.create_sheet(),
        "Source Data": wb.create_sheet(),
        "Validation Summary": wb.create_sheet(),
    }
    sheets["Executive Summary"].title = "Executive Summary"
    for name, ws in sheets.items():
        ws.title = name
    _executive(sheets["Executive Summary"], document)
    _matrices(sheets[ISSUER_BY_PLATFORM], document, issuers_as_rows=True)
    _matrices(sheets[PLATFORM_BY_ISSUER], document, issuers_as_rows=False)
    _source(sheets["Source Data"], document["rows"])
    _validation(sheets["Validation Summary"], document)
    return wb


def _issuer_document(document: Mapping[str, Any], issuer: str) -> dict[str, Any]:
    rows = [dict(row) for row in document["rows"] if row["issuer_name"] == issuer]
    comparisons = []
    for item in document["comparisons"]:
        view = dict(item)
        view["lines"] = [dict(line) for line in item.get("lines", []) if line.get("issuer_name") == issuer]
        comparisons.append(view)
    snapshots = [dict(snap) for snap in document["snapshots"]
                 if any(row["plan_year"] == snap["plan_year"] and str(row["snapshot_id"]) == str(snap["snapshot_id"])
                        for row in rows)]
    validation = [dict(check) for check in document["validation"] if check.get("layer") != "reporting"]
    return {**document, "rows": rows, "snapshots": snapshots, "comparisons": comparisons, "validation": validation}


def write_master(directory: Path, document: Mapping[str, Any]) -> Path:
    path = directory / "weekly_enrollment_report.xlsx"
    build_workbook(document).save(path)
    return path


def write_issuer_workbooks(directory: Path, document: Mapping[str, Any], filenames: Mapping[str, str]) -> dict[str, Path]:
    written = {}
    folder = directory / "issuers"
    folder.mkdir(parents=True, exist_ok=True)
    for issuer, stem in filenames.items():
        path = folder / f"{stem}.xlsx"
        build_workbook(_issuer_document(document, issuer)).save(path)
        written[issuer] = path
    return written
