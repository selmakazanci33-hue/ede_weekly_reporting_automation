"""Business filter review: report filters as observed and flag discrepancies.

Filters are taken separately for each source (the Breakdown widget's own JAQL,
its definition metadata, EDE Details, dashboard filters); one widget's filters
are never assumed to apply to another. Nothing here changes a dashboard filter.
Flags are review findings, not blockers.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from ede.config import BusinessRules
from ede.sanitize import MAX_LISTED_MEMBERS, is_identifier_field

_YEAR = re.compile(r"^(\d{4})(?:$|-)")


def _walk(jaql: Mapping[str, Any], origin: str):
    yield origin, jaql
    context = jaql.get("context")
    if isinstance(context, Mapping):
        for value in context.values():
            if isinstance(value, Mapping):
                yield from _walk(value, "measure_context")


def _any_true(value: Any, key: str) -> bool:
    if isinstance(value, Mapping):
        return any(k == key and v is True for k, v in value.items()) or any(_any_true(v, key) for v in value.values())
    if isinstance(value, list):
        return any(_any_true(v, key) for v in value)
    return False


def _members(filter_obj: Mapping[str, Any]) -> list[Any] | None:
    members = filter_obj.get("members")
    if isinstance(members, list):
        return members
    nested = filter_obj.get("filter")
    if isinstance(nested, Mapping) and isinstance(nested.get("members"), list):
        return nested["members"]
    return None


def _exclude_members(filter_obj: Mapping[str, Any]) -> list[Any] | None:
    for candidate in (filter_obj, filter_obj.get("filter") if isinstance(filter_obj.get("filter"), Mapping) else {}):
        exclude = candidate.get("exclude") if isinstance(candidate, Mapping) else None
        if isinstance(exclude, Mapping) and isinstance(exclude.get("members"), list):
            return exclude["members"]
    return None


def filter_entry(jaql: Mapping[str, Any], source: str, origin: str, disabled: bool = False) -> dict[str, Any] | None:
    filter_obj = jaql.get("filter")
    if not isinstance(filter_obj, Mapping):
        return None
    identifier = is_identifier_field(jaql.get("table"), jaql.get("column"), jaql.get("dim"))
    members = _members(filter_obj)
    exclude = _exclude_members(filter_obj)
    entry: dict[str, Any] = {
        "source": source,
        "origin": origin,
        "dim": jaql.get("dim"),
        "title": jaql.get("title"),
        "level": jaql.get("level"),
        "datatype": jaql.get("datatype"),
        "disabled": disabled,
        "turned_off": _any_true(filter_obj, "turnedOff"),
        "identifier_field": identifier,
    }
    if identifier:
        entry["member_count"] = len(members) if members is not None else None
    else:
        entry["members"] = members[:MAX_LISTED_MEMBERS] if members is not None else None
        entry["exclude_members"] = exclude[:MAX_LISTED_MEMBERS] if exclude is not None else None
        if members is None and exclude is None:
            entry["condition_keys"] = sorted(k for k in filter_obj if k not in ("explicit", "multiSelection"))
    return entry


def entries_from_payload(payload: Mapping[str, Any] | None, source: str) -> list[dict[str, Any]]:
    out = []
    metadata = payload.get("metadata") if isinstance(payload, Mapping) else None
    for item in metadata if isinstance(metadata, list) else []:
        if isinstance(item, Mapping) and isinstance(item.get("jaql"), Mapping):
            base = "scope" if item.get("panel") == "scope" else f"panel:{item.get('panel')}"
            for origin, jaql in _walk(item["jaql"], base):
                entry = filter_entry(jaql, source, origin, item.get("disabled") is True)
                if entry:
                    out.append(entry)
    return out


def entries_from_jaqls(jaqls: Iterable[tuple[str, Mapping[str, Any], bool]], source: str) -> list[dict[str, Any]]:
    out = []
    for origin, jaql, disabled in jaqls:
        for sub_origin, sub in _walk(jaql, origin):
            entry = filter_entry(sub, source, sub_origin, disabled)
            if entry:
                out.append(entry)
    return out


def _is_year_filter(entry: Mapping[str, Any]) -> bool:
    text = f"{entry.get('dim') or ''} {entry.get('title') or ''}".lower()
    return entry.get("level") == "years" or "year" in text


def _years(entry: Mapping[str, Any]) -> list[str]:
    found = set()
    for member in entry.get("members") or []:
        match = _YEAR.match(str(member))
        if match:
            found.add(match.group(1))
    return sorted(found)


def _observed_years(sources: Iterable[tuple[str, list[dict[str, Any]]]]) -> dict[str, list[str]]:
    """Year filter members per source, for plan-year validation; nothing is compared or changed here."""
    out: dict[str, list[str]] = {}
    for name, entries in sources:
        years = sorted({y for e in entries if not e["identifier_field"] and _is_year_filter(e) for y in _years(e)})
        if years:
            out[name] = years
    return out


def _is_permission_filter(entry: Mapping[str, Any]) -> bool:
    return "permission" in f"{entry.get('dim') or ''} {entry.get('title') or ''}".lower()


def _flags_for(entries: list[dict[str, Any]], source: str, rules: BusinessRules) -> list[dict[str, Any]]:
    flags = []
    for entry in entries:
        if entry["identifier_field"] or entry["disabled"]:
            continue
        if _is_year_filter(entry):
            years = _years(entry)
            if rules.expected_plan_year is None:
                flags.append({"code": "PLAN_YEAR_UNVERIFIED", "source": source, "dim": entry["dim"],
                              "detail": f"Year filter members {years or entry.get('members')}; "
                                        "EDE_EXPECTED_PLAN_YEAR is not set, so it was not compared."})
            elif years != [rules.expected_plan_year]:
                flags.append({"code": "PLAN_YEAR_MISMATCH", "source": source, "dim": entry["dim"],
                              "detail": f"Year filter members {years} differ from the expected plan year "
                                        f"{rules.expected_plan_year}."})
        if _is_permission_filter(entry):
            expected = rules.expected_permission_status.upper()
            others = sorted({str(m) for m in entry.get("members") or [] if str(m).upper() != expected})
            if others:
                flags.append({"code": "PERMISSION_STATUS_INCLUDES_NON_ACTIVE", "source": source, "dim": entry["dim"],
                              "detail": f"Members include {others} in addition to/instead of {expected}."})
            if entry.get("exclude_members"):
                flags.append({"code": "PERMISSION_FILTER_NESTED_EXCLUSION", "source": source, "dim": entry["dim"],
                              "detail": f"The filter also excludes {entry['exclude_members']}; the effective "
                                        "permission scope must be confirmed in Sisense."})
            if entry["turned_off"]:
                flags.append({"code": "PERMISSION_FILTER_TURNED_OFF", "source": source, "dim": entry["dim"],
                              "detail": "The filter carries turnedOff=true (nested); confirm in Sisense whether it "
                                        "is applied."})
    return flags


def _comparable(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(e["dim"]): e for e in entries if e["origin"] == "scope" or e["source"].endswith("definition")}


def compare_sources(left: list[dict[str, Any]], right: list[dict[str, Any]], left_name: str,
                    right_name: str) -> list[dict[str, Any]]:
    a, b = _comparable(left), _comparable(right)
    differences = []
    for dim in sorted(set(a) | set(b)):
        if dim not in a or dim not in b:
            differences.append({"code": "FILTER_PRESENT_IN_ONE_WIDGET_ONLY", "dim": dim,
                                "present_in": left_name if dim in a else right_name})
            continue
        fields = ("members", "exclude_members", "turned_off", "disabled", "member_count")
        changed = [f for f in fields if a[dim].get(f) != b[dim].get(f)]
        if changed:
            differences.append({"code": "FILTER_DIFFERS_BETWEEN_WIDGETS", "dim": dim, "fields": changed})
    return differences


def review(*, breakdown_payload: Mapping[str, Any] | None, breakdown_definition: Mapping[str, Any] | None,
           details_payload: Mapping[str, Any] | None, dashboard_filters: list[tuple[Mapping[str, Any], bool]],
           breakdown_definition_jaqls: list[tuple[str, Mapping[str, Any], bool]],
           rules: BusinessRules, breakdown_pivot2_query: Mapping[str, Any] | None = None) -> dict[str, Any]:
    pivot2_source = breakdown_payload is None and breakdown_pivot2_query is not None
    breakdown_observed = (entries_from_payload(breakdown_pivot2_query, "breakdown_pivot2_query") if pivot2_source
                          else entries_from_payload(breakdown_payload, "breakdown_observed_jaql"))
    breakdown_defined = entries_from_jaqls(breakdown_definition_jaqls, "breakdown_definition")
    details_observed = entries_from_payload(details_payload, "ede_details_observed_jaql")
    dashboard = entries_from_jaqls((("dashboard_filter", j, d) for j, d in dashboard_filters), "dashboard_definition")

    flags = []
    observed_name = "breakdown_pivot2_query" if pivot2_source else "breakdown_observed_jaql"
    for entries, name in ((breakdown_observed, observed_name), (breakdown_defined, "breakdown_definition"),
                          (details_observed, "ede_details_observed_jaql"), (dashboard, "dashboard_definition")):
        flags.extend(_flags_for(entries, name, rules))

    if breakdown_payload is not None:
        status = "BREAKDOWN_FILTERS_CAPTURED"
        comparison = compare_sources(breakdown_observed, details_observed, "breakdown", "ede_details")
    elif pivot2_source:
        status = "BREAKDOWN_FILTERS_CAPTURED_FROM_PIVOT2_QUERY"
        comparison = compare_sources(breakdown_observed, details_observed, "breakdown", "ede_details")
    elif breakdown_definition is not None:
        status = "BREAKDOWN_FILTERS_FROM_DEFINITION_ONLY"
        comparison = compare_sources(breakdown_defined + dashboard, details_observed, "breakdown", "ede_details")
    else:
        status = "BREAKDOWN_FILTERS_NOT_CAPTURED"
        comparison = []
    return {
        "status": status,
        "rules": {"expected_plan_year": rules.expected_plan_year,
                  "expected_permission_status": rules.expected_permission_status},
        "breakdown_observed_jaql_filters": breakdown_observed,
        "breakdown_definition_filters": breakdown_defined,
        "dashboard_filters": dashboard,
        "ede_details_observed_jaql_filters": details_observed,
        "flags": flags,
        "observed_plan_years": _observed_years(((observed_name, breakdown_observed),
                                                ("breakdown_definition", breakdown_defined),
                                                ("dashboard_definition", dashboard),
                                                ("ede_details_observed_jaql", details_observed))),
        "breakdown_vs_ede_details": comparison,
        "note": "EDE Details filters are reported for comparison only and are not assumed to apply to the "
                "Breakdown widget. No dashboard filter was changed.",
    }
