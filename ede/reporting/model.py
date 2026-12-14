"""Unified weekly dataset, scope notes, Georgia Access coverage, and snapshot comparison.

Rows come from approved plan-year snapshots. Partner names, issuer names, and
matrix size are taken from the snapshot. Nothing here is hardcoded from a
particular week. A missing enrollment count stays missing. Plan years are
never added together. Georgia Access Direct is a coverage status, not a count.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from ede.discovery.definitions import DefinitionIndex, panel_jaqls
from ede.extraction.approval import is_year_filter
from ede.extraction.dataset import SNAPSHOT_DIRNAME
from ede.sanitize import is_identifier_field

SOURCE_SYSTEM = "Sisense"
ORIGINATION_EDE = "EDE Partner"
GEORGIA_ACCESS_DIRECT = "Georgia Access Direct"
NOT_VERIFIED = "NOT_VERIFIED"

DATASET_FIELDS = (
    "snapshot_date",
    "plan_year",
    "issuer_name",
    "origination_type",
    "origination_platform",
    "enrollment_count",
    "source_system",
    "snapshot_id",
)
DATASET_LABELS = {
    "snapshot_date": "Snapshot Date",
    "plan_year": "Plan Year",
    "issuer_name": "Issuer Name",
    "origination_type": "Origination Type",
    "origination_platform": "Origination Platform",
    "enrollment_count": "Enrollment Count",
    "source_system": "Source System",
    "snapshot_id": "Snapshot Id",
}

SCOPE_STATEMENT = (
    "Counts are the Sisense Breakdown of Enrollments by EDE and Issuer cells for the selected plan year. "
    "The approved measure and filters are preserved as observed. "
    "Enrollment Status and Enrollee Status are reported from the query that Sisense sent. "
    "When those filters include both Enrolled and Pending, the extract covers that combined scope and is "
    "not labeled completed-only. "
    "Partner Permission Status stays unresolved when its filter uses a nested exclusion or a turnedOff flag, "
    "and the extract is not labeled active-only. "
    "Business confirmation is required before either label is used. "
    "A missing cell is not zero. Totals that add observed cells are not a verified distinct-enrollment total. "
    "Plan years are stored and reported separately and are never combined."
)

GEORGIA_ACCESS_NOTE = (
    "Georgia Access Direct is NOT VERIFIED. No enrollment count is reported for it. "
    "It is not calculated by subtracting EDE partner counts from an overall enrollment total, "
    "because equivalent scope and mutually exclusive origination categories have not been validated."
)


def first_seen(values: Sequence[Any]) -> list[Any]:
    seen: list[Any] = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen


def snapshot_date(timestamp: str) -> str:
    return timestamp[:10]


def rows_from_snapshot(snapshot: Any) -> list[dict[str, Any]]:
    """One dataset row per partner-issuer cell. ``enrollment_count`` is None when Sisense omitted the cell."""
    date = snapshot_date(snapshot.snapshot_timestamp)
    rows = []
    for source in snapshot.rows:
        count = source["enrollment_count"]
        if count is not None and not isinstance(count, int):
            raise ValueError("enrollment_count must be an integer or missing")
        rows.append({
            "snapshot_date": date,
            "plan_year": source["plan_year"],
            "issuer_name": source["issuer_name"],
            "origination_type": ORIGINATION_EDE,
            "origination_platform": source["ede_partner_name"],
            "enrollment_count": count,
            "source_system": SOURCE_SYSTEM,
            "snapshot_id": snapshot.snapshot_id,
        })
    return rows


def _members(filter_obj: Mapping[str, Any]) -> list[Any] | None:
    if isinstance(filter_obj.get("members"), list):
        return list(filter_obj["members"])
    nested = filter_obj.get("filter")
    if isinstance(nested, Mapping) and isinstance(nested.get("members"), list):
        return list(nested["members"])
    return None


def observed_scope(jaql: Mapping[str, Any]) -> dict[str, Any]:
    """Document the filters Sisense actually sent. Identifier members are not copied."""
    filters = []
    metadata = jaql.get("metadata")
    for item in metadata if isinstance(metadata, list) else []:
        if not isinstance(item, Mapping) or not isinstance(item.get("jaql"), Mapping):
            continue
        inner = item["jaql"]
        filter_obj = inner.get("filter")
        if not isinstance(filter_obj, Mapping):
            continue
        identifier = is_identifier_field(inner.get("table"), inner.get("column"), inner.get("dim"))
        members = _members(filter_obj)
        text = json.dumps(filter_obj)
        filters.append({
            "dim": inner.get("dim"),
            "title": inner.get("title"),
            "identifier_field": identifier,
            "members": None if identifier or members is None else [str(member) for member in members],
            "member_count": None if members is None else len(members),
            "turned_off": '"turnedOff": true' in text,
            "exclusion": '"exclude"' in text,
            "plan_year_filter": is_year_filter(inner),
        })
    return {
        "filters": filters,
        "measure_preserved": True,
        "completed_only_label": False,
        "active_only_label": False,
        "statement": SCOPE_STATEMENT,
    }


def assess_georgia_access(index: DefinitionIndex) -> dict[str, Any]:
    """Look for a Georgia Access direct origination widget in the dashboard already observed.

    A matching title is only a candidate. Scope equivalence is not assumed, so the status
    stays ``NOT_VERIFIED`` and no count is produced.
    """
    candidates = []
    for widget_id, widget in index.widgets.items():
        title = str(widget.get("title") or "")
        texts = [title]
        for _panel, jaql, _disabled in panel_jaqls(widget):
            texts.append(str(jaql.get("title") or ""))
            texts.append(str(jaql.get("dim") or ""))
        blob = " ".join(texts).casefold()
        if "georgia access" in blob or "ga direct" in blob:
            candidates.append({"widget_id": widget_id, "title": title})
    return {
        "origination_platform": GEORGIA_ACCESS_DIRECT,
        "status": NOT_VERIFIED,
        "enrollment_count": None,
        "counted_as_zero": False,
        "calculated_by_subtraction": False,
        "authoritative_source_identified": False,
        "candidate_widgets": candidates,
        "note": GEORGIA_ACCESS_NOTE,
    }


def _load_rows(path: Any) -> tuple[list[dict[str, Any]], str | None]:
    document = json.loads(path.read_text(encoding="utf-8"))
    rows = document.get("rows") if isinstance(document, Mapping) else None
    if not isinstance(rows, list):
        return [], None
    lineage = path.with_name(path.stem + "_lineage.json")
    status = None
    if lineage.is_file():
        payload = json.loads(lineage.read_text(encoding="utf-8"))
        if isinstance(payload, Mapping):
            status = payload.get("status") if isinstance(payload.get("status"), str) else None
    return rows, status


def previous_snapshot(private_dir: Any, plan_year: int, current_id: str) -> dict[str, Any] | None:
    """The latest earlier immutable snapshot for this plan year, excluding the one just written."""
    folder = private_dir / SNAPSHOT_DIRNAME / f"PY{plan_year}"
    if not folder.is_dir():
        return None
    found = []
    for path in sorted(folder.glob("*.json")):
        if path.name.endswith("_lineage.json"):
            continue
        rows, status = _load_rows(path)
        if not rows or rows[0].get("snapshot_id") == current_id:
            continue
        found.append({"snapshot_id": rows[0].get("snapshot_id"), "snapshot_timestamp": rows[0].get("snapshot_timestamp"),
                      "status": status, "rows": rows})
    return found[-1] if found else None


def _key(row: Mapping[str, Any]) -> tuple[Any, Any]:
    return (row.get("issuer_name"), row.get("ede_partner_name") or row.get("origination_platform"))


def compare_snapshot(current_rows: Sequence[Mapping[str, Any]], prior: Mapping[str, Any] | None,
                     plan_year: int) -> dict[str, Any]:
    """Cell-level comparison. A missing count is never treated as zero, so it has no numeric delta."""
    if prior is None:
        return {"plan_year": plan_year, "compared": False, "prior_snapshot_id": None, "lines": [],
                "unchanged": 0, "increased": 0, "decreased": 0, "added": 0, "removed": 0,
                "missing_not_compared": 0}
    current = {_key(row): row.get("enrollment_count") for row in current_rows}
    previous = {_key(row): row.get("enrollment_count") for row in prior["rows"]}
    lines = []
    for key in first_seen(list(current) + [key for key in previous if key not in current]):
        now, then = current.get(key), previous.get(key)
        if key not in previous:
            change, delta = "ADDED", None
        elif key not in current:
            change, delta = "REMOVED", None
        elif now is None or then is None:
            change, delta = "MISSING", None
        elif now > then:
            change, delta = "INCREASED", now - then
        elif now < then:
            change, delta = "DECREASED", now - then
        else:
            change, delta = "UNCHANGED", 0
        if change == "UNCHANGED":
            continue
        lines.append({"issuer_name": key[0], "origination_platform": key[1], "plan_year": plan_year,
                      "current": now if key in current else None, "prior": then if key in previous else None,
                      "delta": delta, "change": change})
    counts = {name: sum(1 for line in lines if line["change"] == name)
              for name in ("INCREASED", "DECREASED", "ADDED", "REMOVED", "MISSING")}
    unchanged = sum(1 for key in current if key in previous and current[key] == previous[key]
                    and current[key] is not None)
    return {
        "plan_year": plan_year,
        "compared": True,
        "prior_snapshot_id": prior.get("snapshot_id"),
        "prior_snapshot_timestamp": prior.get("snapshot_timestamp"),
        "prior_status": prior.get("status"),
        "unchanged": unchanged,
        "increased": counts["INCREASED"],
        "decreased": counts["DECREASED"],
        "added": counts["ADDED"],
        "removed": counts["REMOVED"],
        "missing_not_compared": counts["MISSING"],
        "lines": lines,
    }
