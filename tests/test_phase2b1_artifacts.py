"""Phase 2B.1 regressions: WebSocket diagnostics through the complete production artifact-writing path."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from unittest import mock

from ede.config import load_settings
from ede.discovery.evaluate import PARTIAL
from ede.discovery.pivot2 import PIVOT2_CONFIRMED
from ede.discovery.report import write_reports
from ede.discovery.runner import run_discovery
from ede.sanitize import SensitiveOutputError, assert_no_secret_keys
from ede.sisense.observer import QueryTrafficObserver
from ede.sisense.websocket_frames import SAFE_CATEGORIES, SECURITY_HANDSHAKE, parse_frame, shape
from tests.fakes import FakeRequest, FakeResponse
from tests.fixtures.synthetic import BASE, DASHBOARD_ID, DASHBOARD_URL, ENDPOINT, HOST, details_payload, dumps
from tests.test_phase2b_pivot2 import FORBIDDEN, SID, XSRF, GatewaySocket, full_exchange, live_like_definition
from tests.test_read_only_discovery import FAST_OBSERVATION_ENV, FakeContext, FakePage, FakeSession

AUTH_SECRET = "AUTH-BEARER-SECRET"
EXTRA_FRAMES = [
    ("received", '42/pivot2,["csrf",{"X-XSRF-TOKEN":"%s"}]' % XSRF),
    ("sent", '42/pivot2,["authenticate",{"token":"%s"}]' % AUTH_SECRET),
    ("received", '42/pivot2,["sessionRefresh",{"sessionId":"%s"}]' % SID),
    ("received", '42/pivot2,["{\\"eventName\\": \\"csrfToken\\"}",{"v":"%s"}]' % XSRF),
    ("sent", "40/pivot2,"),
]
CONSUMER_BODY = '{"values": [[{"data": 900001}, {"data": "CONSUMER-NAME"}]]}'
SECRETS = FORBIDDEN + (AUTH_SECRET, "900001", "CONSUMER-NAME", "sessionRefresh", "csrfToken")
APPROVED_REPORT_FILES = ["reports/discovery/ede_widget_discovery.html", "reports/discovery/ede_widget_discovery.json"]


def relative_posix(root: PurePath, path: PurePath) -> str:
    """Platform-independent relative path (forward slashes on Windows and POSIX alike)."""
    return path.relative_to(root).as_posix()


def written_files(root: Path) -> list[str]:
    return sorted(relative_posix(root, p) for p in root.rglob("*") if p.is_file())


def live_like_session(root):
    """A fake browser session that saw the live-reported traffic: one EDE Details REST query, the dashboard
    definition, and a Socket.IO pivot2 exchange with handshake, CSRF and session messages."""
    context, page = FakeContext(), FakePage()
    observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
    observer.attach(context)
    context.emit("page", page)
    definition = FakeRequest(f"{BASE}/api/v1/dashboards/{DASHBOARD_ID}", method="GET",
                             response=FakeResponse(200, dumps(live_like_definition())))
    details_response = FakeResponse(200, CONSUMER_BODY)
    details = FakeRequest(ENDPOINT, post_data=dumps({**details_payload(), "widget": f"{'c' * 24};EDE Details"}),
                          response=details_response)
    for request in (definition, details):
        context.emit("request", request)
        context.emit("requestfinished", request)
    socket = GatewaySocket()
    page.emit("websocket", socket)
    for direction, payload in full_exchange() + EXTRA_FRAMES:
        socket.emit("framesent" if direction == "sent" else "framereceived", payload)
    settings = load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL, **FAST_OBSERVATION_ENV,
                                      "EDE_WIDGET_SCROLL_ENABLED": "false"}, project_root=root)
    return settings, FakeSession(observer, context, page), details_response


def run_live_like():
    root = Path(tempfile.mkdtemp())
    settings, session, details_response = live_like_session(root)
    authenticator = mock.Mock()
    authenticator.return_value.open_session.return_value = session
    stdout = io.StringIO()
    with mock.patch("playwright.sync_api.sync_playwright", return_value=mock.MagicMock()), \
            mock.patch("ede.sisense.auth.SisenseAuthenticator", authenticator), redirect_stdout(stdout):
        outcome = run_discovery(settings)
    return root, outcome, details_response, stdout.getvalue()


class EndToEndArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root, cls.outcome, cls.details_response, cls.stdout = run_live_like()
        cls.json_text = cls.outcome.json_report.read_text(encoding="utf-8")
        cls.html_text = cls.outcome.html_report.read_text(encoding="utf-8")
        cls.report = json.loads(cls.json_text)

    def test_artifacts_written_with_security_handshake_counts(self):
        self.assertEqual(self.report["status"], PARTIAL)
        self.assertEqual(self.report["pivot2_transport"]["status"], PIVOT2_CONFIRMED)
        categories = self.report["traffic"]["network"]["websockets"][0]["categories"]
        self.assertEqual(categories["received:security_handshake"], 2)
        self.assertEqual(categories["sent:security_handshake"], 2)
        self.assertEqual(categories["received:event:other"], 2)
        self.assertEqual(categories["sent:pivot_query"], 1)
        self.assertEqual(categories["received:pivot_data"], 2)
        self.assertEqual(categories["received:pivot_finish"], 1)
        self.assertEqual(categories["sent:socketio_connect"], 2)
        for label, count in categories.items():
            self.assertIn(label.partition(":")[2], SAFE_CATEGORIES)
            self.assertIs(type(count), int)
        self.assertIn("received:security_handshake", self.html_text)

    def test_no_secrets_raw_payloads_or_consumer_values_in_any_output(self):
        for name, text in (("json", self.json_text), ("html", self.html_text), ("console", self.stdout)):
            for secret in SECRETS:
                with self.subTest(output=name, secret=secret):
                    self.assertNotIn(secret, text)
        assert_no_secret_keys(self.report)
        timeline = self.report["traffic"]["network"]["websocket_frame_timeline"]
        self.assertTrue(all(frame["category"] in SAFE_CATEGORIES for frame in timeline))

    def test_ede_details_response_never_read_and_only_reports_written(self):
        self.assertEqual(self.details_response.body_reads, 0)
        self.assertEqual(written_files(self.root), APPROVED_REPORT_FILES)
        self.assertIsNone(self.outcome.payload_path)


class CrossPlatformPathTests(unittest.TestCase):
    def test_windows_and_posix_relative_paths_normalize_identically(self):
        windows = PureWindowsPath(r"C:\Users\analyst\ede")
        posix = PurePosixPath("/Users/analyst/ede")
        for name in ("ede_widget_discovery.html", "ede_widget_discovery.json"):
            self.assertEqual(relative_posix(windows, windows / "reports" / "discovery" / name),
                             f"reports/discovery/{name}")
            self.assertEqual(relative_posix(posix, posix / "reports" / "discovery" / name),
                             f"reports/discovery/{name}")
        self.assertEqual(str(PureWindowsPath("reports/discovery/x.json")), r"reports\discovery\x.json",
                         "str() is platform-dependent, which is why comparisons use as_posix()")

    def test_extra_or_misplaced_file_still_detected(self):
        root = Path(tempfile.mkdtemp())
        for relative in APPROVED_REPORT_FILES + ["runtime/private/frames.json"]:
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text("{}", encoding="utf-8")
        self.assertNotEqual(written_files(root), APPROVED_REPORT_FILES)
        self.assertIn("runtime/private/frames.json", written_files(root))


class ArtifactValidatorTests(unittest.TestCase):
    def setUp(self):
        self.report = copy.deepcopy(EndToEndArtifactTests.report if hasattr(EndToEndArtifactTests, "report")
                                    else json.loads(run_live_like()[1].json_report.read_text(encoding="utf-8")))

    def assert_rejected(self, mutate):
        report = copy.deepcopy(self.report)
        mutate(report)
        directory = Path(tempfile.mkdtemp())
        with self.assertRaises(SensitiveOutputError):
            write_reports(directory, report)
        self.assertFalse((directory / "discovery").exists(), "nothing is written when validation fails")

    def ws(self, report):
        return report["traffic"]["network"]["websockets"][0]

    def test_valid_report_round_trips(self):
        json_path, _ = write_reports(Path(tempfile.mkdtemp()), self.report)
        self.assertEqual(json.loads(json_path.read_text(encoding="utf-8"))["traffic"], self.report["traffic"])

    def test_live_failure_label_still_rejected_by_unchanged_secret_key_guard(self):
        with self.assertRaisesRegex(SensitiveOutputError, r"received:csrf"):
            assert_no_secret_keys({"categories": {"received:csrf": 1}})
        self.assert_rejected(lambda r: self.ws(r)["categories"].update({"received:csrf": 1}))

    def test_unexpected_or_malicious_category_labels_rejected(self):
        for label in ("received:event:status", "received:Partner Alpha", "sent:pivot_query:x", "pivot_query",
                      "inbound:pivot_data", "received:<script>", f"received:{XSRF}"):
            with self.subTest(label=label):
                self.assert_rejected(lambda r, label=label: self.ws(r)["categories"].update({label: 1}))

    def test_non_numeric_or_negative_counts_rejected(self):
        for value in ("1", -1, 1.5, True, None, [1], {"n": 1}):
            with self.subTest(value=value):
                self.assert_rejected(lambda r, value=value: self.ws(r)["categories"].update({"sent:pivot_query": value}))
        self.assert_rejected(lambda r: self.ws(r).update({"categories": [["sent:pivot_query", 1]]}))

    def test_unsafe_namespace_and_timeline_rejected(self):
        self.assert_rejected(lambda r: self.ws(r)["namespaces"].update({"/pivot2?x=1": 1}))
        self.assert_rejected(lambda r: self.ws(r)["namespaces"].update({"/pivot2": "14"}))
        self.assert_rejected(lambda r: r["traffic"]["network"]["websocket_frame_timeline"][0].update(
            {"category": "csrf"}))
        self.assert_rejected(lambda r: r["traffic"]["network"]["websocket_frame_timeline"].append(
            {"direction": "received", "category": "event:sessionRefresh"}))

    def test_actual_sensitive_fields_still_rejected(self):
        self.assert_rejected(lambda r: r["traffic"]["network"].update({"cookie": "x"}))
        self.assert_rejected(lambda r: self.ws(r).update({"X-XSRF-TOKEN": "x"}))
        self.assert_rejected(lambda r: r["pivot2_transport"].update({"sessionId": "x"}))
        self.assert_rejected(lambda r: r.update({"authorization": "Bearer x"}))


class SourceLabelTests(unittest.TestCase):
    def test_security_events_never_parsed_or_named(self):
        for name in ("csrf", "CSRF", "authenticate", "auth", "token", "login"):
            info, argument = parse_frame('42/pivot2,["%s",{"v":"%s"}]' % (name, XSRF), "sent")
            self.assertEqual((info["category"], argument), (SECURITY_HANDSHAKE, None))
            self.assertNotIn(XSRF, json.dumps(info))

    def test_every_produced_label_is_allowlisted(self):
        for direction, payload in full_exchange() + EXTRA_FRAMES + [("received", "6"), ("received", b"\x01")]:
            self.assertIn(parse_frame(payload, direction)[0]["category"], SAFE_CATEGORIES)

    def test_response_shape_omits_sensitive_key_names(self):
        structure = shape({"rows": [], "sessionId": "x", "csrfToken": "y", "authToken": "z"})
        self.assertEqual(list(structure["keys"]), ["rows"])
        self.assertEqual(structure["unlisted_keys"], 3)


if __name__ == "__main__":
    unittest.main()
