"""Weekly enrollment origination reports. Synthetic Sisense frames only; no network and no live login."""

import io
import json
import tempfile
import unittest
import zipfile
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from openpyxl import load_workbook

from ede import cli
from ede.config import load_settings
from ede.discovery.definitions import DefinitionIndex
from ede.reporting.excel_report import MASTER_SHEETS, excel_text, write_master
from ede.reporting.model import NOT_VERIFIED, assess_georgia_access, observed_scope
from ede.reporting.pipeline import run_observed_session, run_weekly, year_prompt
from ede.reporting.validate import reporting_failed
from ede.sisense.observer import QueryTrafficObserver
from tests.fixtures.synthetic import BREAKDOWN_ID, DASHBOARD_ID, DASHBOARD_URL, HOST
from tests.test_phase2b_pivot2 import GatewaySocket
from tests.test_phase2c_responses import ID_A, ID_C, live_query, pivot_frame
from tests.test_phase3a_extraction import ISSUERS, PARTNERS, approval, as_frames, messages, row, with_year
from tests.test_read_only_discovery import FAST_OBSERVATION_ENV, FakeContext, FakePage, FakeSession

SECRET_ISSUER = "SECRET_ISSUER_ZZZ"
OBSERVED_AT = datetime(2026, 12, 14, 15, 30, tzinfo=timezone.utc)


def feed(socket, frames):
    for direction, payload in frames:
        socket.emit("framesent" if direction == "sent" else "framereceived", payload)


def query_frames(query, guid, msgs):
    return [("sent", pivot_frame(guid, query))] + as_frames(msgs, guid)


def open_session(frames):
    context, page = FakeContext(), FakePage()
    observer = QueryTrafficObserver(HOST, DASHBOARD_ID)
    observer.attach(context)
    context.emit("page", page)
    socket = GatewaySocket()
    page.emit("websocket", socket)
    feed(socket, frames)
    return FakeSession(observer, context, page), socket


def settings(root, years="2027"):
    env = {"EDE_DASHBOARD_URL": DASHBOARD_URL, "EDE_REPORT_PLAN_YEARS": years, "EDE_WIDGET_SCROLL_ENABLED": "false",
           **FAST_OBSERVATION_ENV}
    return load_settings(environ=env, project_root=root)


def document_json(html):
    start = html.index("const DATA = ") + len("const DATA = ")
    payload, _ = json.JSONDecoder().raw_decode(html[start:])
    return payload


def cell_text(path):
    texts = []
    workbook = load_workbook(path)
    for sheet in workbook.worksheets:
        texts.append(sheet.sheet_state)
        for row in sheet.iter_rows():
            texts.extend(str(cell.value) for cell in row if cell.value is not None)
    with zipfile.ZipFile(path) as archive:
        raw = b"\n".join(archive.read(name) for name in archive.namelist())
    return workbook, texts, raw


class ScopeAndCoverageTests(unittest.TestCase):
    def test_scope_keeps_enrolled_pending_and_refuses_both_labels(self):
        scope = observed_scope(live_query())
        statuses = [item["members"] for item in scope["filters"] if item["title"] == "Enrollment Status"]
        self.assertEqual(statuses, [["Enrolled", "Pending"]])
        permission = next(item for item in scope["filters"] if "Permission" in (item["title"] or ""))
        self.assertTrue(permission["turned_off"] or permission["exclusion"])
        self.assertFalse(scope["completed_only_label"])
        self.assertFalse(scope["active_only_label"])
        self.assertIn("not labeled completed-only", scope["statement"])
        self.assertIn("not labeled active-only", scope["statement"])

    def test_georgia_access_direct_is_not_verified_and_not_a_count(self):
        index = DefinitionIndex()
        index.widgets["a" * 24] = {"oid": "a" * 24, "title": "Georgia Access Direct Enrollments",
                                   "metadata": {"panels": []}}
        index.widgets[BREAKDOWN_ID] = {"oid": BREAKDOWN_ID, "title": "Breakdown of Enrollments by EDE and Issuer",
                                       "metadata": {"panels": []}}
        coverage = assess_georgia_access(index)
        self.assertEqual(coverage["status"], NOT_VERIFIED)
        self.assertIsNone(coverage["enrollment_count"])
        self.assertFalse(coverage["counted_as_zero"])
        self.assertFalse(coverage["calculated_by_subtraction"])
        self.assertFalse(coverage["authoritative_source_identified"])
        self.assertEqual([item["title"] for item in coverage["candidate_widgets"]],
                         ["Georgia Access Direct Enrollments"])
        self.assertIn("not calculated by subtracting", coverage["note"])

    def test_identifier_filter_members_are_not_copied(self):
        scope = observed_scope({"metadata": [{"jaql": {"dim": "[household.household_id]", "column": "household_id",
                                                       "title": "Household", "filter": {"members": ["900001"]}},
                                              "panel": "scope"}]})
        self.assertIsNone(scope["filters"][0]["members"])
        self.assertEqual(scope["filters"][0]["member_count"], 1)


class WeeklyExtractionTests(unittest.TestCase):
    def run_extract(self, years, frames, prompts=None):
        root = Path(tempfile.mkdtemp())
        session, socket = open_session(frames)
        seen = prompts if prompts is not None else []

        def operator(prompt):
            seen.append(prompt)
            return ""

        with mock.patch("ede.reporting.pipeline.observe_dashboard", return_value={}):
            result = run_observed_session(session, settings(root, years), approval(), input_fn=operator,
                                          observed_at=OBSERVED_AT)
        result["root"] = root
        result["session"] = session
        result["socket"] = socket
        return result

    def test_py2027_extracts_without_a_prompt_and_keeps_missing_cells(self):
        secret = [("sent", pivot_frame("other-guid-0001", {**with_year(live_query(), 2027), "widget": "b" * 24}))]
        secret += as_frames([("data", {"data": [{"value": SECRET_ISSUER, "data": ["424242"]}]})], "other-guid-0001")
        frames = query_frames(with_year(live_query(), 2027), ID_A, messages()) + secret
        result = self.run_extract("2027", frames)
        rows = result["document"]["rows"]
        self.assertEqual(result["document"]["plan_years"], [2027])
        self.assertIn((PARTNERS[0], ISSUERS[1], 0),
                      {(row["origination_platform"], row["issuer_name"], row["enrollment_count"]) for row in rows})
        missing = next(row for row in rows if row["origination_platform"] == PARTNERS[1]
                       and row["issuer_name"] == ISSUERS[1])
        self.assertIsNone(missing["enrollment_count"])
        self.assertTrue(all(row["origination_type"] == "EDE Partner" and row["source_system"] == "Sisense"
                            for row in rows))
        self.assertEqual(result["document"]["georgia_access_direct"]["status"], NOT_VERIFIED)
        self.assertFalse(result["document"]["comparisons"][0]["compared"])
        self.assertEqual(result["session"].observer.pivot2_messages(), {})
        blob = json.dumps(result["document"])
        self.assertNotIn(SECRET_ISSUER, blob)
        self.assertNotIn("424242", blob)
        dashboard = document_json(result["dashboard"].read_text(encoding="utf-8"))
        self.assertIn(ISSUERS[1], {row["issuer_name"] for row in dashboard["rows"]})
        issuer_html = result["issuer_html"][ISSUERS[0]].read_text(encoding="utf-8")
        issuer_data = document_json(issuer_html)
        self.assertTrue(all(row["issuer_name"] == ISSUERS[0] for row in issuer_data["rows"]))
        self.assertNotIn(ISSUERS[1], issuer_html)
        self.assertNotIn(SECRET_ISSUER, issuer_html)
        workbook, texts, raw = cell_text(result["workbook"])
        self.assertEqual(tuple(workbook.sheetnames), MASTER_SHEETS)
        self.assertTrue(all(state == "visible" for state in texts if state in {"visible", "hidden"}))
        self.assertIn("missing", texts)
        self.assertIn(0, [cell.value for sheet in workbook.worksheets for row in sheet.iter_rows() for cell in row])
        issuer_book, issuer_texts, issuer_raw = cell_text(result["issuer_xlsx"][ISSUERS[0]])
        self.assertTrue(all(sheet.sheet_state == "visible" for sheet in issuer_book.worksheets))
        self.assertNotIn(ISSUERS[1], issuer_texts)
        self.assertNotIn(ISSUERS[1].encode(), issuer_raw)
        self.assertNotIn(SECRET_ISSUER.encode(), issuer_raw)
        evidence = json.dumps(result["session"].observer.pivot2_evidence())
        diagnostics = json.dumps(result["session"].observer.diagnostics())
        self.assertNotIn("7351", evidence)
        self.assertNotIn("7351", diagnostics)
        self.assertTrue((result["root"] / "runtime" / "private" / "snapshots" / "PY2027").is_dir())
        self.assertFalse(reporting_failed(result["document"]["validation"]))
        self.assertTrue(any(item.get("layer") == "reporting" and item["status"] == "PASS"
                            for item in result["document"]["validation"]))

    def test_operator_selects_a_missing_plan_year_and_a_second_year_stays_separate(self):
        frames = query_frames(with_year(live_query(), 2026), ID_A, messages())
        prompts = []
        root = Path(tempfile.mkdtemp())
        session, socket = open_session(frames)

        def operator(prompt):
            prompts.append(prompt)
            feed(socket, query_frames(with_year(live_query(), 2027), ID_C, messages(rows=(row(PARTNERS[0], "8", "9", "17"),))))
            return ""

        with mock.patch("ede.reporting.pipeline.observe_dashboard", return_value={}):
            result = run_observed_session(session, settings(root, "2027,2026"), approval(), input_fn=operator,
                                          observed_at=OBSERVED_AT)
        self.assertEqual(len(prompts), 1)
        self.assertIn("2027", prompts[0])
        self.assertIn("Do not save the shared dashboard", prompts[0])
        self.assertEqual(result["document"]["plan_years"], [2027, 2026])
        years = {row["plan_year"] for row in result["document"]["rows"]}
        self.assertEqual(years, {2027, 2026})
        py2027 = [row for row in result["document"]["rows"] if row["plan_year"] == 2027]
        self.assertEqual(sorted(row["enrollment_count"] for row in py2027 if row["origination_platform"] == PARTNERS[0]
                                and row["issuer_name"] == ISSUERS[0]), [8])
        folders = sorted(path.name for path in (root / "runtime" / "private" / "snapshots").iterdir())
        self.assertEqual(folders, ["PY2026", "PY2027"])

    def test_comparison_uses_the_previous_snapshot_and_does_not_treat_missing_as_zero(self):
        first = self.run_extract("2027", query_frames(with_year(live_query(), 2027), ID_A, messages()))
        session, socket = open_session([])
        changed = (row(PARTNERS[0], 7352, 0, 7352), row(PARTNERS[1], 1289, None, 1289), row(PARTNERS[2], 0, 42, 42))

        def operator(prompt):
            feed(socket, query_frames(with_year(live_query(), 2027), ID_C, messages(rows=changed)))
            return prompt

        with mock.patch("ede.reporting.pipeline.observe_dashboard", return_value={}):
            second = run_observed_session(session, settings(first["root"], "2027"), approval(), input_fn=operator,
                                          observed_at=datetime(2026, 12, 21, 15, 30, tzinfo=timezone.utc))
        comparison = second["document"]["comparisons"][0]
        self.assertTrue(comparison["compared"])
        self.assertEqual(comparison["prior_snapshot_id"], first["document"]["snapshots"][0]["snapshot_id"])
        delta = next(line for line in comparison["lines"] if line["origination_platform"] == PARTNERS[0]
                     and line["issuer_name"] == ISSUERS[0])
        self.assertEqual((delta["prior"], delta["current"], delta["delta"]), (7351, 7352, 1))
        missing = next(line for line in comparison["lines"] if line["origination_platform"] == PARTNERS[1]
                       and line["issuer_name"] == ISSUERS[1])
        self.assertEqual(missing["change"], "MISSING")
        self.assertIsNone(missing["delta"])

    def test_csv_control_failure_still_writes_reports(self):
        root = Path(tempfile.mkdtemp())
        csv_path = root / "control.csv"
        csv_path.write_text("ede_partner_name,issuer_name,enrollment_count\nNobody,Nobody,1\n", encoding="utf-8")
        session, _socket = open_session(query_frames(with_year(live_query(), 2027), ID_A, messages()))
        record = {"widget_id": BREAKDOWN_ID, "datasource": "MAIN",
                  "rows_dimension": "[enrollment_partners.business_name]",
                  "columns_dimension": "[enrollment.insurer_name]", "measure_dimension": "[enrollment.id]",
                  "measure_aggregation": "count", "definition_fingerprint": approval().definition_fingerprint,
                  "business_scope_approved": True}
        verified = root / "runtime" / "verified"
        verified.mkdir(parents=True)
        (verified / "pivot2_extraction_approval.json").write_text(json.dumps(record), encoding="utf-8")

        @contextmanager
        def opener():
            yield session

        with mock.patch("ede.reporting.pipeline.observe_dashboard", return_value={}), redirect_stdout(io.StringIO()):
            code = run_weekly(settings(root, "2027"), reconcile_csvs=[f"2027={csv_path}"], opener=opener)
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertTrue(any((root / "reports").rglob("weekly_enrollment_report.xlsx")))
        self.assertTrue((root / "runtime" / "private" / "snapshots" / "PY2027").is_dir())

    def test_rejected_approval_writes_nothing(self):
        root = Path(tempfile.mkdtemp())
        with redirect_stdout(io.StringIO()) as out:
            code = run_weekly(settings(root, "2027"))
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("approval record", out.getvalue())
        self.assertFalse((root / "runtime" / "private").exists())


class ReportShapeTests(unittest.TestCase):
    def test_excel_text_is_not_a_formula(self):
        self.assertEqual(excel_text("=cmd"), "'=cmd")
        document = {
            "scope": {"statement": "scope", "filters": []},
            "georgia_access_direct": {"status": NOT_VERIFIED, "note": "not a count", "enrollment_count": None},
            "snapshots": [{"plan_year": 2027, "snapshot_id": "abc123abc123", "snapshot_timestamp": "2026-12-14T15:30:00Z",
                           "reconciliation_status": "NOT_PERFORMED"}],
            "comparisons": [{"plan_year": 2027, "compared": False, "prior_snapshot_id": None, "lines": []}],
            "rows": [{"snapshot_date": "2026-12-14", "plan_year": 2027, "issuer_name": "Issuer",
                      "origination_type": "EDE Partner", "origination_platform": "=cmd", "enrollment_count": None,
                      "source_system": "Sisense", "snapshot_id": "abc123abc123"}],
            "validation": [{"check": "GEORGIA_ACCESS_DIRECT", "status": NOT_VERIFIED, "detail": "not a count"}],
        }
        path = Path(tempfile.mkdtemp()) / "report.xlsx"
        write_master(path.parent, document)
        workbook = load_workbook(path.parent / "weekly_enrollment_report.xlsx")
        values = [cell.value for sheet in workbook.worksheets for row in sheet.iter_rows() for cell in row]
        self.assertIn("'=cmd", values)
        self.assertNotIn("=cmd", values)
        self.assertIn("missing", values)
        self.assertIn("NOT_VERIFIED", values)

    def test_prompt_names_the_year(self):
        self.assertIn("2027", year_prompt(2027))
        self.assertIn("Do not save the shared dashboard", year_prompt(2027))


class CommandTests(unittest.TestCase):
    def test_run_requires_plan_years_and_extract_stays_pending(self):
        self.assertNotIn("run", cli.PENDING_COMMANDS)
        out = io.StringIO()
        with mock.patch.dict("os.environ", {"EDE_DASHBOARD_URL": DASHBOARD_URL}, clear=True), \
                mock.patch("ede.config.load_dotenv", lambda *a, **k: None), redirect_stdout(out):
            code = cli.main(["run"])
        self.assertEqual(code, cli.EXIT_CONFIG)
        self.assertIn("EDE_REPORT_PLAN_YEARS", out.getvalue())
        with redirect_stdout(io.StringIO()) as pending:
            self.assertEqual(cli.main(["extract"]), cli.EXIT_PENDING)
        self.assertIn("PENDING", pending.getvalue())

    def test_plan_years_are_configuration(self):
        configured = load_settings(environ={"EDE_DASHBOARD_URL": DASHBOARD_URL, "EDE_REPORT_PLAN_YEARS": "2027,2026"},
                                   project_root=Path(tempfile.mkdtemp()))
        self.assertEqual(configured.report_plan_years, (2027, 2026))

    def test_reporting_package_sends_nothing_and_does_not_read_details_bodies(self):
        package = Path(__file__).resolve().parents[1] / "ede" / "reporting"
        for path in package.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for forbidden in (".body(", ".emit(", ".send(", ".goto(", "ede.sisense.client"):
                self.assertNotIn(forbidden, text, path.name)


if __name__ == "__main__":
    unittest.main()
