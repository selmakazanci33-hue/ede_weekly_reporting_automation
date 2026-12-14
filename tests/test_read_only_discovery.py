"""Discovery and connection checks must never issue their own Sisense requests."""

import ast
import io
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ede.config import load_settings
from ede.discovery.runner import run_discovery
from ede.sisense.observer import QueryTrafficObserver
from tests.fakes import FakeEmitter, FakeRequest, FakeResponse
from tests.fixtures.synthetic import (
    DASHBOARD_ID,
    DASHBOARD_URL,
    ENDPOINT,
    HOST,
    breakdown_payload,
    breakdown_response,
    details_payload,
    dumps,
)

PACKAGE = Path(__file__).resolve().parent.parent / "ede"
READ_ONLY_MODULES = sorted((PACKAGE / "discovery").glob("*.py")) + [
    PACKAGE / "sisense" / "auth.py",
    PACKAGE / "sisense" / "observer.py",
    PACKAGE / "sisense" / "request_metadata.py",
]
FAST_OBSERVATION_ENV = {
    "EDE_SCROLL_QUIET_MS": "1", "EDE_SCROLL_MAX_WAIT_MS": "1", "SLOW_TIMEOUT": "1", "VERY_SLOW_TIMEOUT": "1",
    "EDE_SCROLL_MIN_WAIT_MS": "1", "EDE_INITIAL_OBSERVATION_MS": "1", "EDE_FINAL_OBSERVATION_MS": "1",
}
FORBIDDEN_CALLS = {"post", "fetch", "put", "delete", "patch", "route", "set_extra_http_headers", "add_cookies"}


def _is_context(node: ast.AST) -> bool:
    """``context.request`` / ``session.context.request`` / ``playwright.request`` (APIRequestContext access)."""
    name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""
    return "context" in name.lower() or name in {"playwright", "p"}


class StaticReadOnlyTests(unittest.TestCase):
    def test_no_client_import_or_request_calls(self):
        for path in READ_ONLY_MODULES:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                with self.subTest(module=path.name):
                    if isinstance(node, ast.ImportFrom):
                        self.assertNotEqual(node.module, "ede.sisense.client")
                        self.assertNotIn("SisenseJaqlClient", [alias.name for alias in node.names])
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        self.assertNotIn(node.func.attr, FORBIDDEN_CALLS, f"{path.name}:{node.lineno}")
                    if isinstance(node, ast.Attribute) and node.attr == "request" and _is_context(node.value):
                        self.fail(f"{path.name}:{node.lineno} touches an APIRequestContext")


class ForbiddenRequestChannel:
    def __getattr__(self, name):
        raise AssertionError(f"discovery used context.request.{name}")


class FakeContext(FakeEmitter):
    request = ForbiddenRequestChannel()

    def close(self):
        pass


class FakeMouse:
    def __init__(self):
        self.wheels = 0

    def move(self, x, y):
        pass

    def wheel(self, dx, dy):
        self.wheels += 1


class FakePage(FakeEmitter):
    viewport_size = {"width": 1000, "height": 800}

    def __init__(self):
        super().__init__()
        self.mouse = FakeMouse()

    def evaluate(self, _script):
        return 0

    def wait_for_timeout(self, ms):
        time.sleep(ms / 1000)


class FakeSession:
    def __init__(self, observer, context, page):
        self.observer = observer
        self.context = context
        self.page = page
        self.reused_saved_state = True
        self.closed = False

    def close(self):
        self.closed = True


class RunDiscoveryReadOnlyTests(unittest.TestCase):
    def test_full_discovery_flow_issues_no_requests(self):
        root = Path(tempfile.mkdtemp())
        settings = load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL, **FAST_OBSERVATION_ENV},
                                 project_root=root)
        context, page = FakeContext(), FakePage()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        breakdown_response_obj = FakeResponse(200, dumps(breakdown_response()))
        details_response_obj = FakeResponse(200, '{"values": [[{"data": 900001}]]}')
        for payload, response in ((breakdown_payload(), breakdown_response_obj), (details_payload(), details_response_obj)):
            request = FakeRequest(ENDPOINT, post_data=dumps(payload), response=response)
            context.emit("request", request)
            context.emit("requestfinished", request)
        session = FakeSession(observer, context, page)

        authenticator = mock.Mock()
        authenticator.return_value.open_session.return_value = session
        playwright_cm = mock.MagicMock()
        with mock.patch("playwright.sync_api.sync_playwright", return_value=playwright_cm), \
                mock.patch("ede.sisense.auth.SisenseAuthenticator", authenticator), redirect_stdout(io.StringIO()):
            outcome = run_discovery(settings)

        self.assertEqual(outcome.result.status, "DISCOVERY_COMPLETE_PENDING_REVIEW")
        self.assertTrue(session.closed)
        self.assertEqual(details_response_obj.body_reads, 0)
        self.assertEqual(breakdown_response_obj.body_reads, 1)
        self.assertTrue((root / "runtime" / "verified" / "breakdown_widget.json").is_file())
        report_text = outcome.json_report.read_text(encoding="utf-8")
        self.assertNotIn("900001", report_text)


if __name__ == "__main__":
    unittest.main()
