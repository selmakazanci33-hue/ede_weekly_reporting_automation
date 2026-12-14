"""Sanitized description of an observed widget JAQL payload.

Lists dimensions, measures (formula and context fields), and filters exactly
as the dashboard sent them. Filter members on identifier-like columns are
replaced with counts; nothing here is inferred.
"""

from __future__ import annotations

from typing import Any, Mapping

from ede.sanitize import filter_has_values, is_identifier_field, summarize_filter
from ede.sisense.fingerprint import datasource_identity, split_reference

FIELD_KEYS = ("table", "column", "dim", "datatype", "level", "title", "agg", "sort", "isDashboardFilter")
ITEM_FLAGS = ("panel", "disabled", "source", "locked", "isDashboardFilter")


def item_role(item: Mapping[str, Any]) -> str:
    jaql = item.get("jaql") if isinstance(item.get("jaql"), Mapping) else {}
    if item.get("panel") == "scope":
        return "filter"
    if jaql.get("type") == "measure" or "formula" in jaql or "agg" in jaql:
        return "measure"
    return "dimension"


def _is_identifier(jaql: Mapping[str, Any]) -> bool:
    return is_identifier_field(jaql.get("table"), jaql.get("column"), jaql.get("dim"))


def describe_jaql(jaql: Mapping[str, Any]) -> dict[str, Any]:
    identifier = _is_identifier(jaql)
    out: dict[str, Any] = {key: jaql[key] for key in FIELD_KEYS if key in jaql}
    if "type" in jaql:
        out["type"] = jaql["type"]
    if "formula" in jaql:
        out["formula"] = jaql["formula"]
    context = jaql.get("context")
    if isinstance(context, Mapping):
        out["context"] = {key: describe_jaql(value) if isinstance(value, Mapping) else value
                          for key, value in context.items()}
    if "filter" in jaql:
        out["filter"] = summarize_filter(jaql["filter"], identifier=identifier)
    if identifier:
        out["identifier_field"] = True
    return out


def describe_item(index: int, item: Mapping[str, Any]) -> dict[str, Any]:
    jaql = item.get("jaql") if isinstance(item.get("jaql"), Mapping) else {}
    out: dict[str, Any] = {"index": index, "role": item_role(item)}
    out.update({key: item[key] for key in ITEM_FLAGS if key in item})
    out["jaql"] = describe_jaql(jaql)
    return out


def describe_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    metadata = payload.get("metadata")
    items = [item for item in metadata if isinstance(item, Mapping)] if isinstance(metadata, list) else []
    described = [describe_item(index, item) for index, item in enumerate(items)]
    dashboard = split_reference(payload.get("dashboard"))
    widget = split_reference(payload.get("widget"))
    return {
        "dashboard": {"id": dashboard[0], "title": dashboard[1]} if dashboard else None,
        "widget": {"id": widget[0], "title": widget[1]} if widget else None,
        "datasource": datasource_identity(payload),
        "top_level_keys": sorted(payload.keys()),
        "query_options": {key: payload[key] for key in ("format", "by", "count", "offset", "isMaskedResult",
                                                        "m2mThresholdFlag", "grandTotals", "ungroup")
                          if key in payload},
        "dimensions": [d for d in described if d["role"] == "dimension"],
        "measures": [d for d in described if d["role"] == "measure"],
        "filters": [d for d in described if d["role"] == "filter"],
        "item_count": len(items),
    }


def _walk_filters(jaql: Mapping[str, Any]):
    yield jaql
    context = jaql.get("context")
    if isinstance(context, Mapping):
        for value in context.values():
            if isinstance(value, Mapping):
                yield from _walk_filters(value)


def identifier_filters_with_values(payload: Mapping[str, Any]) -> list[str]:
    """Dims of identifier-like fields whose filters carry selection values (must not be persisted)."""
    metadata = payload.get("metadata")
    found: list[str] = []
    for item in metadata if isinstance(metadata, list) else []:
        if not isinstance(item, Mapping) or not isinstance(item.get("jaql"), Mapping):
            continue
        for jaql in _walk_filters(item["jaql"]):
            if _is_identifier(jaql) and "filter" in jaql and filter_has_values(jaql["filter"]):
                found.append(str(jaql.get("dim") or jaql.get("column") or "unknown"))
    return found


def identifier_dimensions(payload: Mapping[str, Any]) -> list[str]:
    """Identifier-like fields used as result dimensions (the response would be consumer-level)."""
    metadata = payload.get("metadata")
    found: list[str] = []
    for item in metadata if isinstance(metadata, list) else []:
        if isinstance(item, Mapping) and item_role(item) == "dimension" and isinstance(item.get("jaql"), Mapping):
            if _is_identifier(item["jaql"]):
                found.append(str(item["jaql"].get("dim") or item["jaql"].get("column") or "unknown"))
    return found
