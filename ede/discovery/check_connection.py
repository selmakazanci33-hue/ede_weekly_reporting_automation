"""`python -m ede check-connection`: authenticate and confirm the dashboard's own JAQL traffic.

Sends no JAQL request. Reports only names, statuses, and booleans.
"""

from __future__ import annotations

import logging
from typing import Callable

from ede.config import Settings
from ede.discovery.scroll import page_pump, wait_for_quiet
from ede.sisense.endpoints import parse_jaql_endpoint
from ede.sisense.models import RequestMetadataUnavailable
from ede.sisense.request_metadata import csrf_header_matches_context_cookie, headers_from_requests

logger = logging.getLogger(__name__)


def run_check_connection(settings: Settings, password_prompt: Callable[[], str] | None = None) -> bool:
    from playwright.sync_api import sync_playwright

    from ede.sisense.auth import SisenseAuthenticator, prompt_password

    with sync_playwright() as playwright:
        session = SisenseAuthenticator(playwright, settings, password_prompt or prompt_password).open_session()
        try:
            observer = session.observer
            wait_for_quiet(observer, settings.scroll.quiet_ms, settings.timeouts.default, page_pump(session.page),
                           min_wait_ms=settings.scroll.initial_observation_ms)
            observer.stop()
            requests = observer.jaql_requests()
            endpoints = sorted({e.path for e in (parse_jaql_endpoint(r.url, settings.host) for r in requests) if e})
            try:
                forwarded = headers_from_requests(requests)
                csrf_ok = csrf_header_matches_context_cookie(forwarded, session.context, settings.base_url + "/")
                header_names = forwarded.names()
            except RequestMetadataUnavailable:
                csrf_ok, header_names = False, []
            print("Connection check")
            print(f"  Session reused from saved state: {session.reused_saved_state}")
            print(f"  Dashboard id loaded: {settings.dashboard_id}")
            print(f"  Dashboard JAQL requests observed: {len(requests)}")
            print(f"  JAQL endpoints observed: {endpoints or 'none'}")
            print(f"  Successful dashboard JAQL observed: {observer.has_successful_jaql()}")
            print(f"  Request metadata header names: {header_names or 'none'}")
            print(f"  CSRF header matches session cookie: {csrf_ok}")
            ok = observer.has_successful_jaql() and csrf_ok
            print(f"  Result: {'PASS' if ok else 'FAIL'}")
            return ok
        finally:
            session.close()
