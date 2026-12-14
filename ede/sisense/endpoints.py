"""Endpoint allow-list.

Only the verified Sisense host is in scope. JAQL endpoints follow the path
shape verified by the OE pipeline (``/api/datasources/<datasource>/jaql``);
the datasource segment is taken from the dashboard's own requests, never
assumed. Extraction is pinned to the exact endpoint recorded by discovery.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from ede.sisense.models import UnverifiedEndpointError

JAQL_PATH = re.compile(r"^/api/datasources/(?P<datasource>[^/]+)/jaql$")
DASHBOARD_DEFINITION_PATH = re.compile(
    r"^/api(?:/v1)?/dashboards/(?P<dashboard_id>[0-9A-Fa-f]{24})(?:/widgets)?/?$"
)
QUERY_PATH_HINTS = ("jaql", "pivot")


@dataclass(frozen=True)
class JaqlEndpoint:
    url: str
    path: str
    datasource: str


def parse_jaql_endpoint(url: str, host: str) -> JaqlEndpoint | None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != host or parts.query or parts.fragment:
        return None
    match = JAQL_PATH.match(parts.path)
    if match is None:
        return None
    return JaqlEndpoint(url=f"https://{host}{parts.path}", path=parts.path,
                        datasource=unquote(match.group("datasource")))


def is_dashboard_definition(url: str, host: str, dashboard_id: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != host:
        return False
    match = DASHBOARD_DEFINITION_PATH.match(parts.path)
    return match is not None and match.group("dashboard_id") == dashboard_id


def unrecognized_query_path(url: str, host: str) -> str | None:
    """Path of a same-host request that looks like a query channel but is not a JAQL endpoint."""
    parts = urlsplit(url)
    if parts.netloc != host:
        return None
    lowered = parts.path.lower()
    if JAQL_PATH.match(parts.path) or not any(hint in lowered for hint in QUERY_PATH_HINTS):
        return None
    return parts.path


def assert_allowed_endpoint(url: str, *, host: str, pinned: str) -> JaqlEndpoint:
    """Only the exact JAQL endpoint recorded by discovery may be called."""
    endpoint = parse_jaql_endpoint(url, host)
    if endpoint is None:
        raise UnverifiedEndpointError(f"Refusing endpoint outside the JAQL allow-list: {url!r}")
    if endpoint.url != pinned:
        raise UnverifiedEndpointError(
            f"Refusing endpoint {endpoint.url!r}; only the discovered endpoint {pinned!r} is allowed"
        )
    return endpoint
