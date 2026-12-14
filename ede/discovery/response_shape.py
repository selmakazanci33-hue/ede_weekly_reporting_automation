"""Value-free description of a JAQL response body.

Records keys, headers, row/column counts, per-column cell keys, data types,
and null counts. Never records cell values. Headers are column titles from
the widget definition, not data.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Mapping

MAX_TREE_DEPTH = 1


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    if isinstance(value, Mapping):
        return "object"
    return type(value).__name__


def _type_tree(value: Any, depth: int = 0) -> Any:
    if isinstance(value, Mapping):
        if depth >= MAX_TREE_DEPTH:
            return {"type": "object", "key_count": len(value)}
        return {"type": "object", "keys": {key: _type_tree(item, depth + 1) for key, item in value.items()}}
    if isinstance(value, list):
        return {"type": "list", "length": len(value)}
    return {"type": _type_name(value)}


def _rows(values: Any) -> tuple[str, list[list[Any]]]:
    if not isinstance(values, list):
        return "absent", []
    if not values:
        return "empty", []
    if all(isinstance(row, list) for row in values):
        return "rows_of_cells", values
    if all(isinstance(cell, Mapping) for cell in values):
        return "single_row_of_cells", [values]
    return "mixed", []


def describe_response(body: Mapping[str, Any], request_count: Any = None) -> dict[str, Any]:
    headers = body.get("headers")
    layout, rows = _rows(body.get("values"))
    column_count = max((len(row) for row in rows), default=0)
    columns = []
    for index in range(column_count):
        cell_keys: Counter[str] = Counter()
        data_types: Counter[str] = Counter()
        nulls = 0
        for row in rows:
            if index >= len(row):
                continue
            cell = row[index]
            if isinstance(cell, Mapping):
                cell_keys.update(cell.keys())
                data = cell.get("data")
            else:
                data = cell
            data_types[_type_name(data)] += 1
            if data is None or (isinstance(data, str) and data.upper() in {"N\\A", "N/A", ""}):
                nulls += 1
        columns.append({
            "index": index,
            "header": headers[index] if isinstance(headers, list) and index < len(headers)
            and isinstance(headers[index], str) else None,
            "cell_keys": dict(sorted(cell_keys.items())),
            "data_types": dict(sorted(data_types.items())),
            "null_or_na_count": nulls,
        })
    row_count = len(rows)
    possibly_truncated = isinstance(request_count, int) and request_count > 0 and row_count >= request_count
    return {
        "top_level_keys": sorted(body.keys()),
        "structure": _type_tree(body)["keys"] if isinstance(body, Mapping) else None,
        "headers": [h for h in headers if isinstance(h, str)] if isinstance(headers, list) else None,
        "values_layout": layout,
        "row_count": row_count,
        "column_count": column_count,
        "columns": columns,
        "ragged_rows": len({len(row) for row in rows}) > 1,
        "error_flag": bool(body.get("error")),
        "request_count_setting": request_count,
        "possibly_truncated": possibly_truncated,
    }
