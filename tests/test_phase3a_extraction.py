"""Phase 3A: guarded Pivot2 aggregate parser, authorization, plan-year snapshots, reconciliation (synthetic data).

Fixtures follow the published Sisense pivot client contract (see ede.extraction.schema). They do not prove the live
schema; the live schema profile in the discovery report does.
"""

import copy
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

from ede import cli
from ede.discovery.pivot2 import CONFIRMED_BY_WIDGET_ID, PROBABLE_BY_FIELD_OVERLAP, RESPONSE_COMPLETE, evaluate_pivot2
from ede.discovery.report import _pivot2_lines
from ede.extraction import schema
from ede.extraction.approval import (
    ApprovalRecordError,
    ApprovedDefinition,
    ExtractionNotAuthorized,
    authorize,
    definition_fingerprint,
    filter_summary,
    load_approval,
    plan_year_check,
)
from ede.extraction.dataset import BUSINESS_FIELDS, SnapshotError, assert_single_plan_year, build_snapshot, write_snapshot
from ede.extraction.parser import CALCULATED, SOURCE_REPORTED, UNAVAILABLE, ParseError, parse_aggregate, totals_availability
from ede.extraction.plan_years import PlanYearError, parse_plan_years
from ede.extraction.reconcile import FAIL, NOT_COMPARED, PASS, ExportFormatError, load_manual_export, reconcile
from ede.sanitize import assert_no_secret_keys
from tests.fixtures.synthetic import BREAKDOWN_ID
from tests.test_phase2c_responses import ID_A, ID_B, live_query, observed, pivot_frame

PARTNERS = ("Partner Alpha", "Partner Beta", "Partner Gamma")
ISSUERS = ("Issuer One", "Issuer Two")
SYNTHETIC_NAMES = PARTNERS + ISSUERS
OBSERVED_AT = datetime(2026, 12, 14, 15, 30, tzinfo=timezone.utc)


def headers(grand_index=None, order=(0, 1)):
    root = {"value": schema.ROOT_MARKER, "children": [{"value": ISSUERS[i], "index": i} for i in order]}
    if grand_index is not None:
        root["index"] = grand_index
    return root


def row(name, *cells):
    return {"value": name, "data": list(cells)}


ROWS = (row(PARTNERS[0], 7351, 0, 7351), row(PARTNERS[1], 1289, None, 1289), row(PARTNERS[2], 0, 42, 42))


def messages(rows=ROWS, grand_index=2, grand=None, chunks=None, total_rows=None, rows_count=None):
    """The live order: headers, metadata, data, dataFinish, totalRows, finish."""
    out = [("headers", headers(grand_index)), ("metadata", {"isSingleBranchTree": False})]
    for chunk in chunks if chunks is not None else [{"data": list(rows)}]:
        out.append(("data", chunk))
    if grand is not None:
        out.insert(1, ("grand", grand))
    count = len(rows) if rows_count is None else rows_count
    out += [("dataFinish", {"rowsCount": count}),
            ("totalRows", total_rows or {"rowsCount": count, "queryRowsCount": 9, "limitReached": False}),
            ("finish", {})]
    return out


def as_frames(msgs, guid=ID_A):
    return [("received", f"42/pivot2," + json.dumps([f"{kind}-{guid}", json.dumps(body)])) for kind, body in msgs]


def profiles(msgs):
    out = {}
    for kind, body in msgs:
        out[kind] = schema.merge_profiles(out.get(kind), schema.profile_message(kind, json.dumps(body)))
    return out


def approval(query=None, **changes):
    record = {"widget_id": BREAKDOWN_ID, "datasource": "MAIN",
              "rows_dimension": "[enrollment_partners.business_name]", "columns_dimension": "[enrollment.insurer_name]",
              "measure_dimension": "[enrollment.id]", "measure_aggregation": "count",
              "definition_fingerprint": definition_fingerprint(query or live_query()), "business_scope_approved": True}
    record.update(changes)
    return ApprovedDefinition.from_mapping(record)


def selected(attribution=CONFIRMED_BY_WIDGET_ID, state=RESPONSE_COMPLETE):
    return {"attribution": attribution, "response_attribution": {"state": state}}


def gate(query=None, **overrides):
    query = query if query is not None else live_query()
    arguments = dict(operator_approved=True, approval=approval(), requested_plan_year=2025,
                     selected_query=selected(), jaql=query, details_body_reads=0,
                     schema_status=schema.SCHEMA_SUPPORTED)
    arguments.update(overrides)
    return authorize(**arguments)


def with_year(query, year):
    query = copy.deepcopy(query)
    for item in query["metadata"]:
        if item["jaql"].get("level") == "years":
            item["jaql"]["filter"]["members"] = [f"{year}-01-01T00:00:00"]
    return query


class SchemaProfileTests(unittest.TestCase):
    def test_contract_response_matches_supported_layout(self):
        result = schema.conformance(profiles(messages()), [k for k, _ in messages()])
        self.assertEqual(result["status"], schema.SCHEMA_SUPPORTED, result["issues"])
        self.assertTrue(result["row_totals_source_reported"])
        self.assertFalse(result["column_totals_source_reported"])

    def test_profile_never_holds_labels_or_values(self):
        text = json.dumps(profiles(messages()))
        for forbidden in SYNTHETIC_NAMES + ("7351", "1289"):
            self.assertNotIn(forbidden, text)
        assert_no_secret_keys(profiles(messages()))

    def test_unsupported_layouts_are_reported(self):
        nested = messages()
        nested[0] = ("headers", {"children": [{"value": "Group", "children": [{"value": ISSUERS[0], "index": 0}]}]})
        self.assertIn("NESTED_COLUMN_HEADERS", schema.conformance(profiles(nested))["issues"])
        text_cells = messages(rows=[row(PARTNERS[0], "7,351", 1, 2)])
        self.assertIn("UNSUPPORTED_CELL_KINDS", schema.conformance(profiles(text_cells))["issues"])
        truncated = messages(total_rows={"rowsCount": 3, "limitReached": True})
        self.assertIn("RESPONSE_TRUNCATED_LIMIT_REACHED", schema.conformance(profiles(truncated))["issues"])
        mismatch = messages(rows_count=7)
        self.assertIn("ROW_COUNT_MISMATCH", schema.conformance(profiles(mismatch))["issues"])
        incomplete = messages()[:-1]
        self.assertIn("MISSING_FINISH_MESSAGE", schema.conformance(profiles(incomplete))["issues"])

    def test_nothing_observed(self):
        self.assertEqual(schema.conformance({})["status"], schema.SCHEMA_NOT_OBSERVED)


class ParserTests(unittest.TestCase):
    def test_header_to_cell_mapping_uses_leaf_index_not_position(self):
        msgs = messages(rows=[row(PARTNERS[0], 5, 9)], grand_index=None)
        msgs[0] = ("headers", headers(order=(1, 0)))
        cells = {(c.ede_partner_name, c.issuer_name): c.enrollment_count for c in parse_aggregate(msgs).cells}
        self.assertEqual(cells, {(PARTNERS[0], ISSUERS[0]): 5, (PARTNERS[0], ISSUERS[1]): 9})

    def test_missing_cells_stay_missing_and_zero_stays_zero(self):
        parsed = parse_aggregate(messages())
        cells = {(c.ede_partner_name, c.issuer_name): c.enrollment_count for c in parsed.cells}
        self.assertIsNone(cells[(PARTNERS[1], ISSUERS[1])])
        self.assertEqual(cells[(PARTNERS[0], ISSUERS[1])], 0)
        self.assertEqual((parsed.missing_cells, parsed.zero_cells), (1, 2))

    def test_totals_are_labelled_by_source(self):
        parsed = parse_aggregate(messages())
        self.assertEqual(parsed.row_totals[PARTNERS[0]].source, SOURCE_REPORTED)
        self.assertEqual(parsed.row_totals[PARTNERS[0]].value, 7351)
        self.assertEqual(parsed.row_totals[PARTNERS[1]].missing_cells, 1)
        self.assertEqual(parsed.column_totals[ISSUERS[0]].source, CALCULATED)
        self.assertEqual(parsed.column_totals[ISSUERS[0]].value, 8640)
        self.assertEqual(parsed.grand_total.source, CALCULATED)
        self.assertEqual(totals_availability(parsed),
                         {"row_totals": SOURCE_REPORTED, "column_totals": CALCULATED, "grand_total": CALCULATED})

    def test_source_grand_totals_when_the_grand_message_is_present(self):
        parsed = parse_aggregate(messages(grand={"data": {"value": "Grand Total", "data": [8640, 42, 8682]}}))
        self.assertEqual(parsed.column_totals[ISSUERS[1]], parsed.column_totals[ISSUERS[1]].__class__(42,
                         SOURCE_REPORTED, 1))
        self.assertEqual((parsed.grand_total.value, parsed.grand_total.source), (8682, SOURCE_REPORTED))

    def test_without_row_totals_everything_is_calculated(self):
        parsed = parse_aggregate(messages(rows=[row(PARTNERS[0], 3, 4)], grand_index=None))
        self.assertEqual(parsed.row_totals[PARTNERS[0]].source, CALCULATED)
        self.assertEqual(parsed.row_totals[PARTNERS[0]].value, 7)

    def test_empty_result_has_no_grand_total(self):
        parsed = parse_aggregate(messages(rows=[], chunks=[{"data": []}]))
        self.assertEqual((parsed.cells, parsed.grand_total.source), ([], UNAVAILABLE))

    def test_chunks_in_every_contract_form_are_combined_in_order(self):
        chunks = [{"data": [ROWS[0]]}, {"data": ROWS[1]}, {"data": {"value": schema.ROOT_MARKER, "children": [ROWS[2]]}},
                  {"data": []}]
        parsed = parse_aggregate(messages(chunks=chunks))
        self.assertEqual(parsed.partners, list(PARTNERS))

    def test_duplicate_chunks_and_rows_fail_closed(self):
        with self.assertRaises(ParseError) as caught:
            parse_aggregate(messages(chunks=[{"data": [ROWS[0]]}, {"data": [ROWS[0]]}], rows_count=2))
        self.assertEqual(caught.exception.code, "DUPLICATE_RESPONSE_CHUNK")
        with self.assertRaises(ParseError) as caught:
            parse_aggregate(messages(rows=[ROWS[0], row(PARTNERS[0], 1, 1, 2)]))
        self.assertEqual(caught.exception.code, "DUPLICATE_PARTNER_ROW")

    def test_incomplete_or_disordered_responses_fail_closed(self):
        cases = {
            "INCOMPLETE_RESPONSE": messages()[:-1],
            "ERROR_MESSAGE_RECEIVED": messages()[:-1] + [("error", {}), ("finish", {})],
            "DATA_AFTER_DATA_FINISH": messages()[:3] + [messages()[3], ("data", {"data": []})] + messages()[4:],
            "DATA_BEFORE_HEADERS": [messages()[2]] + messages()[:2] + messages()[3:],
            "MULTIPLE_HEADER_MESSAGES": [messages()[0]] + messages(),
            "MESSAGES_AFTER_FINISH": messages() + [("metadata", {})],
            "UNSUPPORTED_MESSAGE_TYPE": messages()[:-1] + [("dataBars", {}), ("finish", {})],
        }
        for code, msgs in cases.items():
            with self.subTest(code=code), self.assertRaises(ParseError) as caught:
                parse_aggregate(msgs)
            self.assertEqual(caught.exception.code, code)

    def test_expected_versus_observed_row_counts(self):
        for code, msgs in (("ROW_COUNT_MISMATCH", messages(rows_count=4)),
                           ("RESPONSE_TRUNCATED_LIMIT_REACHED",
                            messages(total_rows={"rowsCount": 3, "limitReached": True})),
                           ("RESPONSE_TRUNCATED_ROW_COUNT", messages(total_rows={"rowsCount": 500}))):
            with self.subTest(code=code), self.assertRaises(ParseError) as caught:
                parse_aggregate(msgs)
            self.assertEqual(caught.exception.code, code)

    def test_unsupported_layouts_and_cells_fail_closed(self):
        nested_columns = messages()
        nested_columns[0] = ("headers", {"children": [{"value": "G", "children": [{"value": "X", "index": 0}]}]})
        duplicate_issuer = messages()
        duplicate_issuer[0] = ("headers", {"children": [{"value": ISSUERS[0], "index": 0},
                                                        {"value": ISSUERS[0], "index": 1}]})
        no_index = messages()
        no_index[0] = ("headers", {"children": [{"value": ISSUERS[0]}]})
        cases = {
            "NESTED_COLUMN_HEADERS": nested_columns,
            "DUPLICATE_ISSUER_LABEL": duplicate_issuer,
            "COLUMN_LEAF_WITHOUT_INDEX": no_index,
            "GRAND_TOTAL_INDEX_COLLIDES_WITH_COLUMN": messages(grand_index=1),
            "NESTED_ROW_HEADERS": messages(rows=[{"value": PARTNERS[0], "data": [1, 2], "children": [row("x", 1)]}]),
            "PARTIAL_ROW_NODES": messages(rows=[{**row(PARTNERS[0], 1, 2), "isPart": True}]),
            "ROW_WITHOUT_LABEL": messages(rows=[row("", 1, 2)]),
            "ROW_WITHOUT_CELL_ARRAY": messages(rows=[{"value": PARTNERS[0], "data": {"a": 1}}]),
            "NON_INTEGER_COUNT": messages(rows=[row(PARTNERS[0], 1.5, 2)]),
            "NEGATIVE_COUNT": messages(rows=[row(PARTNERS[0], -1, 2)]),
            "UNSUPPORTED_CELL_FORMAT": messages(rows=[row(PARTNERS[0], "7,351", 2)]),
            "UNMAPPED_CELL_POSITIONS": messages(rows=[row(PARTNERS[0], 1, 2, 3, 99)]),
            "DATA_CHUNK_NOT_RECOGNIZED": messages(chunks=[{"data": [1, 2]}]),
        }
        for code, msgs in cases.items():
            with self.subTest(code=code), self.assertRaises(ParseError) as caught:
                parse_aggregate(msgs)
            self.assertEqual(caught.exception.code, code)
        for cell in (True, {"value": 5, "text": "5"}):
            with self.assertRaises(ParseError):
                parse_aggregate(messages(rows=[row(PARTNERS[0], cell, 2)]))

    def test_integral_floats_are_counts(self):
        parsed = parse_aggregate(messages(rows=[row(PARTNERS[0], 5.0, 2)], grand_index=None))
        self.assertEqual([c.enrollment_count for c in parsed.cells], [5, 2])

    def test_json_string_arguments_as_received(self):
        parsed = parse_aggregate([(kind, json.dumps(body)) for kind, body in messages()])
        self.assertEqual(len(parsed.cells), 6)
        with self.assertRaises(ParseError) as caught:
            parse_aggregate([("headers", "{not json")] + messages()[1:])
        self.assertEqual(caught.exception.code, "UNDECODABLE_MESSAGE")

    def test_parse_errors_never_carry_labels_or_values(self):
        for msgs in (messages(rows=[ROWS[0], row(PARTNERS[0], 77, 1, 78)]), messages(rows=[row(PARTNERS[0], "7,351", 2)]),
                     messages(rows_count=9)):
            with self.assertRaises(ParseError) as caught:
                parse_aggregate(msgs)
            for forbidden in SYNTHETIC_NAMES + ("7,351", "7351", "77"):
                self.assertNotIn(forbidden, str(caught.exception))


class AuthorizationTests(unittest.TestCase):
    def test_all_checks_pass_for_the_approved_definition(self):
        result = gate()
        self.assertTrue(result.approved, result.failed)
        result.require()

    def test_fingerprint_ignores_only_the_plan_year_members(self):
        base = definition_fingerprint(live_query())
        self.assertEqual(definition_fingerprint(with_year(live_query(), 2026)), base)
        self.assertEqual(definition_fingerprint({**live_query(), "queryGuid": "x"}), base)
        changes = []
        query = live_query()
        query["metadata"][4]["jaql"]["filter"]["members"] = ["Health"]
        changes.append(query)
        query = live_query()
        query["metadata"][7]["jaql"]["filter"]["filter"]["turnedOff"] = False
        changes.append(query)
        query = live_query()
        query["metadata"][2]["jaql"]["agg"] = "countduplicates"
        changes.append(query)
        query = live_query()
        query["metadata"].pop()
        changes.append(query)
        for changed in changes:
            self.assertNotEqual(definition_fingerprint(changed), base)

    def test_each_requirement_blocks_extraction(self):
        consumer = live_query()
        consumer["metadata"].append({"jaql": {"dim": "[enrollment.id]", "title": "id"}, "panel": "rows"})
        filter_changed = live_query()
        filter_changed["metadata"][5]["jaql"]["filter"]["members"] = ["Enrolled"]
        count_all = live_query()
        count_all["metadata"][2]["jaql"]["agg"] = "countduplicates"
        cases = {
            "OPERATOR_APPROVAL": dict(operator_approved=False),
            "APPROVAL_RECORD": dict(approval=None),
            "QUERY_CONFIRMED_BY_WIDGET_ID": dict(selected_query=selected(PROBABLE_BY_FIELD_OVERLAP)),
            "WIDGET_ID": dict(approval=approval(widget_id="0123456789abcdef01234567")),
            "DATASOURCE": dict(approval=approval(datasource="OTHER")),
            "MEASURE": dict(query=count_all),
            "DEFINITION_FINGERPRINT": dict(query=filter_changed),
            "BUSINESS_SCOPE_APPROVED": dict(approval=approval(business_scope_approved=False)),
            "PLAN_YEAR": dict(requested_plan_year=2026),
            "RESPONSE_COMPLETE": dict(selected_query=selected(state="RESPONSE_ATTRIBUTED_INCOMPLETE")),
            "NO_CONSUMER_LEVEL_OUTPUT": dict(query=consumer),
            "EDE_DETAILS_NOT_READ": dict(details_body_reads=1),
            "RESPONSE_SCHEMA_SUPPORTED": dict(schema_status=schema.SCHEMA_UNSUPPORTED),
        }
        for check, overrides in cases.items():
            with self.subTest(check=check):
                query = overrides.pop("query", None)
                result = gate(query, **overrides)
                self.assertFalse(result.approved)
                self.assertIn(check, result.failed)
                with self.assertRaises(ExtractionNotAuthorized):
                    result.require()

    def test_count_aggregation_is_never_substituted(self):
        approved_count_all = approval(measure_aggregation="countduplicates")
        self.assertIn("MEASURE", gate(approval=approved_count_all).failed)

    def test_plan_year_must_match_exactly(self):
        self.assertTrue(plan_year_check(live_query(), 2025)[0])
        self.assertFalse(plan_year_check(live_query(), 2026)[0])
        two_years = live_query()
        two_years["metadata"][3]["jaql"]["filter"]["members"].append("2026-01-01T00:00:00")
        self.assertFalse(plan_year_check(two_years, 2025)[0])
        off = live_query()
        off["metadata"][3]["jaql"]["filter"]["turnedOff"] = True
        self.assertFalse(plan_year_check(off, 2025)[0])
        no_year = live_query()
        del no_year["metadata"][3]
        self.assertFalse(plan_year_check(no_year, 2025)[0])

    def test_approval_for_one_year_does_not_cover_another_without_matching_query(self):
        query_2026 = with_year(live_query(), 2026)
        self.assertTrue(gate(query_2026, requested_plan_year=2026).approved)
        self.assertIn("PLAN_YEAR", gate(query_2026, requested_plan_year=2027).failed)

    def test_all_eleven_filters_are_preserved_in_the_summary(self):
        summary = filter_summary(live_query())
        self.assertEqual(len(summary), 11)
        self.assertEqual(sum(1 for f in summary if f["plan_year_filter"]), 1)
        self.assertEqual(sum(1 for f in summary if f["turned_off"]), 1)

    def test_approval_record_validation_and_loading(self):
        with self.assertRaises(ApprovalRecordError):
            ApprovedDefinition.from_mapping({"widget_id": BREAKDOWN_ID})
        with self.assertRaises(ApprovalRecordError):
            approval(definition_fingerprint="md5:abc")
        with self.assertRaises(ApprovalRecordError):
            approval(business_scope_approved="yes")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(load_approval(Path(tmp)))
            (Path(tmp) / "pivot2_extraction_approval.json").write_text("{bad", encoding="utf-8")
            with self.assertRaises(ApprovalRecordError):
                load_approval(Path(tmp))
            record = {"widget_id": BREAKDOWN_ID, "datasource": "MAIN", "rows_dimension": "r",
                      "columns_dimension": "c", "measure_dimension": "m", "measure_aggregation": "count",
                      "definition_fingerprint": "sha256:00", "business_scope_approved": False}
            (Path(tmp) / "pivot2_extraction_approval.json").write_text(json.dumps(record), encoding="utf-8")
            self.assertFalse(load_approval(Path(tmp)).business_scope_approved)


class PlanYearTests(unittest.TestCase):
    def test_parse_plan_years(self):
        self.assertEqual(parse_plan_years("2026,2027"), (2026, 2027))
        self.assertEqual(parse_plan_years(" 2025 , 2026 "), (2025, 2026))
        self.assertEqual(parse_plan_years(""), ())
        for bad in ("2026,2026", "2026,,2027", "26", "2026;2027", "1999", "PY2026"):
            with self.subTest(bad=bad), self.assertRaises(PlanYearError):
                parse_plan_years(bad)

    def test_plan_years_are_read_and_default_empty(self):
        from ede.config import load_settings
        from tests.fixtures.synthetic import DASHBOARD_URL

        config = (Path(__file__).resolve().parents[1] / "ede" / "config.py").read_text(encoding="utf-8")
        self.assertIn('env.str("EDE_REPORT_PLAN_YEARS")', config)
        configured = load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL}, project_root=Path(tempfile.mkdtemp()))
        self.assertEqual(configured.report_plan_years, ())


class SnapshotTests(unittest.TestCase):
    def snapshot(self, year=2025, query=None, **kwargs):
        parsed = parse_aggregate(messages())
        authorization = gate(query, requested_plan_year=year)
        return build_snapshot(parsed, authorization, plan_year=year, observed_at=OBSERVED_AT, **kwargs)

    def test_rows_carry_only_business_fields_and_keep_missing(self):
        snap = self.snapshot(snapshot_id="0123456789ab")
        self.assertTrue(all(tuple(r) == BUSINESS_FIELDS for r in snap.rows))
        self.assertEqual(len(snap.rows), 6)
        self.assertIn(None, [r["enrollment_count"] for r in snap.rows])
        self.assertEqual(snap.snapshot_timestamp, "2026-12-14T15:30:00Z")
        self.assertEqual(snap.lineage["status"], "PENDING_RECONCILIATION")

    def test_lineage_is_separate_and_free_of_values_and_secrets(self):
        lineage = self.snapshot().lineage
        assert_no_secret_keys(lineage)
        text = json.dumps(lineage)
        for forbidden in SYNTHETIC_NAMES + ("7351", ID_A, ID_B):
            self.assertNotIn(forbidden, text)
        self.assertEqual((lineage["missing_cells"], lineage["zero_cells"]), (1, 2))

    def test_snapshot_requires_an_approved_authorization_for_the_same_year(self):
        parsed = parse_aggregate(messages())
        with self.assertRaises(ExtractionNotAuthorized):
            build_snapshot(parsed, gate(operator_approved=False), plan_year=2025, observed_at=OBSERVED_AT)
        with self.assertRaises(SnapshotError):
            build_snapshot(parsed, gate(), plan_year=2026, observed_at=OBSERVED_AT)
        with self.assertRaises(SnapshotError):
            build_snapshot(parsed, gate(), plan_year=2025, observed_at=datetime(2026, 12, 14))

    def test_plan_years_are_stored_separately_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp)
            first = write_snapshot(private, self.snapshot(2026, with_year(live_query(), 2026)))
            second = write_snapshot(private, self.snapshot(2027, with_year(live_query(), 2027)))
            relative = [p.relative_to(private).as_posix() for p in first + second]
            self.assertTrue(relative[0].startswith("snapshots/PY2026/") and relative[2].startswith("snapshots/PY2027/"))
            self.assertTrue(relative[1].endswith("_lineage.json"))
            for path in first + second:
                self.assertNotIn(":", path.name)
            data = json.loads(first[0].read_text(encoding="utf-8"))
            self.assertEqual(assert_single_plan_year(data["rows"]), 2026)
            snap = self.snapshot(2026, with_year(live_query(), 2026), snapshot_id="aaaaaaaaaaaa")
            write_snapshot(private, snap)
            with self.assertRaises(SnapshotError):
                write_snapshot(private, snap)

    def test_years_are_never_combined(self):
        rows = [dict(r) for r in self.snapshot().rows]
        rows[0]["plan_year"] = 2026
        with self.assertRaises(SnapshotError):
            assert_single_plan_year(rows)

    def test_snapshot_paths_are_platform_neutral(self):
        stem = "20261214T153000Z_0123456789ab.json"
        for pure in (PureWindowsPath("C:/runtime/private") / "snapshots" / "PY2026" / stem,
                     PurePosixPath("/runtime/private") / "snapshots" / "PY2026" / stem):
            self.assertEqual(pure.parts[-3:], ("snapshots", "PY2026", stem))


def wide_csv(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.parsed = parse_aggregate(messages())

    def tearDown(self):
        self.tmp.cleanup()

    def export(self, lines, year=2025):
        return load_manual_export(wide_csv(self.dir / "export.csv", lines), year)

    MATCHING = ["business_name,Issuer One,Issuer Two,Grand Total", '"Partner Alpha","7,351",0,"7,351"',
                "Partner Beta,1289,,1289", "Partner Gamma,0,42,42", 'Grand Total,"8,640",42,"8,682"']

    def checks(self, result):
        return {c["check"]: c["status"] for c in result.checks}

    def test_matching_export_passes(self):
        result = reconcile(self.parsed, self.export(self.MATCHING), 2025)
        self.assertEqual(result.status, PASS, result.checks)
        self.assertEqual(self.checks(result)["ROW_TOTALS"], PASS)
        self.assertEqual(self.checks(result)["COLUMN_TOTALS"], PASS)

    def test_cell_and_missing_versus_zero_mismatches_fail(self):
        lines = list(self.MATCHING)
        lines[2] = "Partner Beta,1289,0,1289"
        result = reconcile(self.parsed, self.export(lines), 2025)
        cell = next(c for c in result.checks if c["check"] == "CELL_VALUES")
        self.assertEqual((result.status, cell["missing_versus_zero"]), (FAIL, 1))

    def test_coverage_and_plan_year_failures(self):
        lines = self.MATCHING[:3] + self.MATCHING[4:]
        checks = self.checks(reconcile(self.parsed, self.export(lines), 2025))
        self.assertEqual(checks["PARTNER_COVERAGE"], FAIL)
        lines = ["business_name,Issuer One,Issuer Three,Grand Total"] + self.MATCHING[1:]
        self.assertEqual(self.checks(reconcile(self.parsed, self.export(lines), 2025))["ISSUER_COVERAGE"], FAIL)
        self.assertEqual(self.checks(reconcile(self.parsed, self.export(self.MATCHING, 2026), 2025))["PLAN_YEAR"], FAIL)

    def test_totals_mismatch_and_absent_totals(self):
        lines = list(self.MATCHING)
        lines[-1] = "Grand Total,8640,42,9999"
        self.assertEqual(self.checks(reconcile(self.parsed, self.export(lines), 2025))["GRAND_TOTAL"], FAIL)
        plain = ["business_name,Issuer One,Issuer Two", "Partner Alpha,7351,0", "Partner Beta,1289,",
                 "Partner Gamma,0,42"]
        checks = self.checks(reconcile(self.parsed, self.export(plain), 2025))
        self.assertEqual((checks["ROW_TOTALS"], checks["GRAND_TOTAL"]), (NOT_COMPARED, NOT_COMPARED))
        self.assertEqual(checks["CELL_VALUES"], PASS)

    def test_long_format_and_rejected_exports(self):
        long = ["ede_partner_name,issuer_name,enrollment_count"] + [
            f"{c.ede_partner_name},{c.issuer_name},{'' if c.enrollment_count is None else c.enrollment_count}"
            for c in self.parsed.cells]
        self.assertEqual(reconcile(self.parsed, self.export(long), 2025).status, PASS)
        for bad in (self.MATCHING + ["Partner Alpha,1,1,2"], ["business_name,Issuer One", "Partner Alpha,7.5"],
                    ["business_name,Issuer One,Issuer One", "Partner Alpha,1,2"], ["business_name"],
                    long + [long[1]]):
            with self.subTest(bad=bad[-1]), self.assertRaises(ExportFormatError):
                self.export(bad)


class DiscoveryIntegrationTests(unittest.TestCase):
    def evaluate(self, frames):
        evidence = observed(frames).pivot2_evidence()
        return evaluate_pivot2(evidence, None, BREAKDOWN_ID)[0]

    def test_live_like_response_is_profiled_but_extraction_stays_disabled(self):
        section = self.evaluate([("sent", pivot_frame(ID_A))] + as_frames(messages()))
        query = section["breakdown_query"]
        self.assertEqual(query["response"]["schema_conformance"]["status"], schema.SCHEMA_SUPPORTED)
        readiness = query["extraction_readiness"]
        self.assertEqual(readiness["extraction"], "DISABLED_PENDING_APPROVAL")
        self.assertTrue(readiness["eligible_for_approval"])
        self.assertEqual(readiness["definition_fingerprint"], definition_fingerprint(live_query()))
        self.assertEqual(readiness["plan_year_filters"][0]["years"], ["2025"])
        self.assertEqual(readiness["filters_preserved"], 11)
        self.assertEqual(query["response"]["schema_profile"]["data"]["row_nodes"], 3)

    def test_report_section_has_no_response_values(self):
        section = self.evaluate([("sent", pivot_frame(ID_A))] + as_frames(messages()))
        assert_no_secret_keys(section)
        text = json.dumps(section) + "\n".join(_pivot2_lines(section))
        for forbidden in SYNTHETIC_NAMES + ("7351", "1289", ID_A):
            self.assertNotIn(forbidden, text)
        self.assertIn("Response schema: SCHEMA_MATCHES_SUPPORTED_LAYOUT", text)
        self.assertIn("Extraction: DISABLED_PENDING_APPROVAL", text)

    def test_unsupported_live_layout_is_not_eligible(self):
        msgs = messages(rows=[row(PARTNERS[0], {"value": 1}, 2)])
        query = self.evaluate([("sent", pivot_frame(ID_A))] + as_frames(msgs))["breakdown_query"]
        self.assertEqual(query["response"]["schema_conformance"]["status"], schema.SCHEMA_UNSUPPORTED)
        self.assertFalse(query["extraction_readiness"]["eligible_for_approval"])

    def test_unconfirmed_second_query_is_never_extracted(self):
        other = live_query(widget_ref=False)
        other["metadata"] = other["metadata"][:2] + [
            {"jaql": {"dim": "[enrollment.id]", "agg": "count", "title": "n"}, "panel": "measures"}]
        other["metadata"][1]["panel"] = "rows"
        frames = [("sent", pivot_frame(ID_A)), ("sent", pivot_frame(ID_B, other))]
        section = self.evaluate(frames + as_frames(messages()) + as_frames(messages(), ID_B))
        query = section["breakdown_query"]
        self.assertEqual(query["attribution"], CONFIRMED_BY_WIDGET_ID)
        probable = {"attribution": PROBABLE_BY_FIELD_OVERLAP, "response_attribution": {"state": RESPONSE_COMPLETE}}
        self.assertIn("QUERY_CONFIRMED_BY_WIDGET_ID", gate(other, selected_query=probable).failed)

    def test_extract_command_remains_pending(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["extract"]), cli.EXIT_PENDING)
        self.assertIn("PENDING", out.getvalue())


class ScopeSafetyTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1] / "ede" / "extraction"

    def test_extraction_package_sends_nothing(self):
        imports = re.compile(r"^\s*(?:from|import)\s+(playwright|requests|urllib\.request|http|socket|websocket|"
                             r"ede\.sisense\.(?:client|browser|auth))\b", re.MULTILINE)
        for path in self.ROOT.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(imports.search(text), path.name)
            for call in (".emit(", ".send(", ".evaluate(", ".goto("):
                self.assertNotIn(call, text, path.name)


if __name__ == "__main__":
    unittest.main()
