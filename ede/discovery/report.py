"""Discovery report writers (JSON, offline HTML, console summary)."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Mapping

from ede.files import write_private_json, write_private_text
from ede.sanitize import assert_no_secret_keys
from ede.sisense.websocket_frames import validate_network_diagnostics

JSON_NAME = "ede_widget_discovery.json"
HTML_NAME = "ede_widget_discovery.html"


def write_reports(reports_dir: Path, report: Mapping[str, Any]) -> tuple[Path, Path]:
    traffic = report.get("traffic")
    validate_network_diagnostics(traffic.get("network") if isinstance(traffic, Mapping) else None)
    assert_no_secret_keys(report)
    directory = reports_dir / "discovery"
    json_path = write_private_json(directory / JSON_NAME, dict(report))
    html_path = write_private_text(directory / HTML_NAME, render_html(report))
    return json_path, html_path


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _pre(value: Any) -> str:
    return f"<pre>{_esc(json.dumps(value, indent=2, ensure_ascii=False))}</pre>"


def _field_rows(items: list[Mapping[str, Any]]) -> str:
    if not items:
        return "<p><em>none</em></p>"
    rows = []
    for item in items:
        jaql = item.get("jaql", {})
        rows.append(
            "<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in (
                item.get("index"), item.get("panel"), jaql.get("title"), jaql.get("dim"), jaql.get("datatype"),
                jaql.get("level"), jaql.get("agg"), jaql.get("formula"), item.get("disabled"),
                "yes" if jaql.get("identifier_field") else "",
            )) + f"<td>{_pre(jaql.get('filter')) if 'filter' in jaql else ''}"
            f"{_pre(jaql.get('context')) if 'context' in jaql else ''}</td></tr>"
        )
    header = "".join(f"<th>{h}</th>" for h in ("#", "Panel", "Title", "Dim", "Datatype", "Level", "Agg",
                                               "Formula", "Disabled", "Identifier", "Filter / Context"))
    return f"<table><tr>{header}</tr>{''.join(rows)}</table>"


def _widget_html(section: Mapping[str, Any]) -> str:
    parts = [f"<h2>{_esc(section.get('title'))}</h2>",
             f"<p>Status: <b>{_esc(section.get('status'))}</b> &middot; Widget id: {_esc(section.get('widget_id'))}"
             f" &middot; Queries: {_esc(section.get('query_count'))} &middot; HTTP: {_esc(section.get('http_statuses'))}"
             f"{' &middot; Response: ' + _esc(section.get('response_policy')) if section.get('response_policy') else ''}</p>"]
    for definition in section.get("definitions", []):
        body = definition.get("definition", {})
        parts.append(f"<h3>Definition {_esc(definition.get('definition_fingerprint'))}</h3>")
        parts.append(f"<p>Endpoint: <code>{_esc(definition.get('endpoint'))}</code> &middot; Datasource: "
                     f"{_esc(definition.get('datasource'))} &middot; Requests: {_esc(definition.get('request_count'))}"
                     f" &middot; Settings: {_esc(definition.get('request_settings'))}</p>")
        parts.append(f"<p>Datasource identity: {_esc(body.get('datasource'))} &middot; Query options: "
                     f"{_esc(body.get('query_options'))}</p>")
        for label in ("dimensions", "measures", "filters"):
            parts.append(f"<h4>{label.title()}</h4>{_field_rows(body.get(label, []))}")
    if "response_structure" in section:
        parts.append("<h3>Response structure (no values)</h3>" + _pre(section["response_structure"]))
    definition = section.get("dashboard_definition")
    if definition:
        parts.append(f"<h3>Dashboard definition metadata (type {_esc(definition.get('type'))}, subtype "
                     f"{_esc(definition.get('subtype'))})</h3><p>{_esc(definition.get('note'))}</p>")
        for panel in definition.get("panels", []):
            parts.append(f"<h4>Panel: {_esc(panel.get('name'))}</h4>{_field_rows(panel.get('items', []))}")
    return "\n".join(parts)


def _flags_html(review: Mapping[str, Any]) -> str:
    flags = review.get("flags") or []
    items = "".join(f"<li><b>{_esc(f['code'])}</b> [{_esc(f['source'])}] {_esc(f.get('dim'))}: {_esc(f['detail'])}</li>"
                    for f in flags) or "<li>none</li>"
    return f"<p>Status: <b>{_esc(review.get('status'))}</b></p><ul>{items}</ul>"


def render_html(report: Mapping[str, Any]) -> str:
    blockers = "".join(
        f"<li><b>{_esc(b['code'])}</b>{' (critical)' if b.get('critical') else ''}: {_esc(b['message'])}"
        f"{_pre(b['details']) if b.get('details') else ''}</li>"
        for b in report.get("blockers", [])
    ) or "<li>none</li>"
    others = "".join(
        f"<tr><td>{_esc(w['title'])}</td><td>{_esc(w['widget_id'])}</td><td>{_esc(w['query_count'])}</td>"
        f"<td>{_esc(w['http_statuses'])}</td></tr>" for w in report.get("other_widgets", [])
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>EDE widget discovery</title>
<style>
body{{font-family:-apple-system,Segoe UI,sans-serif;margin:24px;color:#1b1f24}}
table{{border-collapse:collapse;margin:8px 0;font-size:13px}}
td,th{{border:1px solid #c9d1d9;padding:4px 8px;vertical-align:top;text-align:left}}
th{{background:#f3f5f7}} pre{{margin:0;font-size:12px;white-space:pre-wrap}}
.status{{font-size:18px;font-weight:600}}
</style></head><body>
<h1>Georgia Access &mdash; EDE widget discovery</h1>
<p class="status">{_esc(report.get('status'))}</p>
<p>Generated (UTC): {_esc(report.get('generated_at_utc'))} &middot; Dashboard: {_esc(report.get('dashboard'))}</p>
<p>Source of truth: {_esc(report.get('source_of_truth'))}</p>
<h2>Blockers</h2><ul>{blockers}</ul>
<h2>Traffic and network diagnostics (sanitized)</h2>{_pre(report.get('traffic'))}
<h2>Pivot2 WebSocket transport (sanitized)</h2>{_pre(report.get('pivot2_transport'))}
<h2>Business filter review</h2>{_flags_html(report.get('business_filter_review', {}))}
{_pre(report.get('business_filter_review'))}
<h2>Dashboard filters (definition)</h2>{_pre(report.get('dashboard_filters'))}
<h2>Scrolling</h2>{_pre(report.get('scroll'))}
{_widget_html(report.get('breakdown_widget', {}))}
{_widget_html(report.get('ede_details_widget', {}))}
<h2>Other widgets observed</h2>
<table><tr><th>Title</th><th>Widget id</th><th>Queries</th><th>HTTP</th></tr>{others}</table>
<h2>Pending verification</h2><ul>{''.join(f'<li>{_esc(p)}</li>' for p in report.get('pending_verification', []))}</ul>
</body></html>
"""


def _field_line(item: Mapping[str, Any]) -> str:
    jaql = item.get("jaql", {})
    bits = [f"[{item.get('panel')}]", repr(jaql.get("title")), str(jaql.get("dim") or "")]
    for key in ("datatype", "level", "agg"):
        if jaql.get(key):
            bits.append(f"{key}={jaql[key]}")
    if jaql.get("formula"):
        bits.append(f"formula={jaql['formula']}")
    if item.get("disabled"):
        bits.append("DISABLED")
    if jaql.get("identifier_field"):
        bits.append("IDENTIFIER-FIELD")
    line = "      " + " ".join(b for b in bits if b)
    if "context" in jaql:
        line += "\n        context: " + json.dumps(jaql["context"], ensure_ascii=False)
    if "filter" in jaql:
        line += "\n        filter: " + json.dumps(jaql["filter"], ensure_ascii=False)
    return line


def _network_lines(traffic: Mapping[str, Any]) -> list[str]:
    network = traffic.get("network") or {}
    lines = [f"JAQL attribution: {traffic.get('jaql_attribution')}"]
    if traffic.get("unattributed_payload_top_level_keys"):
        lines.append(f"Unattributed JAQL payload keys: {traffic['unattributed_payload_top_level_keys']}")
    if not network:
        return lines
    lines.append(f"JAQL started/finished: {network.get('jaql_requests_started')}/"
                 f"{network.get('jaql_requests_finished_retained')}  first/last JAQL ms after listener: "
                 f"{network.get('first_jaql_ms_after_listener')}/{network.get('last_jaql_ms_after_listener')}  "
                 f"events ignored after stop: {network.get('events_ignored_after_stop')}")
    lines.append("Same-host request patterns (method pattern: requests, statuses, allow-listed):")
    for entry in network.get("same_host_request_patterns", [])[:25]:
        lines.append(f"  {entry['method']} {entry['pattern']}: {entry['requests']} {entry['statuses']}"
                     f"{' JAQL-ALLOWLISTED' if entry['jaql_allowlisted'] else ''}"
                     f"{' EXCLUDED-BY-ALLOWLIST' if entry['excluded_by_allowlist'] else ''}")
    for ws in network.get("websockets", []):
        lines.append(f"  WebSocket {ws['path']}: sent={ws['frames_sent']} received={ws['frames_received']} "
                     f"sent-frames-mentioning-targets={ws['sent_frames_mentioning_targets']} "
                     f"namespaces={ws.get('namespaces', {})}")
        if ws.get("categories"):
            lines.append(f"    Frame categories: {ws['categories']}")
        for namespace, counts in (ws.get("namespace_categories") or {}).items():
            lines.append(f"    Namespace {namespace}: {counts}")
    if "websocket_frames_after_stop" in network:
        lines.append(f"  WebSocket frames after stop (keep-alives expected): {network['websocket_frames_after_stop']}")
    return lines


def _pivot2_lines(pivot: Mapping[str, Any] | None) -> list[str]:
    if not pivot:
        return []
    lines = ["", f"Pivot2 WebSocket transport: {pivot.get('status')} ({pivot.get('queries_observed')} pivot2 "
                 f"quer{'y' if pivot.get('queries_observed') == 1 else 'ies'} observed; "
                 f"paths {pivot.get('transport', {}).get('websocket_paths')}, "
                 f"namespaces {pivot.get('transport', {}).get('namespaces')})"]
    query = pivot.get("breakdown_query")
    if query:
        definition = query.get("definition", {})
        lines.append(f"  Breakdown query {query.get('query_id')}: {query.get('attribution')} "
                     f"({'; '.join(query.get('attribution_reasons', []))}); sent at {query.get('t_ms')} ms")
        lines.append(f"    Datasource: {definition.get('datasource')}  Options: {definition.get('query_options')}  "
                     f"Top-level keys: {definition.get('top_level_keys')}")
        for label in ("dimensions", "measures", "filters"):
            items = definition.get(label, [])
            lines.append(f"    {label.title()} ({len(items)}):")
            lines.extend(_field_line(item) for item in items)
        for usage in query.get("identifier_usage", []):
            lines.append(f"    Identifier field {usage['dim']}: {usage['usage']} (agg {usage.get('agg')}, "
                         f"consumer-level output: {usage['consumer_level_output']})")
        response = query.get("response", {})
        attribution = query.get("response_attribution") or {}
        lines.append(f"    Response attribution: {attribution.get('state')} "
                     f"(headers={attribution.get('headers_observed')} "
                     f"data-structure={attribution.get('data_structure_observed')} "
                     f"grand-total-structure={attribution.get('grand_total_structure_observed')} "
                     f"completion={attribution.get('completion_observed')} "
                     f"unknown-types={attribution.get('unknown_message_types')})")
        lines.append(f"    Response: received={response.get('received')} order={response.get('message_order')} "
                     f"counts={response.get('message_types')} frames={response.get('frames')} "
                     f"bytes={response.get('bytes')} finished={response.get('finished')} "
                     f"error={response.get('error_received')} envelopes={response.get('envelopes')} "
                     f"correlation-formats={response.get('correlation_formats')} (values not recorded)")
        conformance = response.get("schema_conformance") or {}
        if conformance:
            lines.append(f"    Response schema: {conformance.get('status')} issues={conformance.get('issues')} "
                         f"observations={conformance.get('observations')} "
                         f"rejected-cell-formats={conformance.get('rejected_cell_formats')} "
                         f"truncation-check={conformance.get('truncation_check')} "
                         f"row-totals-source={conformance.get('row_totals_source_reported')} "
                         f"column-totals-source={conformance.get('column_totals_source_reported')}")
            for kind, profile in (response.get("schema_profile") or {}).items():
                lines.append(f"      Schema profile {kind}: {profile}")
        readiness = query.get("extraction_readiness") or {}
        if readiness:
            lines.append(f"    Extraction: {readiness.get('extraction')} "
                         f"(eligible for approval: {readiness.get('eligible_for_approval')})")
            lines.append(f"      Approval fingerprint: {readiness.get('definition_fingerprint')}")
            lines.append(f"      Plan-year filters: {readiness.get('plan_year_filters')}; filters preserved: "
                         f"{readiness.get('filters_preserved')} ({readiness.get('filters_turned_off')} turned off)")
        if query.get("selected_because"):
            lines.append(f"    Selected: {query['selected_because']}")
        for extra in query.get("additional_attributed_queries", []):
            lines.append(f"    Also attributed: {extra['query_id']} {extra['attribution']} {extra['response_state']} "
                         f"(definition identical: {extra['definition_identical_to_selected']})")
    envelopes = pivot.get("response_envelopes")
    if envelopes:
        lines.append(f"  Response chains: {envelopes.get('chains_observed')} observed, "
                     f"{envelopes.get('chains_without_matching_query')} without a matching query, "
                     f"{envelopes.get('unknown_type_messages')} unknown-type messages")
    for other in pivot.get("other_queries", []):
        lines.append(f"  Other pivot2 query {other.get('query_id')}: {other.get('attribution')}, "
                     f"{other.get('item_count')} items, response {other.get('response', {}).get('message_order')}")
    return lines


def _definition_lines(definition: Mapping[str, Any] | None) -> list[str]:
    if not definition:
        return []
    lines = [f"  Dashboard definition: type={definition.get('type')} subtype={definition.get('subtype')} "
             f"datasource={definition.get('datasource')}"]
    for panel in definition.get("panels", []):
        lines.append(f"    Panel {panel.get('name')} ({len(panel.get('items', []))}):")
        lines.extend("  " + _field_line({**item, "panel": panel.get("name")}) for item in panel.get("items", []))
    return lines


def _container_line(item: Mapping[str, Any]) -> str:
    axes = "+".join(axis for axis in ("x", "y") if item.get(axis)) or "-"
    classes = ".".join(item.get("classes") or [])
    return (f"    {item.get('key')} <{item.get('tag')}{'.' + classes if classes else ''}> axes={axes} "
            f"visible={item.get('client_width')}x{item.get('client_height')} "
            f"content={item.get('scroll_width')}x{item.get('scroll_height')} "
            f"at left={item.get('scroll_left')} top={item.get('scroll_top')}")


def _widget_scroll_lines(widget_scroll: Mapping[str, Any] | None) -> list[str]:
    if not widget_scroll:
        return []
    rejected = widget_scroll.get("candidates_rejected_as_excluded") or 0
    rejected_note = f"; {rejected} candidate element(s) rejected because they contain EDE Details" if rejected else ""
    if not widget_scroll.get("widget_found"):
        return [f"Breakdown widget scrolling: not performed ({widget_scroll.get('reason')}{rejected_note})"]
    lines = [f"Breakdown widget scrolling (located by {widget_scroll.get('widget_located_by')}{rejected_note}): "
             f"horizontal effect {widget_scroll.get('horizontal_scroll_effect')}, nested vertical effect "
             f"{widget_scroll.get('nested_vertical_scroll_effect')}, requests during widget scroll "
             f"{widget_scroll.get('requests_during_widget_scroll')}"]
    lines.append("  Scroll containers inside the widget:")
    lines.extend(_container_line(item) for item in widget_scroll.get("widget_scroll_containers", [])[:10])
    for sweep in widget_scroll.get("sweeps", []):
        lines.append(f"  {sweep['axis'].title()} sweep {sweep['container']}: {sweep['stop_reason']} after "
                     f"{sweep['steps']} step(s) ({sweep['steps_moved']} moved, mode {sweep['mode']}), position "
                     f"{sweep['final_position']}/{sweep['max_position']}, {sweep['seconds']} sec -> "
                     f"{sweep['effect']} {sweep['requests_during_sweep']}")
    for stage, probe in (widget_scroll.get("pivot_dom_probe") or {}).items():
        if isinstance(probe, Mapping) and probe.get("found"):
            lines.append(f"  Pivot DOM structure {stage}: elements={probe.get('elements')} "
                         f"text-leaf-elements={probe.get('text_leaf_elements')} tables={probe.get('tables')} "
                         f"roles={[r['name'] for r in probe.get('roles', [])]} "
                         f"top-classes={[c['name'] for c in probe.get('classes', [])[:6]]} "
                         f"numeric-attributes={probe.get('numeric_attributes')}")
    lines.append(f"  Largest page-level scroll containers ({len(widget_scroll.get('page_scroll_containers', []))}):")
    lines.extend(_container_line(item) for item in widget_scroll.get("page_scroll_containers", [])[:5])
    return lines


def summary_lines(report: Mapping[str, Any]) -> list[str]:
    lines = [f"Discovery status: {report.get('status')}",
             f"Dashboard: {report.get('dashboard', {}).get('id')} ({report.get('dashboard', {}).get('title')})",
             f"JAQL requests observed: {report.get('traffic', {}).get('jaql_requests_observed')}"]
    lines.extend(_network_lines(report.get("traffic", {})))
    scroll = report.get("scroll") or {}
    if scroll:
        lines.append(f"Scrolling: {scroll.get('stop_reason')} after {scroll.get('steps')} step(s) in "
                     f"{scroll.get('elapsed_seconds')} sec (mode {scroll.get('scroll_mode')}); timeline "
                     f"{scroll.get('observation_timeline')}")
        lines.extend(_widget_scroll_lines(scroll.get("widget_scroll")))
    for key in ("breakdown_widget", "ede_details_widget"):
        section = report.get(key, {})
        lines.append("")
        lines.append(f"{section.get('title')}: {section.get('status')} (widget id {section.get('widget_id')})")
        for definition in section.get("definitions", []):
            body = definition.get("definition", {})
            lines.append(f"  Definition {definition.get('definition_fingerprint')}")
            lines.append(f"    Endpoint: {definition.get('endpoint')}  Datasource: {definition.get('datasource')}")
            lines.append(f"    Request settings: {definition.get('request_settings')}")
            for label in ("dimensions", "measures", "filters"):
                items = body.get(label, [])
                lines.append(f"    {label.title()} ({len(items)}):")
                lines.extend(_field_line(item) for item in items)
        shape = section.get("response_structure")
        if shape:
            lines.append(f"  Response: layout={shape['values_layout']} rows={shape['row_count']} "
                         f"columns={shape['column_count']} headers={shape['headers']} "
                         f"possibly_truncated={shape['possibly_truncated']}")
        if section.get("response_policy") == "NOT_READ":
            lines.append("  Response: NOT READ (consumer-level widget)")
        lines.extend(_definition_lines(section.get("dashboard_definition")))
    lines.extend(_pivot2_lines(report.get("pivot2_transport")))
    review = report.get("business_filter_review") or {}
    if review:
        lines.append("")
        lines.append(f"Business filter review: {review.get('status')}")
        for flag in review.get("flags", []):
            lines.append(f"  - {flag['code']} [{flag['source']}] {flag.get('dim')}: {flag['detail']}")
        for diff in review.get("breakdown_vs_ede_details", []):
            lines.append(f"  - {diff['code']}: {diff['dim']} {diff.get('fields') or diff.get('present_in')}")
        for source, years in (review.get("observed_plan_years") or {}).items():
            lines.append(f"  Plan years in {source}: {years}")
        for entry in review.get("breakdown_dashboard_filter_inheritance", []):
            lines.append(f"  Dashboard filter {entry['dim']} -> Breakdown: {entry['status']}")
    blockers = report.get("blockers", [])
    lines.append("")
    lines.append("Blockers: none" if not blockers else "Blockers:")
    for blocker in blockers:
        lines.append(f"  - {blocker['code']}{' (critical)' if blocker['critical'] else ''}: {blocker['message']}")
    return lines
