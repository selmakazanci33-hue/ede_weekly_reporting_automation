import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from ede.config import load_settings
from ede.discovery.evaluate import (
    BLOCKED,
    COMPLETE,
    PARTIAL,
    ObservedQuery,
    evaluate_discovery,
    normalize_label,
    widget_titles_from_definitions,
)
from ede.discovery.payload_store import (
    PENDING_STATUS,
    build_payload_record,
    load_breakdown_payload,
    save_breakdown_payload,
)
from ede.discovery.report import render_html, summary_lines, write_reports
from ede.discovery.response_shape import describe_response
from ede.discovery.runner import observed_queries, persist_outcome, targets_observed
from ede.discovery.structure import describe_payload, identifier_dimensions, identifier_filters_with_values
from ede.sanitize import SensitiveOutputError
from ede.sisense.fingerprint import definition_fingerprint
from ede.sisense.models import InvalidJaqlPayloadError, VerifiedPayloadNotApproved
from ede.sisense.observer import QueryTrafficObserver
from tests.fakes import FakeEmitter, FakeRequest, FakeResponse, FakeWebSocket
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
    details_payload,
    dumps,
    other_payload,
)

FIXED_NOW = lambda: datetime(2099, 1, 5, 12, 0, tzinfo=timezone.utc)  # noqa: E731
CONSUMER_VALUES = ("900001", "900002")


class Reader:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.text


def query(seq, payload, status=200, response=None):
    raw = dumps(payload)
    return ObservedQuery(seq, ENDPOINT, status, json.loads(raw), raw, ["content-type", "x-xsrf-token"],
                         Reader(dumps(response)) if response is not None else None)


def evaluate(queries, **kwargs):
    return evaluate_discovery(queries, host=HOST, dashboard_id=DASHBOARD_ID, dashboard_url=DASHBOARD_URL,
                              now=FIXED_NOW, **kwargs)


def standard_queries():
    details_reader_query = query(3, details_payload(), response={"values": [[{"data": 900001}]]})
    return [
        query(1, other_payload(), response={"values": []}),
        query(2, breakdown_payload(), response=breakdown_response()),
        details_reader_query,
    ]


class StructureTests(unittest.TestCase):
    def test_breakdown_definition(self):
        described = describe_payload(breakdown_payload())
        self.assertEqual(described["widget"], {"id": BREAKDOWN_ID, "title": "Breakdown of Enrollments by EDE and Issuer"})
        self.assertEqual([d["jaql"]["title"] for d in described["dimensions"]], ["EDE Partner", "Issuer"])
        self.assertEqual(described["measures"][0]["jaql"]["formula"], "COUNT([ab12])")
        self.assertIn("[ab12]", described["measures"][0]["jaql"]["context"])
        self.assertEqual(described["filters"][0]["jaql"]["filter"]["members"], [2099])
        self.assertTrue(described["filters"][0]["isDashboardFilter"])

    def test_details_identifier_filter_redacted(self):
        text = json.dumps(describe_payload(details_payload()))
        for value in CONSUMER_VALUES:
            self.assertNotIn(value, text)
        self.assertEqual(identifier_filters_with_values(details_payload()), ["[synthetic_household.household_id]"])
        self.assertEqual(identifier_dimensions(details_payload()), ["[synthetic_enrollment.enrollment_id]"])

    def test_identifier_measure_context_is_allowed(self):
        payload = breakdown_payload()
        payload["metadata"][2]["jaql"]["context"]["[ab12]"].update(
            {"column": "enrollment_id", "dim": "[synthetic_enrollment.enrollment_id]"})
        self.assertEqual(identifier_dimensions(payload), [])
        self.assertEqual(identifier_filters_with_values(payload), [])


class ResponseShapeTests(unittest.TestCase):
    def test_shape_has_no_values(self):
        shape = describe_response(breakdown_response(), request_count=50000)
        text = json.dumps(shape)
        for value in ("Partner Alpha", "Issuer One", "120"):
            self.assertNotIn(value, text)
        self.assertEqual(shape["row_count"], 3)
        self.assertEqual(shape["column_count"], 3)
        self.assertEqual(shape["headers"], ["EDE Partner", "Issuer", "Enrollments"])
        self.assertEqual(shape["columns"][2]["data_types"], {"int": 3})
        self.assertFalse(shape["possibly_truncated"])

    def test_truncation_flag(self):
        self.assertTrue(describe_response(breakdown_response(), request_count=3)["possibly_truncated"])

    def test_single_row_layout_and_nulls(self):
        shape = describe_response({"values": [{"data": None}, {"data": 4}]})
        self.assertEqual(shape["values_layout"], "single_row_of_cells")
        self.assertEqual(shape["columns"][0]["null_or_na_count"], 1)


class EvaluateTests(unittest.TestCase):
    def test_complete_discovery(self):
        queries = standard_queries()
        result = evaluate(queries, scroll={"steps": 2})
        self.assertEqual(result.status, COMPLETE)
        breakdown = result.report["breakdown_widget"]
        self.assertEqual(breakdown["status"], "OBSERVED_PENDING_REVIEW")
        self.assertEqual(breakdown["widget_id"], BREAKDOWN_ID)
        self.assertEqual(breakdown["definitions"][0]["datasource"], "SyntheticEDE")
        self.assertEqual(breakdown["definitions"][0]["endpoint"], "/api/datasources/SyntheticEDE/jaql")
        self.assertEqual(result.breakdown_fingerprint, definition_fingerprint(breakdown_payload()))
        self.assertEqual(result.breakdown_body, breakdown_response())

        details = result.report["ede_details_widget"]
        self.assertEqual(details["response_policy"], "NOT_READ")
        self.assertEqual(queries[2].read_response_text.calls, 0)
        self.assertEqual(queries[0].read_response_text.calls, 0)
        self.assertEqual(result.report["other_widgets"][0]["title"], "Synthetic KPI")

    def test_report_contains_no_consumer_or_response_values(self):
        text = json.dumps(evaluate(standard_queries()).report)
        for value in CONSUMER_VALUES + ("Partner Alpha", "Issuer Two"):
            self.assertNotIn(value, text)

    def test_no_traffic(self):
        result = evaluate([], websocket_paths=["/socket.io/"])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(result.report["blockers"][0]["code"], "NO_DASHBOARD_QUERY_TRAFFIC")
        self.assertEqual(result.report["blockers"][0]["details"]["websocket_paths"], ["/socket.io/"])

    def test_breakdown_missing_with_definition_hint(self):
        definitions = [[{"oid": BREAKDOWN_ID, "title": "Breakdown of Enrollments by EDE and Issuer", "type": "pivot2"}]]
        result = evaluate([query(1, other_payload())], definition_bodies=definitions,
                          unrecognized_query_paths=["/api/datasources/SyntheticEDE/pivot"])
        blocker = next(b for b in result.report["blockers"] if b["code"] == "BREAKDOWN_WIDGET_NOT_OBSERVED")
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(blocker["details"]["widget_ids_in_dashboard_definition"], [BREAKDOWN_ID])
        self.assertEqual(blocker["details"]["unrecognized_query_endpoints"], ["/api/datasources/SyntheticEDE/pivot"])

    def test_details_missing_is_partial(self):
        result = evaluate([query(1, breakdown_payload(), response=breakdown_response())])
        self.assertEqual(result.status, PARTIAL)
        self.assertEqual([b["code"] for b in result.report["blockers"]], ["EDE_DETAILS_NOT_OBSERVED"])

    def test_breakdown_not_successful(self):
        result = evaluate([query(1, breakdown_payload(), status=500), query(2, details_payload())])
        self.assertEqual(result.status, BLOCKED)
        self.assertIn("BREAKDOWN_NOT_SUCCESSFUL", [b["code"] for b in result.report["blockers"]])

    def test_multiple_definitions_block(self):
        changed = breakdown_payload()
        changed["metadata"][3]["jaql"]["filter"]["members"] = [2098]
        result = evaluate([query(1, breakdown_payload(), response=breakdown_response()),
                           query(2, changed, response=breakdown_response()), query(3, details_payload())])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(result.report["breakdown_widget"]["definitions"]), 2)
        self.assertIsNone(result.breakdown_query)

    def test_repeated_identical_definition_is_one(self):
        result = evaluate([query(1, breakdown_payload(queryGuid="a"), response=breakdown_response()),
                           query(2, breakdown_payload(queryGuid="b"), response=breakdown_response()),
                           query(3, details_payload())])
        self.assertEqual(result.status, COMPLETE)
        self.assertEqual(result.report["breakdown_widget"]["definitions"][0]["request_count"], 2)

    def test_identifier_dimension_blocks_without_reading(self):
        payload = breakdown_payload()
        payload["metadata"][0]["jaql"].update({"column": "household_id", "dim": "[synthetic_household.household_id]"})
        q = query(1, payload, response=breakdown_response())
        result = evaluate([q, query(2, details_payload())])
        self.assertIn("BREAKDOWN_HAS_IDENTIFIER_DIMENSION", [b["code"] for b in result.report["blockers"]])
        self.assertEqual(q.read_response_text.calls, 0)

    def test_unparseable_and_error_responses(self):
        q = query(1, breakdown_payload())
        q.read_response_text = Reader("<html>login</html>")
        result = evaluate([q, query(2, details_payload())])
        self.assertIn("BREAKDOWN_RESPONSE_UNPARSEABLE", [b["code"] for b in result.report["blockers"]])
        result = evaluate([query(1, breakdown_payload(), response={"error": True, "details": "x"}),
                           query(2, details_payload())])
        self.assertIn("BREAKDOWN_RESPONSE_ERROR", [b["code"] for b in result.report["blockers"]])

    def test_duplicate_title(self):
        dup = breakdown_payload(widget="eeeeeeeeeeeeeeeeeeeeeeee;Breakdown of Enrollments by EDE and Issuer")
        result = evaluate([query(1, breakdown_payload(), response=breakdown_response()), query(2, dup),
                           query(3, details_payload())])
        self.assertIn("DUPLICATE_TARGET_TITLE", [b["code"] for b in result.report["blockers"]])
        self.assertEqual(result.status, BLOCKED)

    def test_other_dashboard_requests_ignored(self):
        foreign = breakdown_payload(dashboard="ffffffffffffffffffffffff;Other")
        result = evaluate([query(1, foreign)])
        self.assertIn("WRONG_DASHBOARD", [b["code"] for b in result.report["blockers"]])

    def test_title_normalization(self):
        self.assertEqual(normalize_label("  Breakdown of  Enrollments\u00a0by EDE and Issuer "),
                         normalize_label("breakdown of enrollments by ede and issuer"))
        payload = breakdown_payload(widget=f"{BREAKDOWN_ID};")
        result = evaluate([query(1, payload, response=breakdown_response()), query(2, details_payload())],
                          definition_bodies=[{"title": "Dash", "widgets": [
                              {"oid": BREAKDOWN_ID, "title": "Breakdown of Enrollments by EDE and Issuer"}]}])
        self.assertEqual(result.report["breakdown_widget"]["widget_id"], BREAKDOWN_ID)

    def test_definition_parsing(self):
        title, widgets = widget_titles_from_definitions([{"title": "D", "widgets": [{"oid": "w1", "title": "T"}]},
                                                         [{"_id": "w2", "title": "U", "type": "tablewidget"}]])
        self.assertEqual(title, "D")
        self.assertEqual(widgets["w2"]["type"], "tablewidget")


class PayloadStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def record(self, payload=None):
        return build_payload_record(raw_body=dumps(payload or breakdown_payload()), url=ENDPOINT, host=HOST,
                                    title="Breakdown of Enrollments by EDE and Issuer")

    def test_save_and_load_requires_approval(self):
        record = self.record()
        self.assertEqual(record["status"], PENDING_STATUS)
        self.assertEqual(record["datasource"], "SyntheticEDE")
        save_breakdown_payload(self.dir, record)
        with self.assertRaises(VerifiedPayloadNotApproved):
            load_breakdown_payload(self.dir, None, HOST)
        with self.assertRaises(VerifiedPayloadNotApproved):
            load_breakdown_payload(self.dir, "sha256:" + "0" * 64, HOST)
        query = load_breakdown_payload(self.dir, record["definition_fingerprint"], HOST)
        self.assertEqual(query.endpoint, ENDPOINT)
        self.assertEqual(query.raw_body, dumps(breakdown_payload()))

    def test_tampering_detected(self):
        record = self.record()
        path = save_breakdown_payload(self.dir, record)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["raw_body"] = data["raw_body"].replace("COUNT", "SUM")
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(InvalidJaqlPayloadError):
            load_breakdown_payload(self.dir, record["definition_fingerprint"], HOST)

    def test_refuses_identifier_values_and_details(self):
        with self.assertRaises(SensitiveOutputError):
            self.record(details_payload())

    def test_refuses_unlisted_endpoint(self):
        with self.assertRaises(InvalidJaqlPayloadError):
            build_payload_record(raw_body=dumps(breakdown_payload()), url=f"{BASE}/api/datasources/X/pivot",
                                 host=HOST, title="t")


class ReportTests(unittest.TestCase):
    def test_reports_written_and_escaped(self):
        result = evaluate(standard_queries())
        result.report["breakdown_widget"]["title"] = "<script>x</script>"
        out = Path(tempfile.mkdtemp())
        json_path, html_path = write_reports(out, result.report)
        self.assertTrue(json_path.is_file())
        html_text = html_path.read_text(encoding="utf-8")
        self.assertNotIn("<script>x", html_text)
        self.assertIn("NOT_READ", html_text)
        self.assertIn("Discovery status: DISCOVERY_COMPLETE_PENDING_REVIEW", summary_lines(result.report)[0])

    def test_report_with_session_key_refused(self):
        report = evaluate([]).report
        report["traffic"]["cookie"] = "x"
        with self.assertRaises(SensitiveOutputError):
            write_reports(Path(tempfile.mkdtemp()), report)

    def test_html_renders_blocked(self):
        self.assertIn("DISCOVERY_BLOCKED", render_html(evaluate([]).report))


class ObserverTests(unittest.TestCase):
    def test_observer_records_and_main_flow_reads(self):
        context = FakeEmitter()
        observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
        observer.attach(context)
        page = FakeEmitter()
        context.emit("page", page)

        jaql = FakeRequest(ENDPOINT, post_data=dumps(breakdown_payload()), response=FakeResponse(200, dumps(breakdown_response())))
        details = FakeRequest(ENDPOINT, post_data=dumps(details_payload()), response=FakeResponse(200, "{}"))
        definition = FakeRequest(f"{BASE}/api/v1/dashboards/{DASHBOARD_ID}", method="GET",
                                 response=FakeResponse(200, "{}"))
        pivot = FakeRequest(f"{BASE}/api/datasources/SyntheticEDE/pivot")
        unrelated = FakeRequest(f"{BASE}/api/v1/settings")
        for request in (jaql, details, pivot, unrelated):
            context.emit("request", request)
        self.assertEqual(observer.in_flight(), 2)
        for request in (jaql, details, definition, unrelated):
            context.emit("requestfinished", request)
        page.emit("websocket", FakeWebSocket("wss://gahixreports.getinsured.com/socket.io/?EIO=4"))

        self.assertEqual(observer.in_flight(), 0)
        self.assertEqual(len(observer.jaql_requests()), 2)
        self.assertEqual(len(observer.definition_requests()), 1)
        self.assertEqual(observer.unrecognized_query_paths(), ["/api/datasources/SyntheticEDE/pivot"])
        self.assertEqual(observer.websocket_paths(), ["/socket.io/"])
        self.assertTrue(observer.has_successful_jaql())
        self.assertTrue(targets_observed(observer)())

        queries = observed_queries(observer)
        self.assertEqual([q.widget[0] for q in queries], [BREAKDOWN_ID, DETAILS_ID])
        self.assertEqual(jaql.response().body_reads, 0)
        self.assertEqual(details.response().body_reads, 0)

        observer.stop()
        context.emit("requestfinished", FakeRequest(ENDPOINT, post_data="{}", response=FakeResponse(200)))
        self.assertEqual(len(observer.jaql_requests()), 2)

        result = evaluate(queries)
        self.assertEqual(jaql.response().body_reads, 1)
        self.assertEqual(details.response().body_reads, 0)
        self.assertEqual(result.status, COMPLETE)


class PersistOutcomeTests(unittest.TestCase):
    def settings(self, root):
        return load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL}, project_root=root)

    def test_complete_saves_payload_but_not_response_by_default(self):
        root = Path(tempfile.mkdtemp())
        outcome = persist_outcome(self.settings(root), evaluate(standard_queries()), save_response=False)
        self.assertTrue((root / "runtime" / "verified" / "breakdown_widget.json").is_file())
        self.assertIsNone(outcome.response_path)
        self.assertFalse((root / "runtime" / "private").exists())
        saved = json.loads(outcome.json_report.read_text(encoding="utf-8"))
        self.assertEqual(saved["saved_payload"]["status"], PENDING_STATUS)

    def test_optional_aggregate_response(self):
        root = Path(tempfile.mkdtemp())
        outcome = persist_outcome(self.settings(root), evaluate(standard_queries()), save_response=True)
        self.assertEqual(json.loads(outcome.response_path.read_text(encoding="utf-8"))["body"], breakdown_response())

    def test_blocked_saves_nothing(self):
        root = Path(tempfile.mkdtemp())
        outcome = persist_outcome(self.settings(root), evaluate([]), save_response=True)
        self.assertIsNone(outcome.payload_path)
        self.assertFalse((root / "runtime" / "verified").exists())
        self.assertTrue(outcome.html_report.is_file())


if __name__ == "__main__":
    unittest.main()
