from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


class SisenseError(Exception):
    """Base class for all Sisense errors."""


class AuthenticationError(SisenseError):
    """Login failed, session expired, or the request was redirected to login (HTTP 401/3xx)."""


class AuthorizationError(SisenseError):
    """Authenticated but not permitted (HTTP 403)."""


class InvalidJaqlPayloadError(SisenseError):
    """Payload failed local validation or was rejected by Sisense (HTTP 400)."""


class UnverifiedEndpointError(SisenseError):
    """An endpoint outside the allow-list was supplied."""


class TransientSisenseError(SisenseError):
    """A failure that is reasonable to retry (HTTP 502/503/504, landing timeout)."""


class LandingTimeout(TransientSisenseError):
    """Neither the dashboard nor a login form appeared in time."""


class UnexpectedResponseError(SisenseError):
    """An HTTP status that is neither success nor a known retryable/terminal case."""


class ResponseValidationError(SisenseError):
    """The JAQL response did not have the expected structure."""


class BrowserNotAvailableError(SisenseError):
    """The configured installed browser channel could not be launched."""


class RequestMetadataUnavailable(SisenseError):
    """Required request metadata could not be taken from a successful dashboard JAQL request."""


class VerifiedPayloadNotApproved(SisenseError):
    """The discovered payload exists but has not been approved by a reviewer."""


@dataclass(frozen=True)
class JaqlQuery:
    """A JAQL body taken from a reviewed, dashboard-observed request."""

    name: str
    endpoint: str
    body: Mapping[str, Any]
    raw_body: str | None = None


@dataclass(frozen=True)
class JaqlResponse:
    status: int
    body: dict[str, Any]
    duration_seconds: float
    attempts: int
