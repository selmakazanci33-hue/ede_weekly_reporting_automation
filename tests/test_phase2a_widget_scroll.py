"""Phase 2A: horizontal and nested scrolling inside the Breakdown pivot widget."""

import ast
import json
import os
import re
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

from ede.config import BREAKDOWN_WIDGET_TITLE, EDE_DETAILS_WIDGET_TITLE, BusinessRules, ScrollSettings, load_settings
from ede.discovery.report import summary_lines
from ede.discovery.runner import observe_dashboard
from ede.discovery.scroll import (
    CONTAINER_FIELDS,
    CONTAINER_POSITION_JS,
    CONTAINER_STEP_JS,
    SCROLL_INVENTORY_JS,
    SCROLL_POSITION_JS,
    SCROLL_STEP_JS,
    explore_widget_scroll,
    scroll_effect,
)
from ede.sisense.auth import SisenseAuthenticator
from ede.sisense.observer import QueryTrafficObserver
from tests.fakes import FakeEmitter
from tests.fixtures.synthetic import (
    BREAKDOWN_ID,
    DASHBOARD_ID,
    DASHBOARD_URL,
    HOST,
    breakdown_payload,
    details_payload,
)
from tests.test_phase2a_observation import (
    DeferredDispatchContext,
    FakeClock,
    Session,
    fast_settings,
    schedule_jaql,
)

SETTINGS = ScrollSettings(quiet_ms=500, max_wait_per_step_ms=5000, horizontal_max_steps=20,
                          horizontal_step_pixels=400, horizontal_min_wait_ms=2000, nested_vertical_max_steps=10,
                          step_pixels=300, max_widget_containers=4, widget_scroll_max_seconds=600)
FAST_WIDGET = {"EDE_HSCROLL_MIN_WAIT_MS": "20", "EDE_HSCROLL_MAX_STEPS": "10", "EDE_WIDGET_VSCROLL_MAX_STEPS": "5"}


class Box:
    """Scroll geometry of one element in the fake DOM."""

    def __init__(self, key, x=False, y=False, cw=800, ch=400, sw=800, sh=400, tag="div", classes=(),
                 honours_scroll_to=True):
        self.key, self.x, self.y, self.tag, self.classes = key, x, y, tag, list(classes)
        self.cw, self.ch, self.sw, self.sh = cw, ch, sw, sh
        self.left = self.top = 0
        self.honours_scroll_to = honours_scroll_to

    @property
    def scope(self):
        return self.key.split("-")[0]

    def item(self):
        return {"key": self.key, "scope": self.scope, "tag": self.tag, "classes": self.classes, "x": self.x,
                "y": self.y, "client_width": self.cw, "client_height": self.ch, "scroll_width": self.sw,
                "scroll_height": self.sh, "scroll_left": self.left, "scroll_top": self.top, "left": 10, "top": 20}

    def limits(self, axis):
        return (self.cw, self.sw, self.left) if axis == "x" else (self.ch, self.sh, self.top)

    def set(self, axis, value):
        if axis == "x":
            self.left = value
        else:
            self.top = value


class Mouse:
    def __init__(self, page):
        self.page, self.wheels, self.position = page, [], None

    def move(self, x, y):
        self.position = (x, y)

    def wheel(self, dx, dy):
        self.wheels.append((dx, dy))
        for box in self.page.boxes.values():
            if not box.honours_scroll_to:
                axis, delta = ("x", dx) if dx else ("y", dy)
                client, size, current = box.limits(axis)
                box.set(axis, min(current + delta, max(0, size - client)))


class DomPage(FakeEmitter):
    """Answers the scroll scripts from Box geometry and delivers network events only while pumped."""

    viewport_size = {"width": 1400, "height": 900}

    def __init__(self, context, clock, boxes, widget_found=True, on_scroll=None, real_time=False):
        super().__init__()
        self.context, self.clock, self.real_time = context, clock, real_time
        self.boxes = {box.key: box for box in boxes}
        self.widget_found, self.on_scroll = widget_found, on_scroll
        self.mouse = Mouse(self)
        self.history = []
        self.scripts = []
        self.inventory_args = []
        self.on_pump = None

    def wait_for_timeout(self, ms):
        if self.on_pump:
            self.on_pump()
        if self.real_time:
            time.sleep(ms / 1000)
        else:
            self.clock.now += ms / 1000
        self.context.deliver(self.clock())

    def evaluate(self, script, arg=None):
        self.scripts.append(script)
        if script is SCROLL_INVENTORY_JS:
            self.inventory_args.append(arg)
            items = [box.item() for box in self.boxes.values() if self.widget_found or box.scope == "page"]
            return {"widget_found": self.widget_found, "widget_located_by": "widget_id" if self.widget_found else None,
                    "items": items}
        if script is CONTAINER_STEP_JS:
            box = self.boxes.get(arg["key"])
            if box is None:
                return None
            axis = arg["axis"]
            client, size, before = box.limits(axis)
            maximum = max(0, size - client)
            if box.honours_scroll_to:
                box.set(axis, min(before + min(arg["pixels"], int(client * 0.8)), maximum))
            after = box.limits(axis)[2]
            if after > before:
                self.history.append((box.key, axis, after))
                if self.on_scroll:
                    self.on_scroll(box.key, axis, after)
            return {"before": before, "position": after, "max": maximum, "moved": after > before,
                    "at_end": after >= maximum - 2, "client_size": client, "scroll_size": size,
                    "center": {"x": 400, "y": 300}}
        if script is CONTAINER_POSITION_JS:
            box = self.boxes.get(arg["key"])
            return box.limits(arg["axis"])[2] if box else None
        if script is SCROLL_STEP_JS:
            return {"before": 0, "position": 0, "max": 0, "moved": False, "at_end": True, "container": "div"}
        return 0


def pivot_boxes():
    return [Box("widget-0", y=True, cw=900, ch=400, sw=900, sh=1000, classes=["widget-body"]),
            Box("widget-1", x=True, y=True, cw=800, ch=300, sw=1600, sh=900, classes=["pivot-scroller"]),
            Box("widget-2", x=True, cw=800, ch=40, sw=1600, sh=40, classes=["pivot-header"]),
            Box("page-3", y=True, cw=1400, ch=800, sw=1400, sh=5000, classes=["dashboard-layout"])]


class WidgetScrollFakeDomTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.context = DeferredDispatchContext()
        self.observer = QueryTrafficObserver(HOST, DASHBOARD_ID, clock=self.clock)
        self.observer.attach(self.context)

    def explore(self, page, settings=SETTINGS):
        return explore_widget_scroll(page, self.observer, settings, [BREAKDOWN_ID], "Breakdown",
                                     sleep=lambda s: page.wait_for_timeout(s * 1000),
                                     clock=self.clock)

    def test_horizontal_sweep_left_to_right_captures_lazy_column_query(self):
        scheduled = []

        def on_scroll(key, axis, position):
            if axis == "x" and position >= 1600 and not scheduled:
                scheduled.append(schedule_jaql(self.context, self.clock() + 0.5, breakdown_payload()))

        pivot = Box("widget-0", x=True, cw=800, ch=300, sw=3000, sh=300, classes=["pivot-scroller"])
        page = DomPage(self.context, self.clock, [pivot], on_scroll=on_scroll)
        result = self.explore(page)
        positions = [p for key, axis, p in page.history if axis == "x"]
        self.assertEqual(positions, [400, 800, 1200, 1600, 2000, 2200])
        sweep = result["sweeps"][0]
        self.assertEqual((sweep["axis"], sweep["stop_reason"]), ("horizontal", "END_OF_CONTAINER"))
        self.assertEqual((sweep["final_position"], sweep["max_position"]), (2200, 2200))
        self.assertEqual(sweep["requests_during_sweep"]["jaql_requests_started"], 1)
        self.assertEqual(sweep["effect"], "TRIGGERED_JAQL")
        self.assertEqual(result["horizontal_scroll_effect"], "TRIGGERED_JAQL")
        self.assertEqual(len(self.observer.jaql_requests()), 1, "request delivered while horizontal scrolling")
        self.assertGreaterEqual(self.clock.now, 6 * 2.0, "each horizontal step dwells for the minimum wait")

    def test_horizontal_scroll_without_requests_means_previously_loaded_data(self):
        pivot = Box("widget-0", x=True, cw=800, ch=300, sw=2000, sh=300)
        result = self.explore(DomPage(self.context, self.clock, [pivot]))
        self.assertEqual(result["horizontal_scroll_effect"], "NO_NEW_REQUESTS")
        self.assertEqual(result["nested_vertical_scroll_effect"], "NO_SCROLLABLE_CONTAINER")
        self.assertEqual(result["requests_during_widget_scroll"]["jaql_requests_started"], 0)

    def test_nested_containers_and_independent_axis_boundaries(self):
        page = DomPage(self.context, self.clock, pivot_boxes())
        result = self.explore(page)
        sweeps = {(s["axis"], s["container"]): s for s in result["sweeps"]}
        self.assertEqual(set(sweeps), {("horizontal", "widget-1"), ("horizontal", "widget-2"),
                                       ("vertical", "widget-0"), ("vertical", "widget-1")})
        grid_x, grid_y = sweeps[("horizontal", "widget-1")], sweeps[("vertical", "widget-1")]
        self.assertEqual((grid_x["final_position"], grid_x["max_position"]), (800, 800))
        self.assertEqual((grid_y["final_position"], grid_y["max_position"]), (600, 600))
        self.assertTrue(all(s["stop_reason"] == "END_OF_CONTAINER" for s in sweeps.values()))
        self.assertEqual(page.boxes["page-3"].top, 0, "page-level containers are listed, not swept here")
        self.assertEqual([c["key"] for c in result["page_scroll_containers"]], ["page-3"])
        self.assertEqual(len(result["widget_scroll_containers"]), 3)
        first_vertical = next(i for i, s in enumerate(result["sweeps"]) if s["axis"] == "vertical")
        self.assertTrue(all(s["axis"] == "horizontal" for s in result["sweeps"][:first_vertical]))

    def test_bounds_max_steps_and_time_limit(self):
        wide = Box("widget-0", x=True, cw=500, ch=300, sw=50_000, sh=300)
        result = self.explore(DomPage(self.context, self.clock, [wide]),
                              ScrollSettings(quiet_ms=100, horizontal_max_steps=3, horizontal_min_wait_ms=100))
        self.assertEqual((result["sweeps"][0]["stop_reason"], result["sweeps"][0]["steps"]), ("MAX_STEPS", 3))
        self.clock.now = 0.0
        wide.left = 0
        result = self.explore(DomPage(self.context, self.clock, [wide]),
                              ScrollSettings(quiet_ms=100, horizontal_min_wait_ms=2000, widget_scroll_max_seconds=5))
        self.assertEqual(result["sweeps"][0]["stop_reason"], "TIME_LIMIT")
        self.assertLess(self.clock.now, 10)

    def test_widget_not_found_lists_page_containers_without_scrolling(self):
        page = DomPage(self.context, self.clock, pivot_boxes(), widget_found=False)
        result = self.explore(page)
        self.assertEqual(result["reason"], "TARGET_WIDGET_ELEMENT_NOT_FOUND")
        self.assertFalse(result["performed"])
        self.assertNotIn(CONTAINER_STEP_JS, page.scripts)
        self.assertEqual([c["key"] for c in result["page_scroll_containers"]], ["page-3"])

    def test_wheel_fallback_for_custom_scrollers(self):
        custom = Box("widget-0", x=True, cw=800, ch=300, sw=1600, sh=300, honours_scroll_to=False)
        page = DomPage(self.context, self.clock, [custom])
        result = self.explore(page)
        sweep = result["sweeps"][0]
        self.assertEqual(sweep["mode"], "mouse_wheel")
        self.assertEqual(page.mouse.wheels[0], (400, 0), "horizontal wheel delta")
        self.assertEqual(custom.left, 800)
        self.assertEqual(sweep["stop_reason"], "END_OF_CONTAINER")

    def test_disabled_by_configuration(self):
        page = DomPage(self.context, self.clock, pivot_boxes())
        result = self.explore(page, ScrollSettings(widget_scroll_enabled=False))
        self.assertEqual(result, {"performed": False, "reason": "DISABLED"})
        self.assertEqual(page.scripts, [])

    def test_scroll_effect_classification(self):
        base = dict.fromkeys(("jaql_requests_started", "same_host_tracked_requests", "websocket_frames_sent",
                              "websocket_frames_received", "sent_frames_mentioning_targets"), 0)
        self.assertEqual(scroll_effect(base), "NO_NEW_REQUESTS")
        self.assertEqual(scroll_effect({**base, "websocket_frames_sent": 2}), "WEBSOCKET_FRAMES_ONLY")
        self.assertEqual(scroll_effect({**base, "websocket_frames_sent": 2, "sent_frames_mentioning_targets": 1}),
                         "TRIGGERED_WEBSOCKET_QUERY_FRAMES")
        self.assertEqual(scroll_effect({**base, "same_host_tracked_requests": 1}), "TRIGGERED_OTHER_REQUESTS")
        self.assertEqual(scroll_effect({**base, "same_host_tracked_requests": 1, "jaql_requests_started": 1}),
                         "TRIGGERED_JAQL")


class WidgetScrollLifecycleTests(unittest.TestCase):
    def test_observer_stays_active_through_horizontal_scroll_until_final_drain(self):
        context = DeferredDispatchContext()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)

        def on_scroll(key, axis, position):
            if axis == "x" and position == 800:
                schedule_jaql(context, time.monotonic() + 0.03, breakdown_payload())

        page = DomPage(context, time.monotonic, [Box("widget-0", x=True, cw=800, ch=300, sw=2400, sh=300)],
                       on_scroll=on_scroll, real_time=True)
        settings = fast_settings(**FAST_WIDGET)
        scroll = observe_dashboard(Session(observer, context, page), settings, interactive=False)
        widget = scroll["widget_scroll"]
        self.assertEqual(widget["horizontal_scroll_effect"], "TRIGGERED_JAQL")
        self.assertEqual(scroll["observation_timeline"]["jaql_after_widget_scroll"], 1)
        self.assertEqual(scroll["observation_timeline"]["jaql_at_stop"], 1)
        self.assertEqual(observer.diagnostics()["events_ignored_after_stop"], 0)
        self.assertTrue(observer.stopped)

    def test_settings_from_environment(self):
        settings = fast_settings(EDE_HSCROLL_MAX_STEPS="7", EDE_HSCROLL_STEP_PIXELS="250",
                                 EDE_HSCROLL_MIN_WAIT_MS="1500", EDE_WIDGET_VSCROLL_MAX_STEPS="4",
                                 EDE_WIDGET_MAX_SCROLL_CONTAINERS="2", EDE_WIDGET_SCROLL_MAX_SECONDS="90",
                                 EDE_WIDGET_SCROLL_ENABLED="false")
        s = settings.scroll
        self.assertEqual((s.horizontal_max_steps, s.horizontal_step_pixels, s.horizontal_min_wait_ms,
                          s.nested_vertical_max_steps, s.max_widget_containers, s.widget_scroll_max_seconds,
                          s.widget_scroll_enabled), (7, 250, 1500, 4, 2, 90, False))


class VerticalDomPage(DomPage):
    """Page-level container that scrolls vertically before the widget sweep."""

    def __init__(self, *args, page_max=2100, on_page_scroll=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.page_position, self.page_max, self.on_page_scroll = 0, page_max, on_page_scroll

    def evaluate(self, script, arg=None):
        if script is SCROLL_STEP_JS:
            self.scripts.append(script)
            before = self.page_position
            self.page_position = min(before + arg, self.page_max)
            if self.page_position > before:
                self.history.append(("page", "y", self.page_position))
                if self.on_page_scroll:
                    self.on_page_scroll(self.page_position)
            return {"before": before, "position": self.page_position, "max": self.page_max,
                    "moved": self.page_position > before, "at_end": self.page_position >= self.page_max - 2,
                    "container": "div", "client_size": 800, "scroll_size": self.page_max + 800,
                    "horizontal_overflow": False}
        return super().evaluate(script, arg)


class VerticalAndHorizontalIntegrationTests(unittest.TestCase):
    def test_vertical_then_horizontal_with_events_processed_throughout(self):
        context = DeferredDispatchContext()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        scheduled = []

        def on_page_scroll(position):
            if position == 1400:
                scheduled.append("details")
                schedule_jaql(context, time.monotonic() + 0.03, details_payload())

        def on_widget_scroll(key, axis, position):
            if axis == "x" and position == 1200:
                scheduled.append("breakdown")
                schedule_jaql(context, time.monotonic() + 0.03, breakdown_payload())

        page = VerticalDomPage(context, time.monotonic, [Box("widget-0", x=True, cw=800, ch=300, sw=2400, sh=300)],
                               on_scroll=on_widget_scroll, real_time=True, on_page_scroll=on_page_scroll)
        scroll = observe_dashboard(Session(observer, context, page), fast_settings(**FAST_WIDGET), interactive=False)

        self.assertEqual(scheduled, ["details", "breakdown"])
        axes = [axis for key, axis, _ in page.history]
        self.assertEqual(axes, ["y", "y", "y", "x", "x", "x", "x"], "page scrolls down fully, then the pivot right")
        self.assertEqual((scroll["stop_reason"], scroll["page_vertical_position"]), ("END_OF_PAGE", 2100))
        timeline = scroll["observation_timeline"]
        self.assertEqual((timeline["jaql_after_scroll"], timeline["jaql_after_widget_scroll"],
                          timeline["jaql_at_stop"]), (1, 2, 2))
        widget = scroll["widget_scroll"]
        self.assertEqual(widget["horizontal_scroll_effect"], "TRIGGERED_JAQL")
        self.assertEqual(widget["requests_during_widget_scroll"]["jaql_requests_started"], 1)
        diagnostics = observer.diagnostics()
        self.assertEqual((diagnostics["jaql_requests_started"], diagnostics["jaql_requests_finished_retained"],
                          diagnostics["jaql_in_flight_at_stop"], diagnostics["events_ignored_after_stop"]),
                         (2, 2, 0, 0))


class FullLifecycleTests(unittest.TestCase):
    def test_every_phase_records_requests_until_final_observation(self):
        """Authentication, initial, vertical, horizontal, nested, interactive and final phases all keep recording."""
        context = DeferredDispatchContext()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        phases = []
        window_open, window_closed = threading.Event(), threading.Event()

        def add(phase, payload, delay=0.03):
            phases.append(phase)
            schedule_jaql(context, time.monotonic() + delay, payload)

        def on_page_scroll(position):
            if position == 1400:
                add("vertical", details_payload())

        def on_widget_scroll(key, axis, position):
            if (axis, position) in (("x", 800), ("y", 240)):
                add("horizontal" if axis == "x" else "nested_vertical", breakdown_payload())

        def on_pump():
            if window_open.is_set() and "interactive" not in phases:
                add("interactive", details_payload())
            if window_closed.is_set() and "final" not in phases:
                add("final", details_payload(), delay=0.6)

        def operator(prompt):
            window_open.set()
            time.sleep(1.2)
            window_closed.set()
            return ""

        pivot = Box("widget-0", x=True, y=True, cw=800, ch=300, sw=2400, sh=900)
        page = VerticalDomPage(context, time.monotonic, [pivot], on_scroll=on_widget_scroll, real_time=True,
                               on_page_scroll=on_page_scroll)
        page.on_pump = on_pump
        settings = fast_settings(**FAST_WIDGET, EDE_FINAL_OBSERVATION_MS="1200")

        add("authentication", details_payload())
        SisenseAuthenticator(playwright=None, settings=settings)._wait(page, 0.1)
        self.assertEqual(len(observer.jaql_requests()), 1, "delivered during an authentication wait")
        add("initial", details_payload(), delay=0.05)
        scroll = observe_dashboard(Session(observer, context, page), settings, interactive=True, input_fn=operator)

        self.assertEqual(phases, ["authentication", "initial", "vertical", "horizontal", "nested_vertical",
                                  "interactive", "final"])
        timeline = scroll["observation_timeline"]
        self.assertEqual(timeline["jaql_after_initial_observation"], 2)
        self.assertEqual(timeline["jaql_after_scroll"], 3)
        self.assertEqual(timeline["jaql_after_widget_scroll"], 5)
        self.assertEqual((scroll["ended_by"], scroll["jaql_requests_during_window"]), ("ENTER", 1))
        self.assertEqual(timeline["jaql_at_stop"], 7, "the final request arrived during final observation")
        self.assertEqual(scroll["widget_scroll"]["nested_vertical_scroll_effect"], "TRIGGERED_JAQL")
        diagnostics = observer.diagnostics()
        self.assertEqual((diagnostics["jaql_in_flight_at_stop"], diagnostics["events_ignored_after_stop"]), (0, 0))
        self.assertEqual(page.inventory_args[0]["exclude_titles"], [EDE_DETAILS_WIDGET_TITLE])
        self.assertEqual(page.inventory_args[0]["title"], BREAKDOWN_WIDGET_TITLE)


PRE_PHASE_2A_ENV = {
    "SISENSE_BASE_URL": "https://gahixreports.getinsured.com", "EDE_DASHBOARD_URL": DASHBOARD_URL,
    "EDE_DASHBOARD_ID": "", "EDE_DASHBOARD_TITLE": "", "SISENSE_EMAIL": "", "SISENSE_HEADLESS": "false",
    "PLAYWRIGHT_BROWSER_CHANNEL": "msedge", "SISENSE_SSO_WAIT_SECONDS": "300", "SHORT_TIMEOUT": "10000",
    "DEFAULT_TIMEOUT": "30000", "SLOW_TIMEOUT": "60000", "VERY_SLOW_TIMEOUT": "120000",
    "JAQL_MAX_ATTEMPTS": "3", "JAQL_BACKOFF_SECONDS": "2,5,10", "JAQL_BACKOFF_JITTER": "0.2",
    "EDE_SCROLL_MAX_STEPS": "12", "EDE_SCROLL_STEP_PIXELS": "700", "EDE_SCROLL_QUIET_MS": "2500",
    "EDE_SCROLL_MAX_WAIT_MS": "20000", "EDE_LOG_FORMAT": "text", "EDE_FAILURE_SCREENSHOTS": "false",
    "EDE_BREAKDOWN_APPROVED_FINGERPRINT": "", "SISENSE_LOGIN_EMAIL_SELECTOR": "",
    "SISENSE_LOGIN_SUBMIT_SELECTOR": "",
}


class BackwardCompatibilityTests(unittest.TestCase):
    def test_pre_phase_2a_env_loads_with_new_defaults(self):
        settings = load_settings(environ=PRE_PHASE_2A_ENV, project_root=Path(tempfile.mkdtemp()))
        defaults = ScrollSettings()
        self.assertEqual(settings.scroll, replace(defaults, max_steps=12, step_pixels=700, quiet_ms=2500,
                                                  max_wait_per_step_ms=20000))
        self.assertEqual((settings.scroll.min_wait_per_step_ms, settings.scroll.initial_observation_ms,
                          settings.scroll.final_observation_ms, settings.scroll.interactive_timeout_seconds,
                          settings.scroll.widget_scroll_enabled, settings.scroll.horizontal_max_steps,
                          settings.scroll.horizontal_step_pixels, settings.scroll.horizontal_min_wait_ms,
                          settings.scroll.nested_vertical_max_steps, settings.scroll.max_widget_containers,
                          settings.scroll.widget_scroll_max_seconds),
                         (3000, 10000, 5000, 600, True, 20, 400, 2000, 10, 4, 240))
        self.assertEqual(settings.business_rules, BusinessRules(expected_plan_year=None,
                                                                expected_permission_status="ACTIVE"))

    def test_env_example_declares_every_variable_the_code_reads(self):
        root = Path(__file__).resolve().parent.parent
        declared = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", (root / ".env.example").read_text(), re.M))
        read = set(re.findall(r'env\.\w+\(\s*"([A-Z][A-Z0-9_]+)"', (root / "ede" / "config.py").read_text()))
        self.assertEqual(read - declared, set())


class WidgetScrollSafetyTests(unittest.TestCase):
    def test_inventory_script_reads_geometry_not_content(self):
        for script in (SCROLL_INVENTORY_JS, CONTAINER_STEP_JS, CONTAINER_POSITION_JS):
            for forbidden in ("innerText", "innerHTML", "outerHTML", "fetch(", "XMLHttpRequest", "value"):
                self.assertNotIn(forbidden, script)
        self.assertEqual(SCROLL_INVENTORY_JS.count("textContent"), 1, "title is compared in the browser only")

    def test_discovery_never_clicks_types_or_submits(self):
        """Filters can only change through UI input; discovery uses scroll positions and the mouse wheel only."""
        package = Path(__file__).resolve().parent.parent / "ede" / "discovery"
        forbidden = {"click", "dblclick", "fill", "type", "press", "select_option", "check", "uncheck", "tap",
                     "set_input_files", "dispatch_event", "drag_to", "insert_text", "set_checked"}
        for path in package.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, forbidden, f"{path.name}:{node.lineno}")
                if isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, "keyboard", f"{path.name}:{node.lineno}")
        for script in (SCROLL_STEP_JS, SCROLL_POSITION_JS, SCROLL_INVENTORY_JS, CONTAINER_STEP_JS,
                       CONTAINER_POSITION_JS):
            for token in (".click(", "dispatchEvent", "submit(", ".value", "fetch(", "XMLHttpRequest", "sendBeacon",
                          "WebSocket", "localStorage", "cookie"):
                self.assertNotIn(token, script)

    def test_summary_shows_geometry_and_counts_only(self):
        context, clock = DeferredDispatchContext(), FakeClock()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID, clock=clock)
        page = DomPage(context, clock, pivot_boxes())
        widget = explore_widget_scroll(page, observer, SETTINGS, [BREAKDOWN_ID], "Breakdown",
                                       sleep=lambda s: page.wait_for_timeout(s * 1000), clock=clock)
        for item in widget["widget_scroll_containers"] + widget["page_scroll_containers"]:
            self.assertLessEqual(set(item), set(CONTAINER_FIELDS))
        text = "\n".join(summary_lines({"scroll": {"widget_scroll": widget}}))
        self.assertIn("Horizontal sweep widget-1: END_OF_CONTAINER", text)
        self.assertIn("visible=800x300 content=1600x900", text)
        self.assertIn("horizontal effect NO_NEW_REQUESTS", text)


SYNTHETIC_DASHBOARD = """<!doctype html><html><body style="margin:0">
<div id="layout" class="dashboard-layout" style="height:700px;width:1200px;overflow-y:auto">
  <div widgetid="DETAILS" style="height:400px;width:1100px">
    <div class="widget-title">EDE Details</div>
    <div id="details-scroller" style="height:300px;width:1000px;overflow:auto">
      <table style="width:3000px"><tr><td>900001</td><td>CONSUMER-NAME</td></tr></table>
      <div style="height:900px"></div>
    </div>
  </div>
  <div BREAKDOWN_ATTR style="height:600px;width:1100px">
    <div class="widget-title">Breakdown of Enrollments by EDE and Issuer</div>
    <div class="widget-body" style="height:500px;width:1000px">
      <div id="pivot" class="pivot-scroller" style="height:400px;width:700px;overflow:auto">
        <div style="width:2600px;height:1300px">Issuer A Issuer B</div>
      </div>
    </div>
  </div>
  <div style="height:1500px"></div>
</div></body></html>"""


class WidgetScrollRealBrowserTests(unittest.TestCase):
    """Runs the real scroll scripts in a local headless browser on a synthetic page; all requests are aborted."""

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright

            cls.playwright = sync_playwright().start()
            channel = os.environ.get("EDE_TEST_BROWSER_CHANNEL")
            cls.browser = cls.playwright.chromium.launch(headless=True, **({"channel": channel} if channel else {}))
        except Exception as exc:
            if getattr(cls, "playwright", None):
                cls.playwright.stop()
            raise unittest.SkipTest(f"local headless browser unavailable: {type(exc).__name__}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def page_for(self, breakdown_attr, pivot_width=2600):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.abort())
        page = context.new_page()
        page.set_content(SYNTHETIC_DASHBOARD.replace("BREAKDOWN_ATTR", breakdown_attr)
                         .replace("width:2600px", f"width:{pivot_width}px"))
        return page

    def run_sweep(self, page, ids=(BREAKDOWN_ID,), title=BREAKDOWN_WIDGET_TITLE):
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        settings = ScrollSettings(quiet_ms=10, max_wait_per_step_ms=200, horizontal_min_wait_ms=10,
                                  horizontal_step_pixels=400, step_pixels=300, horizontal_max_steps=20,
                                  nested_vertical_max_steps=20)
        return explore_widget_scroll(page, observer, settings, list(ids), title,
                                     exclude_widget_ids=["DETAILS"], exclude_titles=[EDE_DETAILS_WIDGET_TITLE])

    def details_untouched(self, page):
        return page.evaluate("[document.getElementById('details-scroller').scrollLeft,"
                             " document.getElementById('details-scroller').scrollTop]") == [0, 0]

    def test_title_fallback_never_climbs_into_ede_details(self):
        page = self.page_for("", pivot_width=600)
        result = self.run_sweep(page, ids=())
        self.assertEqual(result["widget_located_by"], "title")
        self.assertEqual([s["axis"] for s in result["sweeps"]], ["vertical"])
        self.assertEqual(len(result["widget_scroll_containers"]), 1)
        self.assertTrue(self.details_untouched(page))

    def test_candidate_containing_ede_details_is_rejected(self):
        page = self.page_for(f'widgetid="{BREAKDOWN_ID}"')
        outer = "c" * 24
        page.evaluate(f"document.getElementById('layout').setAttribute('data-oid', '{outer}')")
        result = self.run_sweep(page, ids=(outer,), title=None)
        self.assertFalse(result["widget_found"])
        self.assertEqual(result["candidates_rejected_as_excluded"], 1)
        self.assertEqual(result["sweeps"], [])
        self.assertTrue(self.details_untouched(page))
        self.assertIn("rejected because they contain EDE Details",
                      "\n".join(summary_lines({"scroll": {"widget_scroll": result}})))

    def test_nested_pivot_found_by_widget_id_and_swept_to_both_ends(self):
        page = self.page_for(f'widgetid="{BREAKDOWN_ID}"')
        result = self.run_sweep(page)
        self.assertEqual(result["widget_located_by"], "widget_id")
        pivot = [c for c in result["widget_scroll_containers"] if "pivot-scroller" in c["classes"]]
        self.assertEqual(len(pivot), 1)
        self.assertTrue(pivot[0]["x"] and pivot[0]["y"])
        sweeps = {s["axis"]: s for s in result["sweeps"]}
        self.assertEqual(sweeps["horizontal"]["stop_reason"], "END_OF_CONTAINER")
        self.assertEqual(sweeps["horizontal"]["final_position"], sweeps["horizontal"]["max_position"])
        self.assertGreater(sweeps["horizontal"]["steps_moved"], 3, "incremental, capped at 80% of visible width")
        self.assertEqual(sweeps["vertical"]["final_position"], sweeps["vertical"]["max_position"])
        self.assertEqual(page.evaluate("document.getElementById('pivot').scrollLeft"),
                         sweeps["horizontal"]["max_position"])
        self.assertTrue(self.details_untouched(page), "the EDE Details table is not scrolled")
        self.assertIn("dashboard-layout", json.dumps(result["page_scroll_containers"]))
        dumped = json.dumps(result)
        for value in ("900001", "CONSUMER-NAME", "Issuer A"):
            self.assertNotIn(value, dumped)

    def test_widget_located_by_title_when_id_attribute_absent(self):
        page = self.page_for('class="widget"')
        result = self.run_sweep(page)
        self.assertEqual(result["widget_located_by"], "title")
        self.assertEqual(result["horizontal_scroll_effect"], "NO_NEW_REQUESTS")
        self.assertTrue(self.details_untouched(page))


if __name__ == "__main__":
    unittest.main()
