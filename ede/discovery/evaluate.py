"""Evaluation of the dashboard's observed query traffic.

Works on ``ObservedQuery`` records (built from Playwright requests in the main
flow, or from synthetic fixtures in tests). Only the Breakdown widget's
response body is ever read, and only when exactly one successful definition
was observed and it has no identifier dimensions. EDE Details response
bodies are never read.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urlsplit

from ede.config import BREAKDOWN_WIDGET_TITLE, EDE_DETAILS_WIDGET_TITLE, BusinessRules
from ede.discovery import business_filters
from ede.discovery.definitions import (
    dashboard_filter_inheritance,
    dashboard_filter_jaqls,
    definition_index,
    describe_dashboard_filters,
    describe_definition_widget,
    panel_jaqls,
)
from ede.discovery.pivot2 import PIVOT2_CONFIRMED, evaluate_pivot2
from ede.discovery.response_shape import describe_response
from ede.discovery.structure import describe_payload, identifier_dimensions, identifier_filters_with_values
from ede.sisense.endpoints import parse_jaql_endpoint
from ede.sisense.fingerprint import definition_fingerprint, request_settings, split_reference

COMPLETE = "DISCOVERY_COMPLETE_PENDING_REVIEW"
PARTIAL = "DISCOVERY_PARTIAL"
BLOCKED = "DISCOVERY_BLOCKED"

CRITICAL_BLOCKERS = frozenset({
    "NO_DASHBOARD_QUERY_TRAFFIC",
    "BREAKDOWN_WIDGET_NOT_OBSERVED",
    "BREAKDOWN_NOT_SUCCESSFUL",
    "BREAKDOWN_RESPONSE_UNAVAILABLE",
    "BREAKDOWN_RESPONSE_UNPARSEABLE",
    "BREAKDOWN_RESPONSE_ERROR",
    "MULTIPLE_BREAKDOWN_DEFINITIONS",
    "BREAKDOWN_PAYLOAD_CONTAINS_IDENTIFIER_VALUES",
    "BREAKDOWN_HAS_IDENTIFIER_DIMENSION",
    "DUPLICATE_TARGET_TITLE",
    "WRONG_DASHBOARD",
})

_BARE_ID = re.compile(r"^[0-9A-Fa-f]{24}$")
_DASHES = re.compile(r"[\u2010-\u2015\u2212]")
_SPACES = re.compile(r"\s+")


def widget_reference(value: Any) -> tuple[str, str] | None:
    """``"<id>;<title>"`` or a bare 24-hex widget id -> (id, title)."""
    reference = split_reference(value)
    if reference is not None:
        return reference
    if isinstance(value, str) and _BARE_ID.match(value.strip()):
        return value.strip(), ""
    return None


def attribution_reason(payload: Mapping[str, Any] | None) -> str:
    if payload is None:
        return "request_body_missing_or_not_json"
    if "widget" not in payload:
        return "payload_has_no_widget_field"
    if widget_reference(payload.get("widget")) is None:
        return "widget_field_not_recognized"
    return "attributed"


def normalize_label(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value)
    text = _DASHES.sub("-", text)
    return _SPACES.sub(" ", text).strip().casefold()


@dataclass
class ObservedQuery:
    sequence: int
    url: str
    status: int | None
    payload: Mapping[str, Any] | None
    raw_body: str | None
    header_names: list[str] = field(default_factory=list)
    read_response_text: Callable[[], str] | None = None

    def endpoint_path(self, host: str) -> str | None:
        endpoint = parse_jaql_endpoint(self.url, host)
        return endpoint.path if endpoint else None

    def datasource_path(self, host: str) -> str | None:
        endpoint = parse_jaql_endpoint(self.url, host)
        return endpoint.datasource if endpoint else None

    @property
    def widget(self) -> tuple[str, str] | None:
        return widget_reference(self.payload.get("widget")) if self.payload else None

    @property
    def dashboard(self) -> tuple[str, str] | None:
        return split_reference(self.payload.get("dashboard")) if self.payload else None


@dataclass
class Blocker:
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def critical(self) -> bool:
        return self.code in CRITICAL_BLOCKERS

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "critical": self.critical, "message": self.message, "details": self.details}


@dataclass
class DiscoveryResult:
    report: dict[str, Any]
    breakdown_query: ObservedQuery | None = None
    breakdown_body: dict[str, Any] | None = None
    breakdown_fingerprint: str | None = None

    @property
    def status(self) -> str:
        return self.report["status"]


def payload_from_text(text: str | None) -> Mapping[str, Any] | None:
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, Mapping) else None


def widget_titles_from_definitions(bodies: Iterable[Any]) -> tuple[str | None, dict[str, dict[str, Any]]]:
    """Dashboard title and widget id -> {title, type, subtype} from dashboard-definition responses (in memory)."""
    index = definition_index(bodies)
    widgets = {
        ident: {key: widget.get(key) if isinstance(widget.get(key), str) else None for key in ("title", "type", "subtype")}
        for ident, widget in index.widgets.items()
    }
    return index.dashboard_title, widgets


def _statuses(queries: list[ObservedQuery]) -> dict[str, int]:
    return dict(sorted(Counter(str(q.status) for q in queries).items()))


def _definitions(queries: list[ObservedQuery]) -> dict[str, list[ObservedQuery]]:
    groups: dict[str, list[ObservedQuery]] = {}
    for query in queries:
        if query.payload is not None:
            groups.setdefault(definition_fingerprint(query.payload), []).append(query)
    return groups


def _widget_summary(widget_id: str, title: str | None, queries: list[ObservedQuery], host: str) -> dict[str, Any]:
    return {
        "widget_id": widget_id,
        "title": title,
        "query_count": len(queries),
        "http_statuses": _statuses(queries),
        "endpoints": sorted({q.endpoint_path(host) or "unknown" for q in queries}),
    }


def evaluate_discovery(
    queries: list[ObservedQuery],
    *,
    host: str,
    dashboard_id: str,
    dashboard_url: str,
    definition_bodies: Iterable[Any] = (),
    unrecognized_query_paths: Iterable[str] = (),
    websocket_paths: Iterable[str] = (),
    scroll: Mapping[str, Any] | None = None,
    traffic_diagnostics: Mapping[str, Any] | None = None,
    business_rules: BusinessRules | None = None,
    pivot2_evidence: Mapping[str, Any] | None = None,
    breakdown_title: str = BREAKDOWN_WIDGET_TITLE,
    details_title: str = EDE_DETAILS_WIDGET_TITLE,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> DiscoveryResult:
    blockers: list[Blocker] = []
    unrecognized = sorted(set(unrecognized_query_paths))
    websockets = sorted(set(websocket_paths))
    definition_bodies = list(definition_bodies)
    index = definition_index(definition_bodies)
    dashboard_title, definition_widgets = widget_titles_from_definitions(definition_bodies)
    attribution: Counter[str] = Counter()
    unattributed_keys: set[str] = set()

    by_widget: dict[str, list[ObservedQuery]] = {}
    titles: dict[str, str | None] = {}
    unattributed = 0
    other_dashboards: set[str] = set()
    for query in queries:
        widget = query.widget
        if widget is None:
            unattributed += 1
            attribution[attribution_reason(query.payload)] += 1
            if query.payload is not None:
                unattributed_keys.update(str(key) for key in query.payload.keys())
            continue
        dashboard = query.dashboard
        if dashboard is not None:
            if dashboard[0] != dashboard_id:
                other_dashboards.add(dashboard[0])
                attribution["other_dashboard"] += 1
                continue
            dashboard_title = dashboard_title or dashboard[1]
        attribution["attributed"] += 1
        by_widget.setdefault(widget[0], []).append(query)
        titles[widget[0]] = widget[1] or titles.get(widget[0])
    for widget_id, info in definition_widgets.items():
        if not titles.get(widget_id) and info.get("title"):
            titles[widget_id] = info["title"]

    def matches(target: str) -> list[str]:
        wanted = normalize_label(target)
        return [wid for wid in by_widget
                if wanted in (normalize_label(titles.get(wid)),
                              normalize_label(definition_widgets.get(wid, {}).get("title")))]

    def defined_ids(target: str) -> list[str]:
        wanted = normalize_label(target)
        return [wid for wid, info in definition_widgets.items() if normalize_label(info.get("title")) == wanted]

    def defined_only(target: str) -> list[str]:
        wanted = normalize_label(target)
        return [wid for wid, info in definition_widgets.items()
                if normalize_label(info.get("title")) == wanted and wid not in by_widget]

    hints = {
        "unrecognized_query_endpoints": unrecognized,
        "websocket_paths": websockets,
        "observed_widget_titles": sorted({t for t in titles.values() if t}),
    }

    if not queries:
        blockers.append(Blocker("NO_DASHBOARD_QUERY_TRAFFIC",
                                "No JAQL requests matching /api/datasources/<datasource>/jaql were observed.", hints))
    if other_dashboards and not by_widget:
        blockers.append(Blocker("WRONG_DASHBOARD", "Observed JAQL requests belong to a different dashboard id.",
                                {"observed_dashboard_ids": sorted(other_dashboards)}))

    breakdown_ids = matches(breakdown_title)
    details_ids = matches(details_title)
    for target, ids in ((breakdown_title, breakdown_ids), (details_title, details_ids)):
        if len(ids) > 1:
            blockers.append(Blocker("DUPLICATE_TARGET_TITLE",
                                    f"More than one widget is titled {target!r}; the widget id must be confirmed.",
                                    {"widget_ids": ids}))

    breakdown_section: dict[str, Any] = {"title": breakdown_title, "status": "NOT_OBSERVED"}
    result = DiscoveryResult(report={})
    breakdown_defined = defined_ids(breakdown_title)
    pivot_widget_id = breakdown_ids[0] if len(breakdown_ids) == 1 else (
        breakdown_defined[0] if len(breakdown_defined) == 1 else None)
    pivot_section, pivot_jaql = evaluate_pivot2(pivot2_evidence, index.widgets.get(pivot_widget_id or ""),
                                                pivot_widget_id)
    if len(breakdown_ids) == 1:
        breakdown_section = _evaluate_breakdown(breakdown_ids[0], by_widget[breakdown_ids[0]], host,
                                                breakdown_title, blockers, result)
        breakdown_section["widget_type"] = definition_widgets.get(breakdown_ids[0], {}).get("type")
        breakdown_section["widget_subtype"] = definition_widgets.get(breakdown_ids[0], {}).get("subtype")
    elif not breakdown_ids and pivot_section["status"] == PIVOT2_CONFIRMED:
        pivot_query = pivot_section["breakdown_query"]
        breakdown_section.update({
            "status": "OBSERVED_VIA_PIVOT2_WEBSOCKET_PENDING_REVIEW",
            "widget_id": pivot_widget_id,
            "transport": "pivot2_websocket",
            "query_attribution": pivot_query["attribution"],
            "response_policy": "NOT_READ (pivot2 response values are not read during discovery)",
        })
        blockers.append(Blocker(
            "BREAKDOWN_TRANSPORT_PIVOT2_WEBSOCKET",
            "The Breakdown widget's own query was observed on the Sisense pivot2 WebSocket, not the REST JAQL "
            "endpoint, so the REST extraction path does not apply as built. Review the captured definition and "
            "response structure, then approve an extraction method.",
            {"query_id": pivot_query["query_id"], "attribution": pivot_query["attribution"],
             "response_state": pivot_query["response_attribution"]["state"],
             "response_message_order": pivot_query["response"].get("message_order"),
             "response_finished": pivot_query["response"].get("finished")},
        ))
    elif not breakdown_ids and (queries or defined_ids(breakdown_title)):
        in_definition = defined_only(breakdown_title)
        blockers.append(Blocker(
            "BREAKDOWN_WIDGET_NOT_OBSERVED",
            f"No observed JAQL request was attributed to a widget titled {breakdown_title!r}."
            + (" The widget is present in the dashboard definition but issued no JAQL request on the "
               "allow-listed endpoint (it may use another query channel or did not load)." if in_definition else ""),
            {**hints, "widget_ids_in_dashboard_definition": in_definition,
             "widget_types_in_dashboard_definition": {wid: definition_widgets[wid].get("type") for wid in in_definition},
             "jaql_attribution": dict(attribution),
             "pivot2_status": pivot_section["status"],
             "pivot2_queries_observed": pivot_section["queries_observed"]},
        ))

    details_section: dict[str, Any] = {"title": details_title, "status": "NOT_OBSERVED", "response_policy": "NOT_READ"}
    if len(details_ids) == 1:
        details_section = _evaluate_details(details_ids[0], by_widget[details_ids[0]], host, details_title)
        details_section["widget_type"] = definition_widgets.get(details_ids[0], {}).get("type")
    elif not details_ids and queries:
        blockers.append(Blocker("EDE_DETAILS_NOT_OBSERVED",
                                f"No observed JAQL request was attributed to a widget titled {details_title!r}.",
                                {"widget_ids_in_dashboard_definition": defined_only(details_title)}))

    breakdown_definition_widget = index.widgets.get(breakdown_ids[0] if len(breakdown_ids) == 1 else
                                                    (breakdown_defined[0] if len(breakdown_defined) == 1 else ""))
    if breakdown_definition_widget is not None:
        breakdown_section["dashboard_definition"] = describe_definition_widget(breakdown_definition_widget)
    details_defined = defined_ids(details_title)
    details_definition_widget = index.widgets.get(details_ids[0] if len(details_ids) == 1 else
                                                  (details_defined[0] if len(details_defined) == 1 else ""))
    if details_definition_widget is not None:
        details_section["dashboard_definition"] = describe_definition_widget(details_definition_widget)
    details_payload = None
    if len(details_ids) == 1:
        details_payloads = [q.payload for q in by_widget[details_ids[0]] if q.payload is not None and q.status == 200]
        details_payload = details_payloads[-1] if details_payloads else None
    filter_review = business_filters.review(
        breakdown_payload=result.breakdown_query.payload if result.breakdown_query else None,
        breakdown_definition=breakdown_definition_widget,
        details_payload=details_payload,
        dashboard_filters=dashboard_filter_jaqls(index.dashboard_filters),
        breakdown_definition_jaqls=panel_jaqls(breakdown_definition_widget) if breakdown_definition_widget else [],
        rules=business_rules or BusinessRules(),
        breakdown_pivot2_query=pivot_jaql if pivot_section["status"] == PIVOT2_CONFIRMED else None,
    )
    filter_review["breakdown_dashboard_filter_inheritance"] = dashboard_filter_inheritance(
        breakdown_definition_widget, index.dashboard_filters)

    target_ids = set(breakdown_ids) | set(details_ids)
    other_widgets = [_widget_summary(wid, titles.get(wid), qs, host)
                     for wid, qs in sorted(by_widget.items(), key=lambda kv: kv[1][0].sequence)
                     if wid not in target_ids]
    endpoints = Counter((q.endpoint_path(host) or "unknown", q.datasource_path(host)) for q in queries)

    if any(b.critical for b in blockers):
        status = BLOCKED
    elif blockers:
        status = PARTIAL
    else:
        status = COMPLETE

    result.report = {
        "report_type": "ede_widget_discovery",
        "status": status,
        "generated_at_utc": now().isoformat(timespec="seconds"),
        "source_of_truth": "Sisense dashboard network traffic observed in the authenticated browser session",
        "dashboard": {"id": dashboard_id, "title": dashboard_title, "url_path": _url_path(dashboard_url)},
        "traffic": {
            "jaql_requests_observed": len(queries),
            "unattributed_jaql_requests": unattributed,
            "requests_for_other_dashboards": sum(1 for q in queries if q.dashboard and q.dashboard[0] != dashboard_id),
            "endpoints": [{"path": path, "datasource": ds, "requests": count}
                          for (path, ds), count in sorted(endpoints.items())],
            "unrecognized_query_endpoints": unrecognized,
            "websocket_paths": websockets,
            "dashboard_definition_widgets": len(definition_widgets),
            "dashboard_definition_responses": len(definition_bodies),
            "jaql_attribution": dict(sorted(attribution.items())),
            "unattributed_payload_top_level_keys": sorted(unattributed_keys),
            "network": dict(traffic_diagnostics or {}),
        },
        "dashboard_filters": describe_dashboard_filters(index.dashboard_filters),
        "scroll": dict(scroll or {}),
        "breakdown_widget": breakdown_section,
        "ede_details_widget": details_section,
        "other_widgets": other_widgets,
        "business_filter_review": filter_review,
        "pivot2_transport": pivot_section,
        "blockers": [b.as_dict() for b in blockers],
        "pending_verification": [
            "Reviewer must confirm the Breakdown widget definition, measure, and filter scope before the parser "
            "is implemented and before EDE_BREAKDOWN_APPROVED_FINGERPRINT is set.",
            "coverage_year and hios_issuer_id are only populated if they are dimensions of the Breakdown widget.",
            "The EDE Details HIOS ID is not assumed to identify the enrollment issuer.",
        ],
    }
    return result


def _url_path(url: str) -> str:
    return urlsplit(url).path


def _evaluate_breakdown(widget_id: str, queries: list[ObservedQuery], host: str, title: str,
                        blockers: list[Blocker], result: DiscoveryResult) -> dict[str, Any]:
    section: dict[str, Any] = {
        "title": title,
        "widget_id": widget_id,
        "status": "OBSERVED",
        "query_count": len(queries),
        "http_statuses": _statuses(queries),
    }
    successful = [q for q in queries if q.status == 200 and q.payload is not None]
    if not successful:
        section["status"] = "NOT_SUCCESSFUL"
        blockers.append(Blocker("BREAKDOWN_NOT_SUCCESSFUL", "No Breakdown widget request returned HTTP 200.",
                                {"http_statuses": section["http_statuses"]}))
        return section

    groups = _definitions(successful)
    section["definitions"] = [
        {"definition_fingerprint": fp, "request_count": len(qs), "endpoint": qs[-1].endpoint_path(host),
         "datasource": qs[-1].datasource_path(host), "request_settings": request_settings(qs[-1].payload),
         "request_header_names": qs[-1].header_names, "definition": describe_payload(qs[-1].payload)}
        for fp, qs in groups.items()
    ]
    if len(groups) > 1:
        section["status"] = "MULTIPLE_DEFINITIONS"
        blockers.append(Blocker(
            "MULTIPLE_BREAKDOWN_DEFINITIONS",
            "The Breakdown widget issued more than one distinct successful query definition (e.g. a filter changed "
            "during observation, or the widget issues separate data/total queries). Review the definitions; "
            "nothing was saved.",
            {"fingerprints": list(groups)},
        ))
        return section

    fingerprint, group = next(iter(groups.items()))
    query = group[-1]
    payload = query.payload
    section["definition_fingerprint"] = fingerprint

    leaked = identifier_filters_with_values(payload)
    if leaked:
        section["status"] = "IDENTIFIER_FILTER_VALUES"
        blockers.append(Blocker("BREAKDOWN_PAYLOAD_CONTAINS_IDENTIFIER_VALUES",
                                "The Breakdown payload filters identifier fields with explicit values; it will not "
                                "be saved.", {"fields": leaked}))
        return section
    identifier_dims = identifier_dimensions(payload)
    if identifier_dims:
        section["status"] = "IDENTIFIER_DIMENSION"
        blockers.append(Blocker("BREAKDOWN_HAS_IDENTIFIER_DIMENSION",
                                "The Breakdown widget groups by an identifier field, so its response is consumer-level; "
                                "the response was not read.", {"fields": identifier_dims}))
        return section

    if query.read_response_text is None:
        section["status"] = "RESPONSE_UNAVAILABLE"
        blockers.append(Blocker("BREAKDOWN_RESPONSE_UNAVAILABLE", "The Breakdown response body is not available."))
        return section
    try:
        text = query.read_response_text()
    except Exception as exc:
        section["status"] = "RESPONSE_UNAVAILABLE"
        blockers.append(Blocker("BREAKDOWN_RESPONSE_UNAVAILABLE",
                                f"The Breakdown response body could not be read ({type(exc).__name__})."))
        return section
    try:
        body = json.loads(text)
        if not isinstance(body, dict):
            raise ValueError("not an object")
    except (ValueError, TypeError):
        section["status"] = "RESPONSE_UNPARSEABLE"
        blockers.append(Blocker("BREAKDOWN_RESPONSE_UNPARSEABLE", "The Breakdown response is not a JSON object."))
        return section

    section["response_structure"] = describe_response(body, request_settings(payload).get("count"))
    if body.get("error"):
        section["status"] = "RESPONSE_ERROR"
        blockers.append(Blocker("BREAKDOWN_RESPONSE_ERROR", "The Breakdown response reports an error."))
        return section

    section["status"] = "OBSERVED_PENDING_REVIEW"
    result.breakdown_query = query
    result.breakdown_body = body
    result.breakdown_fingerprint = fingerprint
    return section


def _evaluate_details(widget_id: str, queries: list[ObservedQuery], host: str, title: str) -> dict[str, Any]:
    groups = _definitions([q for q in queries if q.payload is not None])
    return {
        "title": title,
        "widget_id": widget_id,
        "status": "OBSERVED" if any(q.status == 200 for q in queries) else "NOT_SUCCESSFUL",
        "query_count": len(queries),
        "http_statuses": _statuses(queries),
        "response_policy": "NOT_READ",
        "response_policy_reason": "EDE Details is consumer-level; response bodies are never read or persisted.",
        "definitions": [
            {"definition_fingerprint": fp, "request_count": len(qs), "endpoint": qs[-1].endpoint_path(host),
             "datasource": qs[-1].datasource_path(host), "request_settings": request_settings(qs[-1].payload),
             "definition": describe_payload(qs[-1].payload)}
            for fp, qs in groups.items()
        ],
        "issuer_identity_note": "Any HIOS ID dimension here describes EDE Details rows; it is not assumed to be the "
                                "enrollment issuer of the Breakdown widget.",
    }
