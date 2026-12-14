"""Extraction authorization for the Pivot2 Breakdown query.

Extraction is disabled unless every check passes for the one query being
extracted: explicit operator approval, an approval record for the exact widget,
datasource, row and column dimensions, measure and aggregation (pinned exactly
as observed; nothing is substituted), an approved definition fingerprint, the
requested plan year, a complete attributed response, no consumer-level output,
no EDE Details body reads, and business approval of the filter scope.

The definition fingerprint covers the datasource, dimensions, measure, layout
options and every filter exactly, except the plan-year members, which are
normalized so one approval covers each plan year while the year itself is
checked separately. Any other filter change alters the fingerprint.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ede.discovery.pivot2 import CONFIRMED_BY_WIDGET_ID, RESPONSE_COMPLETE, _widget_ref, identifier_usage
from ede.discovery.structure import item_role
from ede.extraction.schema import SCHEMA_SUPPORTED
from ede.sanitize import is_identifier_field
from ede.sisense.fingerprint import canonical, datasource_identity

APPROVAL_FILENAME = "pivot2_extraction_approval.json"
PLAN_YEAR_PLACEHOLDER = "<plan-year>"
LAYOUT_KEYS = ("format", "count", "offset", "grandTotals")
APPROVAL_FIELDS = ("widget_id", "datasource", "rows_dimension", "columns_dimension", "measure_dimension",
                   "measure_aggregation", "definition_fingerprint", "business_scope_approved")

_YEAR = re.compile(r"^(\d{4})(?:$|-)")


class ApprovalRecordError(ValueError):
    pass


class ExtractionNotAuthorized(PermissionError):
    pass


@dataclass(frozen=True)
class ApprovedDefinition:
    widget_id: str
    datasource: str
    rows_dimension: str
    columns_dimension: str
    measure_dimension: str
    measure_aggregation: str
    definition_fingerprint: str
    business_scope_approved: bool

    @classmethod
    def from_mapping(cls, record: Mapping[str, Any]) -> "ApprovedDefinition":
        missing = [name for name in APPROVAL_FIELDS if name not in record]
        if missing:
            raise ApprovalRecordError(f"approval record is missing {', '.join(missing)}")
        texts = {name: record[name] for name in APPROVAL_FIELDS if name != "business_scope_approved"}
        if any(not isinstance(v, str) or not v.strip() for v in texts.values()):
            raise ApprovalRecordError("approval record fields must be non-empty text")
        if not isinstance(record["business_scope_approved"], bool):
            raise ApprovalRecordError("business_scope_approved must be true or false")
        if not str(record["definition_fingerprint"]).startswith("sha256:"):
            raise ApprovalRecordError("definition_fingerprint must be a sha256: fingerprint from the discovery report")
        return cls(**{k: v.strip() for k, v in texts.items()},
                   business_scope_approved=record["business_scope_approved"])


def load_approval(verified_dir: Path) -> ApprovedDefinition | None:
    """The operator-written approval record; absent means extraction is not approved."""
    path = verified_dir / APPROVAL_FILENAME
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ApprovalRecordError("approval record is not valid JSON") from exc
    if not isinstance(record, Mapping):
        raise ApprovalRecordError("approval record must be a JSON object")
    return ApprovedDefinition.from_mapping(record)


def _items(jaql: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    metadata = jaql.get("metadata")
    return [i for i in metadata if isinstance(i, Mapping) and isinstance(i.get("jaql"), Mapping)] \
        if isinstance(metadata, list) else []


def is_year_filter(inner: Mapping[str, Any]) -> bool:
    text = f"{inner.get('dim') or ''} {inner.get('title') or ''}".lower()
    return inner.get("level") == "years" or "year" in text


def _replace_members(filter_obj: Any, replacement: Any) -> Any:
    if isinstance(filter_obj, Mapping):
        return {k: (replacement(v) if k == "members" and isinstance(v, list) else _replace_members(v, replacement))
                for k, v in filter_obj.items()}
    if isinstance(filter_obj, list):
        return [_replace_members(v, replacement) for v in filter_obj]
    return filter_obj


def _filter_material(inner: Mapping[str, Any]) -> Any:
    filter_obj = copy.deepcopy(inner.get("filter"))
    if is_identifier_field(inner.get("table"), inner.get("column"), inner.get("dim")):
        return _replace_members(filter_obj, lambda members: {"member_count": len(members)})
    if is_year_filter(inner):
        return _replace_members(filter_obj, lambda members: [PLAN_YEAR_PLACEHOLDER])
    return _replace_members(filter_obj, lambda members: sorted(str(m) for m in members))


def _item_material(item: Mapping[str, Any]) -> dict[str, Any]:
    inner = item["jaql"]
    material = {
        "panel": item.get("panel"), "disabled": item.get("disabled") is True,
        "dim": str(inner.get("dim") or "").lower(), "level": inner.get("level"), "agg": inner.get("agg"),
        "formula": inner.get("formula"),
    }
    if isinstance(inner.get("context"), Mapping):
        material["context"] = sorted(
            json.dumps(_item_material({"jaql": v}), sort_keys=True) for v in inner["context"].values()
            if isinstance(v, Mapping))
    if "filter" in inner:
        material["filter"] = canonical(_filter_material(inner))
    return material


def definition_fingerprint(jaql: Mapping[str, Any]) -> str:
    material = {
        "datasource": str(datasource_identity(jaql).get("title") or "").lower(),
        "layout": {key: canonical(jaql[key]) for key in LAYOUT_KEYS if key in jaql},
        "items": sorted(json.dumps(_item_material(item), sort_keys=True) for item in _items(jaql)),
    }
    digest = hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return f"sha256:{digest.hexdigest()}"


def year_filters(jaql: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every plan-year filter in the query, with the years its members select."""
    out = []
    for item in _items(jaql):
        inner = item["jaql"]
        if not isinstance(inner.get("filter"), Mapping) or not is_year_filter(inner):
            continue
        filter_obj = inner["filter"]
        nested = filter_obj.get("filter") if isinstance(filter_obj.get("filter"), Mapping) else {}
        members = filter_obj.get("members") if isinstance(filter_obj.get("members"), list) else nested.get("members")
        years = sorted({m.group(1) for m in (_YEAR.match(str(v)) for v in members or []) if m})
        out.append({"dim": inner.get("dim"), "years": years, "has_members": isinstance(members, list),
                    "member_count": len(members) if isinstance(members, list) else 0,
                    "disabled": item.get("disabled") is True,
                    "turned_off": '"turnedOff": true' in json.dumps(filter_obj),
                    "exclusion": '"exclude"' in json.dumps(filter_obj)})
    return out


def plan_year_check(jaql: Mapping[str, Any], requested: int) -> tuple[bool, str]:
    filters = year_filters(jaql)
    if len(filters) != 1:
        return False, f"{len(filters)} plan-year filters in the query (exactly one required)"
    entry = filters[0]
    if entry["disabled"] or entry["turned_off"] or entry["exclusion"] or not entry["has_members"]:
        return False, "the plan-year filter is disabled, turned off, an exclusion or has no member list"
    if entry["member_count"] != 1 or entry["years"] != [str(requested)]:
        return False, f"query selects years {entry['years']}, requested {requested}"
    return True, f"query selects exactly {requested}"


def filter_summary(jaql: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Business filters as preserved in the query (members only for non-identifier fields)."""
    out = []
    for item in _items(jaql):
        inner = item["jaql"]
        if item_role(item) != "filter" and "filter" not in inner:
            continue
        filter_obj = inner.get("filter") if isinstance(inner.get("filter"), Mapping) else {}
        text = json.dumps(filter_obj)
        nested = filter_obj.get("filter") if isinstance(filter_obj.get("filter"), Mapping) else {}
        members = filter_obj.get("members") if isinstance(filter_obj.get("members"), list) else nested.get("members")
        out.append({"dim": inner.get("dim"), "title": inner.get("title"), "panel": item.get("panel"),
                    "selection": "members" if isinstance(members, list) else "exclusion" if '"exclude"' in text
                    else "all" if filter_obj.get("all") is True else "condition",
                    "member_count": len(members) if isinstance(members, list) else None,
                    "turned_off": '"turnedOff": true' in text, "disabled": item.get("disabled") is True,
                    "plan_year_filter": is_year_filter(inner)})
    return out


def _panel_fields(jaql: Mapping[str, Any], panel: str) -> list[Mapping[str, Any]]:
    return [i["jaql"] for i in _items(jaql) if str(i.get("panel") or "").lower() == panel
            and i.get("disabled") is not True]


@dataclass(frozen=True)
class Authorization:
    approved: bool
    plan_year: int
    checks: tuple[dict[str, Any], ...]
    fingerprint: str | None

    @property
    def failed(self) -> list[str]:
        return [check["check"] for check in self.checks if not check["passed"]]

    def require(self) -> None:
        if not self.approved:
            raise ExtractionNotAuthorized("extraction not authorized: " + ", ".join(self.failed))


def authorize(*, operator_approved: bool, approval: ApprovedDefinition | None, requested_plan_year: int,
              selected_query: Mapping[str, Any] | None, jaql: Mapping[str, Any] | None,
              details_body_reads: int, schema_status: str | None = None) -> Authorization:
    """Every check is evaluated and reported; extraction is approved only if all pass."""
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    query = selected_query or {}
    jaql = jaql or {}
    check("OPERATOR_APPROVAL", operator_approved is True, "explicit operator approval for this run")
    check("APPROVAL_RECORD", approval is not None, "approved definition record present")
    check("QUERY_CONFIRMED_BY_WIDGET_ID", query.get("attribution") == CONFIRMED_BY_WIDGET_ID,
          f"attribution {query.get('attribution')}")
    fingerprint = definition_fingerprint(jaql) if jaql else None
    if approval is not None:
        check("WIDGET_ID", _widget_ref(jaql.get("widget")) == approval.widget_id, "query widget reference")
        observed_ds = str(datasource_identity(jaql).get("title") or "")
        check("DATASOURCE", observed_ds.lower() == approval.datasource.lower(), "datasource title")
        rows, columns = _panel_fields(jaql, "rows"), _panel_fields(jaql, "columns")
        measures = _panel_fields(jaql, "measures") + _panel_fields(jaql, "values")
        check("ROWS_DIMENSION", [str(r.get("dim")).lower() for r in rows] == [approval.rows_dimension.lower()],
              f"{len(rows)} row field(s)")
        check("COLUMNS_DIMENSION",
              [str(c.get("dim")).lower() for c in columns] == [approval.columns_dimension.lower()],
              f"{len(columns)} column field(s)")
        check("MEASURE", len(measures) == 1
              and str(measures[0].get("dim")).lower() == approval.measure_dimension.lower()
              and measures[0].get("agg") == approval.measure_aggregation and not measures[0].get("formula"),
              f"{len(measures)} measure(s); aggregation must equal the approved value exactly")
        check("DEFINITION_FINGERPRINT", fingerprint == approval.definition_fingerprint,
              "any filter, field or layout change alters the fingerprint")
        check("BUSINESS_SCOPE_APPROVED", approval.business_scope_approved,
              "permission scope and Application Status reviewed and approved by the business")
    year_ok, year_detail = plan_year_check(jaql, requested_plan_year) if jaql else (False, "no query")
    check("PLAN_YEAR", year_ok, year_detail)
    response_state = (query.get("response_attribution") or {}).get("state")
    check("RESPONSE_COMPLETE", response_state == RESPONSE_COMPLETE, f"response state {response_state}")
    consumer = [u for u in identifier_usage(jaql) if u["consumer_level_output"]] if jaql else []
    check("NO_CONSUMER_LEVEL_OUTPUT", bool(jaql) and not consumer, f"{len(consumer)} grouping identifier field(s)")
    check("EDE_DETAILS_NOT_READ", details_body_reads == 0, f"{details_body_reads} EDE Details body read(s)")
    check("RESPONSE_SCHEMA_SUPPORTED", schema_status == SCHEMA_SUPPORTED, f"schema status {schema_status}")
    approved = all(c["passed"] for c in checks) and approval is not None
    return Authorization(approved, requested_plan_year, tuple(checks), fingerprint)
