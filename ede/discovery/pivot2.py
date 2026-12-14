"""Evaluation of passively observed Sisense pivot2 WebSocket queries.

A pivot2 widget does not use the REST JAQL endpoint: it emits a ``pivot``
Socket.IO message carrying its JAQL over the ``/gateway`` WebSocket (namespace
``/pivot2``) and receives ``headers``/``metadata``/``data``/``grand``/``finish``
chunks correlated by query id. Each observed query is attributed to the target
widget by widget reference or by matching its fields and aggregations against
the widget's dashboard definition. This works even for queries sent before the
definition was known. Only sanitized descriptions and response type structure
are reported; no response values are read.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from ede.discovery import business_filters
from ede.discovery.definitions import panel_jaqls
from ede.discovery.structure import _is_identifier, describe_payload, item_role
from ede.sisense.fingerprint import datasource_identity, split_reference

CONFIRMED_BY_WIDGET_ID = "CONFIRMED_BY_WIDGET_ID"
CONFIRMED_BY_FIELD_SIGNATURE = "CONFIRMED_BY_FIELD_SIGNATURE"
PROBABLE_BY_FIELD_OVERLAP = "PROBABLE_BY_FIELD_OVERLAP"
NOT_ATTRIBUTED = "NOT_ATTRIBUTED"
CONFIRMED = frozenset({CONFIRMED_BY_WIDGET_ID, CONFIRMED_BY_FIELD_SIGNATURE})

PIVOT2_CONFIRMED = "PIVOT2_WEBSOCKET_QUERY_CONFIRMED"
PIVOT2_PROBABLE = "PIVOT2_WEBSOCKET_QUERY_PROBABLE"
PIVOT2_NOT_ATTRIBUTED = "PIVOT2_QUERIES_NOT_ATTRIBUTED"
PIVOT2_NOT_OBSERVED = "PIVOT2_QUERY_NOT_OBSERVED"

_PANELS = {"rows": "rows", "columns": "columns", "values": "measures", "measures": "measures",
           "filters": "scope", "scope": "scope"}
_BARE_ID = re.compile(r"^[0-9A-Fa-f]{24}$")
RESPONSE_COMPLETE = ("finish",)


def _dim(jaql: Mapping[str, Any]) -> str:
    dim = jaql.get("dim")
    if not dim and isinstance(jaql.get("context"), Mapping):
        dims = sorted(str(v.get("dim")) for v in jaql["context"].values() if isinstance(v, Mapping) and v.get("dim"))
        dim = "|".join(dims)
    return str(dim or jaql.get("formula") or "").strip().lower()


def _agg(jaql: Mapping[str, Any]) -> str | None:
    agg = jaql.get("agg")
    return str(agg).lower() if agg else None


def _empty_signature() -> dict[str, list[Any]]:
    return {"rows": [], "columns": [], "measures": [], "scope": []}


def definition_signature(widget: Mapping[str, Any]) -> dict[str, list[Any]]:
    signature = _empty_signature()
    for panel, jaql, disabled in panel_jaqls(widget):
        group = _PANELS.get(panel.lower())
        if group is None or disabled:
            continue
        signature[group].append((_dim(jaql), _agg(jaql)) if group == "measures" else _dim(jaql))
    return {key: sorted(value, key=str) for key, value in signature.items()}


def query_signature(jaql: Mapping[str, Any]) -> dict[str, list[Any]]:
    signature = _empty_signature()
    metadata = jaql.get("metadata")
    for item in metadata if isinstance(metadata, list) else []:
        if not isinstance(item, Mapping) or not isinstance(item.get("jaql"), Mapping) or item.get("disabled") is True:
            continue
        panel = str(item.get("panel") or "").lower()
        group = _PANELS.get(panel) or {"filter": "scope", "measure": "measures"}.get(item_role(item), "rows")
        signature[group].append((_dim(item["jaql"]), _agg(item["jaql"])) if group == "measures"
                                else _dim(item["jaql"]))
    return {key: sorted(value, key=str) for key, value in signature.items()}


def _non_filter_dims(signature: Mapping[str, list[Any]]) -> set[str]:
    return set(signature["rows"]) | set(signature["columns"]) | {dim for dim, _ in signature["measures"]}


def _widget_ref(value: Any) -> str | None:
    reference = split_reference(value)
    if reference:
        return reference[0]
    return value if isinstance(value, str) and _BARE_ID.match(value) else None


def attribute(jaql: Mapping[str, Any], widget: Mapping[str, Any] | None, widget_id: str | None) -> tuple[str, list[str]]:
    reasons: list[str] = []
    reference = _widget_ref(jaql.get("widget"))
    if widget_id and reference == widget_id:
        return CONFIRMED_BY_WIDGET_ID, ["query widget reference equals the verified widget id"]
    if widget is None:
        return NOT_ATTRIBUTED, ["no dashboard definition for the target widget"]
    expected, observed = definition_signature(widget), query_signature(jaql)
    same_fields = all(expected[k] == observed[k] for k in ("rows", "columns", "measures"))
    expected_ds = (widget.get("datasource") or {}).get("title") if isinstance(widget.get("datasource"), Mapping) else None
    observed_ds = datasource_identity(jaql).get("title")
    datasource_ok = not expected_ds or not observed_ds or str(expected_ds).lower() == str(observed_ds).lower()
    if same_fields and _non_filter_dims(expected) and datasource_ok:
        reasons.append("rows, columns and measures (with aggregation) equal the widget definition")
        if expected_ds and observed_ds:
            reasons.append("datasource title matches")
        return CONFIRMED_BY_FIELD_SIGNATURE, reasons
    overlap = _non_filter_dims(expected) & _non_filter_dims(observed)
    if len(overlap) >= 2 and datasource_ok:
        return PROBABLE_BY_FIELD_OVERLAP, [f"{len(overlap)} of {len(_non_filter_dims(expected))} definition fields "
                                           "present in the query"]
    return NOT_ATTRIBUTED, ["fields do not match the widget definition"]


def identifier_usage(jaql: Mapping[str, Any]) -> list[dict[str, Any]]:
    """How identifier-like fields are used: an aggregated COUNT measure is not consumer-level output."""
    usage = []
    metadata = jaql.get("metadata")
    for item in metadata if isinstance(metadata, list) else []:
        if not isinstance(item, Mapping) or not isinstance(item.get("jaql"), Mapping):
            continue
        inner = item["jaql"]
        candidates = [inner] + [v for v in (inner.get("context") or {}).values() if isinstance(v, Mapping)]
        for candidate in candidates:
            if not _is_identifier(candidate):
                continue
            role = item_role(item)
            usage.append({
                "dim": candidate.get("dim"),
                "usage": {"measure": "AGGREGATE_MEASURE", "filter": "FILTER"}.get(role, "GROUPING_DIMENSION"),
                "agg": inner.get("agg"),
                "formula": inner.get("formula"),
                "consumer_level_output": role == "dimension",
            })
    return usage


def _response_summary(chain: Mapping[str, Any] | None) -> dict[str, Any]:
    if not chain:
        return {"received": False}
    types = chain.get("message_types", {})
    return {
        "received": True,
        "message_order": chain.get("order", []),
        "message_types": types,
        "frames": chain.get("frames"),
        "bytes": chain.get("bytes"),
        "duration_ms": (chain["last_ms"] - chain["first_ms"])
        if chain.get("last_ms") is not None and chain.get("first_ms") is not None else None,
        "finished": "finish" in types,
        "error_received": "error" in types,
        "structure": chain.get("shapes", {}),
        "values_read": False,
    }


def evaluate_pivot2(evidence: Mapping[str, Any] | None, widget: Mapping[str, Any] | None,
                    widget_id: str | None) -> tuple[dict[str, Any], Mapping[str, Any] | None]:
    """Return (sanitized report section, attributed query JAQL for in-memory filter review)."""
    evidence = evidence or {}
    queries: Iterable[Mapping[str, Any]] = evidence.get("queries") or []
    responses: Mapping[str, Any] = evidence.get("responses") or {}
    section: dict[str, Any] = {
        "transport": {"protocol": "Socket.IO over WebSocket", "websocket_paths": evidence.get("websocket_paths", []),
                      "namespaces": evidence.get("namespaces", [])},
        "queries_observed": 0,
        "breakdown_query": None,
        "other_queries": [],
        "note": "Queries are the dashboard's own pivot2 messages, observed passively. Response values are not read; "
                "only message types, sizes, and type structure are reported.",
    }
    attributed: list[tuple[str, Mapping[str, Any]]] = []
    for query in queries:
        jaql = query.get("jaql") or {}
        level, reasons = attribute(jaql, widget, widget_id)
        section["queries_observed"] += 1
        entry = {"query_id": query.get("guid"), "t_ms": query.get("t_ms"), "namespace": query.get("namespace"),
                 "attribution": level, "attribution_reasons": reasons}
        if level == NOT_ATTRIBUTED:
            entry["item_count"] = len(jaql.get("metadata") or []) if isinstance(jaql.get("metadata"), list) else 0
            entry["response"] = {k: v for k, v in _response_summary(responses.get(query.get("guid"))).items()
                                 if k not in ("structure",)}
            section["other_queries"].append(entry)
            continue
        attributed.append((level, {**entry, "_jaql": jaql}))

    chosen = next((e for lvl, e in attributed if lvl in CONFIRMED), None) or (attributed[0][1] if attributed else None)
    jaql = None
    if chosen is not None:
        jaql = chosen.pop("_jaql")
        chosen["definition"] = describe_payload(jaql)
        chosen["identifier_usage"] = identifier_usage(jaql)
        chosen["response"] = _response_summary(responses.get(chosen["query_id"]))
        chosen["repeat_queries_with_same_attribution"] = sum(1 for lvl, _ in attributed) - 1
        section["breakdown_query"] = chosen
    for _, entry in attributed:
        entry.pop("_jaql", None)

    if chosen is not None and chosen["attribution"] in CONFIRMED:
        section["status"] = PIVOT2_CONFIRMED
    elif chosen is not None:
        section["status"] = PIVOT2_PROBABLE
    elif section["queries_observed"]:
        section["status"] = PIVOT2_NOT_ATTRIBUTED
    else:
        section["status"] = PIVOT2_NOT_OBSERVED
    return section, jaql


def filter_entries(jaql: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return business_filters.entries_from_payload(jaql, "breakdown_pivot2_query")
