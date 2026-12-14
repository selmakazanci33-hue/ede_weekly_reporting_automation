import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ede import cli
from ede.config import ScrollSettings, load_settings
from ede.discovery.scroll import controlled_scroll, wait_for_quiet
from ede.sisense.auth import SisenseAuthenticator
from tests.fixtures.synthetic import DASHBOARD_URL


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeObserver:
    def __init__(self, clock, busy_until=0.0):
        self.clock = clock
        self.busy_until = busy_until
        self.requests = []

    def in_flight(self):
        return 1 if self.clock() < self.busy_until else 0

    def seconds_since_activity(self):
        return max(0.0, self.clock() - self.busy_until)

    def jaql_requests(self):
        return self.requests


class FakeMouse:
    def __init__(self, page):
        self.page = page
        self.wheels = 0

    def move(self, x, y):
        pass

    def wheel(self, dx, dy):
        self.wheels += 1
        self.page.position = min(self.page.position + dy, self.page.max_position)


class FakePage:
    def __init__(self, max_position):
        self.position = 0
        self.max_position = max_position
        self.viewport_size = {"width": 1000, "height": 800}
        self.mouse = FakeMouse(self)

    def evaluate(self, _script):
        return self.position


SCROLL = ScrollSettings(max_steps=10, step_pixels=500, quiet_ms=1000, max_wait_per_step_ms=5000)


class ScrollTests(unittest.TestCase):
    def test_wait_for_quiet(self):
        clock = FakeClock()
        self.assertTrue(wait_for_quiet(FakeObserver(clock, busy_until=2.0), 1000, 10_000, clock.sleep, clock))
        self.assertGreaterEqual(clock.now, 3.0)
        clock = FakeClock()
        self.assertFalse(wait_for_quiet(FakeObserver(clock, busy_until=100.0), 1000, 2000, clock.sleep, clock))

    def test_stops_when_targets_observed(self):
        clock = FakeClock()
        page = FakePage(10_000)
        steps = iter([False, False, True])
        summary = controlled_scroll(page, FakeObserver(clock), SCROLL, lambda: next(steps), clock.sleep, clock)
        self.assertEqual(summary["stop_reason"], "TARGETS_OBSERVED")
        self.assertEqual(summary["steps"], 2)

    def test_stops_at_end_of_page(self):
        clock = FakeClock()
        page = FakePage(1000)
        summary = controlled_scroll(page, FakeObserver(clock), SCROLL, lambda: False, clock.sleep, clock)
        self.assertEqual(summary["stop_reason"], "END_OF_PAGE")
        self.assertLess(summary["steps"], SCROLL.max_steps)

    def test_step_limit(self):
        clock = FakeClock()
        summary = controlled_scroll(FakePage(10**9), FakeObserver(clock), SCROLL, lambda: False, clock.sleep, clock)
        self.assertEqual(summary["stop_reason"], "MAX_STEPS")
        self.assertEqual(summary["steps"], SCROLL.max_steps)


class FakeLocator:
    def __init__(self, visible):
        self.visible = visible
        self.first = self

    def is_visible(self):
        return self.visible


class FakeAuthPage:
    def __init__(self, url, password_visible=False):
        self.url = url
        self.password_visible = password_visible

    def locator(self, _selector):
        return FakeLocator(self.password_visible)

    def get_by_text(self, *_args, **_kwargs):
        return FakeLocator(False)


class FakeTraffic:
    def __init__(self, ok):
        self.ok = ok

    def has_successful_jaql(self):
        return self.ok


class AuthClassifyTests(unittest.TestCase):
    def authenticator(self, success):
        settings = load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL}, project_root=Path(tempfile.mkdtemp()))
        auth = SisenseAuthenticator(playwright=None, settings=settings, sleep=lambda _: None)
        auth.observer = FakeTraffic(success)
        return auth

    def test_states(self):
        auth = self.authenticator(success=True)
        self.assertEqual(auth.classify(FakeAuthPage(DASHBOARD_URL)), "dashboard")
        self.assertEqual(auth.classify(FakeAuthPage(DASHBOARD_URL, password_visible=True)), "login")
        self.assertEqual(auth.classify(FakeAuthPage("https://login.microsoftonline.com/x")), "external_sso")
        self.assertIsNone(auth.classify(FakeAuthPage("https://gahixreports.getinsured.com/app/account/login")))

    def test_dashboard_requires_observed_success(self):
        auth = self.authenticator(success=False)
        self.assertIsNone(auth.classify(FakeAuthPage(DASHBOARD_URL)))

    def test_headless_external_sso_refused(self):
        from dataclasses import replace

        from ede.sisense.models import AuthenticationError

        auth = self.authenticator(success=False)
        auth._settings = replace(auth._settings, headless=True)
        with self.assertRaises(AuthenticationError):
            auth._await_external_sso(FakeAuthPage("https://login.microsoftonline.com/x"))


class CliTests(unittest.TestCase):
    def run_cli(self, argv, environ):
        out = io.StringIO()
        with mock.patch.dict("os.environ", environ, clear=True), \
                mock.patch("ede.config.load_dotenv", lambda *a, **k: None), redirect_stdout(out):
            code = cli.main(argv)
        return code, out.getvalue()

    def test_pending_commands_fail_closed(self):
        for command in cli.PENDING_COMMANDS:
            with self.subTest(command=command):
                code, out = self.run_cli([command], {})
                self.assertEqual(code, cli.EXIT_PENDING)
                self.assertIn("PENDING", out)

    def test_discover_without_dashboard_url_stops(self):
        code, out = self.run_cli(["discover"], {})
        self.assertEqual(code, cli.EXIT_CONFIG)
        self.assertIn("EDE_DASHBOARD_URL", out)

    def test_discover_dispatch(self):
        fake = mock.Mock()
        fake.result.status = "DISCOVERY_COMPLETE_PENDING_REVIEW"
        with mock.patch("ede.discovery.runner.run_discovery", return_value=fake) as run, \
                mock.patch("ede.cli.configure_logging"):
            code, _ = self.run_cli(["discover", "--interactive", "--max-scroll-steps", "4"],
                                   {"EDE_DASHBOARD_URL": DASHBOARD_URL})
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(run.call_args.kwargs["interactive"])
        self.assertEqual(run.call_args.kwargs["max_scroll_steps"], 4)


if __name__ == "__main__":
    unittest.main()
