"""Request metadata taken from the dashboard's own successful JAQL request.

Header names are the allow-list verified in the OE pipeline on the same
Sisense host. Values are read at runtime from the observed browser request,
held in memory only, and never logged or persisted.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping
from urllib.parse import unquote

from ede.sisense.models import RequestMetadataUnavailable

FORWARDED_HEADER_NAMES = (
    "x-xsrf-token",
    "x-sisense-origin",
    "x-tenant-id",
    "internal",
    "origin",
    "referer",
)
REQUIRED_HEADER_NAME = "x-xsrf-token"
PAIRED_COOKIE_NAME = "XSRF-TOKEN"


class ForwardedHeaders:
    """Allow-listed header values held in memory; repr/str expose names only."""

    __slots__ = ("_values",)

    def __init__(self, values: Mapping[str, str]):
        unexpected = set(values) - set(FORWARDED_HEADER_NAMES)
        if unexpected:
            raise ValueError(f"Headers outside the verified allow-list: {sorted(unexpected)}")
        self._values = dict(values)

    def names(self) -> list[str]:
        return sorted(self._values)

    def as_headers(self) -> dict[str, str]:
        return dict(self._values)

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def __repr__(self) -> str:
        return f"ForwardedHeaders(names={self.names()})"

    __str__ = __repr__


def headers_from_requests(requests: Iterable[Any], endpoint_url: str | None = None) -> ForwardedHeaders:
    """Allow-listed headers from the first HTTP 200 dashboard JAQL POST (optionally to ``endpoint_url``)."""
    for request in requests:
        try:
            if endpoint_url is not None and request.url != endpoint_url:
                continue
            response = request.response()
            if response is None or response.status != 200:
                continue
            headers = {name.lower(): value for name, value in request.all_headers().items()}
        except Exception:
            continue
        if REQUIRED_HEADER_NAME not in headers:
            continue
        return ForwardedHeaders({name: headers[name] for name in FORWARDED_HEADER_NAMES if name in headers})
    raise RequestMetadataUnavailable(
        "No successful (HTTP 200) dashboard JAQL request with the verified CSRF header was observed "
        "in the authenticated BrowserContext; refusing to send a JAQL request"
    )


def observed_header_names(request: Any) -> list[str]:
    """Header names (never values) of an observed request, for the discovery report."""
    try:
        return sorted(name.lower() for name in request.all_headers())
    except Exception:
        return []


def csrf_header_matches_context_cookie(forwarded: ForwardedHeaders, context: Any, url: str) -> bool:
    header_value = forwarded.get(REQUIRED_HEADER_NAME)
    cookie_values = [c.get("value") for c in context.cookies([url]) if c.get("name") == PAIRED_COOKIE_NAME]
    if header_value is None or len(cookie_values) != 1 or cookie_values[0] is None:
        return False
    return unquote(header_value) == unquote(cookie_values[0])
