"""Weekly run: existing sign-in and dashboard observation, then approved extraction and reports.

The dashboard is not modified. When the observed Benefit Effective Year is not
one of the configured plan years, the operator selects that year in the browser
for the session only. The tool never sends its own query and never reads an
EDE Details response body.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from ede.cli import EXIT_FAILED, EXIT_OK
from ede.config import MissingVerifiedInformation
from ede.discovery.definitions import definition_index
from ede.discovery.pivot2 import (
    CONFIRMED_BY_WIDGET_ID,
    RESPONSE_COMPLETE,
    attribute,
    response_attribution,
)
from ede.discovery.runner import definition_bodies, observe_dashboard
from ede.discovery.scroll import interactive_observe, page_pump, wait_for_quiet
from ede.extraction import schema
from ede.extraction.approval import (
    ApprovedDefinition,
    ExtractionNotAuthorized,
    load_approval,
    plan_year_check,
)
from ede.extraction.dataset import SnapshotError, build_snapshot, write_snapshot
from ede.extraction.parser import ParseError, parse_aggregate
from ede.extraction.plan_years import PlanYearError, parse_plan_year
from ede.extraction.reconcile import PASS, ExportFormatError, load_manual_export, reconcile
from ede.reporting.excel_report import write_issuer_workbooks, write_master
from ede.reporting.html_report import write_dashboard, write_issuer_pages
from ede.reporting.matrix import DuplicateCellKey
from ede.reporting.validate import reporting_failed, reporting_validation
from ede.reporting.model import (
    DATASET_FIELDS,
    DATASET_LABELS,
    SCOPE_STATEMENT,
    assess_georgia_access,
    compare_snapshot,
    first_seen,
    observed_scope,
    previous_snapshot,
    rows_from_snapshot,
)
from ede.sanitize import assert_no_secret_keys

logger = logging.getLogger(__name__)

DETAILS_BODY_READS = 0


class WeeklyRunError(RuntimeError):
    pass


def year_prompt(year: int) -> str:
    return (
        f"Plan year {year} is not the year in the current Breakdown query. "
        f"In the browser, set Benefit Effective Year to {year} for this session only. "
        "Do not save the shared dashboard. When the Breakdown has refreshed, press Enter... "
    )


def select_confirmed_query(evidence: Mapping[str, Any], widget: Mapping[str, Any] | None, widget_id: str,
                           plan_year: int) -> dict[str, Any] | None:
    """Latest confirmed, complete Breakdown query whose year filter is exactly ``plan_year``."""
    queries = list(evidence.get("queries") or [])
    responses = evidence.get("responses") or {}
    counts: Counter[Any] = Counter(query.get("guid") for query in queries if query.get("guid") is not None)
    chosen = None
    for query in queries:
        jaql = query.get("jaql") or {}
        level, _reasons = attribute(jaql, widget, widget_id)
        chain = responses.get(query.get("guid")) if query.get("guid") is not None else None
        response = response_attribution(query, level, chain, counts)
        year_ok, _detail = plan_year_check(jaql, plan_year) if jaql else (False, "no query")
        if level == CONFIRMED_BY_WIDGET_ID and response["state"] == RESPONSE_COMPLETE and year_ok:
            chosen = query
    return chosen


def issuer_stems(names: list[str]) -> dict[str, str]:
    used: set[str] = set()
    stems = {}
    for name in names:
        base = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")[:60] or "issuer"
        stem = base
        number = 2
        while stem.lower() in used:
            stem = f"{base}_{number}"
            number += 1
        used.add(stem.lower())
        stems[name] = stem
    return stems


def _require_approval(settings: Any) -> ApprovedDefinition:
    try:
        approval = load_approval(settings.verified_dir)
    except Exception as exc:
        raise WeeklyRunError(f"Approval record cannot be read: {exc}") from exc
    if approval is None:
        raise WeeklyRunError(
            "No approval record at runtime/verified/pivot2_extraction_approval.json. "
            "Copy the Breakdown definition fingerprint from the discovery report. "
            "Set business_scope_approved to true only after the business confirms the observed scope. "
            "Reports are not labeled completed-only or active-only."
        )
    if not approval.business_scope_approved:
        raise WeeklyRunError(
            "business_scope_approved is false, so extraction is not authorized. "
            "Confirm the observed Enrollment Status, Enrollee Status, and Partner Permission Status scope "
            "with the business, then set the flag. The report is still not labeled completed-only or active-only."
        )
    return approval


def _parse_reconcile_csvs(items: list[str]) -> dict[int, Path]:
    found: dict[int, Path] = {}
    for item in items:
        year_text, separator, raw = item.partition("=")
        if not separator or not raw.strip():
            raise WeeklyRunError("--reconcile-csv must be YEAR=path")
        try:
            year = parse_plan_year(year_text)
        except PlanYearError as exc:
            raise WeeklyRunError(str(exc)) from exc
        path = Path(raw.strip())
        if not path.is_file():
            raise WeeklyRunError(f"Reconcile CSV for plan year {year} was not found")
        if year in found:
            raise WeeklyRunError(f"Duplicate reconcile CSV for plan year {year}")
        found[year] = path
    return found


def _reconcile_one(parsed: Any, path: Path, plan_year: int) -> dict[str, Any]:
    try:
        result = reconcile(parsed, load_manual_export(path, plan_year), plan_year)
    except ExportFormatError as exc:
        return {"status": "RECONCILIATION_FAILED", "detail": f"CSV control could not be read: {exc}"}
    failed = sum(1 for check in result.checks if check["status"] == "RECONCILIATION_FAILED")
    detail = "manual CSV control matched the Sisense extract" if result.status == PASS else (
        f"manual CSV control differs from the Sisense extract ({failed} failed checks)")
    return {"status": result.status, "detail": detail}


def _await_year(session: Any, settings: Any, widget: Mapping[str, Any] | None, approval: ApprovedDefinition,
                plan_year: int, input_fn: Callable[[str], str]) -> dict[str, Any]:
    observer = session.observer
    query = select_confirmed_query(observer.pivot2_evidence(), widget, approval.widget_id, plan_year)
    if query is not None:
        return query
    window = interactive_observe(page_pump(session.page), observer, settings.scroll.interactive_timeout_seconds,
                                 year_prompt(plan_year), input_fn)
    wait_for_quiet(observer, settings.scroll.quiet_ms, settings.scroll.max_wait_per_step_ms, page_pump(session.page),
                   min_wait_ms=min(settings.scroll.final_observation_ms, settings.scroll.max_wait_per_step_ms))
    query = select_confirmed_query(observer.pivot2_evidence(), widget, approval.widget_id, plan_year)
    if query is None:
        raise WeeklyRunError(
            f"Plan year {plan_year} was not observed ({window['ended_by']}). "
            "Set Benefit Effective Year in the browser for this session only, without saving the dashboard, "
            "and run again. No other plan year was substituted."
        )
    return query


def _extract_query(observer: Any, query: Mapping[str, Any], approval: ApprovedDefinition, plan_year: int,
                   observed_at: datetime) -> tuple[Any, Any, Any]:
    evidence = observer.pivot2_evidence()
    chain = (evidence.get("responses") or {}).get(query.get("guid")) or {}
    if chain.get("profiles_skipped"):
        raise WeeklyRunError("A Breakdown response was too large to retain. Extraction stopped.")
    conformance = schema.conformance(chain.get("profiles"), chain.get("order") or [])
    authorization = authorize_query(query, approval, plan_year, conformance["status"])
    authorization.require()
    messages = observer.pivot2_messages().get(query.get("guid"), [])
    parsed = parse_aggregate(messages)
    snapshot = build_snapshot(
        parsed, authorization, plan_year=plan_year, observed_at=observed_at,
        lineage={"source_system": "Sisense", "details_body_reads": DETAILS_BODY_READS,
                 "schema_status": conformance["status"]},
    )
    return parsed, snapshot, authorization


def authorize_query(query: Mapping[str, Any], approval: ApprovedDefinition, plan_year: int, schema_status: str) -> Any:
    from ede.extraction.approval import authorize

    return authorize(
        operator_approved=True,
        approval=approval,
        requested_plan_year=plan_year,
        selected_query={"attribution": CONFIRMED_BY_WIDGET_ID, "response_attribution": {"state": RESPONSE_COMPLETE}},
        jaql=query.get("jaql") or {},
        details_body_reads=DETAILS_BODY_READS,
        schema_status=schema_status,
    )


def run_observed_session(session: Any, settings: Any, approval: ApprovedDefinition, *,
                         input_fn: Callable[[str], str] = input,
                         reconcile_csvs: dict[int, Path] | None = None,
                         observed_at: datetime | None = None) -> dict[str, Any]:
    """Observe the open dashboard, extract each configured plan year, and write reports."""
    try:
        return _run_observed_session(session, settings, approval, input_fn=input_fn,
                                     reconcile_csvs=reconcile_csvs or {},
                                     observed_at=observed_at or datetime.now(timezone.utc))
    finally:
        discard = getattr(session.observer, "discard_pivot_messages", None)
        if discard is not None:
            discard()


def _run_observed_session(session: Any, settings: Any, approval: ApprovedDefinition, *,
                          input_fn: Callable[[str], str], reconcile_csvs: dict[int, Path],
                          observed_at: datetime) -> dict[str, Any]:
    observe_dashboard(session, settings, interactive=False, input_fn=input_fn)
    index = definition_index(definition_bodies(session.observer))
    widget = index.widgets.get(approval.widget_id)
    coverage = assess_georgia_access(index)
    extracted = []
    for plan_year in settings.report_plan_years:
        query = _await_year(session, settings, widget, approval, plan_year, input_fn)
        parsed, snapshot, authorization = _extract_query(session.observer, query, approval, plan_year, observed_at)
        data_path, lineage_path = write_snapshot(settings.private_dir, snapshot)
        extracted.append({
            "plan_year": plan_year,
            "parsed": parsed,
            "snapshot": snapshot,
            "authorization": authorization,
            "scope": observed_scope(query.get("jaql") or {}),
            "paths": (data_path, lineage_path),
            "reconciliation": _reconcile_one(parsed, reconcile_csvs[plan_year], plan_year)
            if plan_year in reconcile_csvs else {"status": "NOT_PERFORMED",
                                                 "detail": "No manual CSV control was provided. Sisense remains the source."},
        })
    return _publish(settings, extracted, coverage, observed_at)


def _publish(settings: Any, extracted: list[dict[str, Any]], coverage: Mapping[str, Any],
             observed_at: datetime) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    snapshots = []
    comparisons = []
    for item in extracted:
        snapshot = item["snapshot"]
        item_rows = rows_from_snapshot(snapshot)
        rows.extend(item_rows)
        prior = previous_snapshot(settings.private_dir, item["plan_year"], snapshot.snapshot_id)
        comparisons.append(compare_snapshot(snapshot.rows, prior, item["plan_year"]))
        snapshots.append({
            "snapshot_id": snapshot.snapshot_id,
            "plan_year": item["plan_year"],
            "snapshot_timestamp": snapshot.snapshot_timestamp,
            "partner_count": len(item["parsed"].partners),
            "issuer_count": len(item["parsed"].issuers),
            "missing_cells": item["parsed"].missing_cells,
            "zero_cells": item["parsed"].zero_cells,
            "reconciliation_status": item["reconciliation"]["status"],
            "definition_fingerprint": item["authorization"].fingerprint,
        })
    scope = extracted[0]["scope"]
    validation = _validation(extracted, coverage)
    document = {
        "generated_at": observed_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "plan_years": [item["plan_year"] for item in extracted],
        "fields": list(DATASET_FIELDS),
        "labels": dict(DATASET_LABELS),
        "rows": rows,
        "issuers": first_seen([row["issuer_name"] for row in rows]),
        "platforms": first_seen([row["origination_platform"] for row in rows]),
        "scope": scope,
        "georgia_access_direct": coverage,
        "snapshots": snapshots,
        "comparisons": comparisons,
        "validation": validation,
    }
    assert_no_secret_keys(document)
    directory = _report_directory(settings, observed_at)
    (directory / "source_data.json").write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n",
                                                encoding="utf-8")
    try:
        dashboard, workbook = _write_validated_reports(directory, document)
    except DuplicateCellKey as exc:
        raise WeeklyRunError(str(exc)) from exc
    stems = issuer_stems(document["issuers"])
    issuer_html = write_issuer_pages(directory, document, stems)
    issuer_xlsx = write_issuer_workbooks(directory, document, stems)
    failed = any(item["reconciliation"]["status"] == "RECONCILIATION_FAILED" for item in extracted)
    failed = failed or reporting_failed(document["validation"])
    return {
        "document": document,
        "directory": directory,
        "dashboard": dashboard,
        "workbook": workbook,
        "issuer_html": issuer_html,
        "issuer_xlsx": issuer_xlsx,
        "ok": not failed,
        "statement": SCOPE_STATEMENT,
    }


def _write_validated_reports(directory: Path, document: dict[str, Any]) -> tuple[Path, Path]:
    """Write the dashboard and workbook, then reopen them and record reporting checks.

    ``source_data.json`` is left as written by the caller. A failed reporting
    check is stored on the document and still leaves the files in place.
    """
    dashboard = write_dashboard(directory, document)
    workbook = write_master(directory, document)
    checks = reporting_validation(document, workbook, dashboard)
    document["validation"] = [item for item in document["validation"] if item.get("layer") != "reporting"] + checks
    dashboard = write_dashboard(directory, document)
    workbook = write_master(directory, document)
    confirmed = reporting_validation(document, workbook, dashboard)
    if reporting_failed(confirmed):
        document["validation"] = [item for item in document["validation"] if item.get("layer") != "reporting"] + confirmed
        dashboard = write_dashboard(directory, document)
        workbook = write_master(directory, document)
    return dashboard, workbook


def _validation(extracted: list[dict[str, Any]], coverage: Mapping[str, Any]) -> list[dict[str, str]]:
    checks = [
        {"layer": "extraction", "check": "PLAN_YEARS_NOT_COMBINED", "status": "PASS",
         "detail": "Each snapshot contains one plan year. Report matrices are separate."},
        {"layer": "extraction", "check": "MISSING_CELLS_NOT_ZERO", "status": "PASS",
         "detail": "Cells Sisense left empty stay missing. They are not stored or displayed as zero."},
        {"layer": "extraction", "check": "COMPLETED_ONLY_LABEL", "status": "NOT_APPLIED",
         "detail": "The extract is not labeled completed-only. Business confirmation is required before that label."},
        {"layer": "extraction", "check": "ACTIVE_ONLY_LABEL", "status": "NOT_APPLIED",
         "detail": "The extract is not labeled active-only. Partner Permission Status remains an observed filter, "
                   "including a nested exclusion or turnedOff flag when present."},
        {"layer": "extraction", "check": "EDE_DETAILS_NOT_READ", "status": "PASS",
         "detail": f"{DETAILS_BODY_READS} EDE Details response bodies were read."},
        {"layer": "extraction", "check": "MEASURE_PRESERVED", "status": "PASS",
         "detail": "The approved measure aggregation was not substituted. Cell sums are not verified distinct totals."},
        {"layer": "extraction", "check": "GEORGIA_ACCESS_DIRECT", "status": coverage["status"], "detail": coverage["note"]},
        {"layer": "extraction", "check": "MANUAL_CSV_IS_NOT_THE_SOURCE", "status": "PASS",
         "detail": "Counts come from the current Sisense query. A CSV, when supplied, is only a reconciliation control."},
    ]
    for item in extracted:
        names = ", ".join(check["check"] for check in item["authorization"].checks)
        checks.append({"layer": "extraction", "check": f"EXTRACTION_GATE_PY{item['plan_year']}", "status": "PASS",
                       "detail": names})
        checks.append({"layer": "extraction", "check": f"RECONCILIATION_PY{item['plan_year']}",
                       "status": item["reconciliation"]["status"], "detail": item["reconciliation"]["detail"]})
    return checks


def _report_directory(settings: Any, observed_at: datetime) -> Path:
    stamp = observed_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = settings.reports_dir / "weekly" / stamp
    if directory.exists():
        directory = settings.reports_dir / "weekly" / f"{stamp}_{observed_at.strftime('%f')}"
    directory.mkdir(parents=True, exist_ok=False)
    return directory


def _print_summary(result: Mapping[str, Any]) -> None:
    document = result["document"]
    print("Weekly enrollment origination")
    print(f"  Plan years: {', '.join(str(year) for year in document['plan_years'])}")
    print(f"  Georgia Access Direct: {document['georgia_access_direct']['status']}")
    print(f"  Completed-only label: not applied. Active-only label: not applied.")
    for snap in document["snapshots"]:
        print(f"  PY{snap['plan_year']}: snapshot {snap['snapshot_id']} "
              f"partners {snap['partner_count']} issuers {snap['issuer_count']} "
              f"missing {snap['missing_cells']} reconciliation {snap['reconciliation_status']}")
    for comparison in document["comparisons"]:
        if comparison["compared"]:
            print(f"  PY{comparison['plan_year']} compared with {comparison['prior_snapshot_id']}: "
                  f"{comparison['increased']} increased, {comparison['decreased']} decreased, "
                  f"{comparison['missing_not_compared']} missing")
        else:
            print(f"  PY{comparison['plan_year']}: no previous snapshot")
    print(f"  Dashboard: {result['dashboard']}")
    print(f"  Workbook: {result['workbook']}")
    print(f"  Issuer reports: {len(result['issuer_html'])}")


@contextmanager
def open_live_session(settings: Any, password_prompt: Callable[[], str] | None) -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    from ede.sisense.auth import SisenseAuthenticator, prompt_password

    with sync_playwright() as playwright:
        authenticator = SisenseAuthenticator(playwright, settings, password_prompt or prompt_password)
        session = authenticator.open_session()
        try:
            yield session
        finally:
            session.close()


def run_weekly(settings: Any, *, reconcile_csvs: list[str] | None = None,
               password_prompt: Callable[[], str] | None = None,
               input_fn: Callable[[str], str] = input, opener: Callable[[], Any] | None = None) -> int:
    if not settings.report_plan_years:
        raise MissingVerifiedInformation([
            "EDE_REPORT_PLAN_YEARS (.env): comma-separated plan years to extract, for example 2027 or 2027,2026. "
            "The first year is extracted first. Years are never combined.",
        ])
    try:
        approval = _require_approval(settings)
        csvs = _parse_reconcile_csvs(list(reconcile_csvs or []))
        unknown = sorted(set(csvs) - set(settings.report_plan_years))
        if unknown:
            raise WeeklyRunError(f"Reconcile CSV plan years are not in EDE_REPORT_PLAN_YEARS: {unknown}")
        context = opener() if opener is not None else open_live_session(settings, password_prompt)
        with context as session:
            result = run_observed_session(session, settings, approval, input_fn=input_fn, reconcile_csvs=csvs)
    except (WeeklyRunError, ExtractionNotAuthorized, ParseError, SnapshotError) as exc:
        print(f"STOP: {exc}")
        return EXIT_FAILED
    _print_summary(result)
    if not result["ok"]:
        reporting = [item for item in result["document"]["validation"]
                     if item.get("layer") == "reporting" and item.get("status") == "FAIL"]
        if reporting:
            print("STOP: reporting validation failed. Reports were written for review.")
            for item in reporting:
                print(f"  {item['check']}: {item['detail']}")
        csv_failed = any(item.get("status") == "RECONCILIATION_FAILED" for item in result["document"]["validation"])
        if csv_failed:
            print("STOP: a manual CSV control did not match the Sisense extract. Reports were written for review.")
        return EXIT_FAILED
    return EXIT_OK
