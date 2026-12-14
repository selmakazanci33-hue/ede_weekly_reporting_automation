"""Definition fingerprint for a widget JAQL payload.

A one-way sha256 over the business definition: dashboard id, widget id,
datasource, the ordered dimension/measure items, the scope-filter multiset,
and remaining top-level query options. Volatile request fields are excluded,
so a fingerprint changes only when the widget's meaning changes.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping

VOLATILE_TOP_LEVEL = frozenset({
    "queryGuid", "count", "offset", "isMaskedResult", "m2mThresholdFlag", "by", "format",
    "metadata", "datasource", "dashboard", "widget", "culture", "ungroup_hint",
})
VOLATILE_ITEM_KEYS = frozenset({"instanceid", "format", "collapsed", "handlers", "isMaskedResponse"})
SEMANTIC_JAQL_KEYS = (
    "table", "column", "dim", "datatype", "level", "type", "agg", "title", "formula",
    "context", "filter", "sort", "isDashboardFilter", "field", "merged", "bucket",
)
ITEM_KEYS = ("panel", "disabled", "source", "isDashboardFilter", "locked")
_CONTEXT_KEY = re.compile(r"\[[^\[\]]+\]")


def split_reference(value: Any) -> tuple[str, str] | None:
    """``"<id>;<title>"`` (dashboard/widget fields) -> (id, title)."""
    if not isinstance(value, str) or ";" not in value:
        return None
    ident, title = value.split(";", 1)
    return ident, title


def canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: canonical(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        items = [canonical(item) for item in value]
        if all(isinstance(item, (str, int, float, bool)) or item is None for item in items):
            return sorted(items, key=lambda item: json.dumps(item))
        return items
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(canonical(value), sort_keys=True, separators=(",", ":"))


def _jaql_definition(jaql: Mapping[str, Any]) -> dict[str, Any]:
    definition = {key: jaql[key] for key in SEMANTIC_JAQL_KEYS if key in jaql}
    formula = definition.get("formula")
    context = definition.get("context")
    if isinstance(formula, str) and isinstance(context, Mapping):
        order: list[str] = []
        for key in _CONTEXT_KEY.findall(formula):
            if key in context and key not in order:
                order.append(key)
        order += sorted(key for key in context if key not in order)
        for index, key in enumerate(order):
            formula = formula.replace(key, f"{{{index}}}")
        definition["formula"] = formula.strip()
        definition["context"] = [
            _jaql_definition(context[key]) if isinstance(context[key], Mapping) else context[key] for key in order
        ]
    return definition


def item_definition(item: Mapping[str, Any]) -> dict[str, Any]:
    jaql = item.get("jaql") if isinstance(item.get("jaql"), Mapping) else {}
    definition: dict[str, Any] = {"jaql": _jaql_definition(jaql)}
    for key in ITEM_KEYS:
        if key in item and key not in VOLATILE_ITEM_KEYS:
            definition[key] = item[key]
    definition["disabled"] = item.get("disabled") is True
    return definition


def datasource_identity(payload: Mapping[str, Any]) -> dict[str, Any]:
    datasource = payload.get("datasource")
    if isinstance(datasource, str):
        return {"title": datasource}
    if isinstance(datasource, Mapping):
        return {key: datasource[key] for key in ("id", "title", "fullname", "live") if key in datasource}
    return {}


def fingerprint_material(payload: Mapping[str, Any]) -> dict[str, Any]:
    metadata = payload.get("metadata")
    items = [item for item in metadata if isinstance(item, Mapping)] if isinstance(metadata, list) else []
    dashboard = split_reference(payload.get("dashboard"))
    widget = split_reference(payload.get("widget"))
    return {
        "dashboard": dashboard[0] if dashboard else None,
        "widget": widget[0] if widget else None,
        "datasource": datasource_identity(payload),
        "items": [canonical_json(item_definition(item)) for item in items if item.get("panel") != "scope"],
        "scope_filters": sorted(canonical_json(item_definition(item)) for item in items if item.get("panel") == "scope"),
        "options": {key: canonical(value) for key, value in payload.items() if key not in VOLATILE_TOP_LEVEL},
    }


def definition_fingerprint(payload: Mapping[str, Any]) -> str:
    material = fingerprint_material(payload)
    digest = hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return f"sha256:{digest.hexdigest()}"


def request_settings(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Paging-related settings recorded separately from the fingerprint (truncation checks)."""
    return {key: payload.get(key) for key in ("count", "offset", "isMaskedResult", "format") if key in payload}


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
