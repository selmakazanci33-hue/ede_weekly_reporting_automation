"""Minimal stand-ins for Playwright objects used by unit tests."""

from __future__ import annotations

from typing import Any, Callable


class FakeResponse:
    def __init__(self, status: int = 200, body: str = "{}"):
        self.status = status
        self._body = body
        self.body_reads = 0

    def body(self) -> bytes:
        self.body_reads += 1
        return self._body.encode("utf-8")


class FakeRequest:
    def __init__(self, url: str, method: str = "POST", post_data: str | None = None,
                 response: FakeResponse | None = None, headers: dict[str, str] | None = None):
        self.url = url
        self.method = method
        self.post_data = post_data
        self._response = response
        self._headers = headers or {}

    def response(self) -> FakeResponse | None:
        return self._response

    def all_headers(self) -> dict[str, str]:
        return dict(self._headers)


class FakeEmitter:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Callable[[Any], None]]] = {}
        self.pages: list[Any] = []

    def on(self, event: str, handler: Callable[[Any], None]) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event: str, value: Any) -> None:
        for handler in self.handlers.get(event, []):
            handler(value)


class FakeWebSocket:
    def __init__(self, url: str):
        self.url = url
