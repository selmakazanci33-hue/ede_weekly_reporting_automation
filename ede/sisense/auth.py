"""Browser authentication and session lifecycle for Sisense (EDE dashboard).

Readiness is decided from what the page actually does, not from a guessed
title: the dashboard is ready when the page is on the Sisense host at the
configured dashboard id and the dashboard has completed an HTTP 200 JAQL
request (or the optional configured title is visible). A visible password
field means a Sisense login form; a page on another host means external
SSO/MFA, which the operator completes in the headed browser.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal, Sequence
from urllib.parse import urlsplit

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, Request
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from ede.config import MissingVerifiedInformation, Settings
from ede.console import SecureInputUnavailable, StdinBusy, prompt_secret
from ede.files import ensure_private_dir, make_private
from ede.sisense.browser import launch_browser
from ede.sisense.models import AuthenticationError, LandingTimeout
from ede.sisense.observer import QueryTrafficObserver
from ede.sisense.retry import RetryPolicy, run_with_retry

logger = logging.getLogger(__name__)

PageState = Literal["dashboard", "login", "external_sso"]
POLL_SECONDS = 0.5


def prompt_password() -> str:
    return prompt_secret()


@dataclass
class AuthenticatedSession:
    browser: Browser
    context: BrowserContext
    page: Page
    observer: QueryTrafficObserver
    reused_saved_state: bool

    def close(self) -> None:
        try:
            self.context.close()
        finally:
            self.browser.close()


class SisenseAuthenticator:
    def __init__(
        self,
        playwright: Playwright,
        settings: Settings,
        password_prompt: Callable[[], str] = prompt_password,
        extra_observers: Sequence[Any] = (),
        sleep: Callable[[float], None] | None = None,
    ):
        self._playwright = playwright
        self._settings = settings
        self._password_prompt = password_prompt
        self._extra_observers = tuple(extra_observers)
        self._sleep = sleep
        self._navigation_retry = RetryPolicy.from_settings(settings.retry)
        self.observer: QueryTrafficObserver | None = None

    def open_session(self) -> AuthenticatedSession:
        """Return a context that is verified to be on the EDE dashboard as an authenticated user."""
        browser = launch_browser(self._playwright, self._settings.browser_channel, self._settings.headless)
        page: Page | None = None
        try:
            state_path = self._settings.storage_state_path
            if state_path.is_file():
                logger.info("Saved session found; verifying")
                context = self._new_context(browser, storage_state=state_path)
                page = context.new_page()
                try:
                    reused = self._open_dashboard(page) == "dashboard" and self._is_authenticated(page)
                except LandingTimeout:
                    reused = False
                if reused:
                    logger.info("Sisense session verified (saved state)")
                    return AuthenticatedSession(browser, context, page, self.observer, reused_saved_state=True)
                logger.info("Saved session is expired or invalid; discarding it")
                context.close()
                page = None
                state_path.unlink(missing_ok=True)

            context = self._new_context(browser)
            page = context.new_page()
            state = self._open_dashboard(page)
            if state == "login":
                self._login(page)
            elif state == "external_sso":
                self._await_external_sso(page)
            if not self._is_authenticated(page):
                raise AuthenticationError("EDE dashboard did not load as an authenticated user after sign-in")
            logger.info("Authentication successful")
            self._save_state(context)
            return AuthenticatedSession(browser, context, page, self.observer, reused_saved_state=False)
        except KeyboardInterrupt:
            browser.close()
            raise
        except Exception:
            if page is not None:
                self._capture_failure(page)
            browser.close()
            raise

    def _new_context(self, browser: Browser, storage_state: Path | None = None) -> BrowserContext:
        context = browser.new_context(storage_state=str(storage_state)) if storage_state else browser.new_context()
        context.set_default_timeout(self._settings.timeouts.default)
        context.set_default_navigation_timeout(self._settings.timeouts.slow)
        self.observer = QueryTrafficObserver(self._settings.host, self._settings.dashboard_id)
        self.observer.attach(context)
        for observer in self._extra_observers:
            observer.attach(context)
        return context

    def _wait(self, page: Page, seconds: float) -> None:
        """Wait through Playwright so network events keep reaching the observer (never time.sleep in a session)."""
        if self._sleep is not None:
            self._sleep(seconds)
        else:
            page.wait_for_timeout(max(1, int(seconds * 1000)))

    # State detection ---------------------------------------------------------

    def _password_visible(self, page: Page) -> bool:
        try:
            return page.locator(self._settings.login_selectors.password).first.is_visible()
        except PlaywrightError:
            return False

    def _title_visible(self, page: Page) -> bool:
        title = self._settings.dashboard_title
        if not title:
            return False
        try:
            return page.get_by_text(title, exact=True).first.is_visible()
        except PlaywrightError:
            return False

    def _on_dashboard(self, page: Page) -> bool:
        parts = urlsplit(page.url)
        return parts.netloc == self._settings.host and self._settings.dashboard_id in page.url

    def _dashboard_ready(self, page: Page) -> bool:
        if not self._on_dashboard(page) or self._password_visible(page):
            return False
        return self._title_visible(page) or (self.observer is not None and self.observer.has_successful_jaql())

    def classify(self, page: Page) -> PageState | None:
        if self._password_visible(page):
            return "login"
        if self._dashboard_ready(page):
            return "dashboard"
        if urlsplit(page.url).netloc not in ("", self._settings.host):
            return "external_sso"
        return None

    def _wait_for_state(self, page: Page, timeout_ms: int) -> PageState:
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            state = self.classify(page)
            if state is not None:
                return state
            if time.monotonic() >= deadline:
                raise LandingTimeout(
                    f"Neither the EDE dashboard nor a sign-in page was detected within {timeout_ms / 1000:.0f} sec"
                )
            self._wait(page, POLL_SECONDS)

    def _open_dashboard(self, page: Page) -> PageState:
        def attempt(n: int) -> PageState:
            timeout = self._settings.timeouts.for_attempt(n)
            page.goto(self._settings.dashboard_url, wait_until="domcontentloaded", timeout=timeout)
            return self._wait_for_state(page, timeout)

        state = run_with_retry(attempt, policy=self._navigation_retry, description="Dashboard navigation",
                               sleep=lambda seconds: self._wait(page, seconds))
        logger.info("Dashboard navigation landed on: %s", state)
        return state

    def _is_authenticated(self, page: Page) -> bool:
        if urlsplit(page.url).netloc != self._settings.host:
            logger.warning("Page is not on the Sisense host")
            return False
        if self._password_visible(page):
            return False
        if self._settings.dashboard_id not in page.url:
            logger.warning("Configured dashboard id is not in the current URL")
            return False
        if not self._dashboard_ready(page):
            return False
        logger.info("EDE dashboard id %s is loaded", self._settings.dashboard_id)
        return True

    # Sign-in ------------------------------------------------------------------

    def _await_external_sso(self, page: Page) -> None:
        if self._settings.headless:
            raise AuthenticationError(
                "Single sign-on page detected while SISENSE_HEADLESS=true; interactive SSO/MFA requires a "
                "headed browser. Set SISENSE_HEADLESS=false and complete sign-in in the browser window."
            )
        wait = self._settings.sso_wait_seconds
        logger.info("Single sign-on page detected. Complete sign-in (and MFA) in the browser window; "
                    "waiting up to %d sec", wait)
        deadline = time.monotonic() + wait
        renavigated = False
        while time.monotonic() < deadline:
            if self._password_visible(page):
                self._login(page)
                return
            if self._dashboard_ready(page):
                return
            parts = urlsplit(page.url)
            if not renavigated and parts.netloc == self._settings.host and not self._on_dashboard(page):
                renavigated = True
                logger.info("Signed in on the Sisense host; returning to the EDE dashboard")
                page.goto(self._settings.dashboard_url, wait_until="domcontentloaded",
                          timeout=self._settings.timeouts.slow)
            self._wait(page, POLL_SECONDS)
        raise AuthenticationError(f"Sign-in was not completed within {wait} sec")

    def _login(self, page: Page) -> None:
        selectors = self._settings.login_selectors
        if not selectors.email:
            raise MissingVerifiedInformation([
                "SISENSE_LOGIN_EMAIL_SELECTOR (.env): a verified CSS selector for the email/username field "
                "on the Sisense login page",
            ])
        if not self._settings.email:
            raise MissingVerifiedInformation(["SISENSE_EMAIL (.env): the Sisense login email"])

        timeouts = self._settings.timeouts
        email_field = page.locator(selectors.email).first
        password_field = page.locator(selectors.password).first
        try:
            email_field.wait_for(state="visible", timeout=timeouts.short)
        except PlaywrightTimeoutError as exc:
            raise AuthenticationError(
                "Login form detected but the configured email field is not visible; check SISENSE_LOGIN_EMAIL_SELECTOR"
            ) from exc

        logger.info("Login form detected; credentials required")
        try:
            password = self._password_prompt()
        except (SecureInputUnavailable, StdinBusy) as exc:
            raise AuthenticationError(str(exc)) from None
        if not password:
            raise AuthenticationError("No password entered")
        try:
            email_field.fill(self._settings.email, timeout=timeouts.short)
            password_field.fill(password, timeout=timeouts.short)
        finally:
            del password

        def is_submission(request: Request) -> bool:
            return request.method == "POST" or request.is_navigation_request()

        try:
            with page.expect_event("request", predicate=is_submission, timeout=timeouts.short):
                if selectors.submit:
                    page.locator(selectors.submit).first.click(timeout=timeouts.short)
                else:
                    password_field.press("Enter", timeout=timeouts.short)
        except PlaywrightTimeoutError as exc:
            if selectors.submit:
                raise AuthenticationError("Clicking SISENSE_LOGIN_SUBMIT_SELECTOR did not submit the login form") from exc
            raise MissingVerifiedInformation([
                "SISENSE_LOGIN_SUBMIT_SELECTOR (.env): pressing Enter did not submit the login form",
            ]) from exc
        logger.info("Credentials submitted; waiting for the dashboard (complete MFA in the browser if prompted)")

        deadline = time.monotonic() + max(timeouts.very_slow / 1000, self._settings.sso_wait_seconds)
        while time.monotonic() < deadline:
            if self._dashboard_ready(page):
                return
            self._wait(page, POLL_SECONDS)
        raise AuthenticationError("EDE dashboard did not load after login")

    # Persistence / artifacts -------------------------------------------------

    def _save_state(self, context: BrowserContext) -> None:
        path = self._settings.storage_state_path
        ensure_private_dir(path.parent)
        context.storage_state(path=str(path))
        make_private(path)
        logger.info("Session state saved under runtime/auth (never commit or copy this file)")

    def _capture_failure(self, page: Page) -> None:
        if not self._settings.failure_screenshots:
            logger.info("Failure screenshot skipped (EDE_FAILURE_SCREENSHOTS=false; the dashboard can show "
                        "consumer-level data)")
            return
        try:
            artifacts = ensure_private_dir(self._settings.artifacts_dir)
            if self._password_visible(page):
                page.locator(self._settings.login_selectors.password).first.fill("", timeout=self._settings.timeouts.short)
            path = artifacts / f"auth_failure_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            page.screenshot(path=str(path), timeout=self._settings.timeouts.short)
            make_private(path)
            logger.error("Failure screenshot saved: %s", path.name)
        except PlaywrightError as exc:
            logger.warning("Could not capture failure screenshot: %s", type(exc).__name__)
