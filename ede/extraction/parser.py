"""Parse one attributed Pivot2 aggregate response into partner x issuer counts.

Input is the ordered list of ``(message_type, argument)`` pairs the dashboard
received for a single confirmed query (see ``schema`` for the contract). The
supported layout is exactly one row level (EDE partner) and one column level
(issuer) with a single COUNT measure. Cells are accepted only by the shared
``numeric`` rule (the one the schema profile reports). Anything else (nested
headers, partial nodes, rejected cell formats, non-contiguous column indexes,
rows with missing or extra cell positions, duplicate rows or labels, missing
row counts, truncated or incomplete responses) raises ``ParseError``.

Calculated totals (``CALCULATED_CELL_SUM``) add cells; with a distinct-count
measure they are not verified distinct enrollment totals.

Error messages carry a code and structural counts only, never labels or values.
A missing cell (``None``) stays missing; it is never turned into zero.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ede.extraction import numeric, schema

SOURCE_REPORTED = "SOURCE_REPORTED"
CALCULATED = "CALCULATED_CELL_SUM"
UNAVAILABLE = "UNAVAILABLE"

REQUIRED_TYPES = schema.REQUIRED_MESSAGE_TYPES
SUPPORTED_TYPES = schema.SUPPORTED_MESSAGE_TYPES


class ParseError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class Cell:
    ede_partner_name: str
    issuer_name: str
    enrollment_count: int | None


@dataclass(frozen=True)
class Total:
    value: int | None
    source: str
    missing_cells: int = 0


@dataclass
class ParsedAggregate:
    partners: list[str]
    issuers: list[str]
    cells: list[Cell]
    row_totals: dict[str, Total]
    column_totals: dict[str, Total]
    grand_total: Total
    rows_count_reported: int | None
    message_order: list[str]
    observations: list[str] = field(default_factory=list)

    @property
    def missing_cells(self) -> int:
        return sum(1 for cell in self.cells if cell.enrollment_count is None)

    @property
    def zero_cells(self) -> int:
        return sum(1 for cell in self.cells if cell.enrollment_count == 0)


def _label(node: Mapping[str, Any], what: str) -> str:
    value = node.get("value")
    if not isinstance(value, str) or not value.strip() or value == schema.ROOT_MARKER:
        raise ParseError(f"{what}_WITHOUT_LABEL")
    return value.strip()


def _count(value: Any, position: str) -> int | None:
    """The same rule as the schema profile (``numeric``); the error names the category, never the value."""
    category, count = numeric.to_count(value)
    if category in numeric.ACCEPTED:
        return count
    if category == "negative":
        raise ParseError("NEGATIVE_COUNT", position)
    if category == "fractional":
        raise ParseError("NON_INTEGER_COUNT", position)
    if category in ("integer_out_of_range", "string_integer_out_of_range"):
        raise ParseError("COUNT_OUT_OF_RANGE", f"{position}: {category}")
    raise ParseError("UNSUPPORTED_CELL_FORMAT", f"{position}: {category}")


def _check_sequence(messages: Sequence[tuple[str, Any]]) -> list[str]:
    order = [kind for kind, _ in messages]
    unknown = sorted({kind for kind in order if kind not in SUPPORTED_TYPES} - {"error"})
    if "error" in order:
        raise ParseError("ERROR_MESSAGE_RECEIVED")
    if unknown:
        raise ParseError("UNSUPPORTED_MESSAGE_TYPE", f"{len(unknown)} type(s)")
    for kind in REQUIRED_TYPES:
        if kind not in order:
            raise ParseError("INCOMPLETE_RESPONSE", f"no {kind} message")
    if order.count("headers") != 1:
        raise ParseError("MULTIPLE_HEADER_MESSAGES")
    for kind in ("dataFinish", "finish", "totalRows", "grand"):
        if order.count(kind) > 1:
            raise ParseError("DUPLICATE_CONTROL_MESSAGE", kind)
    data_positions = [i for i, kind in enumerate(order) if kind == "data"]
    if data_positions[0] < order.index("headers"):
        raise ParseError("DATA_BEFORE_HEADERS")
    if data_positions[-1] > order.index("dataFinish"):
        raise ParseError("DATA_AFTER_DATA_FINISH")
    if order[-1] != "finish":
        raise ParseError("MESSAGES_AFTER_FINISH")
    return order


def _columns(payload: Any) -> tuple[list[tuple[str, int]], int | None]:
    children = schema.header_children(payload)
    if children is None:
        raise ParseError("HEADER_TREE_NOT_RECOGNIZED")
    columns: list[tuple[str, int]] = []
    for node in children:
        if not isinstance(node, Mapping) or node.get("isPart") is True:
            raise ParseError("UNSUPPORTED_HEADER_NODES")
        if isinstance(node.get("children"), list) and node["children"]:
            raise ParseError("NESTED_COLUMN_HEADERS")
        index = node.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ParseError("COLUMN_LEAF_WITHOUT_INDEX")
        columns.append((_label(node, "COLUMN_LEAF"), index))
    if not columns:
        raise ParseError("NO_COLUMNS")
    if len({index for _, index in columns}) != len(columns):
        raise ParseError("DUPLICATE_COLUMN_INDEX")
    if len({name for name, _ in columns}) != len(columns):
        raise ParseError("DUPLICATE_ISSUER_LABEL")
    grand_index = schema.header_grand_index(payload)
    if grand_index is not None and grand_index in {index for _, index in columns}:
        raise ParseError("GRAND_TOTAL_INDEX_COLLIDES_WITH_COLUMN")
    positions = {index for _, index in columns} | ({grand_index} if grand_index is not None else set())
    if positions != set(range(len(positions))):
        raise ParseError("NON_CONTIGUOUS_COLUMN_INDEXES")
    return columns, grand_index


def _rows(chunks: Sequence[Any]) -> list[tuple[str, list[Any]]]:
    rows: list[tuple[str, list[Any]]] = []
    seen: dict[str, list[Any]] = {}
    for chunk in chunks:
        nodes = schema.data_nodes(chunk)
        if nodes is None:
            raise ParseError("DATA_CHUNK_NOT_RECOGNIZED")
        for node in nodes:
            if not isinstance(node, Mapping):
                raise ParseError("DATA_CHUNK_NOT_RECOGNIZED")
            if schema.is_end_marker(node):
                continue
            if node.get("isPart") is True:
                raise ParseError("PARTIAL_ROW_NODES")
            if isinstance(node.get("children"), list) and node["children"]:
                raise ParseError("NESTED_ROW_HEADERS")
            name = _label(node, "ROW")
            cells = node.get("data")
            if not isinstance(cells, list):
                raise ParseError("ROW_WITHOUT_CELL_ARRAY")
            if name in seen:
                raise ParseError("DUPLICATE_RESPONSE_CHUNK" if seen[name] == cells else "DUPLICATE_PARTNER_ROW")
            seen[name] = cells
            rows.append((name, cells))
    return rows


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _sum(values: Sequence[int | None]) -> Total:
    present = [v for v in values if v is not None]
    return Total(sum(present) if present else None, CALCULATED, len(values) - len(present))


def parse_aggregate(messages: Sequence[tuple[str, Any]]) -> ParsedAggregate:
    decoded: list[tuple[str, Any]] = []
    for kind, argument in messages:
        ok, payload = schema.decode(argument)
        if not ok and kind not in ("finish", "metadata"):
            raise ParseError("UNDECODABLE_MESSAGE", kind)
        decoded.append((kind, payload))
    order = _check_sequence(decoded)
    by_type = {kind: payload for kind, payload in decoded if kind != "data"}

    columns, grand_index = _columns(by_type["headers"])
    rows = _rows([payload for kind, payload in decoded if kind == "data"])
    expected_length = len(columns) + (1 if grand_index is not None else 0)

    cells: list[Cell] = []
    row_totals: dict[str, Total] = {}
    for partner, values in rows:
        counts = []
        for issuer, index in columns:
            count = _count(values[index] if index < len(values) else None, f"row {len(row_totals)} col {index}")
            counts.append(count)
            cells.append(Cell(partner, issuer, count))
        if len(values) > expected_length:
            raise ParseError("UNMAPPED_CELL_POSITIONS", f"{len(values) - expected_length} position(s)")
        if len(values) < expected_length:
            raise ParseError("MISSING_CELL_POSITIONS", f"{expected_length - len(values)} position(s)")
        calculated = _sum(counts)
        if grand_index is not None and grand_index < len(values) and values[grand_index] is not None:
            row_totals[partner] = Total(_count(values[grand_index], "row total"), SOURCE_REPORTED,
                                        calculated.missing_cells)
        else:
            row_totals[partner] = calculated

    issuers = [name for name, _ in columns]
    column_totals = {issuer: _sum([c.enrollment_count for c in cells if c.issuer_name == issuer])
                     for issuer in issuers}
    grand_total = _sum([c.enrollment_count for c in cells])
    if "grand" in by_type:
        grand_nodes = [n for n in schema.data_nodes(by_type["grand"]) or []
                       if isinstance(n, Mapping) and not schema.is_end_marker(n)]
        if len(grand_nodes) != 1 or not isinstance(grand_nodes[0].get("data"), list):
            raise ParseError("GRAND_TOTAL_NOT_RECOGNIZED")
        values = grand_nodes[0]["data"]
        for issuer, index in columns:
            if index < len(values) and values[index] is not None:
                column_totals[issuer] = Total(_count(values[index], "column total"), SOURCE_REPORTED,
                                              column_totals[issuer].missing_cells)
        if grand_index is not None and grand_index < len(values) and values[grand_index] is not None:
            grand_total = Total(_count(values[grand_index], "grand total"), SOURCE_REPORTED, grand_total.missing_cells)
    if not rows:
        grand_total = Total(None, UNAVAILABLE)

    finish = by_type.get("dataFinish") if isinstance(by_type.get("dataFinish"), Mapping) else {}
    total_rows = by_type.get("totalRows") if isinstance(by_type.get("totalRows"), Mapping) else {}
    reported, total = finish.get("rowsCount"), total_rows.get("rowsCount")
    if not _is_count(reported) or not _is_count(total):
        raise ParseError("ROW_COUNT_NOT_REPORTED")
    if reported != len(rows):
        raise ParseError("ROW_COUNT_MISMATCH", f"reported {reported}, parsed {len(rows)}")
    if total_rows.get("limitReached") is True:
        raise ParseError("RESPONSE_TRUNCATED_LIMIT_REACHED")
    if total != len(rows):
        raise ParseError("RESPONSE_TRUNCATED_ROW_COUNT", f"total {total}, parsed {len(rows)}")
    observations = [] if isinstance(total_rows.get("limitReached"), bool) else ["LIMIT_REACHED_NOT_REPORTED"]
    return ParsedAggregate(
        partners=[name for name, _ in rows], issuers=issuers, cells=cells, row_totals=row_totals,
        column_totals=column_totals, grand_total=grand_total, rows_count_reported=reported,
        message_order=list(dict.fromkeys(order)), observations=observations,
    )


def totals_availability(parsed: ParsedAggregate) -> dict[str, str]:
    """Where each total level comes from; calculated totals are not assumed to equal Sisense totals."""
    def level(totals: Sequence[Total]) -> str:
        sources = {t.source for t in totals}
        return SOURCE_REPORTED if sources == {SOURCE_REPORTED} else CALCULATED if totals else UNAVAILABLE
    return {"row_totals": level(list(parsed.row_totals.values())),
            "column_totals": level(list(parsed.column_totals.values())),
            "grand_total": parsed.grand_total.source}
