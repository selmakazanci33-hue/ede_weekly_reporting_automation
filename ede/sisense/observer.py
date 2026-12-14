"""Passive observation of the dashboard's own network traffic.

Event handlers only store Request references, counters, URL patterns, and
structural WebSocket frame records (frame text is never kept; client-sent pivot2
query JAQL is held in memory for evaluation, like REST JAQL request bodies).
Bodies, headers, and Request/Response methods are read later from the main
flow, never inside a handler, and response bodies are only read for the
aggregate widget.

Playwright's sync API delivers these events only while the main flow is
inside a Playwright call. Every wait in a session must therefore go through
``page.wait_for_timeout``/``wait_for_event`` (see ``ede.discovery.scroll``);
a ``time.sleep`` or blocking ``input()`` leaves events undelivered.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from ede.extraction.schema import merge_profiles, profile_message
from ede.sisense.endpoints import is_dashboard_definition, parse_jaql_endpoint, unrecognized_query_path
from ede.sisense.websocket_frames import OTHER_EVENT, ROOT_NAMESPACE, parse_frame, shape

MAX_QUERY_REQUESTS = 300
MAX_DEFINITION_REQUESTS = 10
MAX_RECORDED_PATHS = 50
MAX_PATTERNS = 100
MAX_FRAME_RECORDS = 500
MAX_PIVOT_QUERIES = 30
MAX_SHAPE_FRAME_BYTES = 2_000_000
MAX_TIMELINE_FRAMES = 80
TRACKED_RESOURCE_TYPES = frozenset({"xhr", "fetch", "eventsource", "websocket"})

_DATASOURCE_SEGMENT = re.compile(r"^/api/datasources/[^/]+/")
_SEGMENT_RULES = (
    (re.compile(r"^[0-9a-fA-F]{24}$"), "{id}"),
    (re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"), "{uuid}"),
    (re.compile(r"^\d+$"), "{n}"),
    (re.compile(r"^[A-Za-z0-9_\-.=]{32,}$"), "{token}"),
)


def path_pattern(path: str) -> str:
    """URL path with ids, numbers, and token-like segments replaced; never includes query strings."""
    path = _DATASOURCE_SEGMENT.sub("/api/datasources/{datasource}/", path)
    segments = []
    for segment in path.split("/"):
        for rule, placeholder in _SEGMENT_RULES:
            if segment and not segment.startswith("{") and rule.match(segment):
                segment = placeholder
                break
        segments.append(segment)
    return "/".join(segments)


class QueryTrafficObserver:
    def __init__(self, host: str, dashboard_id: str, clock: Callable[[], float] = time.monotonic,
                 watch_terms: Iterable[str] = ()):
        self._host = host
        self._dashboard_id = dashboard_id
        self._clock = clock
        self._lock = threading.Lock()
        self._jaql: list[Any] = []
        self._definitions: list[Any] = []
        self._unrecognized: list[str] = []
        self._websockets: dict[str, dict[str, Any]] = {}
        self._frames: list[dict[str, Any]] = []
        self._frames_truncated = 0
        self._pivot_queries: list[dict[str, Any]] = []
        self._pivot_responses: dict[str, dict[str, Any]] = {}
        self._pivot_messages: dict[str, list[tuple[str, Any]]] = {}
        self._patterns: dict[tuple[str, str], dict[str, Any]] = {}
        self._watch_terms: set[str] = {term for term in watch_terms if term}
        self._in_flight = 0
        self._attached_at: float | None = None
        self._last_activity = clock()
        self._first_jaql_at: float | None = None
        self._last_jaql_at: float | None = None
        self._jaql_requests_seen = 0
        self._tracked_requests_seen = 0
        self._off_host_requests = 0
        self._events_after_stop = 0
        self._frames_after_stop = 0
        self._pending_attachments: dict[str, list[Any]] = {}
        self._dropped = 0
        self._stopped = False
        self._has_success: bool | None = None

    # Attachment -------------------------------------------------------------

    def attach(self, context: Any) -> None:
        """Register on the context before any page navigates, so the first widget requests are seen."""
        self._attached_at = self._clock()
        context.on("request", self._on_request)
        context.on("requestfinished", self._on_finished)
        context.on("requestfailed", self._on_failed)
        context.on("response", self._on_response)
        context.on("page", self._attach_page)
        for page in getattr(context, "pages", []):
            self._attach_page(page)

    def _attach_page(self, page: Any) -> None:
        page.on("websocket", self._on_websocket)

    def add_watch_terms(self, terms: Iterable[str]) -> None:
        """Strings (widget ids/titles) whose presence in *sent* websocket frames is counted, never stored."""
        with self._lock:
            self._watch_terms.update(term for term in terms if term)

    # Handlers (cheap, no driver calls) -----------------------------------------

    def _is_query(self, request: Any) -> bool:
        return request.method == "POST" and parse_jaql_endpoint(request.url, self._host) is not None

    def _pattern_entry(self, method: str, url: str) -> dict[str, Any] | None:
        parts = urlsplit(url)
        key = (method, path_pattern(parts.path))
        entry = self._patterns.get(key)
        if entry is None:
            if len(self._patterns) >= MAX_PATTERNS:
                return None
            entry = self._patterns[key] = {
                "requests": 0, "finished": 0, "failed": 0, "statuses": Counter(),
                "jaql_allowlisted": parse_jaql_endpoint(url, self._host) is not None,
            }
        return entry

    def _tracked(self, request: Any) -> bool:
        if urlsplit(request.url).netloc != self._host:
            return False
        return (getattr(request, "resource_type", "fetch") in TRACKED_RESOURCE_TYPES
                or request.method != "GET" or urlsplit(request.url).path.startswith("/api/"))

    def _on_request(self, request: Any) -> None:
        if self._stopped:
            self._events_after_stop += 1
            return
        try:
            with self._lock:
                self._last_activity = self._clock()
                if urlsplit(request.url).netloc != self._host:
                    self._off_host_requests += 1
                elif self._tracked(request):
                    self._tracked_requests_seen += 1
                    entry = self._pattern_entry(request.method, request.url)
                    if entry is not None:
                        entry["requests"] += 1
                if self._is_query(request):
                    self._in_flight += 1
                    self._jaql_requests_seen += 1
                    now = self._clock()
                    self._first_jaql_at = self._first_jaql_at if self._first_jaql_at is not None else now
                    self._last_jaql_at = now
                elif request.method == "POST":
                    path = unrecognized_query_path(request.url, self._host)
                    if path is not None and path not in self._unrecognized and len(self._unrecognized) < MAX_RECORDED_PATHS:
                        self._unrecognized.append(path)
        except Exception:
            pass

    def _on_finished(self, request: Any) -> None:
        if self._stopped:
            self._events_after_stop += 1
            return
        try:
            with self._lock:
                self._last_activity = self._clock()
                if self._tracked(request):
                    entry = self._pattern_entry(request.method, request.url)
                    if entry is not None:
                        entry["finished"] += 1
                if self._is_query(request):
                    self._in_flight = max(0, self._in_flight - 1)
                    if len(self._jaql) < MAX_QUERY_REQUESTS:
                        self._jaql.append(request)
                        self._has_success = None
                    else:
                        self._dropped += 1
                elif request.method == "GET" and is_dashboard_definition(request.url, self._host, self._dashboard_id):
                    if len(self._definitions) < MAX_DEFINITION_REQUESTS:
                        self._definitions.append(request)
        except Exception:
            pass

    def _on_failed(self, request: Any) -> None:
        if self._stopped:
            self._events_after_stop += 1
            return
        try:
            with self._lock:
                self._last_activity = self._clock()
                if self._tracked(request):
                    entry = self._pattern_entry(request.method, request.url)
                    if entry is not None:
                        entry["failed"] += 1
                if self._is_query(request):
                    self._in_flight = max(0, self._in_flight - 1)
        except Exception:
            pass

    def _on_response(self, response: Any) -> None:
        if self._stopped:
            return
        try:
            request = response.request
            if not self._tracked(request):
                return
            with self._lock:
                entry = self._pattern_entry(request.method, request.url)
                if entry is not None:
                    entry["statuses"][str(response.status)] += 1
        except Exception:
            pass

    def _on_websocket(self, websocket: Any) -> None:
        if self._stopped:
            return
        try:
            parts = urlsplit(websocket.url)
            with self._lock:
                if parts.path not in self._websockets and len(self._websockets) >= MAX_RECORDED_PATHS:
                    return
                stats = self._websockets.setdefault(parts.path, {
                    "same_host": int(parts.netloc == self._host), "connections": 0, "frames_sent": 0,
                    "frames_received": 0, "bytes_received": 0, "sent_frames_mentioning_targets": 0,
                    "categories": Counter(), "namespaces": Counter(), "namespace_categories": {},
                })
                stats["connections"] += 1
                self._last_activity = self._clock()
            path = path_pattern(parts.path)
            websocket.on("framesent", lambda payload: self._on_frame_sent(stats, path, payload))
            websocket.on("framereceived", lambda payload: self._on_frame_received(stats, path, payload))
        except Exception:
            pass

    def _offset_ms(self, value: float) -> int | None:
        return int((value - self._attached_at) * 1000) if self._attached_at is not None else None

    def _record_frame(self, stats: dict[str, Any], path: str, direction: str, payload: Any) -> None:
        """Structural record only; the frame text is not kept (see websocket_frames)."""
        info, argument = parse_frame(payload, direction)
        now = self._clock()
        info["t_ms"] = self._offset_ms(now)
        info["path"] = path
        label = f"{direction}:{info['category']}"
        stats["categories"][label] += 1
        if info.get("namespace"):
            stats["namespaces"][info["namespace"]] += 1
        if info.get("socket"):
            namespace = info.get("namespace", ROOT_NAMESPACE)
            stats["namespace_categories"].setdefault(namespace, Counter())[label] += 1
        if len(self._frames) < MAX_FRAME_RECORDS:
            self._frames.append(info)
        else:
            self._frames_truncated += 1
        guid = info.get("guid")
        if info["category"] == "binary":
            pending = self._pending_attachments.get(path)
            chain = self._pivot_responses.get(pending[0]) if pending else None
            if chain is not None:
                chain["frames"] += 1
                chain["bytes"] += info["size"]
                chain["binary_attachment_frames"] += 1
                pending[1] -= 1
                if pending[1] <= 0:
                    del self._pending_attachments[path]
            return
        if info["category"] == "pivot_query" and argument is not None:
            if len(self._pivot_queries) < MAX_PIVOT_QUERIES:
                self._pivot_queries.append({"guid": guid, "t_ms": info["t_ms"], "path": path,
                                            "namespace": info.get("namespace"), "jaql": argument})
        elif guid and direction == "received" and (info["category"].startswith("pivot_")
                                                   or info["category"] == OTHER_EVENT):
            chain = self._pivot_responses.get(guid)
            if chain is None:
                if len(self._pivot_responses) >= MAX_PIVOT_QUERIES:
                    return
                chain = self._pivot_responses[guid] = {"categories": Counter(), "order": [], "frames": 0,
                                                       "bytes": 0, "first_ms": info["t_ms"], "shapes": {},
                                                       "envelopes": Counter(), "correlation_formats": set(),
                                                       "binary_attachment_frames": 0, "profiles": {},
                                                       "profiles_skipped": 0}
            known = info["category"] != OTHER_EVENT
            message_type = info["category"][len("pivot_"):] if known else "unknown_type"
            chain["envelopes"][info.get("envelope", "event_name")] += 1
            chain["correlation_formats"].add(info.get("correlation_format", "uuid"))
            if info.get("binary_attachments"):
                self._pending_attachments[path] = [guid, info["binary_attachments"]]
            chain["categories"][message_type] += 1
            if message_type not in chain["order"]:
                chain["order"].append(message_type)
            chain["frames"] += 1
            chain["bytes"] += info["size"]
            chain["last_ms"] = info["t_ms"]
            if known and message_type not in chain["shapes"] and info["size"] <= MAX_SHAPE_FRAME_BYTES:
                chain["shapes"][message_type] = shape(argument)
            if known and info["size"] <= MAX_SHAPE_FRAME_BYTES:
                chain["profiles"][message_type] = merge_profiles(chain["profiles"].get(message_type),
                                                                 profile_message(message_type, argument))
            elif known:
                chain["profiles_skipped"] += 1
            if known and info["size"] <= MAX_SHAPE_FRAME_BYTES:
                bucket = self._pivot_messages.setdefault(guid, [])
                if len(bucket) < 10_000:
                    bucket.append((message_type, argument))

    def _on_frame_sent(self, stats: dict[str, Any], path: str, payload: Any) -> None:
        if self._stopped:
            self._frames_after_stop += 1
            return
        try:
            text = payload if isinstance(payload, str) else bytes(payload).decode("utf-8", "ignore")
            with self._lock:
                stats["frames_sent"] += 1
                if any(term in text for term in self._watch_terms):
                    stats["sent_frames_mentioning_targets"] += 1
                self._last_activity = self._clock()
                self._record_frame(stats, path, "sent", payload)
        except Exception:
            pass

    def _on_frame_received(self, stats: dict[str, Any], path: str, payload: Any) -> None:
        if self._stopped:
            self._frames_after_stop += 1
            return
        try:
            with self._lock:
                stats["frames_received"] += 1
                stats["bytes_received"] += len(payload) if payload is not None else 0
                self._last_activity = self._clock()
                self._record_frame(stats, path, "received", payload)
        except Exception:
            pass

    # Main-flow accessors ------------------------------------------------------

    def stop(self) -> None:
        self._stopped = True

    @property
    def stopped(self) -> bool:
        return self._stopped

    def jaql_requests(self) -> list[Any]:
        with self._lock:
            return list(self._jaql)

    def definition_requests(self) -> list[Any]:
        with self._lock:
            return list(self._definitions)

    def unrecognized_query_paths(self) -> list[str]:
        with self._lock:
            return list(self._unrecognized)

    def websocket_paths(self) -> list[str]:
        with self._lock:
            return list(self._websockets)

    def in_flight(self) -> int:
        with self._lock:
            return self._in_flight

    def seconds_since_activity(self) -> float:
        with self._lock:
            return self._clock() - self._last_activity

    def last_activity(self) -> float:
        with self._lock:
            return self._last_activity

    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    def activity_counts(self) -> dict[str, int]:
        """Running counters used to measure what a scroll phase triggered. Counts only."""
        with self._lock:
            return {
                "jaql_requests_started": self._jaql_requests_seen,
                "same_host_tracked_requests": self._tracked_requests_seen,
                "websocket_frames_sent": sum(s["frames_sent"] for s in self._websockets.values()),
                "websocket_frames_received": sum(s["frames_received"] for s in self._websockets.values()),
                "sent_frames_mentioning_targets": sum(s["sent_frames_mentioning_targets"]
                                                      for s in self._websockets.values()),
            }

    def has_successful_jaql(self) -> bool:
        """True once any observed dashboard JAQL POST returned HTTP 200. Main flow only."""
        if self._has_success:
            return True
        for request in self.jaql_requests():
            try:
                response = request.response()
            except Exception:
                continue
            if response is not None and response.status == 200:
                self._has_success = True
                return True
        return False

    def diagnostics(self) -> dict[str, Any]:
        """Sanitized traffic summary: URL patterns, methods, statuses, counts. No headers, bodies, or query strings."""
        with self._lock:
            def offset(value: float | None) -> int | None:
                if value is None or self._attached_at is None:
                    return None
                return int((value - self._attached_at) * 1000)

            patterns = [
                {"method": method, "pattern": pattern, "requests": e["requests"], "finished": e["finished"],
                 "failed": e["failed"], "statuses": dict(sorted(e["statuses"].items())),
                 "jaql_allowlisted": e["jaql_allowlisted"],
                 "excluded_by_allowlist": method == "POST" and not e["jaql_allowlisted"]}
                for (method, pattern), e in sorted(self._patterns.items(), key=lambda kv: (-kv[1]["requests"], kv[0]))
            ]
            return {
                "listener_registered_before_navigation": self._attached_at is not None,
                "jaql_requests_started": self._jaql_requests_seen,
                "jaql_requests_finished_retained": len(self._jaql),
                "jaql_requests_not_retained": self._dropped,
                "jaql_in_flight_at_stop": self._in_flight,
                "first_jaql_ms_after_listener": offset(self._first_jaql_at),
                "last_jaql_ms_after_listener": offset(self._last_jaql_at),
                "same_host_request_patterns": patterns,
                "patterns_truncated": len(self._patterns) >= MAX_PATTERNS,
                "off_host_requests": self._off_host_requests,
                "unrecognized_query_endpoints": list(self._unrecognized),
                "websockets": [{"path": path, **{k: _plain(v) for k, v in stats.items()}}
                               for path, stats in self._websockets.items()],
                "websocket_frame_timeline": [dict(frame) for frame in self._frames[:MAX_TIMELINE_FRAMES]],
                "websocket_frames_recorded": len(self._frames),
                "websocket_frames_not_recorded": self._frames_truncated,
                "pivot2_queries_observed": len(self._pivot_queries),
                "pivot2_response_chains": {guid: _chain_summary(chain) for guid, chain in self._pivot_responses.items()},
                "events_ignored_after_stop": self._events_after_stop,
                "websocket_frames_after_stop": self._frames_after_stop,
            }

    def pivot2_messages(self) -> dict[str, list[tuple[str, Any]]]:
        """In-memory pivot2 response arguments keyed by masked query id, for approved extraction only.

        Discovery reports never read this. Values stay in process memory and are not written by the observer.
        """
        with self._lock:
            return {guid: list(messages) for guid, messages in self._pivot_messages.items()}

    def discard_pivot_messages(self) -> None:
        """Drop retained response arguments once extraction has copied the approved query."""
        with self._lock:
            self._pivot_messages.clear()

    def pivot2_evidence(self) -> dict[str, Any]:
        """Pivot2 queries (client-sent JAQL, in memory only) and response chains keyed by masked query id."""
        with self._lock:
            return {
                "queries": [{**query, "jaql": dict(query["jaql"])} for query in self._pivot_queries],
                "responses": {guid: {**_chain_summary(chain), "shapes": dict(chain["shapes"]),
                                     "profiles": {k: dict(v) for k, v in chain["profiles"].items()},
                                     "profiles_skipped": chain["profiles_skipped"]}
                              for guid, chain in self._pivot_responses.items()},
                "namespaces": sorted({ns for stats in self._websockets.values() for ns in stats["namespaces"]}),
                "websocket_paths": sorted(path_pattern(path) for path in self._websockets),
            }


def _plain(value: Any) -> Any:
    if isinstance(value, Counter):
        return dict(sorted(value.items()))
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in sorted(value.items())}
    return value


def _chain_summary(chain: dict[str, Any]) -> dict[str, Any]:
    return {"message_types": dict(chain["categories"]), "order": list(chain["order"]), "frames": chain["frames"],
            "bytes": chain["bytes"], "first_ms": chain["first_ms"], "last_ms": chain.get("last_ms"),
            "envelopes": dict(sorted(chain["envelopes"].items())),
            "correlation_formats": sorted(chain["correlation_formats"]),
            "binary_attachment_frames": chain["binary_attachment_frames"]}
