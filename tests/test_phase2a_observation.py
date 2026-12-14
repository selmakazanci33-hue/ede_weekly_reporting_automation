"""Phase 2A regressions: event delivery, observation lifecycle, scrolling, interactive window, diagnostics."""

import ast
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ede.config import BusinessRules, ScrollSettings, load_settings
from ede.discovery.business_filters import review
from ede.discovery.definitions import dashboard_filter_jaqls, definition_index, panel_jaqls
from ede.discovery.evaluate import COMPLETE, ObservedQuery, evaluate_discovery
from ede.discovery.report import summary_lines, write_reports
from ede.discovery.runner import observe_dashboard, target_widget_ids
from ede.discovery.scroll import controlled_scroll, interactive_observe, wait_for_quiet
from ede.sisense.auth import SisenseAuthenticator
from ede.sisense.observer import QueryTrafficObserver, path_pattern
from tests.fakes import FakeEmitter, FakeRequest, FakeResponse
from tests.fixtures.synthetic import (
    BASE,
    BREAKDOWN_ID,
    DASHBOARD_ID,
    DASHBOARD_URL,
    DETAILS_ID,
    ENDPOINT,
    HOST,
    breakdown_payload,
    breakdown_response,
    dashboard_definition,
    details_payload,
    details_payload_with_business_filters,
    dumps,
)

PACKAGE = Path(__file__).resolve().parent.parent / "ede"
CONSUMER_VALUES = ("900001", "900002")


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeResponseEvent:
    def __init__(self, request, status):
        self.request = request
        self.status = status
        self.url = request.url


class DeferredDispatchContext(FakeEmitter):
    """Mimics Playwright's sync API: queued browser events reach handlers only while a pump runs."""

    def __init__(self):
        super().__init__()
        self.queue = []

    def schedule(self, due, event, value):
        self.queue.append((due, event, value))

    def deliver(self, now):
        ready = [item for item in self.queue if item[0] <= now]
        self.queue = [item for item in self.queue if item[0] > now]
        for _, event, value in ready:
            self.emit(event, value)

    def close(self):
        pass


class PumpPage(FakeEmitter):
    """A page whose wait_for_timeout is the only place events are delivered (like Playwright sync)."""

    viewport_size = {"width": 1000, "height": 800}

    def __init__(self, context, clock):
        super().__init__()
        self.context = context
        self.clock = clock
        self.pumps = 0
        self.position = 0
        self.max_position = 1400

    def wait_for_timeout(self, ms):
        self.pumps += 1
        time.sleep(ms / 1000)
        self.context.deliver(self.clock())

    def evaluate(self, script, *args):
        if args:
            before = self.position
            self.position = min(self.position + args[0], self.max_position)
            return {"before": before, "position": self.position, "max": self.max_position,
                    "moved": self.position > before, "at_end": self.position >= self.max_position - 2,
                    "container": "div"}
        return self.position


def schedule_jaql(context, due, payload, status=200, body="{}"):
    request = FakeRequest(ENDPOINT, post_data=dumps(payload), response=FakeResponse(status, body))
    context.schedule(due, "request", request)
    context.schedule(due + 0.01, "response", FakeResponseEvent(request, status))
    context.schedule(due + 0.02, "requestfinished", request)
    return request


FAST = {"EDE_SCROLL_QUIET_MS": "50", "EDE_SCROLL_MIN_WAIT_MS": "50", "EDE_SCROLL_MAX_WAIT_MS": "400",
        "EDE_INITIAL_OBSERVATION_MS": "150", "EDE_FINAL_OBSERVATION_MS": "50", "VERY_SLOW_TIMEOUT": "400",
        "EDE_SCROLL_MAX_STEPS": "5", "EDE_SCROLL_STEP_PIXELS": "700"}


def fast_settings(**extra):
    return load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL, **FAST, **extra},
                         project_root=Path(tempfile.mkdtemp()))


class Session:
    def __init__(self, observer, context, page):
        self.observer, self.context, self.page = observer, context, page
        self.reused_saved_state = True

    def close(self):
        pass


class EarlyListenerTests(unittest.TestCase):
    def test_listener_registered_before_first_navigation(self):
        order = []

        class Context(FakeEmitter):
            def on(self, event, handler):
                order.append(f"on:{event}")
                super().on(event, handler)

            def set_default_timeout(self, _):
                pass

            def set_default_navigation_timeout(self, _):
                pass

            def new_page(self):
                order.append("new_page")
                page = FakeEmitter()
                self.emit("page", page)
                return page

        class Browser:
            def new_context(self, **_):
                return context

        context = Context()
        auth = SisenseAuthenticator(playwright=None, settings=fast_settings(), sleep=lambda _: None)
        auth._new_context(Browser())
        page = context.new_page()
        request = FakeRequest(ENDPOINT, post_data=dumps(details_payload()), response=FakeResponse(200))
        context.emit("request", request)
        context.emit("requestfinished", request)

        self.assertLess(order.index("on:request"), order.index("new_page"))
        self.assertLess(order.index("on:requestfinished"), order.index("new_page"))
        self.assertIn("websocket", page.handlers)
        self.assertEqual(len(auth.observer.jaql_requests()), 1)
        self.assertTrue(auth.observer.diagnostics()["listener_registered_before_navigation"])

    def test_auth_waits_pump_playwright_not_time_sleep(self):
        pumped = []

        class Page:
            url = DASHBOARD_URL

            def wait_for_timeout(self, ms):
                pumped.append(ms)

        auth = SisenseAuthenticator(playwright=None, settings=fast_settings())
        auth._wait(Page(), 0.5)
        self.assertEqual(pumped, [500])


class DeferredDeliveryTests(unittest.TestCase):
    def test_time_sleep_would_miss_events_but_pump_delivers_them(self):
        clock = FakeClock()
        context = DeferredDispatchContext()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID, clock=clock)
        observer.attach(context)
        schedule_jaql(context, 0.1, breakdown_payload())

        wait_for_quiet(observer, 100, 1000, clock.sleep, clock, min_wait_ms=500)
        self.assertEqual(len(observer.jaql_requests()), 0, "plain sleeping never delivers browser events")

        page = PumpPage(context, clock)
        wait_for_quiet(observer, 100, 1000, lambda s: (clock.sleep(s), page.wait_for_timeout(0)), clock,
                       min_wait_ms=500)
        self.assertEqual(len(observer.jaql_requests()), 1)

    def test_delayed_widget_request_captured_by_observation_lifecycle(self):
        context = DeferredDispatchContext()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        page = PumpPage(context, time.monotonic)
        start = time.monotonic()
        definition = FakeRequest(f"{BASE}/api/v1/dashboards/{DASHBOARD_ID}", method="GET",
                                 response=FakeResponse(200, dumps(dashboard_definition())))
        context.schedule(start + 0.02, "requestfinished", definition)
        schedule_jaql(context, start + 0.05, details_payload())
        breakdown = schedule_jaql(context, start + 0.30, breakdown_payload(), body=dumps(breakdown_response()))

        scroll = observe_dashboard(Session(observer, context, page), fast_settings(), interactive=False)

        self.assertTrue(observer.stopped)
        self.assertEqual(len(observer.jaql_requests()), 2)
        self.assertIn(breakdown, observer.jaql_requests())
        timeline = scroll["observation_timeline"]
        self.assertEqual(timeline["target_widget_ids_in_definition"]["Breakdown of Enrollments by EDE and Issuer"],
                         [BREAKDOWN_ID])
        self.assertEqual(timeline["jaql_at_stop"], 2)
        self.assertGreaterEqual(page.pumps, 3)

    def test_events_after_stop_are_counted_not_recorded(self):
        context = DeferredDispatchContext()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        observer.stop()
        context.emit("requestfinished", FakeRequest(ENDPOINT, post_data=dumps(breakdown_payload())))
        self.assertEqual(observer.jaql_requests(), [])
        self.assertEqual(observer.diagnostics()["events_ignored_after_stop"], 1)


class ScrollWaitingTests(unittest.TestCase):
    SETTINGS = ScrollSettings(max_steps=10, step_pixels=500, quiet_ms=1000, max_wait_per_step_ms=5000,
                              min_wait_per_step_ms=3000)

    class StaleObserver:
        """Last activity long ago: the old logic returned instantly."""

        def in_flight(self):
            return 0

        def seconds_since_activity(self):
            return 10_000.0

        def jaql_requests(self):
            return []

    class ContainerPage:
        viewport_size = {"width": 1000, "height": 800}

        def __init__(self, max_position, grow_to=None):
            self.position, self.max_position, self.grow_to = 0, max_position, grow_to

        def evaluate(self, script, *args):
            if not args:
                return self.position
            before = self.position
            self.position = min(self.position + args[0], self.max_position)
            at_end = self.position >= self.max_position - 2
            if at_end and self.grow_to and before == self.position:
                self.max_position, self.grow_to = self.grow_to, None
                at_end = False
            return {"before": before, "position": self.position, "max": self.max_position,
                    "moved": self.position > before, "at_end": at_end, "container": "div"}

    def test_minimum_dwell_applies_even_with_stale_activity(self):
        clock = FakeClock()
        self.assertTrue(wait_for_quiet(self.StaleObserver(), 2500, 20_000, clock.sleep, clock, min_wait_ms=3000))
        self.assertGreaterEqual(clock.now, 3.0)
        clock = FakeClock()
        wait_for_quiet(self.StaleObserver(), 2500, 20_000, clock.sleep, clock)
        self.assertGreaterEqual(clock.now, 2.5, "quiet period is measured from the start of the wait")

    def test_each_step_dwells_and_end_requires_no_movement_at_end(self):
        clock = FakeClock()
        summary = controlled_scroll(self.ContainerPage(1200), self.StaleObserver(), self.SETTINGS, lambda: False,
                                    clock.sleep, clock)
        self.assertEqual(summary["scroll_mode"], "container")
        self.assertEqual(summary["stop_reason"], "END_OF_PAGE")
        self.assertEqual(summary["steps"], 4)
        self.assertGreaterEqual(clock.now, summary["steps"] * 3.0)

    def test_lazy_growth_keeps_scrolling(self):
        clock = FakeClock()
        page = self.ContainerPage(1000, grow_to=3000)
        summary = controlled_scroll(page, self.StaleObserver(), self.SETTINGS, lambda: False, clock.sleep, clock)
        self.assertEqual(page.position, 3000)
        self.assertEqual(summary["stop_reason"], "END_OF_PAGE")

    def test_scrolls_target_widget_into_view(self):
        calls = []

        class Locator:
            first = None

            def __init__(self, selector):
                self.selector = selector
                self.first = self

            def count(self):
                return 1 if BREAKDOWN_ID in self.selector and "widgetid" in self.selector else 0

            def scroll_into_view_if_needed(self, timeout):
                calls.append(self.selector)

        page = self.ContainerPage(5000)
        page.locator = Locator
        clock = FakeClock()
        observed = iter([False, True])
        summary = controlled_scroll(page, self.StaleObserver(), self.SETTINGS, lambda: next(observed, True),
                                    clock.sleep, clock, target_widget_ids=[BREAKDOWN_ID])
        self.assertEqual(calls, [f'[widgetid="{BREAKDOWN_ID}"]'])
        self.assertEqual(summary["target_widget_ids_scrolled_into_view"], [BREAKDOWN_ID])
        self.assertEqual(summary["stop_reason"], "TARGETS_OBSERVED")


class InteractiveTests(unittest.TestCase):
    def test_events_processed_while_waiting_for_enter(self):
        context = DeferredDispatchContext()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        clock = FakeClock()
        delivered = threading.Event()
        pumps = []

        def pump(seconds):
            pumps.append(seconds)
            clock.sleep(seconds)
            if len(pumps) == 3:
                request = FakeRequest(ENDPOINT, post_data=dumps(breakdown_payload()), response=FakeResponse(200))
                context.emit("request", request)
                context.emit("requestfinished", request)
                delivered.set()
            time.sleep(0.001)

        def operator_presses_enter(_prompt):
            self.assertTrue(delivered.wait(5), "browser events must flow while input() is pending")
            return ""

        result = interactive_observe(pump, observer, 60, "prompt", operator_presses_enter, clock)
        self.assertEqual(result["ended_by"], "ENTER")
        self.assertEqual(result["jaql_requests_during_window"], 1)
        self.assertGreaterEqual(len(pumps), 3)

    def test_bounded_timeout(self):
        release = threading.Event()
        clock = FakeClock()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        try:
            result = interactive_observe(lambda s: clock.sleep(s), observer, 5, "prompt",
                                         lambda _p: release.wait(10), clock)
        finally:
            release.set()
        self.assertEqual(result["ended_by"], "TIMEOUT")
        self.assertGreaterEqual(result["seconds"], 5)


def query(seq, payload, status=200, body=None):
    raw = dumps(payload) if payload is not None else None
    return ObservedQuery(seq, ENDPOINT, status, json.loads(raw) if raw else None, raw, [],
                         (lambda: dumps(body)) if body is not None else None)


def evaluate(queries, **kwargs):
    return evaluate_discovery(queries, host=HOST, dashboard_id=DASHBOARD_ID, dashboard_url=DASHBOARD_URL, **kwargs)


class AttributionTests(unittest.TestCase):
    def test_unattributed_reasons_and_keys(self):
        no_widget = breakdown_payload()
        del no_widget["widget"]
        odd_widget = breakdown_payload(widget="not-an-id")
        result = evaluate([query(1, no_widget), query(2, odd_widget), query(3, None), query(4, details_payload())])
        traffic = result.report["traffic"]
        self.assertEqual(traffic["unattributed_jaql_requests"], 3)
        self.assertEqual(traffic["jaql_attribution"], {
            "attributed": 1, "payload_has_no_widget_field": 1, "request_body_missing_or_not_json": 1,
            "widget_field_not_recognized": 1})
        self.assertIn("metadata", traffic["unattributed_payload_top_level_keys"])
        blocker = next(b for b in result.report["blockers"] if b["code"] == "BREAKDOWN_WIDGET_NOT_OBSERVED")
        self.assertEqual(blocker["details"]["jaql_attribution"]["payload_has_no_widget_field"], 1)

    def test_bare_widget_id_matched_through_definition_title(self):
        result = evaluate([query(1, breakdown_payload(widget=BREAKDOWN_ID), body=breakdown_response()),
                           query(2, details_payload())], definition_bodies=[dashboard_definition()])
        self.assertEqual(result.status, COMPLETE)
        self.assertEqual(result.report["breakdown_widget"]["widget_id"], BREAKDOWN_ID)

    def test_payload_title_differs_from_definition_title(self):
        renamed = breakdown_payload(widget=f"{BREAKDOWN_ID};Enrollments by Partner")
        result = evaluate([query(1, renamed, body=breakdown_response()), query(2, details_payload())],
                          definition_bodies=[dashboard_definition()])
        self.assertEqual(result.report["breakdown_widget"]["status"], "OBSERVED_PENDING_REVIEW")

    def test_breakdown_in_definition_only_reports_type_and_definition(self):
        result = evaluate([query(1, details_payload())], definition_bodies=[dashboard_definition("pivot2")])
        blocker = next(b for b in result.report["blockers"] if b["code"] == "BREAKDOWN_WIDGET_NOT_OBSERVED")
        self.assertEqual(blocker["details"]["widget_types_in_dashboard_definition"], {BREAKDOWN_ID: "pivot2"})
        definition = result.report["breakdown_widget"]["dashboard_definition"]
        self.assertEqual(definition["type"], "pivot2")
        self.assertEqual([p["name"] for p in definition["panels"]], ["rows", "values", "filters"])
        self.assertEqual(target_widget_ids([dashboard_definition()])["EDE Details"], [DETAILS_ID])


class SafeDiagnosticsTests(unittest.TestCase):
    def test_path_patterns_strip_ids_tokens_and_queries(self):
        self.assertEqual(path_pattern(f"/api/v1/dashboards/{DASHBOARD_ID}/widgets/{BREAKDOWN_ID}"),
                         "/api/v1/dashboards/{id}/widgets/{id}")
        self.assertEqual(path_pattern("/api/datasources/MAIN/jaql"), "/api/datasources/{datasource}/jaql")
        self.assertEqual(path_pattern("/api/users/123456/profile"), "/api/users/{n}/profile")
        self.assertEqual(path_pattern("/api/session/" + "A" * 40), "/api/session/{token}")

    def test_diagnostics_contain_no_secrets_queries_or_consumer_values(self):
        context = FakeEmitter()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID, watch_terms=[BREAKDOWN_ID])
        observer.attach(context)
        page = FakeEmitter()
        context.emit("page", page)
        secret_get = FakeRequest(f"{BASE}/api/v1/users/me?access_token=S3CR3T&email=person@example.org",
                                 method="GET", headers={"cookie": "sid=COOKIEVALUE"})
        pivot = FakeRequest(f"{BASE}/api/datasources/MAIN/pivot", post_data='{"householdId": 900001}')
        jaql = FakeRequest(ENDPOINT, post_data=dumps(details_payload()), response=FakeResponse(200, "{}"))
        for request in (secret_get, pivot, jaql):
            context.emit("request", request)
            context.emit("response", FakeResponseEvent(request, 200))
            context.emit("requestfinished", request)
        context.emit("request", FakeRequest("https://login.example.com/authorize?code=XYZ", method="GET"))
        class WS(FakeEmitter):
            url = f"wss://{HOST}/pivot2/socket.io/?token=WSSECRET"

        ws = WS()
        page.emit("websocket", ws)
        ws.emit("framesent", '{"widget":"%s","jaql":{"members":[900001]}}' % BREAKDOWN_ID)
        ws.emit("framereceived", '{"values":[[900002, "Consumer Name"]]}')

        diagnostics = observer.diagnostics()
        text = json.dumps(diagnostics)
        for forbidden in ("S3CR3T", "person@example.org", "COOKIEVALUE", "XYZ", "WSSECRET", "Consumer Name",
                          "900001", "900002", "householdId"):
            self.assertNotIn(forbidden, text)
        patterns = {(e["method"], e["pattern"]): e for e in diagnostics["same_host_request_patterns"]}
        self.assertTrue(patterns[("POST", "/api/datasources/{datasource}/jaql")]["jaql_allowlisted"])
        self.assertTrue(patterns[("POST", "/api/datasources/{datasource}/pivot")]["excluded_by_allowlist"])
        self.assertEqual(patterns[("GET", "/api/v1/users/me")]["statuses"], {"200": 1})
        self.assertEqual(diagnostics["off_host_requests"], 1)
        websocket = next(w for w in diagnostics["websockets"] if w["frames_sent"])
        self.assertEqual(websocket["path"], "/pivot2/socket.io/")
        self.assertEqual(websocket["sent_frames_mentioning_targets"], 1)
        self.assertEqual(websocket["frames_received"], 1)

    def test_report_redacts_definition_identifier_filters(self):
        result = evaluate([query(1, breakdown_payload(), body=breakdown_response()),
                           query(2, details_payload_with_business_filters())],
                          definition_bodies=[dashboard_definition()],
                          traffic_diagnostics={"same_host_request_patterns": []})
        text = json.dumps(result.report)
        for value in CONSUMER_VALUES + ("Partner Alpha",):
            self.assertNotIn(value, text)
        json_path, html_path = write_reports(Path(tempfile.mkdtemp()), result.report)
        self.assertNotIn("900001", html_path.read_text(encoding="utf-8"))
        self.assertTrue(any("Business filter review" in line for line in summary_lines(result.report)))

    def test_no_time_sleep_or_blocking_input_in_session_code(self):
        modules = list((PACKAGE / "discovery").glob("*.py")) + [PACKAGE / "sisense" / "auth.py"]
        for path in modules:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    with self.subTest(module=path.name, line=node.lineno):
                        is_sleep = node.func.attr == "sleep" and getattr(node.func.value, "id", "") == "time"
                        self.assertFalse(is_sleep, f"{path.name}:{node.lineno} uses time.sleep")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotEqual(node.func.id, "input", f"{path.name}:{node.lineno} blocks on input()")


class BusinessFilterTests(unittest.TestCase):
    def review_for(self, breakdown=None, rules=BusinessRules(), definition=None):
        index = definition_index([definition] if definition else [])
        widget = index.widgets.get(BREAKDOWN_ID)
        return review(breakdown_payload=breakdown, breakdown_definition=widget,
                      details_payload=details_payload_with_business_filters(),
                      dashboard_filters=dashboard_filter_jaqls(index.dashboard_filters),
                      breakdown_definition_jaqls=panel_jaqls(widget) if widget else [], rules=rules)

    def test_details_filters_flagged_but_not_assumed_for_breakdown(self):
        result = self.review_for()
        self.assertEqual(result["status"], "BREAKDOWN_FILTERS_NOT_CAPTURED")
        self.assertEqual(result["breakdown_observed_jaql_filters"], [])
        codes = {(f["code"], f["source"]) for f in result["flags"]}
        self.assertIn(("PERMISSION_STATUS_INCLUDES_NON_ACTIVE", "ede_details_observed_jaql"), codes)
        self.assertIn(("PERMISSION_FILTER_TURNED_OFF", "ede_details_observed_jaql"), codes)
        self.assertIn(("PLAN_YEAR_UNVERIFIED", "ede_details_observed_jaql"), codes)
        details = {f["title"]: f for f in result["ede_details_observed_jaql_filters"]}
        self.assertEqual(details["Insurance Type"]["members"], ["Dental", "Health"])
        self.assertEqual(details["Enrollment Status"]["members"], ["Enrolled", "Pending"])
        self.assertTrue(details["Partner Permission Status"]["turned_off"])

    def test_expected_plan_year_mismatch(self):
        result = self.review_for(rules=BusinessRules(expected_plan_year="2026"))
        mismatch = [f for f in result["flags"] if f["code"] == "PLAN_YEAR_MISMATCH"]
        self.assertEqual(len(mismatch), 1)
        self.assertIn("2025", mismatch[0]["detail"])

    def test_captured_breakdown_filters_compared(self):
        result = self.review_for(breakdown=breakdown_payload())
        self.assertEqual(result["status"], "BREAKDOWN_FILTERS_CAPTURED")
        self.assertEqual(result["breakdown_observed_jaql_filters"][0]["title"], "Plan Year")
        self.assertTrue(any(d["code"] == "FILTER_PRESENT_IN_ONE_WIDGET_ONLY" for d in result["breakdown_vs_ede_details"]))

    def test_definition_only_breakdown_filters(self):
        result = self.review_for(definition=dashboard_definition())
        self.assertEqual(result["status"], "BREAKDOWN_FILTERS_FROM_DEFINITION_ONLY")
        self.assertEqual(result["breakdown_definition_filters"][0]["members"], [2099])
        self.assertEqual(result["dashboard_filters"][0]["members"], ["ACTIVE"])


if __name__ == "__main__":
    unittest.main()
