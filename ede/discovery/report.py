"""Discovery report writers (JSON, offline HTML, console summary)."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Mapping

from ede.files import write_private_json, write_private_text
from ede.sanitize import assert_no_secret_keys

JSON_NAME = "ede_widget_discovery.json"
HTML_NAME = "ede_widget_discovery.html"


def write_reports(reports_dir: Path, report: Mapping[str, Any]) -> tuple[Path, Path]:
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
    return "\n".join(parts)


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
<h2>Traffic</h2>{_pre(report.get('traffic'))}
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


def summary_lines(report: Mapping[str, Any]) -> list[str]:
    lines = [f"Discovery status: {report.get('status')}",
             f"Dashboard: {report.get('dashboard', {}).get('id')} ({report.get('dashboard', {}).get('title')})",
             f"JAQL requests observed: {report.get('traffic', {}).get('jaql_requests_observed')}"]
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
    blockers = report.get("blockers", [])
    lines.append("")
    lines.append("Blockers: none" if not blockers else "Blockers:")
    for blocker in blockers:
        lines.append(f"  - {blocker['code']}{' (critical)' if blocker['critical'] else ''}: {blocker['message']}")
    return lines
