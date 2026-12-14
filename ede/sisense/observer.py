"""Passive observation of the dashboard's own network traffic.

Event handlers only store Request references and counters. Bodies, headers,
and responses are read later from the main flow, never inside a handler,
and response bodies are only read for the aggregate widget.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from ede.sisense.endpoints import is_dashboard_definition, parse_jaql_endpoint, unrecognized_query_path

MAX_QUERY_REQUESTS = 300
MAX_DEFINITION_REQUESTS = 10
MAX_RECORDED_PATHS = 50


class QueryTrafficObserver:
    def __init__(self, host: str, dashboard_id: str, clock: Callable[[], float] = time.monotonic):
        self._host = host
        self._dashboard_id = dashboard_id
        self._clock = clock
        self._lock = threading.Lock()
        self._jaql: list[Any] = []
        self._definitions: list[Any] = []
        self._unrecognized: list[str] = []
        self._websockets: list[str] = []
        self._in_flight = 0
        self._last_activity = clock()
        self._dropped = 0
        self._stopped = False
        self._has_success: bool | None = None

    # Attachment -------------------------------------------------------------

    def attach(self, context: Any) -> None:
        context.on("request", self._on_request)
        context.on("requestfinished", self._on_finished)
        context.on("requestfailed", self._on_failed)
        context.on("page", self._attach_page)
        for page in getattr(context, "pages", []):
            self._attach_page(page)

    def _attach_page(self, page: Any) -> None:
        page.on("websocket", self._on_websocket)

    # Handlers (cheap, no I/O) -------------------------------------------------

    def _is_query(self, request: Any) -> bool:
        return request.method == "POST" and parse_jaql_endpoint(request.url, self._host) is not None

    def _on_request(self, request: Any) -> None:
        if self._stopped:
            return
        try:
            if self._is_query(request):
                with self._lock:
                    self._in_flight += 1
                    self._last_activity = self._clock()
            elif request.method == "POST":
                path = unrecognized_query_path(request.url, self._host)
                if path is not None:
                    with self._lock:
                        if path not in self._unrecognized and len(self._unrecognized) < MAX_RECORDED_PATHS:
                            self._unrecognized.append(path)
                        self._last_activity = self._clock()
        except Exception:
            pass

    def _on_finished(self, request: Any) -> None:
        if self._stopped:
            return
        try:
            if self._is_query(request):
                with self._lock:
                    self._in_flight = max(0, self._in_flight - 1)
                    self._last_activity = self._clock()
                    if len(self._jaql) < MAX_QUERY_REQUESTS:
                        self._jaql.append(request)
                        self._has_success = None
                    else:
                        self._dropped += 1
            elif request.method == "GET" and is_dashboard_definition(request.url, self._host, self._dashboard_id):
                with self._lock:
                    if len(self._definitions) < MAX_DEFINITION_REQUESTS:
                        self._definitions.append(request)
        except Exception:
            pass

    def _on_failed(self, request: Any) -> None:
        if self._stopped:
            return
        try:
            if self._is_query(request):
                with self._lock:
                    self._in_flight = max(0, self._in_flight - 1)
                    self._last_activity = self._clock()
        except Exception:
            pass

    def _on_websocket(self, websocket: Any) -> None:
        if self._stopped:
            return
        try:
            parts = urlsplit(websocket.url)
            with self._lock:
                if parts.path not in self._websockets and len(self._websockets) < MAX_RECORDED_PATHS:
                    self._websockets.append(parts.path)
        except Exception:
            pass

    # Main-flow accessors ------------------------------------------------------

    def stop(self) -> None:
        self._stopped = True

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

    def dropped(self) -> int:
        with self._lock:
            return self._dropped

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
