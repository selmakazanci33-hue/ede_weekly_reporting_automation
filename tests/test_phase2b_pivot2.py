"""Phase 2B regressions: passive Sisense pivot2 WebSocket transport discovery (synthetic frames only)."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from ede.config import BREAKDOWN_WIDGET_TITLE, EDE_DETAILS_WIDGET_TITLE, BusinessRules, ScrollSettings
from ede.discovery.definitions import dashboard_filter_inheritance
from ede.discovery.evaluate import BLOCKED, PARTIAL
from ede.discovery.pivot2 import (
    CONFIRMED_BY_FIELD_SIGNATURE,
    CONFIRMED_BY_WIDGET_ID,
    NOT_ATTRIBUTED,
    PIVOT2_CONFIRMED,
    PIVOT2_NOT_ATTRIBUTED,
    PIVOT2_NOT_OBSERVED,
    PIVOT2_PROBABLE,
    PROBABLE_BY_FIELD_OVERLAP,
    attribute,
    evaluate_pivot2,
    identifier_usage,
)
from ede.discovery.report import summary_lines, write_reports
from ede.discovery.scroll import PIVOT_DOM_PROBE_JS, explore_widget_scroll
from ede.sisense.observer import MAX_PIVOT_QUERIES, QueryTrafficObserver
from ede.sisense.websocket_frames import mask, parse_frame, shape
from tests.fakes import FakeEmitter
from tests.fixtures.synthetic import BREAKDOWN_ID, DASHBOARD_ID, DETAILS_ID, HOST, details_payload_with_business_filters
from tests.test_phase2a_observation import evaluate, query

GUID = "123e4567-e89b-42d3-a456-426614174000"
OTHER_GUID = "abcdef01-2345-4678-9abc-def012345678"
XSRF = "XSRF-SECRET-TOKEN-VALUE"
SID = "SESSION-SID-VALUE"
PARTNERS = ("Partner Alpha", "Partner Beta")
COUNTS = (7351, 1289)


def live_like_definition(ignore=None):
    """Live-reported Breakdown shape: pivot2, rows business_name, columns insurer_name, values COUNT(enrollment.id)."""
    breakdown = {
        "oid": BREAKDOWN_ID, "title": BREAKDOWN_WIDGET_TITLE, "type": "pivot2", "subtype": "pivot2",
        "datasource": {"title": "MAIN", "live": False},
        "metadata": {"panels": [
            {"name": "rows", "items": [{"jaql": {"dim": "[enrollment_partners.business_name]",
                                                 "title": "business_name", "datatype": "text"}}]},
            {"name": "columns", "items": [{"jaql": {"dim": "[enrollment.insurer_name]",
                                                    "title": "insurer_name", "datatype": "text"}}]},
            {"name": "values", "items": [{"jaql": {"dim": "[enrollment.id]", "agg": "count",
                                                   "title": "# of unique id", "datatype": "numeric"}}]},
            {"name": "filters", "items": []},
        ]},
    }
    if ignore is not None:
        breakdown["metadata"]["ignore"] = ignore
    return {
        "oid": DASHBOARD_ID, "title": "Synthetic EDE Dashboard",
        "filters": [
            {"instanceid": "F1", "jaql": {"dim": "[enrollment.benefit_effective_date (Calendar)]", "level": "years",
                                          "title": "Benefit Effective Date",
                                          "filter": {"members": ["2025-01-01T00:00:00"]}}},
            {"instanceid": "F2", "jaql": {"dim": "[enrollment_partners.permission_status]",
                                          "title": "Partner Permission Status",
                                          "filter": {"members": ["ACTIVE", "INACTIVE"],
                                                     "filter": {"turnedOff": True}}}},
        ],
        "widgets": [breakdown,
                    {"oid": DETAILS_ID, "title": EDE_DETAILS_WIDGET_TITLE, "type": "tablewidget",
                     "metadata": {"panels": []}}],
    }


def pivot_jaql(widget_ref=False, columns="[enrollment.insurer_name]", datasource="MAIN"):
    jaql = {
        "datasource": {"title": datasource, "live": False},
        "metadata": [
            {"jaql": {"dim": "[enrollment_partners.business_name]", "title": "business_name", "datatype": "text"},
             "panel": "rows"},
            {"jaql": {"dim": columns, "title": "insurer_name", "datatype": "text"}, "panel": "columns"},
            {"jaql": {"dim": "[enrollment.id]", "agg": "count", "title": "# of unique id"}, "panel": "measures"},
            {"jaql": {"dim": "[enrollment.benefit_effective_date (Calendar)]", "level": "years",
                      "title": "Benefit Effective Date", "filter": {"members": ["2025-01-01T00:00:00"]}},
             "panel": "scope"},
            {"jaql": {"dim": "[enrollment_partners.permission_status]", "title": "Partner Permission Status",
                      "filter": {"members": ["ACTIVE", "INACTIVE"], "filter": {"turnedOff": True}}},
             "panel": "scope"},
        ],
    }
    if widget_ref:
        jaql["widget"] = f"{BREAKDOWN_ID};{BREAKDOWN_WIDGET_TITLE}"
    return jaql


def pivot_frame(guid=GUID, jaql=None):
    return "42/pivot2," + json.dumps(["pivot", json.dumps({"queryGuid": guid, **(jaql or pivot_jaql())})])


def response_frame(kind, guid=GUID):
    bodies = {
        "headers": {"rows": [{"title": "business_name"}], "columns": [{"title": "insurer_name"}]},
        "data": {"rows": [[PARTNERS[0], "Issuer One", COUNTS[0]], [PARTNERS[1], "Issuer Two", COUNTS[1]]]},
        "grand": {"total": sum(COUNTS)},
        "finish": {"totalRows": 2},
    }
    return "42/pivot2," + json.dumps([f"{kind}-{guid}", json.dumps(bodies[kind])])


HANDSHAKE_RECEIVED = ['0{"sid":"%s","pingInterval":25000}' % SID, '40/pivot2,{"sid":"%s"}' % SID,
                      '42/pivot2,["listen"]', '42/pivot2,["register",{}]', '42/pivot2,["csrf"]']
HANDSHAKE_SENT = ['40/pivot2,', '42/pivot2,["register",{}]',
                  '42/pivot2,["{\\"eventName\\": \\"_registerEvent\\", \\"data\\": \\"pivot2\\"}"]',
                  '42/pivot2,["csrf",{"X-XSRF-TOKEN":"%s"}]' % XSRF]
FORBIDDEN = (XSRF, SID, GUID, OTHER_GUID) + PARTNERS + tuple(str(c) for c in COUNTS) + ("Issuer One",)


class GatewaySocket(FakeEmitter):
    url = f"wss://{HOST}/gateway/?EIO=4&transport=websocket"


def observed(frames, watch_terms=()):
    """Feed (direction, payload) frames through a real observer; returns the observer."""
    context = FakeEmitter()
    observer = QueryTrafficObserver(HOST, DASHBOARD_ID, watch_terms=list(watch_terms))
    observer.attach(context)
    page = FakeEmitter()
    context.emit("page", page)
    socket = GatewaySocket()
    page.emit("websocket", socket)
    for direction, payload in frames:
        socket.emit("framesent" if direction == "sent" else "framereceived", payload)
    return observer


def full_exchange(jaql=None, guid=GUID):
    frames = [("received", f) for f in HANDSHAKE_RECEIVED] + [("sent", f) for f in HANDSHAKE_SENT]
    frames += [("sent", pivot_frame(guid, jaql)), ("received", "2"), ("sent", "3")]
    frames += [("received", response_frame(kind, guid)) for kind in ("headers", "data", "data", "grand", "finish")]
    return frames


class FrameParsingTests(unittest.TestCase):
    def test_engine_packets_and_session_ids_not_parsed(self):
        for payload, category in (("2", "engineio_ping"), ("3", "engineio_pong"),
                                  (HANDSHAKE_RECEIVED[0], "engineio_open"),
                                  (HANDSHAKE_RECEIVED[1], "socketio_connect")):
            info, argument = parse_frame(payload, "received")
            self.assertEqual(info["category"], category)
            self.assertIsNone(argument)
            self.assertNotIn(SID, json.dumps(info))
        self.assertEqual(parse_frame(HANDSHAKE_RECEIVED[1], "received")[0]["namespace"], "/pivot2")

    def test_csrf_token_never_parsed(self):
        info, argument = parse_frame(HANDSHAKE_SENT[3], "sent")
        self.assertEqual(info["category"], "security_handshake")
        self.assertIsNone(argument)
        self.assertNotIn(XSRF, json.dumps(info))

    def test_pivot_query_guid_masked_and_jaql_returned_for_memory_only(self):
        info, argument = parse_frame(pivot_frame(), "sent")
        self.assertEqual(info["category"], "pivot_query")
        self.assertEqual(info["guid"], mask(GUID))
        self.assertNotIn(GUID, json.dumps(info))
        self.assertNotIn("queryGuid", argument)
        self.assertEqual(argument["metadata"][2]["jaql"]["agg"], "count")

    def test_response_correlated_by_masked_guid(self):
        info, argument = parse_frame(response_frame("data"), "received")
        self.assertEqual(info["category"], "pivot_data")
        self.assertEqual(info["guid"], parse_frame(pivot_frame(), "sent")[0]["guid"])
        self.assertIsNotNone(argument)

    def test_event_names_categorised_without_identifiers(self):
        self.assertEqual(parse_frame(HANDSHAKE_SENT[2], "sent")[0]["category"], "event:_registerEvent")
        info = parse_frame('42/pivot2,["status-%s",{"x":1}]' % GUID, "received")[0]
        self.assertEqual(info["category"], "event:other", "names outside the allowlist are not echoed")
        self.assertEqual(parse_frame(b"\x00\x01binary", "received")[0]["category"], "binary")
        ack = parse_frame('43/pivot2,7[{"ok":true}]', "received")[0]
        self.assertEqual((ack["category"], ack["ack_id"]), ("socketio_ack", 7))
        self.assertEqual(parse_frame("not a packet", "received")[0]["category"], "text_other")

    def test_shape_contains_types_not_values(self):
        structure = shape(json.dumps({"rows": [[PARTNERS[0], "Issuer One", COUNTS[0]]], "householdId": 900001,
                                      "Healthsherpa": 12, "Partner Alpha": 3, "7351": 1}))
        text = json.dumps(structure)
        for value in (PARTNERS[0], "Issuer One", str(COUNTS[0]), "900001", "Healthsherpa"):
            self.assertNotIn(value, text)
        self.assertEqual(structure["unlisted_keys"], 3, "member-like keys are counted, not named")
        self.assertEqual(structure["keys"]["rows"]["first_item"]["first_item"], "string")
        self.assertEqual(structure["keys"]["rows"]["length"], 1)


class ObserverPivot2Tests(unittest.TestCase):
    def test_initial_load_query_retained_before_watch_terms_and_definitions(self):
        observer = observed(full_exchange())
        observer.add_watch_terms([BREAKDOWN_ID])
        evidence = observer.pivot2_evidence()
        self.assertEqual(len(evidence["queries"]), 1)
        self.assertEqual(evidence["queries"][0]["guid"], mask(GUID))
        self.assertEqual(evidence["namespaces"], ["/pivot2"])
        self.assertEqual(evidence["websocket_paths"], ["/gateway/"])
        chain = evidence["responses"][mask(GUID)]
        self.assertEqual(chain["order"], ["headers", "data", "grand", "finish"])
        self.assertEqual(chain["message_types"]["data"], 2)

    def test_diagnostics_contain_categories_but_no_secrets_ids_or_values(self):
        diagnostics = observed(full_exchange()).diagnostics()
        text = json.dumps(diagnostics)
        for forbidden in FORBIDDEN:
            self.assertNotIn(forbidden, text)
        websocket = diagnostics["websockets"][0]
        self.assertEqual(websocket["categories"]["sent:security_handshake"], 1)
        self.assertEqual(websocket["categories"]["sent:pivot_query"], 1)
        self.assertEqual(websocket["categories"]["received:pivot_data"], 2)
        self.assertEqual(websocket["namespaces"]["/pivot2"], 14, "every frame except open/ping/pong")
        self.assertEqual(diagnostics["pivot2_queries_observed"], 1)
        self.assertEqual(diagnostics["websocket_frames_recorded"], len(full_exchange()))

    def test_frames_after_stop_counted_separately(self):
        context = FakeEmitter()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        page = FakeEmitter()
        context.emit("page", page)
        socket = GatewaySocket()
        page.emit("websocket", socket)
        observer.stop()
        socket.emit("framereceived", "2")
        socket.emit("framesent", pivot_frame())
        diagnostics = observer.diagnostics()
        self.assertEqual(diagnostics["websocket_frames_after_stop"], 2)
        self.assertEqual(diagnostics["events_ignored_after_stop"], 0)
        self.assertEqual(observer.pivot2_evidence()["queries"], [])

    def test_pivot_queries_bounded(self):
        frames = [("sent", pivot_frame(f"{n:08d}-0000-4000-8000-000000000000")) for n in range(MAX_PIVOT_QUERIES + 5)]
        self.assertEqual(len(observed(frames).pivot2_evidence()["queries"]), MAX_PIVOT_QUERIES)


class AttributionTests(unittest.TestCase):
    def widget(self, **kwargs):
        return live_like_definition(**kwargs)["widgets"][0]

    def test_confirmed_by_field_signature_without_widget_reference(self):
        level, reasons = attribute(pivot_jaql(), self.widget(), BREAKDOWN_ID)
        self.assertEqual(level, CONFIRMED_BY_FIELD_SIGNATURE)
        self.assertIn("datasource title matches", reasons)

    def test_confirmed_by_widget_reference(self):
        self.assertEqual(attribute(pivot_jaql(widget_ref=True), None, BREAKDOWN_ID)[0], CONFIRMED_BY_WIDGET_ID)

    def test_aggregation_change_is_not_a_signature_match(self):
        jaql = pivot_jaql()
        jaql["metadata"][2]["jaql"]["agg"] = "countduplicates"
        self.assertEqual(attribute(jaql, self.widget(), BREAKDOWN_ID)[0], PROBABLE_BY_FIELD_OVERLAP)

    def test_partial_overlap_probable_and_other_datasource_not_attributed(self):
        self.assertEqual(attribute(pivot_jaql(columns="[enrollment.state]"), self.widget(), BREAKDOWN_ID)[0],
                         PROBABLE_BY_FIELD_OVERLAP)
        self.assertEqual(attribute(pivot_jaql(datasource="OTHER"), self.widget(), BREAKDOWN_ID)[0], NOT_ATTRIBUTED)

    def test_count_of_identifier_is_aggregate_measure_not_consumer_output(self):
        usage = identifier_usage(pivot_jaql())
        self.assertEqual(usage, [{"dim": "[enrollment.id]", "usage": "AGGREGATE_MEASURE", "agg": "count",
                                  "formula": None, "consumer_level_output": False}])
        raw = pivot_jaql()
        raw["metadata"][0]["jaql"] = {"dim": "[enrollment.id]", "title": "id"}
        grouping = [u for u in identifier_usage(raw) if u["usage"] == "GROUPING_DIMENSION"]
        self.assertTrue(grouping and grouping[0]["consumer_level_output"])

    def test_evaluate_pivot2_statuses(self):
        widget = self.widget()
        self.assertEqual(evaluate_pivot2({}, widget, BREAKDOWN_ID)[0]["status"], PIVOT2_NOT_OBSERVED)
        unrelated = {"queries": [{"guid": "id-x", "jaql": pivot_jaql(datasource="OTHER")}]}
        section, jaql = evaluate_pivot2(unrelated, widget, BREAKDOWN_ID)
        self.assertEqual((section["status"], jaql), (PIVOT2_NOT_ATTRIBUTED, None))
        self.assertNotIn("definition", section["other_queries"][0])
        probable = {"queries": [{"guid": "id-y", "jaql": pivot_jaql(columns="[enrollment.state]")}]}
        self.assertEqual(evaluate_pivot2(probable, widget, BREAKDOWN_ID)[0]["status"], PIVOT2_PROBABLE)

    def test_confirmed_section_reports_structure_without_values(self):
        evidence = observed(full_exchange()).pivot2_evidence()
        section, jaql = evaluate_pivot2(evidence, self.widget(), BREAKDOWN_ID)
        self.assertEqual(section["status"], PIVOT2_CONFIRMED)
        query = section["breakdown_query"]
        self.assertEqual(query["response"]["message_order"], ["headers", "data", "grand", "finish"])
        self.assertTrue(query["response"]["finished"])
        self.assertFalse(query["response"]["values_recorded"])
        self.assertIn("data", query["response"]["structure"])
        self.assertEqual(len(query["definition"]["measures"]), 1)
        self.assertIsNotNone(jaql)
        text = json.dumps(section)
        for forbidden in FORBIDDEN:
            self.assertNotIn(forbidden, text)


class EvaluateIntegrationTests(unittest.TestCase):
    def run_evaluate(self, frames, rules=BusinessRules(), definition=None):
        return evaluate([query(1, details_payload_with_business_filters())],
                        definition_bodies=[definition or live_like_definition()],
                        pivot2_evidence=observed(frames).pivot2_evidence(), business_rules=rules)

    def test_confirmed_pivot2_query_replaces_not_observed_blocker(self):
        result = self.run_evaluate(full_exchange(), rules=BusinessRules(expected_plan_year="2026"))
        report = result.report
        codes = {b["code"]: b for b in report["blockers"]}
        self.assertNotIn("BREAKDOWN_WIDGET_NOT_OBSERVED", codes)
        self.assertFalse(codes["BREAKDOWN_TRANSPORT_PIVOT2_WEBSOCKET"]["critical"])
        self.assertEqual(report["status"], PARTIAL)
        self.assertEqual(report["breakdown_widget"]["status"], "OBSERVED_VIA_PIVOT2_WEBSOCKET_PENDING_REVIEW")
        self.assertEqual(report["breakdown_widget"]["widget_id"], BREAKDOWN_ID)
        self.assertIsNone(result.breakdown_query, "no REST payload stored for the pivot2 query")
        review = report["business_filter_review"]
        self.assertEqual(review["status"], "BREAKDOWN_FILTERS_CAPTURED_FROM_PIVOT2_QUERY")
        flags = {(f["code"], f["source"]) for f in review["flags"]}
        self.assertIn(("PERMISSION_STATUS_INCLUDES_NON_ACTIVE", "breakdown_pivot2_query"), flags)
        self.assertIn(("PERMISSION_FILTER_TURNED_OFF", "breakdown_pivot2_query"), flags)
        self.assertIn(("PLAN_YEAR_MISMATCH", "breakdown_pivot2_query"), flags)
        self.assertEqual({e["status"] for e in review["breakdown_dashboard_filter_inheritance"]},
                         {"EXPECTED_INHERITED"})

    def test_report_and_summary_have_no_secrets_ids_or_values(self):
        report = self.run_evaluate(full_exchange()).report
        text = json.dumps(report)
        for forbidden in FORBIDDEN + ('"_jaql"', "queryGuid"):
            self.assertNotIn(forbidden, text)
        lines = "\n".join(summary_lines(report))
        self.assertIn(f"Pivot2 WebSocket transport: {PIVOT2_CONFIRMED}", lines)
        self.assertIn("[enrollment.id]: AGGREGATE_MEASURE", lines)
        json_path, html_path = write_reports(Path(tempfile.mkdtemp()), report)
        html = html_path.read_text(encoding="utf-8")
        self.assertIn("Pivot2 WebSocket transport", html)
        for forbidden in FORBIDDEN:
            self.assertNotIn(forbidden, html)

    def test_probable_query_keeps_not_observed_blocker(self):
        frames = full_exchange(jaql=pivot_jaql(columns="[enrollment.state]"))
        report = self.run_evaluate(frames).report
        blocker = next(b for b in report["blockers"] if b["code"] == "BREAKDOWN_WIDGET_NOT_OBSERVED")
        self.assertTrue(blocker["critical"])
        self.assertEqual(blocker["details"]["pivot2_status"], PIVOT2_PROBABLE)
        self.assertEqual(report["status"], BLOCKED)
        self.assertEqual(report["business_filter_review"]["status"], "BREAKDOWN_FILTERS_FROM_DEFINITION_ONLY")

    def test_no_websocket_traffic_unchanged_behaviour(self):
        report = self.run_evaluate([]).report
        self.assertEqual(report["pivot2_transport"]["status"], PIVOT2_NOT_OBSERVED)
        self.assertIn("BREAKDOWN_WIDGET_NOT_OBSERVED", {b["code"] for b in report["blockers"]})


class FilterInheritanceTests(unittest.TestCase):
    def statuses(self, ignore, filters=None):
        definition = live_like_definition(ignore=ignore)
        return [e["status"] for e in dashboard_filter_inheritance(definition["widgets"][0],
                                                                   filters or definition["filters"])]

    def test_inheritance_statuses_from_widget_ignore_settings(self):
        self.assertEqual(self.statuses(None), ["EXPECTED_INHERITED"] * 2)
        self.assertEqual(self.statuses({"all": True}), ["IGNORED_BY_WIDGET_ALL"] * 2)
        self.assertEqual(self.statuses({"dimensions": ["[enrollment_partners.permission_status]"]}),
                         ["EXPECTED_INHERITED", "IGNORED_BY_WIDGET_DIMENSION"])
        self.assertEqual(self.statuses({"ids": ["F1"]}), ["IGNORED_BY_WIDGET_FILTER_ID", "EXPECTED_INHERITED"])
        disabled = copy.deepcopy(live_like_definition()["filters"])
        disabled[0]["disabled"] = True
        self.assertEqual(self.statuses(None, disabled), ["DISABLED_ON_DASHBOARD", "EXPECTED_INHERITED"])

    def test_cascading_filter_reported_by_first_level(self):
        cascading = [{"levels": [{"dim": "[enrollment.state]", "title": "State"}, {"dim": "[enrollment.county]"}]}]
        entry = dashboard_filter_inheritance(live_like_definition()["widgets"][0], cascading)[0]
        self.assertEqual((entry["dim"], entry["cascading_levels"]), ("[enrollment.state]", 2))


class DomProbeStaticTests(unittest.TestCase):
    def test_probe_reads_no_text_and_is_read_only(self):
        self.assertEqual(PIVOT_DOM_PROBE_JS.count("textContent"), 1, "text is only tested for presence")
        for forbidden in ("innerText", "innerHTML", "outerHTML", "fetch(", "XMLHttpRequest", ".click(",
                          "dispatchEvent", "setAttribute", "scrollTo", "scrollLeft", "value ="):
            self.assertNotIn(forbidden, PIVOT_DOM_PROBE_JS)
        self.assertIn("aria-label", PIVOT_DOM_PROBE_JS, "aria-label attributes are skipped")


VIRTUAL_PIVOT = """<!doctype html><html><body style="margin:0">
<div widgetid="DETAILS" style="height:200px"><div class="widget-title">EDE Details</div>
  <table><tr><td data-row="0">900001</td><td>CONSUMER-NAME</td></tr></table></div>
<div BREAKDOWN_ATTR style="height:500px;width:1000px">
  <div class="widget-title">Breakdown of Enrollments by EDE and Issuer</div>
  <div id="pivot" class="pivot-scroller" style="height:300px;width:600px;overflow-x:auto;overflow-y:hidden">
    <div id="canvas" style="width:4000px;height:280px;position:relative"></div>
  </div>
</div>
<script>
  const pivot = document.getElementById('pivot'), canvas = document.getElementById('canvas');
  function render() {
    const first = Math.floor(pivot.scrollLeft / 100);
    canvas.innerHTML = '';
    for (let c = first; c < first + 7; c++) for (let r = 0; r < 3; r++) {
      const d = document.createElement('div');
      d.className = 'table-grid__cell'; d.setAttribute('data-col-index', c); d.setAttribute('data-row-index', r);
      d.setAttribute('data-value', 7351); d.setAttribute('aria-label', 'Partner Alpha');
      d.style.cssText = 'position:absolute;width:100px;height:30px;left:' + (c * 100) + 'px;top:' + (r * 30) + 'px';
      d.textContent = r === 0 ? 'Issuer ' + c : 'Partner Alpha 7351';
      canvas.appendChild(d);
    }
  }
  pivot.addEventListener('scroll', render); render();
</script></body></html>"""


class DomProbeRealBrowserTests(unittest.TestCase):
    """Runs the structure probe in a local headless browser on a synthetic virtualized pivot; requests aborted."""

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

    def sweep(self, breakdown_attr, ids=(BREAKDOWN_ID,)):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.abort())
        page = context.new_page()
        page.set_content(VIRTUAL_PIVOT.replace("BREAKDOWN_ATTR", breakdown_attr))
        settings = ScrollSettings(quiet_ms=10, max_wait_per_step_ms=200, horizontal_min_wait_ms=10,
                                  horizontal_step_pixels=400, horizontal_max_steps=20, nested_vertical_max_steps=5)
        return explore_widget_scroll(page, QueryTrafficObserver(HOST, DASHBOARD_ID), settings, list(ids),
                                     BREAKDOWN_WIDGET_TITLE, exclude_widget_ids=["DETAILS"],
                                     exclude_titles=[EDE_DETAILS_WIDGET_TITLE])

    def test_probe_shows_virtualized_columns_without_text(self):
        result = self.sweep(f'widgetid="{BREAKDOWN_ID}"')
        probe = result["pivot_dom_probe"]
        before, after = probe["before_widget_scroll"], probe["after_horizontal_scroll"]
        self.assertTrue(before["found"] and after["found"])
        cols_before = next(a for a in before["numeric_attributes"] if a["name"] == "data-col-index")
        cols_after = next(a for a in after["numeric_attributes"] if a["name"] == "data-col-index")
        self.assertEqual(cols_before["min"], 0)
        self.assertGreater(cols_after["min"], cols_before["max"], "rendered column window moved: virtualized")
        self.assertEqual(before["text_leaf_elements"], 22, "21 rendered cells plus the widget title")
        self.assertIn("table-grid__cell", [c["name"] for c in before["classes"]])
        self.assertNotIn("data-value", [a["name"] for a in before["numeric_attributes"]])
        text = json.dumps(probe)
        for value in ("Issuer 1", "Partner Alpha", "7351", "900001", "CONSUMER-NAME"):
            self.assertNotIn(value, text)

    def test_probe_skipped_when_located_by_title(self):
        result = self.sweep('class="widget"')
        self.assertEqual(result["widget_located_by"], "title")
        self.assertNotIn("pivot_dom_probe", result)

    def test_probe_refuses_root_containing_ede_details(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.abort())
        page = context.new_page()
        page.set_content(f'<div data-oid="{BREAKDOWN_ID}">' + VIRTUAL_PIVOT.replace("BREAKDOWN_ATTR", "") + "</div>")
        probe = page.evaluate(PIVOT_DOM_PROBE_JS, {"widget_ids": [BREAKDOWN_ID], "exclude_ids": ["DETAILS"]})
        self.assertEqual(probe, {"found": False, "rejected_as_excluded": True})


if __name__ == "__main__":
    unittest.main()
