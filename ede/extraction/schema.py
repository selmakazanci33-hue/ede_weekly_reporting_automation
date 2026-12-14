"""Pivot2 aggregate response contract and value-free schema profiles.

The contract is taken from the published Sisense pivot client
(``@sisense/sdk-pivot-query-client`` 2.37.0: ``data-load/AbstractDataLoadService``,
``data-handling/DataService``, ``tree-structure``). It is a contract assumption
until a live schema profile confirms it:

* ``headers``: the column header tree. Leaf nodes carry the column label in
  ``value`` and the cell position in ``index``. A numeric ``index`` on the root
  marks a server-side column grand total (a row total) at that position.
* ``data``: row tree nodes ``{value, data: [...], children?, isPart?}``. A data
  message whose ``data`` member is truthy is unwrapped once (as the client does)
  and may hold one node or a list of nodes. An empty ``{data: []}`` node only
  marks the end of a chunk. A row's cell for a column leaf is ``data[leaf.index]``.
* ``grand``: one rows grand-total node (column totals), sent only when enabled.
* ``dataFinish`` / ``totalRows``: ``rowsCount``; ``totalRows`` also carries
  ``queryRowsCount`` and ``limitReached`` (the result was truncated).

A profile counts structure (node counts, label/index presence, row lengths, and
cell formats from ``numeric.classify``, the same rule the parser applies); it
never keeps labels or cell values, so it is safe for discovery reports.

Truncation: the client detects a limited result by comparing the ``totalRows``
and ``dataFinish`` row counts; an absent ``limitReached`` is reported as not
reported, never read as false.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from ede.extraction import numeric

CONTRACT_SOURCE = "@sisense/sdk-pivot-query-client 2.37.0 (DataService, AbstractDataLoadService, tree-structure)"
ROOT_MARKER = "$*$root$*$"
NODE_KEYS = frozenset({
    "value", "content", "style", "cf", "children", "data", "index", "indexDivergence", "size", "isPart",
    "maxChilds", "level", "minLevel", "isMapped", "childCount", "childDeep", "store", "isHandled",
    "columnsCount", "totalColumnsCount",
})
CELL_KINDS = ("integer", "integral_float", "fractional", "negative", "null", "string", "boolean", "object")

SCHEMA_SUPPORTED = "SCHEMA_MATCHES_SUPPORTED_LAYOUT"
SCHEMA_UNSUPPORTED = "SCHEMA_UNSUPPORTED"
SCHEMA_NOT_OBSERVED = "SCHEMA_NOT_OBSERVED"

_MAX_DEPTH = 32
_MAX_KEYS = frozenset({"max_depth", "max_data_length", "expected_row_length"})
SUPPORTED_MESSAGE_TYPES = frozenset({"headers", "metadata", "data", "grand", "dataFinish", "totalRows", "finish"})
REQUIRED_MESSAGE_TYPES = ("headers", "data", "dataFinish", "totalRows", "finish")
_OUT_OF_RANGE = frozenset({"integer_out_of_range", "string_integer_out_of_range"})


def decode(argument: Any) -> tuple[bool, Any]:
    """The client JSON-parses string payloads; anything else is used as is."""
    if isinstance(argument, str):
        try:
            return True, json.loads(argument)
        except ValueError:
            return False, None
    return argument is not None, argument


def is_end_marker(node: Mapping[str, Any]) -> bool:
    return "children" not in node and "value" not in node and isinstance(node.get("data"), list) \
        and not node["data"]


def is_container(node: Mapping[str, Any]) -> bool:
    """A root wrapper around row nodes: the client's root marker, or a node with only children."""
    if node.get("value") == ROOT_MARKER:
        return True
    return "value" not in node and "data" not in node and isinstance(node.get("children"), list)


def data_nodes(payload: Any) -> list[Any] | None:
    """Row nodes of one data message (containers expanded once, end markers kept); None when unusable."""
    if isinstance(payload, Mapping) and payload.get("data"):
        payload = payload["data"]
    if isinstance(payload, Mapping):
        payload = [payload]
    if not isinstance(payload, list):
        return None
    nodes: list[Any] = []
    for node in payload:
        if isinstance(node, Mapping) and is_container(node):
            nodes.extend(node["children"] if isinstance(node.get("children"), list) else [])
        else:
            nodes.append(node)
    return nodes


def header_children(payload: Any) -> list[Any] | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping) and isinstance(payload.get("children"), list):
        return payload["children"]
    return None


def header_grand_index(payload: Any) -> int | None:
    if isinstance(payload, Mapping) and _is_int(payload.get("index")) and payload["index"] >= 0:
        return payload["index"]
    return None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def cell_kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "negative" if value < 0 else "integer"
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return "fractional"
        if value < 0:
            return "negative"
        return "integral_float" if value.is_integer() else "fractional"
    if isinstance(value, str):
        return "string"
    return "object"


def _leaves(nodes: Sequence[Any], depth: int, out: list[tuple[Any, int]], stats: dict[str, int]) -> None:
    for node in nodes:
        if not isinstance(node, Mapping):
            stats["non_object_nodes"] += 1
            continue
        stats["unrecognized_node_keys"] += sum(1 for key in node if key not in NODE_KEYS)
        stats["partial_nodes"] += 1 if node.get("isPart") is True else 0
        children = node.get("children")
        if isinstance(children, list) and children and depth < _MAX_DEPTH:
            _leaves(children, depth + 1, out, stats)
        else:
            out.append((node, depth))


def _headers_profile(payload: Any) -> dict[str, Any]:
    children = header_children(payload)
    stats = {"non_object_nodes": 0, "unrecognized_node_keys": 0, "partial_nodes": 0}
    leaves: list[tuple[Any, int]] = []
    if children is not None:
        _leaves(children, 1, leaves, stats)
    indexes = [node["index"] for node, _ in leaves if _is_int(node.get("index"))]
    grand = header_grand_index(payload)
    positions = indexes + ([grand] if grand is not None else [])
    expected = max(positions) + 1 if positions and min(positions) >= 0 else 0
    return {
        "expected_row_length": expected,
        "indexes_contiguous": bool(positions) and len(set(positions)) == len(positions)
        and set(positions) == set(range(expected)),
        "root": "array" if isinstance(payload, list) else "object" if isinstance(payload, Mapping) else "other",
        "root_has_children": children is not None,
        "root_marker": isinstance(payload, Mapping) and payload.get("value") == ROOT_MARKER,
        "root_grand_total_index": header_grand_index(payload) is not None,
        "column_counts_present": isinstance(payload, Mapping) and "columnsCount" in payload,
        "max_depth": max((depth for _, depth in leaves), default=0),
        "leaf_nodes": len(leaves),
        "leaves_with_integer_index": len(indexes),
        "distinct_leaf_indexes": len(set(indexes)),
        "leaves_with_text_label": sum(1 for node, _ in leaves if isinstance(node.get("value"), str)
                                      and node["value"].strip()),
        **stats,
    }


def _data_profile(payload: Any) -> dict[str, Any]:
    wrapped = isinstance(payload, Mapping) and bool(payload.get("data"))
    nodes = data_nodes(payload)
    profile: dict[str, Any] = {
        "wrapped": int(wrapped), "arrays": int(isinstance(payload["data"] if wrapped else payload, list)),
        "unusable_messages": int(nodes is None), "row_nodes": 0, "end_markers": 0, "non_object_nodes": 0,
        "rows_with_text_label": 0, "rows_with_children": 0, "rows_with_data_array": 0, "partial_nodes": 0,
        "unrecognized_node_keys": 0, "min_data_length": None, "max_data_length": 0,
        "cell_kinds": dict.fromkeys(CELL_KINDS, 0), "cell_formats": dict.fromkeys(numeric.CATEGORIES, 0),
    }
    for node in nodes or []:
        if not isinstance(node, Mapping):
            profile["non_object_nodes"] += 1
            continue
        if is_end_marker(node):
            profile["end_markers"] += 1
            continue
        profile["row_nodes"] += 1
        profile["unrecognized_node_keys"] += sum(1 for key in node if key not in NODE_KEYS)
        profile["rows_with_text_label"] += int(isinstance(node.get("value"), str) and bool(node["value"].strip()))
        profile["rows_with_children"] += int(isinstance(node.get("children"), list) and bool(node["children"]))
        profile["partial_nodes"] += int(node.get("isPart") is True)
        cells = node.get("data")
        if isinstance(cells, list):
            profile["rows_with_data_array"] += 1
            profile["max_data_length"] = max(profile["max_data_length"], len(cells))
            shortest = profile["min_data_length"]
            profile["min_data_length"] = len(cells) if shortest is None else min(shortest, len(cells))
            for cell in cells:
                profile["cell_kinds"][cell_kind(cell)] += 1
                profile["cell_formats"][numeric.classify(cell)] += 1
    return profile


def _count_profile(payload: Any) -> dict[str, Any]:
    payload = payload if isinstance(payload, Mapping) else {}
    rows = payload.get("rowsCount")
    limit = payload.get("limitReached")
    return {"rows_count_present": _is_int(rows), "rows_count": rows if _is_int(rows) else None,
            "limit_reached": limit if isinstance(limit, bool) else None,
            "query_rows_count_present": _is_int(payload.get("queryRowsCount"))}


def _grand_profile(payload: Any) -> dict[str, Any]:
    nodes = data_nodes(payload) or []
    rows = [n for n in nodes if isinstance(n, Mapping) and not is_end_marker(n)]
    cells = rows[0].get("data") if len(rows) == 1 else None
    return {"grand_nodes": len(rows), "has_data_array": isinstance(cells, list),
            "data_length": len(cells) if isinstance(cells, list) else 0}


_PROFILERS = {"headers": _headers_profile, "data": _data_profile, "grand": _grand_profile,
              "dataFinish": _count_profile, "totalRows": _count_profile}


def profile_message(message_type: str, argument: Any) -> dict[str, Any]:
    ok, payload = decode(argument)
    profile: dict[str, Any] = {"messages": 1, "undecodable": int(not ok)}
    profiler = _PROFILERS.get(message_type)
    if ok and profiler is not None:
        profile.update(profiler(payload))
    return profile


def merge_profiles(first: Mapping[str, Any] | None, second: Mapping[str, Any]) -> dict[str, Any]:
    """Counts are summed, maxima kept; scalar observations keep the latest value."""
    if not first:
        return dict(second)
    merged = dict(first)
    for key, value in second.items():
        if key in _MAX_KEYS:
            merged[key] = max(merged.get(key, 0), value)
        elif key == "min_data_length":
            known = [v for v in (merged.get(key), value) if v is not None]
            merged[key] = min(known) if known else None
        elif key in ("cell_kinds", "cell_formats"):
            names = CELL_KINDS if key == "cell_kinds" else numeric.CATEGORIES
            merged[key] = {k: merged.get(key, {}).get(k, 0) + value.get(k, 0) for k in names}
        elif isinstance(value, int) and not isinstance(value, bool) and key not in ("rows_count",):
            merged[key] = merged.get(key, 0) + value
        else:
            merged[key] = value
    return merged


def conformance(profiles: Mapping[str, Mapping[str, Any]] | None,
                message_order: Sequence[str] = ()) -> dict[str, Any]:
    """Whether the observed structure matches the single supported layout (one row and one column level)."""
    profiles = profiles or {}
    if not profiles:
        return {"status": SCHEMA_NOT_OBSERVED, "issues": [], "observations": [], "contract": CONTRACT_SOURCE}
    issues: list[str] = []
    observations: list[str] = []
    rejected: dict[str, int] = {}
    for kind in REQUIRED_MESSAGE_TYPES:
        if kind not in profiles:
            issues.append(f"MISSING_{kind.upper()}_MESSAGE")
    if "error" in profiles:
        issues.append("ERROR_MESSAGE_RECEIVED")
    if any(p.get("undecodable") for p in profiles.values()):
        issues.append("UNDECODABLE_MESSAGE")
    order = list(message_order)
    if "unknown_type" in order:
        issues.append("UNKNOWN_MESSAGE_TYPES")
    if any(kind not in SUPPORTED_MESSAGE_TYPES | {"error", "unknown_type"} for kind in set(order) | set(profiles)):
        issues.append("UNSUPPORTED_MESSAGE_TYPE")
    if "headers" in order and "data" in order and order.index("data") < order.index("headers"):
        issues.append("DATA_BEFORE_HEADERS")
    if order and "finish" in order and order[-1] != "finish":
        issues.append("MESSAGES_AFTER_FINISH")
    headers = profiles.get("headers") or {}
    if headers:
        if headers.get("messages", 0) > 1:
            issues.append("MULTIPLE_HEADER_MESSAGES")
        if not headers.get("root_has_children"):
            issues.append("HEADER_TREE_NOT_RECOGNIZED")
        if headers.get("max_depth", 0) > 1:
            issues.append("NESTED_COLUMN_HEADERS")
        if headers.get("leaves_with_integer_index", 0) != headers.get("leaf_nodes", 0):
            issues.append("COLUMN_LEAF_WITHOUT_INDEX")
        if headers.get("distinct_leaf_indexes", 0) != headers.get("leaves_with_integer_index", 0):
            issues.append("DUPLICATE_COLUMN_INDEX")
        if headers.get("leaves_with_text_label", 0) != headers.get("leaf_nodes", 0):
            issues.append("COLUMN_LEAF_WITHOUT_LABEL")
        if headers.get("non_object_nodes") or headers.get("partial_nodes"):
            issues.append("UNSUPPORTED_HEADER_NODES")
        if headers.get("leaf_nodes") and not headers.get("indexes_contiguous"):
            issues.append("NON_CONTIGUOUS_COLUMN_INDEXES")
        if headers.get("unrecognized_node_keys"):
            observations.append("HEADER_NODES_HAVE_UNRECOGNIZED_KEYS")
    data = profiles.get("data") or {}
    if data:
        rows = data.get("row_nodes", 0)
        if data.get("unusable_messages") or data.get("non_object_nodes"):
            issues.append("DATA_CHUNK_NOT_RECOGNIZED")
        if data.get("rows_with_children"):
            issues.append("NESTED_ROW_HEADERS")
        if data.get("partial_nodes"):
            issues.append("PARTIAL_ROW_NODES")
        if data.get("rows_with_text_label", 0) != rows:
            issues.append("ROW_WITHOUT_LABEL")
        if data.get("rows_with_data_array", 0) != rows:
            issues.append("ROW_WITHOUT_CELL_ARRAY")
        rejected = {k: n for k, n in (data.get("cell_formats") or {}).items() if n and k not in numeric.ACCEPTED}
        if "fractional" in rejected:
            issues.append("NON_INTEGER_COUNTS")
        if "negative" in rejected:
            issues.append("NEGATIVE_COUNTS")
        if any(k in _OUT_OF_RANGE for k in rejected):
            issues.append("COUNT_OUT_OF_RANGE")
        if any(k not in _OUT_OF_RANGE | {"fractional", "negative"} for k in rejected):
            issues.append("UNSUPPORTED_CELL_KINDS")
        if any(k.startswith("string_") and k not in _OUT_OF_RANGE for k in rejected):
            issues.append("UNSUPPORTED_STRING_FORMATS")
        expected = headers.get("expected_row_length")
        if rows and expected is not None:
            if data.get("max_data_length", 0) > expected:
                issues.append("UNEXPECTED_CELL_POSITIONS")
            if (data.get("min_data_length") or 0) < expected:
                issues.append("MISSING_CELL_POSITIONS")
        if data.get("unrecognized_node_keys"):
            observations.append("ROW_NODES_HAVE_UNRECOGNIZED_KEYS")
        finish = profiles.get("dataFinish") or {}
        if finish.get("rows_count_present") and finish.get("rows_count") != rows:
            issues.append("ROW_COUNT_MISMATCH")
    finish = profiles.get("dataFinish") or {}
    total = profiles.get("totalRows") or {}
    if ("dataFinish" in profiles and not finish.get("rows_count_present")) or \
            ("totalRows" in profiles and not total.get("rows_count_present")):
        issues.append("ROW_COUNT_NOT_REPORTED")
    if total.get("limit_reached") is True:
        issues.append("RESPONSE_TRUNCATED_LIMIT_REACHED")
    elif "totalRows" in profiles and total.get("limit_reached") is None:
        observations.append("LIMIT_REACHED_NOT_REPORTED")
    if total.get("rows_count_present") and finish.get("rows_count_present") and \
            total.get("rows_count") != finish.get("rows_count"):
        issues.append("RESPONSE_TRUNCATED_ROW_COUNT")
    grand = profiles.get("grand") or {}
    if grand and (grand.get("grand_nodes") != 1 or not grand.get("has_data_array")):
        issues.append("GRAND_TOTAL_NOT_RECOGNIZED")
    return {
        "status": SCHEMA_UNSUPPORTED if issues else SCHEMA_SUPPORTED,
        "issues": issues,
        "observations": observations,
        "rejected_cell_formats": rejected,
        "truncation_check": "ROW_COUNTS_COMPARED" if total.get("rows_count_present")
        and finish.get("rows_count_present") else "UNAVAILABLE",
        "row_totals_source_reported": bool(headers.get("root_grand_total_index")),
        "column_totals_source_reported": grand.get("grand_nodes") == 1 and bool(grand.get("has_data_array")),
        "contract": CONTRACT_SOURCE,
    }
