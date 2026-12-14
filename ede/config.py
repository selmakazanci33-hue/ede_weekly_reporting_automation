"""Runtime configuration for the EDE weekly reporting automation.

Verified constants (Sisense host, login password selector, target widget
titles supplied by the business owner) live here. Everything
environment-specific is read from ``.env``. Nothing here is a credential.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from dotenv import load_dotenv

from ede.extraction.plan_years import PlanYearError, parse_plan_years

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Same Sisense host the OE pipeline verified. The EDE dashboard must be on it.
VERIFIED_BASE_URL = "https://gahixreports.getinsured.com"
VERIFIED_PASSWORD_SELECTOR = "#password"

SUPPORTED_BROWSER_CHANNELS = frozenset({"msedge", "chrome"})
DEFAULT_BROWSER_CHANNEL = "msedge"

BREAKDOWN_WIDGET_TITLE = "Breakdown of Enrollments by EDE and Issuer"
EDE_DETAILS_WIDGET_TITLE = "EDE Details"

LOG_FORMATS = frozenset({"text", "json"})

_DASHBOARD_ID = re.compile(r"/dashboards/([0-9A-Fa-f]{24})(?:[/?#]|$)")


class ConfigurationError(Exception):
    """Configuration is present but invalid."""


class MissingVerifiedInformation(ConfigurationError):
    """Required verified information has not been supplied."""

    def __init__(self, items: list[str]):
        self.items = list(items)
        super().__init__(
            "Missing verified information:\n" + "\n".join(f"  - {item}" for item in self.items)
        )


@dataclass(frozen=True)
class Timeouts:
    """Timeout tiers in milliseconds."""

    short: int = 10_000
    default: int = 30_000
    slow: int = 60_000
    very_slow: int = 120_000

    def for_attempt(self, attempt: int) -> int:
        tiers = (self.default, self.slow, self.very_slow)
        return tiers[min(max(attempt, 1), len(tiers)) - 1]


@dataclass(frozen=True)
class RetrySettings:
    max_attempts: int = 3
    backoff_seconds: tuple[float, ...] = (2.0, 5.0, 10.0)
    jitter_ratio: float = 0.2


@dataclass(frozen=True)
class LoginSelectors:
    email: str | None
    password: str
    submit: str | None


@dataclass(frozen=True)
class ScrollSettings:
    max_steps: int = 12
    step_pixels: int = 700
    quiet_ms: int = 2_500
    max_wait_per_step_ms: int = 20_000
    min_wait_per_step_ms: int = 3_000
    initial_observation_ms: int = 10_000
    final_observation_ms: int = 5_000
    interactive_timeout_seconds: int = 600
    widget_scroll_enabled: bool = True
    horizontal_max_steps: int = 20
    horizontal_step_pixels: int = 400
    horizontal_min_wait_ms: int = 2_000
    nested_vertical_max_steps: int = 10
    max_widget_containers: int = 4
    widget_scroll_max_seconds: int = 240


@dataclass(frozen=True)
class BusinessRules:
    """Reviewer expectations used only to flag filter discrepancies; never applied to the dashboard."""

    expected_plan_year: str | None = None
    expected_permission_status: str = "ACTIVE"


@dataclass(frozen=True)
class Settings:
    base_url: str
    email: str | None
    dashboard_url: str
    dashboard_id: str
    dashboard_title: str | None
    headless: bool
    browser_channel: str
    timeouts: Timeouts
    retry: RetrySettings
    login_selectors: LoginSelectors
    scroll: ScrollSettings
    business_rules: BusinessRules
    sso_wait_seconds: int
    failure_screenshots: bool
    log_format: str
    storage_state_path: Path
    artifacts_dir: Path
    logs_dir: Path
    reports_dir: Path
    verified_dir: Path
    private_dir: Path
    report_plan_years: tuple[int, ...] = ()

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).netloc


class _Env:
    def __init__(self, environ: Mapping[str, str]):
        self._environ = environ

    def str(self, name: str, default: str | None = None) -> str | None:
        value = self._environ.get(name)
        if value is None or not value.strip():
            return default
        return value.strip()

    def int(self, name: str, default: int) -> int:
        raw = self.str(name)
        if raw is None:
            return default
        try:
            value = int(raw.replace("_", ""))
        except ValueError as exc:
            raise ConfigurationError(f"{name} must be an integer, got {raw!r}") from exc
        if value <= 0:
            raise ConfigurationError(f"{name} must be positive, got {value}")
        return value

    def float(self, name: str, default: float) -> float:
        raw = self.str(name)
        if raw is None:
            return default
        try:
            value = float(raw)
        except ValueError as exc:
            raise ConfigurationError(f"{name} must be a number, got {raw!r}") from exc
        if value < 0:
            raise ConfigurationError(f"{name} must not be negative, got {value}")
        return value

    def bool(self, name: str, default: bool) -> bool:
        raw = self.str(name)
        if raw is None:
            return default
        lowered = raw.lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        raise ConfigurationError(f"{name} must be true/false, got {raw!r}")

    def backoff(self, name: str, default: tuple[float, ...]) -> tuple[float, ...]:
        raw = self.str(name)
        if raw is None:
            return default
        try:
            values = tuple(float(part) for part in raw.split(",") if part.strip())
        except ValueError as exc:
            raise ConfigurationError(f"{name} must be comma-separated seconds, got {raw!r}") from exc
        if not values or any(v < 0 for v in values):
            raise ConfigurationError(f"{name} must contain non-negative values, got {raw!r}")
        return values

    def path(self, name: str, default: Path, root: Path) -> Path:
        raw = self.str(name)
        if raw is None:
            return default
        path = Path(raw).expanduser()
        return path if path.is_absolute() else root / path


def dashboard_id_from_url(url: str) -> str | None:
    match = _DASHBOARD_ID.search(urlsplit(url).path + "/")
    return match.group(1) if match else None


def _validate_base_url(raw: str) -> str:
    base_url = raw.rstrip("/")
    if base_url != VERIFIED_BASE_URL:
        raise ConfigurationError(
            f"SISENSE_BASE_URL must be the verified base URL {VERIFIED_BASE_URL!r}, got {raw!r}"
        )
    return base_url


def _validate_dashboard_url(url: str, base_url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != urlsplit(base_url).netloc:
        raise ConfigurationError(
            f"EDE_DASHBOARD_URL must be an https URL on {urlsplit(base_url).netloc}, got {url!r}"
        )
    return url


def load_settings(
    env_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
    project_root: Path = PROJECT_ROOT,
) -> Settings:
    if environ is None:
        load_dotenv(env_file or project_root / ".env", override=False)
        environ = os.environ
    env = _Env(environ)

    base_url = _validate_base_url(env.str("SISENSE_BASE_URL", VERIFIED_BASE_URL))
    dashboard_url = env.str("EDE_DASHBOARD_URL")
    if not dashboard_url:
        raise MissingVerifiedInformation([
            "EDE_DASHBOARD_URL (.env): the exact browser address-bar URL of the EDE dashboard "
            "(copy it from the browser, do not construct it)",
        ])
    dashboard_url = _validate_dashboard_url(dashboard_url, base_url)

    url_id = dashboard_id_from_url(dashboard_url)
    configured_id = env.str("EDE_DASHBOARD_ID")
    if configured_id and url_id and configured_id != url_id:
        raise ConfigurationError(
            f"EDE_DASHBOARD_ID {configured_id!r} does not match the id in EDE_DASHBOARD_URL ({url_id!r})"
        )
    dashboard_id = configured_id or url_id
    if not dashboard_id:
        raise MissingVerifiedInformation([
            "EDE_DASHBOARD_ID (.env): the dashboard id could not be read from EDE_DASHBOARD_URL; "
            "copy it from the address bar",
        ])

    browser_channel = env.str("PLAYWRIGHT_BROWSER_CHANNEL", DEFAULT_BROWSER_CHANNEL).lower()
    if browser_channel not in SUPPORTED_BROWSER_CHANNELS:
        raise ConfigurationError(
            f"PLAYWRIGHT_BROWSER_CHANNEL must be one of {sorted(SUPPORTED_BROWSER_CHANNELS)}, "
            f"got {browser_channel!r}"
        )

    log_format = env.str("EDE_LOG_FORMAT", "text").lower()
    if log_format not in LOG_FORMATS:
        raise ConfigurationError(f"EDE_LOG_FORMAT must be one of {sorted(LOG_FORMATS)}, got {log_format!r}")

    runtime = project_root / "runtime"
    try:
        report_plan_years = parse_plan_years(env.str("EDE_REPORT_PLAN_YEARS"))
    except PlanYearError as exc:
        raise ConfigurationError(f"EDE_REPORT_PLAN_YEARS: {exc}") from exc
    return Settings(
        base_url=base_url,
        email=env.str("SISENSE_EMAIL"),
        dashboard_url=dashboard_url,
        dashboard_id=dashboard_id,
        dashboard_title=env.str("EDE_DASHBOARD_TITLE"),
        headless=env.bool("SISENSE_HEADLESS", False),
        browser_channel=browser_channel,
        timeouts=Timeouts(
            short=env.int("SHORT_TIMEOUT", 10_000),
            default=env.int("DEFAULT_TIMEOUT", 30_000),
            slow=env.int("SLOW_TIMEOUT", 60_000),
            very_slow=env.int("VERY_SLOW_TIMEOUT", 120_000),
        ),
        retry=RetrySettings(
            max_attempts=env.int("JAQL_MAX_ATTEMPTS", 3),
            backoff_seconds=env.backoff("JAQL_BACKOFF_SECONDS", (2.0, 5.0, 10.0)),
            jitter_ratio=env.float("JAQL_BACKOFF_JITTER", 0.2),
        ),
        login_selectors=LoginSelectors(
            email=env.str("SISENSE_LOGIN_EMAIL_SELECTOR"),
            password=env.str("SISENSE_LOGIN_PASSWORD_SELECTOR", VERIFIED_PASSWORD_SELECTOR),
            submit=env.str("SISENSE_LOGIN_SUBMIT_SELECTOR"),
        ),
        scroll=ScrollSettings(
            max_steps=env.int("EDE_SCROLL_MAX_STEPS", 12),
            step_pixels=env.int("EDE_SCROLL_STEP_PIXELS", 700),
            quiet_ms=env.int("EDE_SCROLL_QUIET_MS", 2_500),
            max_wait_per_step_ms=env.int("EDE_SCROLL_MAX_WAIT_MS", 20_000),
            min_wait_per_step_ms=env.int("EDE_SCROLL_MIN_WAIT_MS", 3_000),
            initial_observation_ms=env.int("EDE_INITIAL_OBSERVATION_MS", 10_000),
            final_observation_ms=env.int("EDE_FINAL_OBSERVATION_MS", 5_000),
            interactive_timeout_seconds=env.int("EDE_INTERACTIVE_TIMEOUT_SECONDS", 600),
            widget_scroll_enabled=env.bool("EDE_WIDGET_SCROLL_ENABLED", True),
            horizontal_max_steps=env.int("EDE_HSCROLL_MAX_STEPS", 20),
            horizontal_step_pixels=env.int("EDE_HSCROLL_STEP_PIXELS", 400),
            horizontal_min_wait_ms=env.int("EDE_HSCROLL_MIN_WAIT_MS", 2_000),
            nested_vertical_max_steps=env.int("EDE_WIDGET_VSCROLL_MAX_STEPS", 10),
            max_widget_containers=env.int("EDE_WIDGET_MAX_SCROLL_CONTAINERS", 4),
            widget_scroll_max_seconds=env.int("EDE_WIDGET_SCROLL_MAX_SECONDS", 240),
        ),
        business_rules=BusinessRules(
            expected_plan_year=env.str("EDE_EXPECTED_PLAN_YEAR"),
            expected_permission_status=env.str("EDE_EXPECTED_PERMISSION_STATUS", "ACTIVE"),
        ),
        sso_wait_seconds=env.int("SISENSE_SSO_WAIT_SECONDS", 300),
        failure_screenshots=env.bool("EDE_FAILURE_SCREENSHOTS", False),
        log_format=log_format,
        storage_state_path=runtime / "auth" / "sisense_state.json",
        artifacts_dir=runtime / "artifacts",
        logs_dir=runtime / "logs",
        reports_dir=env.path("REPORTS_DIR", project_root / "reports", project_root),
        verified_dir=runtime / "verified",
        private_dir=runtime / "private",
        report_plan_years=report_plan_years,
    )
