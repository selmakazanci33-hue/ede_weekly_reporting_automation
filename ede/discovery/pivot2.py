"""Evaluation of passively observed Sisense pivot2 WebSocket queries.

A pivot2 widget does not use the REST JAQL endpoint: it emits a ``pivot``
Socket.IO message carrying its JAQL over the ``/gateway`` WebSocket (namespace
``/pivot2``) and receives ``headers``/``metadata``/``data``/``grand``/``finish``
chunks correlated by query id. Each observed query is attributed to the target
widget by widget reference or by matching its fields and aggregations against
the widget's dashboard definition. This works even for queries sent before the
definition was known. Only sanitized descriptions and response type structure
are reported; no response values are read.

A response is attributed to a query only through the query's own correlation id
(masked on both sides), never by timing or order. It is reported as attributed
only when the query is confirmed for the widget and no other observed query
shares the id; otherwise the response state says why it is not attributed.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from ede.discovery import business_filters
from ede.discovery.definitions import panel_jaqls
from ede.discovery.structure import _is_identifier, describe_payload, item_role
from ede.extraction import schema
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
RESPONSE_COMPLETE = "RESPONSE_ATTRIBUTED_COMPLETE"
RESPONSE_INCOMPLETE = "RESPONSE_ATTRIBUTED_INCOMPLETE"
RESPONSE_ERROR = "RESPONSE_ATTRIBUTED_ERROR"
RESPONSE_NOT_OBSERVED = "RESPONSE_NOT_OBSERVED"
RESPONSE_NO_CORRELATION_ID = "RESPONSE_NOT_CORRELATABLE_QUERY_HAS_NO_ID"
RESPONSE_SHARED_ID = "RESPONSE_AMBIGUOUS_SHARED_CORRELATION_ID"
RESPONSE_QUERY_NOT_CONFIRMED = "RESPONSE_AMBIGUOUS_QUERY_NOT_CONFIRMED"
ATTRIBUTED_RESPONSES = frozenset({RESPONSE_COMPLETE, RESPONSE_INCOMPLETE, RESPONSE_ERROR})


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
        "envelopes": chain.get("envelopes", {}),
        "correlation_formats": chain.get("correlation_formats", []),
        "binary_attachment_frames": chain.get("binary_attachment_frames", 0),
        "structure": chain.get("shapes", {}),
        "schema_profile": chain.get("profiles", {}),
        "schema_profile_messages_skipped": chain.get("profiles_skipped", 0),
        "schema_conformance": schema.conformance(chain.get("profiles"), chain.get("order", [])),
        "values_recorded": False,
    }


def response_attribution(query: Mapping[str, Any], level: str, chain: Mapping[str, Any] | None,
                         id_counts: Mapping[Any, int]) -> dict[str, Any]:
    """Response state for one query from correlation evidence only (never timing or order)."""
    guid = query.get("guid")
    types = (chain or {}).get("message_types", {})
    if guid is None:
        state = RESPONSE_NO_CORRELATION_ID
    elif id_counts.get(guid, 0) > 1:
        state = RESPONSE_SHARED_ID
    elif chain is None:
        state = RESPONSE_NOT_OBSERVED
    elif level not in CONFIRMED:
        state = RESPONSE_QUERY_NOT_CONFIRMED
    elif "error" in types:
        state = RESPONSE_ERROR
    elif "finish" in types:
        state = RESPONSE_COMPLETE
    else:
        state = RESPONSE_INCOMPLETE
    first, sent = (chain or {}).get("first_ms"), query.get("t_ms")
    return {
        "state": state,
        "query_observed": True,
        "response_envelope_observed": chain is not None,
        "response_attributed": state in ATTRIBUTED_RESPONSES,
        "headers_observed": "headers" in types,
        "data_structure_observed": "data" in (chain or {}).get("shapes", {}),
        "grand_total_structure_observed": "grand" in (chain or {}).get("shapes", {}),
        "completion_observed": "finish" in types,
        "unknown_message_types": types.get("unknown_type", 0),
        "response_before_query": first is not None and sent is not None and first < sent,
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
        "note": "Queries are the dashboard's own pivot2 messages, observed passively. Response values are not "
                "recorded; only message types, sizes, type structure and value-free schema counts are reported.",
    }
    queries = list(queries)
    id_counts: dict[Any, int] = {}
    for query in queries:
        if query.get("guid") is not None:
            id_counts[query["guid"]] = id_counts.get(query["guid"], 0) + 1
    attributed: list[tuple[str, dict[str, Any]]] = []
    for query in queries:
        jaql = query.get("jaql") or {}
        level, reasons = attribute(jaql, widget, widget_id)
        section["queries_observed"] += 1
        chain = responses.get(query.get("guid")) if query.get("guid") is not None else None
        entry = {"query_id": query.get("guid"), "t_ms": query.get("t_ms"), "namespace": query.get("namespace"),
                 "attribution": level, "attribution_reasons": reasons,
                 "response_attribution": response_attribution(query, level, chain, id_counts)}
        if level == NOT_ATTRIBUTED:
            entry["item_count"] = len(jaql.get("metadata") or []) if isinstance(jaql.get("metadata"), list) else 0
            entry["response"] = {k: v for k, v in _response_summary(chain).items()
                                 if k not in ("structure", "schema_profile", "schema_conformance")}
            section["other_queries"].append(entry)
            continue
        attributed.append((level, {**entry, "_jaql": jaql, "_chain": chain}))

    confirmed = [e for lvl, e in attributed if lvl in CONFIRMED]
    complete = [e for e in confirmed if e["response_attribution"]["state"] == RESPONSE_COMPLETE]
    if complete:
        chosen, reason = complete[-1], "latest confirmed query with a complete attributed response"
    elif confirmed:
        chosen, reason = confirmed[-1], "latest confirmed query (no complete attributed response)"
    elif attributed:
        chosen, reason = attributed[0][1], "first probable query (no confirmed query)"
    else:
        chosen, reason = None, None
    jaql = None
    if chosen is not None:
        jaql = chosen["_jaql"]
        definition = describe_payload(jaql)
        chosen["selected_because"] = reason
        chosen["definition"] = definition
        chosen["identifier_usage"] = identifier_usage(jaql)
        chosen["response"] = _response_summary(chosen["_chain"])
        chosen["extraction_readiness"] = extraction_readiness(jaql, chosen)
        chosen["repeat_queries_with_same_attribution"] = len(attributed) - 1
        chosen["additional_attributed_queries"] = [
            {"query_id": e["query_id"], "t_ms": e["t_ms"], "attribution": e["attribution"],
             "response_state": e["response_attribution"]["state"],
             "definition_identical_to_selected": describe_payload(e["_jaql"]) == definition}
            for _, e in attributed if e is not chosen]
        section["breakdown_query"] = chosen
    for _, entry in attributed:
        entry.pop("_jaql", None)
        entry.pop("_chain", None)
    query_ids = set(id_counts)
    section["response_envelopes"] = {
        "chains_observed": len(responses),
        "chains_without_matching_query": sum(1 for guid in responses if guid not in query_ids),
        "unknown_type_messages": sum(c.get("message_types", {}).get("unknown_type", 0) for c in responses.values()),
    }

    if chosen is not None and chosen["attribution"] in CONFIRMED:
        section["status"] = PIVOT2_CONFIRMED
    elif chosen is not None:
        section["status"] = PIVOT2_PROBABLE
    elif section["queries_observed"]:
        section["status"] = PIVOT2_NOT_ATTRIBUTED
    else:
        section["status"] = PIVOT2_NOT_OBSERVED
    return section, jaql


def extraction_readiness(jaql: Mapping[str, Any], chosen: Mapping[str, Any]) -> dict[str, Any]:
    """What an operator reviews before writing an approval record; extraction itself stays disabled."""
    from ede.extraction.approval import definition_fingerprint, filter_summary, year_filters

    filters = filter_summary(jaql)
    return {
        "extraction": "DISABLED_PENDING_APPROVAL",
        "eligible_for_approval": chosen["attribution"] == CONFIRMED_BY_WIDGET_ID
        and chosen["response_attribution"]["state"] == RESPONSE_COMPLETE
        and chosen["response"]["schema_conformance"]["status"] == schema.SCHEMA_SUPPORTED,
        "definition_fingerprint": definition_fingerprint(jaql),
        "plan_year_filters": [{"dim": f["dim"], "years": f["years"], "member_count": f["member_count"],
                               "turned_off": f["turned_off"], "exclusion": f["exclusion"]} for f in year_filters(jaql)],
        "filters_preserved": len(filters),
        "filters_turned_off": sum(1 for f in filters if f["turned_off"]),
    }


def filter_entries(jaql: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return business_filters.entries_from_payload(jaql, "breakdown_pivot2_query")
