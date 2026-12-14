"""`python -m ede discover`: observe the EDE dashboard and report the target widgets.

Sends no JAQL request of its own. It only reads Request/Response objects the
dashboard already produced in the authenticated context, and only reads the
response body of the aggregate Breakdown widget. Pivot2 WebSocket queries are
evaluated from structural frame records; pivot2 response values are not read.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from ede.config import BREAKDOWN_WIDGET_TITLE, EDE_DETAILS_WIDGET_TITLE, Settings
from ede.discovery.definitions import definition_index
from ede.discovery.evaluate import (
    BLOCKED,
    DiscoveryResult,
    ObservedQuery,
    evaluate_discovery,
    normalize_label,
    payload_from_text,
    widget_reference,
)
from ede.discovery.payload_store import build_payload_record, save_aggregate_response, save_breakdown_payload
from ede.discovery.report import summary_lines, write_reports
from ede.discovery.scroll import (
    controlled_scroll,
    explore_widget_scroll,
    interactive_observe,
    page_pump,
    wait_for_quiet,
)
from ede.sisense.observer import QueryTrafficObserver
from ede.sisense.request_metadata import observed_header_names

logger = logging.getLogger(__name__)


@dataclass
class DiscoveryOutcome:
    result: DiscoveryResult
    json_report: Path
    html_report: Path
    payload_path: Path | None
    response_path: Path | None


def _status(request: Any) -> int | None:
    try:
        response = request.response()
    except Exception:
        return None
    return response.status if response is not None else None


def _response_reader(request: Any) -> Callable[[], str]:
    def read() -> str:
        response = request.response()
        if response is None:
            raise LookupError("no response")
        return response.body().decode("utf-8")
    return read


def observed_queries(observer: QueryTrafficObserver) -> list[ObservedQuery]:
    queries = []
    for sequence, request in enumerate(observer.jaql_requests(), start=1):
        try:
            raw = request.post_data
        except Exception:
            raw = None
        queries.append(ObservedQuery(
            sequence=sequence,
            url=request.url,
            status=_status(request),
            payload=payload_from_text(raw),
            raw_body=raw,
            header_names=observed_header_names(request),
            read_response_text=_response_reader(request),
        ))
    return queries


def definition_bodies(observer: QueryTrafficObserver) -> list[Any]:
    bodies = []
    for request in observer.definition_requests():
        try:
            response = request.response()
            if response is None or response.status != 200:
                continue
            bodies.append(json.loads(response.body().decode("utf-8")))
        except Exception:
            continue
    return bodies


TARGET_TITLES = (BREAKDOWN_WIDGET_TITLE, EDE_DETAILS_WIDGET_TITLE)
INTERACTIVE_PROMPT = ("Interactive window: scroll the dashboard in the browser until both target widgets have "
                      "loaded (do not change filters), then press Enter here. Network events keep being recorded "
                      "while you scroll... ")


def target_widget_ids(definitions: list[Any]) -> dict[str, list[str]]:
    """Target title -> widget ids found in observed dashboard-definition responses."""
    index = definition_index(definitions)
    out: dict[str, list[str]] = {title: [] for title in TARGET_TITLES}
    for ident, widget in index.widgets.items():
        for title in TARGET_TITLES:
            if normalize_label(widget.get("title")) == normalize_label(title):
                out[title].append(ident)
    return out


def targets_observed(observer: QueryTrafficObserver,
                     known_ids: Callable[[], dict[str, list[str]]] = lambda: {}) -> Callable[[], bool]:
    """True once a JAQL request was attributed to each target, by payload title or by definition widget id."""
    wanted = {normalize_label(title): title for title in TARGET_TITLES}

    def check() -> bool:
        ids = known_ids()
        seen: set[str] = set()
        for request in observer.jaql_requests():
            try:
                payload = payload_from_text(request.post_data)
            except Exception:
                continue
            reference = widget_reference(payload.get("widget")) if payload else None
            if not reference:
                continue
            if normalize_label(reference[1]) in wanted:
                seen.add(normalize_label(reference[1]))
            for title, widget_ids in ids.items():
                if reference[0] in widget_ids:
                    seen.add(normalize_label(title))
        return set(wanted) <= seen
    return check


def observe_dashboard(session: Any, settings: Settings, *, interactive: bool,
                      input_fn: Callable[[str], str] = input) -> dict[str, Any]:
    """Observation lifecycle: every wait pumps Playwright so the observer keeps receiving events."""
    observer = session.observer
    pump = page_pump(session.page)
    scroll_settings = settings.scroll
    timeline: dict[str, Any] = {}

    timeline["initial_quiet_reached"] = wait_for_quiet(
        observer, scroll_settings.quiet_ms, max(settings.timeouts.very_slow, scroll_settings.initial_observation_ms),
        pump, min_wait_ms=scroll_settings.initial_observation_ms)
    timeline["jaql_after_initial_observation"] = len(observer.jaql_requests())

    ids: dict[str, list[str]] = {}

    def known_ids() -> dict[str, list[str]]:
        return ids

    ids.update(target_widget_ids(definition_bodies(observer)))
    observer.add_watch_terms([wid for wids in ids.values() for wid in wids] + list(TARGET_TITLES))
    timeline["target_widget_ids_in_definition"] = {title: wids for title, wids in ids.items()}

    scroll = controlled_scroll(session.page, observer, scroll_settings, targets_observed(observer, known_ids),
                               pump, target_widget_ids=[wid for wids in ids.values() for wid in wids])
    timeline["jaql_after_scroll"] = len(observer.jaql_requests())

    scroll["widget_scroll"] = explore_widget_scroll(
        session.page, observer, scroll_settings, ids.get(BREAKDOWN_WIDGET_TITLE, []), BREAKDOWN_WIDGET_TITLE, pump,
        exclude_widget_ids=ids.get(EDE_DETAILS_WIDGET_TITLE, []), exclude_titles=[EDE_DETAILS_WIDGET_TITLE])
    timeline["jaql_after_widget_scroll"] = len(observer.jaql_requests())

    if interactive:
        scroll.update(interactive_observe(pump, observer, scroll_settings.interactive_timeout_seconds,
                                          INTERACTIVE_PROMPT, input_fn))

    timeline["final_quiet_reached"] = wait_for_quiet(
        observer, scroll_settings.quiet_ms,
        max(scroll_settings.max_wait_per_step_ms, scroll_settings.final_observation_ms),
        pump, min_wait_ms=scroll_settings.final_observation_ms)
    observer.stop()
    timeline["jaql_at_stop"] = len(observer.jaql_requests())
    scroll["observation_timeline"] = timeline
    if observer.dropped():
        scroll["requests_not_retained"] = observer.dropped()
    return scroll


def run_discovery(settings: Settings, *, interactive: bool = False, max_scroll_steps: int | None = None,
                  save_response: bool = False, password_prompt: Callable[[], str] | None = None,
                  input_fn: Callable[[str], str] = input) -> DiscoveryOutcome:
    from playwright.sync_api import sync_playwright

    from ede.sisense.auth import SisenseAuthenticator, prompt_password

    if max_scroll_steps is not None:
        settings = replace(settings, scroll=replace(settings.scroll, max_steps=max_scroll_steps))

    with sync_playwright() as playwright:
        authenticator = SisenseAuthenticator(playwright, settings, password_prompt or prompt_password)
        session = authenticator.open_session()
        try:
            observer = session.observer
            scroll = observe_dashboard(session, settings, interactive=interactive, input_fn=input_fn)
            result = evaluate_discovery(
                observed_queries(observer),
                host=settings.host,
                dashboard_id=settings.dashboard_id,
                dashboard_url=settings.dashboard_url,
                definition_bodies=definition_bodies(observer),
                unrecognized_query_paths=observer.unrecognized_query_paths(),
                websocket_paths=observer.websocket_paths(),
                pivot2_evidence=observer.pivot2_evidence(),
                scroll=scroll,
                traffic_diagnostics=observer.diagnostics(),
                business_rules=settings.business_rules,
            )
        finally:
            session.close()

    return persist_outcome(settings, result, save_response=save_response)


def persist_outcome(settings: Settings, result: DiscoveryResult, *, save_response: bool) -> DiscoveryOutcome:
    payload_path = response_path = None
    if result.status != BLOCKED and result.breakdown_query is not None and result.breakdown_query.raw_body:
        record = build_payload_record(raw_body=result.breakdown_query.raw_body, url=result.breakdown_query.url,
                                      host=settings.host, title=BREAKDOWN_WIDGET_TITLE)
        payload_path = save_breakdown_payload(settings.verified_dir, record)
        result.report["saved_payload"] = {"path": "runtime/verified/breakdown_widget.json",
                                          "status": record["status"],
                                          "definition_fingerprint": record["definition_fingerprint"],
                                          "raw_body_sha256": record["raw_body_sha256"]}
        if save_response and result.breakdown_body is not None and result.breakdown_fingerprint:
            response_path = save_aggregate_response(settings.private_dir, result.breakdown_body,
                                                    result.breakdown_fingerprint)
            result.report["saved_aggregate_response"] = "runtime/private/breakdown_aggregate_response.json"
    json_path, html_path = write_reports(settings.reports_dir, result.report)
    for line in summary_lines(result.report):
        print(line)
    logger.info("Discovery report: %s", json_path)
    logger.info("Discovery report (HTML): %s", html_path)
    if payload_path:
        logger.info("Observed Breakdown payload saved for review: runtime/verified/breakdown_widget.json")
    return DiscoveryOutcome(result, json_path, html_path, payload_path, response_path)
