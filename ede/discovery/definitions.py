"""Read-only use of dashboard-definition responses the dashboard itself requested.

Sisense dashboard metadata (``/api[/v1]/dashboards/<id>[/widgets]``) carries each
widget's id, title, type, datasource, and panel items (dimensions, values,
filters) plus dashboard-level filters. It is parsed in memory and described
with the same redaction rules as JAQL payloads. No request is sent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from ede.discovery.structure import describe_jaql


@dataclass
class DefinitionIndex:
    dashboard_title: str | None = None
    widgets: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    dashboard_filters: list[Mapping[str, Any]] = field(default_factory=list)


def _widget_id(widget: Mapping[str, Any]) -> str | None:
    ident = widget.get("oid") or widget.get("_id") or widget.get("id")
    return ident if isinstance(ident, str) else None


def definition_index(bodies: Iterable[Any]) -> DefinitionIndex:
    index = DefinitionIndex()
    for body in bodies:
        items: list[Any] = []
        if isinstance(body, list):
            items = body
        elif isinstance(body, Mapping):
            if isinstance(body.get("title"), str):
                index.dashboard_title = body["title"]
            if isinstance(body.get("widgets"), list):
                items = body["widgets"]
            if isinstance(body.get("filters"), list):
                index.dashboard_filters = [f for f in body["filters"] if isinstance(f, Mapping)]
        for widget in items:
            if isinstance(widget, Mapping) and _widget_id(widget):
                index.widgets[_widget_id(widget)] = widget
    return index


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def widget_panels(widget: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    metadata = widget.get("metadata")
    panels = metadata.get("panels") if isinstance(metadata, Mapping) else None
    return [p for p in panels if isinstance(p, Mapping)] if isinstance(panels, list) else []


def panel_jaqls(widget: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any], bool]]:
    """(panel name, jaql, disabled) for every panel item of a widget definition."""
    out = []
    for panel in widget_panels(widget):
        name = _text(panel.get("name")) or "unknown"
        for item in panel.get("items", []) if isinstance(panel.get("items"), list) else []:
            if isinstance(item, Mapping) and isinstance(item.get("jaql"), Mapping):
                out.append((name, item["jaql"], item.get("disabled") is True))
    return out


def dashboard_filter_jaqls(filters: Iterable[Mapping[str, Any]]) -> list[tuple[Mapping[str, Any], bool]]:
    """(jaql, disabled) for dashboard-level filters, including cascading filter levels."""
    out = []
    for item in filters:
        disabled = item.get("disabled") is True
        if isinstance(item.get("jaql"), Mapping):
            out.append((item["jaql"], disabled))
        for level in item.get("levels", []) if isinstance(item.get("levels"), list) else []:
            if isinstance(level, Mapping):
                out.append((level, disabled))
    return out


def describe_definition_widget(widget: Mapping[str, Any]) -> dict[str, Any]:
    datasource = widget.get("datasource") if isinstance(widget.get("datasource"), Mapping) else {}
    panels = []
    for panel in widget_panels(widget):
        items = panel.get("items") if isinstance(panel.get("items"), list) else []
        panels.append({
            "name": _text(panel.get("name")),
            "items": [{"index": i, "disabled": item.get("disabled") is True,
                       "jaql": describe_jaql(item["jaql"])}
                      for i, item in enumerate(items) if isinstance(item, Mapping) and isinstance(item.get("jaql"), Mapping)],
        })
    return {
        "source": "dashboard_definition_response",
        "widget_id": _widget_id(widget),
        "title": _text(widget.get("title")),
        "type": _text(widget.get("type")),
        "subtype": _text(widget.get("subtype")),
        "datasource": {k: datasource[k] for k in ("title", "fullname", "live") if k in datasource},
        "panels": panels,
        "note": "Definition metadata as stored on the dashboard; the dashboard's runtime JAQL request is "
                "authoritative for the executed query scope.",
    }


def dashboard_filter_inheritance(widget: Mapping[str, Any] | None,
                                 filters: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Expected inheritance of each dashboard filter by a widget, from the widget's ``metadata.ignore`` settings.

    This is the definition-level expectation only; the widget's executed query
    (REST JAQL or pivot2 ``pivot`` message) is the evidence of the filters applied.
    """
    metadata = widget.get("metadata") if isinstance(widget, Mapping) else None
    ignore = metadata.get("ignore") if isinstance(metadata, Mapping) else None
    ignore = ignore if isinstance(ignore, Mapping) else {}
    ignore_all = ignore.get("all") is True
    ignored_dims = {str(d).lower() for d in ignore.get("dimensions") or [] if isinstance(d, str)}
    ignored_ids = {str(i) for i in ignore.get("ids") or [] if isinstance(i, str)}
    out = []
    for item in filters:
        jaql = item.get("jaql") if isinstance(item.get("jaql"), Mapping) else (
            item["levels"][0] if isinstance(item.get("levels"), list) and item["levels"]
            and isinstance(item["levels"][0], Mapping) else {})
        dim = jaql.get("dim")
        if item.get("disabled") is True:
            status = "DISABLED_ON_DASHBOARD"
        elif ignore_all:
            status = "IGNORED_BY_WIDGET_ALL"
        elif isinstance(dim, str) and dim.lower() in ignored_dims:
            status = "IGNORED_BY_WIDGET_DIMENSION"
        elif str(item.get("instanceid")) in ignored_ids:
            status = "IGNORED_BY_WIDGET_FILTER_ID"
        else:
            status = "EXPECTED_INHERITED"
        out.append({"dim": dim, "title": jaql.get("title"), "cascading_levels": len(item.get("levels") or []),
                    "status": status})
    return out


def describe_dashboard_filters(filters: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{"disabled": disabled, "jaql": describe_jaql(jaql)} for jaql, disabled in dashboard_filter_jaqls(filters)]
