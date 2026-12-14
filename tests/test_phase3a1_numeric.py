"""Phase 3A.1: validated numeric string cells, matrix integrity, and value-free reporting (synthetic data)."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest import mock

from ede.config import load_settings
from ede.discovery.runner import run_discovery
from ede.extraction import numeric, schema
from ede.extraction.approval import definition_fingerprint
from ede.extraction.parser import CALCULATED, ParseError, parse_aggregate, totals_availability
from ede.sanitize import assert_no_secret_keys
from ede.sisense.observer import QueryTrafficObserver
from tests.fakes import FakeRequest, FakeResponse
from tests.fixtures.synthetic import BASE, DASHBOARD_ID, DASHBOARD_URL, ENDPOINT, HOST, details_payload, dumps
from tests.test_phase2b1_artifacts import APPROVED_REPORT_FILES, written_files
from tests.test_phase2b_pivot2 import GatewaySocket, live_like_definition
from tests.test_phase2c_responses import CONSUMER_BODY, ID_A, ID_B, handshake, live_query, pivot_frame
from tests.test_read_only_discovery import FAST_OBSERVATION_ENV, FakeContext, FakePage, FakeSession

ACCEPTED = {"0": 0, "123": 123, "27563": 27563, "999999999": 999_999_999, None: None}
REJECTED = {
    "N/A": "string_non_numeric",
    "": "string_empty",
    " ": "string_whitespace_only",
    "\t": "string_whitespace_only",
    " 12": "string_surrounding_whitespace",
    "12\r\n": "string_surrounding_whitespace",
    "12.5": "string_fractional_numeric",
    ".5": "string_fractional_numeric",
    "12.0": "string_integral_decimal",
    "-5": "string_negative_numeric",
    "-0": "string_negative_numeric",
    "+5": "string_signed_positive",
    "1e3": "string_scientific_notation",
    "1.5E+3": "string_scientific_notation",
    "NaN": "string_non_finite",
    "Infinity": "string_non_finite",
    "-inf": "string_non_finite",
    "12abc": "string_unsupported_numeric_format",
    "1_000": "string_unsupported_numeric_format",
    "0x1F": "string_unsupported_numeric_format",
    "12,34": "string_unsupported_numeric_format",
    "27,563": "string_formatted_integer",
    "1.234.567": "string_formatted_integer",
    "007": "string_leading_zero_integer",
    "1000000000": "string_integer_out_of_range",
    "9" * 400: "string_integer_out_of_range",
    "x" * 400: "string_non_numeric",
    "\u0661\u0662\u0663": "string_non_ascii_digits",
    "\uff11\uff12": "string_non_ascii_digits",
    "1\u0662": "string_non_ascii_digits",
    True: "boolean",
    False: "boolean",
    -1: "negative",
    1.5: "fractional",
    float("nan"): "non_finite_number",
    float("inf"): "non_finite_number",
    10 ** 12: "integer_out_of_range",
    1e15: "integer_out_of_range",
}
OBJECT_CELLS = ({"value": 5, "text": "5"}, [5])

PARTNER_NAMES = tuple(f"Partner Zeta {n:02d}" for n in range(19))
ISSUER_NAMES = tuple(f"Issuer Omega {n:02d}" for n in range(16))


def live_shaped_rows():
    """19 x 16 like the live profile: string counts and 61 nulls, no row-total position."""
    rows, nulls = [], 0
    for r, partner in enumerate(PARTNER_NAMES):
        cells = []
        for c in range(16):
            if nulls < 61 and (r * 16 + c) % 5 == 0:
                cells.append(None)
                nulls += 1
            else:
                cells.append(str(731_000 + r * 100 + c))
        rows.append({"value": partner, "data": cells})
    return rows


def headers(count=16, indexes=None):
    indexes = list(range(count)) if indexes is None else indexes
    return {"value": schema.ROOT_MARKER, "children": [{"value": ISSUER_NAMES[i], "index": idx}
                                                      for i, idx in enumerate(indexes)]}


def messages(rows, head=None, total_rows=None, data_finish=None):
    total = total_rows if total_rows is not None else {"rowsCount": len(rows), "queryRowsCount": 400}
    return [("headers", head or headers()), ("metadata", {}), ("data", {"data": rows}),
            ("dataFinish", data_finish if data_finish is not None else {"rowsCount": len(rows)}),
            ("totalRows", total), ("finish", {})]


def conformance(msgs, order=None):
    profiles = {}
    for kind, body in msgs:
        profiles[kind] = schema.merge_profiles(profiles.get(kind), schema.profile_message(kind, json.dumps(body)))
    return schema.conformance(profiles, order or [k for k, _ in msgs])


def single_cell(value):
    return messages([{"value": "P", "data": [value, "1"]}], head=headers(2))


class NumericClassificationTests(unittest.TestCase):
    def test_canonical_strings_and_null_are_accepted(self):
        for value, expected in ACCEPTED.items():
            with self.subTest(value=value):
                category, count = numeric.to_count(value)
                self.assertIn(category, numeric.ACCEPTED)
                self.assertEqual(count, expected)
        self.assertEqual(numeric.to_count(0), (numeric.INTEGER, 0))
        self.assertEqual(numeric.to_count(5.0), (numeric.INTEGRAL_FLOAT, 5))

    def test_ambiguous_and_invalid_formats_are_rejected_by_category(self):
        for value, category in REJECTED.items():
            with self.subTest(value=repr(value)[:20]):
                self.assertEqual(numeric.to_count(value), (category, None))
        for value in OBJECT_CELLS:
            self.assertEqual(numeric.to_count(value), ("object", None))

    def test_zero_and_null_stay_distinct(self):
        self.assertEqual(numeric.to_count("0"), (numeric.ASCII_UNSIGNED_INTEGER, 0))
        self.assertEqual(numeric.to_count(None), (numeric.MISSING, None))

    def test_range_is_documented_and_enforced(self):
        self.assertEqual(numeric.MAX_COUNT, 999_999_999)
        self.assertIn(numeric.classify(str(numeric.MAX_COUNT)), numeric.ACCEPTED)
        self.assertNotIn(numeric.classify(str(numeric.MAX_COUNT + 1)), numeric.ACCEPTED)

    def test_category_labels_are_fixed_and_report_safe(self):
        observed = {numeric.classify(v) for v in list(REJECTED) + list(ACCEPTED) + list(OBJECT_CELLS)}
        self.assertLessEqual(observed, set(numeric.CATEGORIES))
        assert_no_secret_keys(dict.fromkeys(numeric.CATEGORIES, 0))


class ProfilerParserConsistencyTests(unittest.TestCase):
    def test_profiler_and_parser_agree_on_every_value(self):
        for value in list(ACCEPTED) + list(REJECTED) + list(OBJECT_CELLS):
            if isinstance(value, float) and value != value or value in (float("inf"),):
                continue  # not representable in strict JSON; covered by direct classification
            with self.subTest(value=repr(value)[:20]):
                supported = conformance(single_cell(value))["status"] == schema.SCHEMA_SUPPORTED
                try:
                    parse_aggregate(single_cell(value))
                    parsed = True
                except ParseError:
                    parsed = False
                self.assertEqual(supported, parsed)
                self.assertEqual(supported, numeric.classify(value) in numeric.ACCEPTED)

    def test_rejected_formats_are_counted_not_recorded(self):
        result = conformance(messages([{"value": "P", "data": ["27,563", "12.5", " 7", "1"]}], head=headers(4)))
        self.assertEqual(result["status"], schema.SCHEMA_UNSUPPORTED)
        self.assertEqual(result["rejected_cell_formats"], {"string_formatted_integer": 1,
                                                           "string_fractional_numeric": 1,
                                                           "string_surrounding_whitespace": 1})
        self.assertIn("UNSUPPORTED_STRING_FORMATS", result["issues"])
        text = json.dumps(result)
        for forbidden in ("27,563", "12.5", "Issuer Omega"):
            self.assertNotIn(forbidden, text)

    def test_parse_errors_name_the_category_never_the_value(self):
        for value in ("27,563", "731905x", "1e9", "\u0661\u0662"):
            with self.assertRaises(ParseError) as caught:
                parse_aggregate(single_cell(value))
            self.assertNotIn(value, str(caught.exception))
            self.assertIn(numeric.classify(value), str(caught.exception))


class LiveShapedMatrixTests(unittest.TestCase):
    def test_live_shape_with_canonical_strings_is_supported_and_parsed(self):
        msgs = messages(live_shaped_rows())
        result = conformance(msgs)
        self.assertEqual(result["status"], schema.SCHEMA_SUPPORTED, result["issues"])
        self.assertEqual(result["truncation_check"], "ROW_COUNTS_COMPARED")
        self.assertIn("LIMIT_REACHED_NOT_REPORTED", result["observations"])
        self.assertFalse(result["row_totals_source_reported"] or result["column_totals_source_reported"])
        parsed = parse_aggregate(msgs)
        self.assertEqual((len(parsed.partners), len(parsed.issuers), len(parsed.cells)), (19, 16, 304))
        self.assertEqual(parsed.missing_cells, 61)
        self.assertIn("LIMIT_REACHED_NOT_REPORTED", parsed.observations)
        self.assertTrue(all(isinstance(c.enrollment_count, int) for c in parsed.cells if c.enrollment_count is not None))

    def test_totals_without_grand_or_root_index_are_cell_sums(self):
        parsed = parse_aggregate(messages(live_shaped_rows()))
        self.assertEqual(totals_availability(parsed), {"row_totals": CALCULATED, "column_totals": CALCULATED,
                                                       "grand_total": CALCULATED})
        self.assertEqual(CALCULATED, "CALCULATED_CELL_SUM")

    def test_mixed_integer_string_and_null_cells(self):
        parsed = parse_aggregate(messages([{"value": "P", "data": [3, "4", None, "0", 0.0]}], head=headers(5)))
        self.assertEqual([c.enrollment_count for c in parsed.cells], [3, 4, None, 0, 0])
        self.assertEqual((parsed.missing_cells, parsed.zero_cells), (1, 2))


class MatrixIntegrityTests(unittest.TestCase):
    def both(self, msgs, issue, code):
        result = conformance(msgs)
        self.assertIn(issue, result["issues"])
        self.assertEqual(result["status"], schema.SCHEMA_UNSUPPORTED)
        with self.assertRaises(ParseError) as caught:
            parse_aggregate(msgs)
        self.assertEqual(caught.exception.code, code)

    def test_short_rows_are_missing_positions_even_when_max_length_matches(self):
        rows = live_shaped_rows()
        rows[7]["data"] = rows[7]["data"][:15]
        self.both(messages(rows), "MISSING_CELL_POSITIONS", "MISSING_CELL_POSITIONS")

    def test_extra_positions_are_rejected_even_when_null(self):
        rows = live_shaped_rows()
        rows[3]["data"] = rows[3]["data"] + [None]
        self.both(messages(rows), "UNEXPECTED_CELL_POSITIONS", "UNMAPPED_CELL_POSITIONS")

    def test_column_indexes_must_be_unique_and_contiguous(self):
        rows = [{"value": "P", "data": ["1", "2", "3"]}]
        self.both(messages(rows, head=headers(2, [0, 2])), "NON_CONTIGUOUS_COLUMN_INDEXES",
                  "NON_CONTIGUOUS_COLUMN_INDEXES")
        self.both(messages(rows[:1], head=headers(2, [1, 1])), "DUPLICATE_COLUMN_INDEX", "DUPLICATE_COLUMN_INDEX")

    def test_duplicate_partner_rows(self):
        rows = live_shaped_rows()
        rows[5] = dict(rows[4])
        with self.assertRaises(ParseError) as caught:
            parse_aggregate(messages(rows))
        self.assertEqual(caught.exception.code, "DUPLICATE_RESPONSE_CHUNK")

    def test_row_counts_must_be_reported_and_consistent(self):
        rows = live_shaped_rows()
        self.both(messages(rows, total_rows={"queryRowsCount": 1}), "ROW_COUNT_NOT_REPORTED", "ROW_COUNT_NOT_REPORTED")
        self.both(messages(rows, data_finish={}), "ROW_COUNT_NOT_REPORTED", "ROW_COUNT_NOT_REPORTED")
        self.both(messages(rows, total_rows={"rowsCount": 25}), "RESPONSE_TRUNCATED_ROW_COUNT",
                  "RESPONSE_TRUNCATED_ROW_COUNT")
        self.both(messages(rows, total_rows={"rowsCount": 19, "limitReached": True}),
                  "RESPONSE_TRUNCATED_LIMIT_REACHED", "RESPONSE_TRUNCATED_LIMIT_REACHED")

    def test_explicit_false_limit_is_not_an_observation(self):
        result = conformance(messages(live_shaped_rows(), total_rows={"rowsCount": 19, "limitReached": False}))
        self.assertNotIn("LIMIT_REACHED_NOT_REPORTED", result["observations"])

    def test_complete_sequence_and_message_types(self):
        msgs = messages(live_shaped_rows())
        without_total = [m for m in msgs if m[0] != "totalRows"]
        self.assertIn("MISSING_TOTALROWS_MESSAGE", conformance(without_total)["issues"])
        with self.assertRaises(ParseError):
            parse_aggregate(without_total)
        bars = msgs[:-1] + [("dataBars", {}), ("finish", {})]
        self.both(bars, "UNSUPPORTED_MESSAGE_TYPE", "UNSUPPORTED_MESSAGE_TYPE")
        order = [k for k, _ in msgs[:-1]] + ["unknown_type", "finish"]
        self.assertIn("UNKNOWN_MESSAGE_TYPES", conformance(msgs, order)["issues"])
        self.assertIn("MESSAGES_AFTER_FINISH", conformance(msgs, [k for k, _ in msgs] + ["metadata"])["issues"])


def response_frames(guid, msgs):
    return [("received", "42/pivot2," + json.dumps([f"{kind}-{guid}", json.dumps(body)])) for kind, body in msgs]


def run_report(rows):
    """A full discovery run (fake browser) with the live-like query, an EDE Details response, and a probable query."""
    root = Path(tempfile.mkdtemp())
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
    probable = live_query(widget_ref=False)
    probable["metadata"][2]["jaql"]["agg"] = "countduplicates"
    frames = handshake("/pivot2") + [("sent", pivot_frame(ID_A)), ("sent", pivot_frame(ID_B, probable))]
    frames += response_frames(ID_A, messages(rows)) + response_frames(ID_B, messages(rows))
    for direction, payload in frames:
        socket.emit("framesent" if direction == "sent" else "framereceived", payload)
    settings = load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL, **FAST_OBSERVATION_ENV,
                                      "EDE_WIDGET_SCROLL_ENABLED": "false"}, project_root=root)
    authenticator = mock.Mock()
    authenticator.return_value.open_session.return_value = FakeSession(observer, context, page)
    stdout = io.StringIO()
    with mock.patch("playwright.sync_api.sync_playwright", return_value=mock.MagicMock()), \
            mock.patch("ede.sisense.auth.SisenseAuthenticator", authenticator), redirect_stdout(stdout):
        outcome = run_discovery(settings)
    return root, outcome, details_response, stdout.getvalue()


class ProductionReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root, cls.outcome, cls.details, cls.stdout = run_report(live_shaped_rows())
        cls.json_text = cls.outcome.json_report.read_text(encoding="utf-8")
        cls.html_text = cls.outcome.html_report.read_text(encoding="utf-8")
        cls.report = json.loads(cls.json_text)
        cls.values = [c for row in live_shaped_rows() for c in row["data"] if c is not None]

    def outputs(self):
        return (("json", self.json_text), ("html", self.html_text), ("console", self.stdout))

    def test_supported_schema_and_disabled_extraction_in_every_output(self):
        query = self.report["pivot2_transport"]["breakdown_query"]
        self.assertEqual(query["response"]["schema_conformance"]["status"], schema.SCHEMA_SUPPORTED)
        self.assertEqual(query["response"]["schema_profile"]["data"]["cell_formats"]
                         [numeric.ASCII_UNSIGNED_INTEGER], 243)
        readiness = query["extraction_readiness"]
        self.assertEqual(readiness["extraction"], "DISABLED_PENDING_APPROVAL")
        self.assertTrue(readiness["eligible_for_approval"])
        self.assertEqual(readiness["definition_fingerprint"], definition_fingerprint(live_query()))
        self.assertEqual(readiness["filters_preserved"], 11)
        for name, text in self.outputs():
            with self.subTest(output=name):
                self.assertIn("SCHEMA_MATCHES_SUPPORTED_LAYOUT", text)
                self.assertIn("DISABLED_PENDING_APPROVAL", text)

    def test_no_cell_values_labels_or_consumer_data_in_any_output(self):
        forbidden = PARTNER_NAMES + ISSUER_NAMES + tuple(self.values) + ("Partner Zeta", "Issuer Omega",
                                                                          "900001", "CONSUMER-NAME", ID_A, ID_B)
        for name, text in self.outputs():
            for value in forbidden:
                with self.subTest(output=name, value=value):
                    self.assertNotIn(value, text)
        self.assertEqual(self.details.body_reads, 0)
        self.assertEqual(written_files(self.root), APPROVED_REPORT_FILES)

    def test_probable_query_is_not_selected(self):
        query = self.report["pivot2_transport"]["breakdown_query"]
        self.assertEqual(query["attribution"], "CONFIRMED_BY_WIDGET_ID")
        others = query["additional_attributed_queries"] + self.report["pivot2_transport"]["other_queries"]
        self.assertTrue(all(o["attribution"] != "CONFIRMED_BY_WIDGET_ID" for o in others))

    def test_rejected_live_formats_are_reported_by_category_only(self):
        rows = live_shaped_rows()
        rows[0]["data"][1] = "27,563"
        root, outcome, details, stdout = run_report(rows)
        report = json.loads(outcome.json_report.read_text(encoding="utf-8"))
        conformance_result = report["pivot2_transport"]["breakdown_query"]["response"]["schema_conformance"]
        self.assertEqual(conformance_result["rejected_cell_formats"], {"string_formatted_integer": 1})
        self.assertFalse(report["pivot2_transport"]["breakdown_query"]["extraction_readiness"]["eligible_for_approval"])
        for text in (outcome.json_report.read_text(encoding="utf-8"), outcome.html_report.read_text(encoding="utf-8"),
                     stdout):
            self.assertNotIn("27,563", text)
            self.assertIn("string_formatted_integer", text)
        self.assertIn("rejected-cell-formats={'string_formatted_integer': 1}", stdout)
        self.assertEqual(details.body_reads, 0)

    def test_report_paths_are_platform_neutral(self):
        for relative in written_files(self.root):
            self.assertNotIn("\\", relative)
            self.assertEqual(PureWindowsPath(relative).as_posix(), PurePosixPath(relative).as_posix())


if __name__ == "__main__":
    unittest.main()
