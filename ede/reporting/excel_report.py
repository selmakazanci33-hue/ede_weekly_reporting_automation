"""Master workbook and one workbook per issuer.

Issuer workbooks are created from that issuer's rows only. They have no hidden
sheets and no other issuer's names or counts.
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

from ede.reporting.model import DATASET_FIELDS, DATASET_LABELS, first_seen

NAVY = "1A3A5C"
HEADER_FILL = PatternFill("solid", fgColor=NAVY)
HEADER_FONT = Font(color="FFFFFF", bold=True, name="Calibri")
TITLE_FONT = Font(bold=True, size=16, color=NAVY, name="Calibri")
SECTION_FONT = Font(bold=True, size=13, color=NAVY, name="Calibri")
BODY_FONT = Font(name="Calibri", size=11, color="1B2838")
MISSING_FILL = PatternFill("solid", fgColor="FFF6E0")
NOTE_FONT = Font(name="Calibri", size=10, italic=True, color="5C6B7A")
THIN = Border(*(Side(style="thin", color="D5DEE7") for _ in range(4)))
WRAP = Alignment(wrap_text=True, vertical="top")

MASTER_SHEETS = (
    "Executive Summary",
    "Issuer x Origination Platform",
    "Platform x Issuer",
    "Source Data",
    "Validation Summary",
)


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
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.oddHeader.left.text = "Internal — not for external distribution"
    ws.oddFooter.left.text = title
    ws.sheet_properties.tabColor = NAVY


def _widths(ws: Worksheet, widths: Sequence[int]) -> None:
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width


def _write_row(ws: Worksheet, row: int, values: Sequence[Any], *, header: bool = False) -> None:
    for column, value in enumerate(values, start=1):
        cell = ws.cell(row, column, excel_text(value))
        cell.font = HEADER_FONT if header else BODY_FONT
        cell.alignment = WRAP
        cell.border = THIN
        if header:
            cell.fill = HEADER_FILL
        if isinstance(value, int) and not header:
            cell.number_format = "#,##0"
            cell.alignment = Alignment(horizontal="right", vertical="top")
        if value == "missing":
            cell.fill = MISSING_FILL


def _heading(ws: Worksheet, row: int, text: str, size: str = "section") -> None:
    cell = ws.cell(row, 1, text)
    cell.font = TITLE_FONT if size == "title" else SECTION_FONT


def _count_text(value: Any) -> Any:
    return "missing" if value is None else value


def _matrix(rows: Sequence[Mapping[str, Any]], plan_year: int, *, platforms_first: bool) -> tuple[list[Any], list[Any], dict]:
    subset = [row for row in rows if row["plan_year"] == plan_year]
    platforms = first_seen([row["origination_platform"] for row in subset])
    issuers = first_seen([row["issuer_name"] for row in subset])
    cells = {(row["origination_platform"], row["issuer_name"]): row["enrollment_count"] for row in subset}
    return (platforms, issuers, cells) if platforms_first else (issuers, platforms, cells)


def _write_matrix(ws: Worksheet, start: int, plan_year: int, rows: Sequence[Mapping[str, Any]], *,
                  platforms_first: bool) -> int:
    across, down, cells = _matrix(rows, plan_year, platforms_first=platforms_first)
    _heading(ws, start, f"Plan year {plan_year}")
    header = ["Origination Platform" if platforms_first else "Issuer Name", *across]
    _write_row(ws, start + 1, header, header=True)
    numeric: list[Any] = []
    for offset, label in enumerate(down):
        values = []
        for column in across:
            count = cells.get((label, column) if platforms_first else (column, label))
            shown = _count_text(count)
            values.append(shown)
            if isinstance(shown, int):
                numeric.append(shown)
        _write_row(ws, start + 2 + offset, [label, *values])
    if numeric and down and across:
        first = start + 2
        last = start + 1 + len(down)
        end = get_column_letter(1 + len(across))
        ws.conditional_formatting.add(
            f"B{first}:{end}{last}",
            ColorScaleRule(start_type="num", start_value=0, start_color="F4F7FA",
                           mid_type="percentile", mid_value=50, mid_color="7FA3C4",
                           end_type="max", end_color="1A3A5C"))
    return start + len(down) + 3


def _platform_totals(rows: Sequence[Mapping[str, Any]], plan_year: int) -> list[tuple[str, int, int]]:
    subset = [row for row in rows if row["plan_year"] == plan_year]
    totals = []
    for platform in first_seen([row["origination_platform"] for row in subset]):
        cells = [row["enrollment_count"] for row in subset if row["origination_platform"] == platform]
        known = [count for count in cells if isinstance(count, int)]
        totals.append((platform, sum(known), len(cells) - len(known)))
    return totals


def _chart(ws: Worksheet, plan_year: int, totals: Sequence[tuple[str, int, int]], anchor: str, origin_col: int,
           origin_row: int) -> None:
    if not totals or not any(item[1] for item in totals):
        return
    header = origin_row
    _write_row(ws, header, [f"PY{plan_year} platform", "Cell sum", "Missing cells"], header=True)
    for offset, (platform, total, missing) in enumerate(totals, start=1):
        _write_row(ws, header + offset, [platform, total, missing])
    chart = BarChart()
    chart.type = "col"
    chart.title = f"Plan year {plan_year} enrollment by platform"
    chart.y_axis.title = "Observed cell sum"
    chart.style = 10
    data = Reference(ws, min_col=origin_col + 1, min_row=header, max_row=header + len(totals))
    cats = Reference(ws, min_col=origin_col, min_row=header + 1, max_row=header + len(totals))
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    chart.shape = 4
    chart.legend = None
    chart.y_axis.majorGridlines = None
    ws.add_chart(chart, anchor)


def _executive(ws: Worksheet, document: Mapping[str, Any]) -> None:
    _prepare(ws, "Executive Summary")
    _widths(ws, [36, 22, 42, 18])
    _heading(ws, 1, "Weekly enrollment origination", "title")
    ws.merge_cells("A2:C2")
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
    _write_row(ws, row, ["Plan Year", "Snapshot Date", "Platforms", "Issuers", "Known cell sum", "Missing cells",
                         "Zero cells", "Previous snapshot"], header=True)
    for snap in document["snapshots"]:
        subset = [item for item in document["rows"] if item["plan_year"] == snap["plan_year"]]
        known = [item["enrollment_count"] for item in subset if isinstance(item["enrollment_count"], int)]
        comparison = next(item for item in document["comparisons"] if item["plan_year"] == snap["plan_year"])
        row += 1
        _write_row(ws, row, [
            snap["plan_year"], subset[0]["snapshot_date"] if subset else "",
            len(first_seen([item["origination_platform"] for item in subset])),
            len(first_seen([item["issuer_name"] for item in subset])),
            sum(known), sum(1 for item in subset if item["enrollment_count"] is None),
            sum(1 for item in subset if item["enrollment_count"] == 0),
            comparison["prior_snapshot_id"] or "none",
        ])
    ws.auto_filter.ref = f"A{header_row}:H{row}"
    ws.freeze_panes = "A5"
    row += 2
    _heading(ws, row, "Platform distribution")
    chart_row = row + 1
    for snap in document["snapshots"]:
        totals = _platform_totals(document["rows"], snap["plan_year"])
        _chart(ws, snap["plan_year"], totals, f"E{chart_row}", 1, chart_row)
        chart_row += max(len(totals), 1) + 18


def _source(ws: Worksheet, rows: Sequence[Mapping[str, Any]]) -> None:
    _prepare(ws, "Source Data")
    _widths(ws, [16, 12, 28, 20, 32, 18, 16, 16])
    _write_row(ws, 1, [DATASET_LABELS[field] for field in DATASET_FIELDS], header=True)
    for index, row in enumerate(rows, start=2):
        _write_row(ws, index, [_count_text(row[field]) if field == "enrollment_count" else row[field]
                               for field in DATASET_FIELDS])
    last = max(2, len(rows) + 1)
    ws.auto_filter.ref = f"A1:H{last}"
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(DATASET_FIELDS))}{last}"


def _validation(ws: Worksheet, document: Mapping[str, Any]) -> None:
    _prepare(ws, "Validation Summary")
    _widths(ws, [42, 28, 88])
    _heading(ws, 1, "Validation summary", "title")
    _write_row(ws, 3, ["Check", "Status", "Detail"], header=True)
    for index, check in enumerate(document["validation"], start=4):
        _write_row(ws, index, [check["check"], check["status"], check["detail"]])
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
        for line in comparison.get("lines", []):
            any_line = True
            _write_row(ws, cursor, [line["plan_year"], line["issuer_name"], line["origination_platform"],
                                    _count_text(line["current"]), _count_text(line["prior"]),
                                    _count_text(line["delta"]), line["change"]])
            cursor += 1
    if not any_line:
        _write_row(ws, cursor, ["—", "—", "No previous snapshot, or no cell changes", "—", "—", "—", "—"])
    ws.freeze_panes = "A4"


def _matrices(ws: Worksheet, document: Mapping[str, Any], *, platforms_first: bool) -> None:
    _prepare(ws, ws.title)
    _widths(ws, [32] + [18] * 12)
    cursor = 1
    _heading(ws, cursor, ws.title, "title")
    cursor += 2
    for snap in document["snapshots"]:
        cursor = _write_matrix(ws, cursor, snap["plan_year"], document["rows"], platforms_first=platforms_first)
    note = ws.cell(cursor, 1, "Blank cells from Sisense are shown as missing, not zero. Plan years are separate matrices.")
    note.font = NOTE_FONT


def build_workbook(document: Mapping[str, Any]) -> Workbook:
    wb = Workbook()
    wb.properties.creator = "EDE weekly reporting"
    wb.properties.title = "Weekly enrollment origination"
    sheets = {
        "Executive Summary": wb.active,
        "Issuer x Origination Platform": wb.create_sheet(),
        "Platform x Issuer": wb.create_sheet(),
        "Source Data": wb.create_sheet(),
        "Validation Summary": wb.create_sheet(),
    }
    sheets["Executive Summary"].title = "Executive Summary"
    for name, ws in sheets.items():
        ws.title = name
    _executive(sheets["Executive Summary"], document)
    _matrices(sheets["Issuer x Origination Platform"], document, platforms_first=False)
    _matrices(sheets["Platform x Issuer"], document, platforms_first=True)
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
                 if any(row["plan_year"] == snap["plan_year"] for row in rows)]
    return {**document, "rows": rows, "snapshots": snapshots, "comparisons": comparisons}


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
