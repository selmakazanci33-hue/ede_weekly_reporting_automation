"""Reporting-layer checks. Counts in the December baseline test are expectations for that snapshot only."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from ede.reporting.excel_report import MASTER_SHEETS, write_master
from ede.reporting.html_report import write_dashboard
from ede.reporting.matrix import DuplicateCellKey, TOTAL_LABEL, index_cells
from ede.reporting.pipeline import _write_validated_reports
from ede.reporting.validate import read_matrix_blocks, reporting_failed, reporting_validation

FORBIDDEN = ("Completed Enrollments Only", "Active Enrollments Only", "Distinct Total Enrollments")
BASELINE_ID = "9eee764aea29"
EXAMPLES = (
    ("Alliant Health Plans", "Alliant Health Plans, Inc.", 408),
    ("Alliant Health Plans", "Ambetter from Peach State Health Plan", 27),
    ("Alliant Health Plans", "Anthem Blue Cross and Blue Shield", 36),
    ("Alliant Health Plans", "Antidote Health Plan", 3),
    ("Anthem BCBS", "Anthem Blue Cross and Blue Shield", 5974),
    ("Centene-Ambetter", "Ambetter from Peach State Health Plan", 15083),
    ("Alliant Health Plans", "CareSource Georgia Co.", None),
)


def cell(platform, issuer, count, *, year=2027, snapshot="snap-1", date="2026-12-14"):
    return {
        "snapshot_date": date, "plan_year": year, "issuer_name": issuer, "origination_type": "EDE Partner",
        "origination_platform": platform, "enrollment_count": count, "source_system": "Sisense",
        "snapshot_id": snapshot,
    }


def document(rows, snapshots=None):
    years = []
    for row in rows:
        if row["plan_year"] not in years and int(row["plan_year"]) not in years:
            years.append(row["plan_year"])
    if snapshots is None:
        snapshots = []
        seen = set()
        for row in rows:
            key = (str(row["snapshot_id"]), int(row["plan_year"]) if not isinstance(row["plan_year"], str) else int(row["plan_year"]))
            if key in seen:
                continue
            seen.add(key)
            snapshots.append({"snapshot_id": row["snapshot_id"], "plan_year": int(key[1]),
                              "snapshot_timestamp": "2026-12-14T00:00:00Z", "reconciliation_status": "NOT_PERFORMED"})
    return {
        "scope": {"statement": "Observed scope. Not completed-only and not active-only.", "filters": []},
        "georgia_access_direct": {"status": "NOT_VERIFIED", "note": "not a count", "enrollment_count": None,
                                  "origination_platform": "Georgia Access Direct"},
        "snapshots": snapshots,
        "comparisons": [{"plan_year": snap["plan_year"], "compared": False, "prior_snapshot_id": None, "lines": []}
                        for snap in snapshots],
        "rows": rows,
        "validation": [{"layer": "extraction", "check": "MEASURE_PRESERVED", "status": "PASS",
                        "detail": "Cell sums are not verified distinct totals."}],
        "fields": ["snapshot_date", "plan_year", "issuer_name", "origination_type", "origination_platform",
                   "enrollment_count", "source_system", "snapshot_id"],
        "labels": {},
        "issuers": [],
        "platforms": [],
    }


def matrix_value(block, row_label, column_label):
    return block["cells"][(row_label, column_label)]


class MatrixRegressionTests(unittest.TestCase):
    def write(self, rows, snapshots=None):
        folder = Path(tempfile.mkdtemp())
        payload = document(rows, snapshots)
        _write_validated_reports(folder, payload)
        return folder, payload

    def test_lookup_uses_platform_and_issuer_in_both_orientations(self):
        rows = [
            cell("Alliant Health Plans", "Alliant Health Plans, Inc.", 408),
            cell("Alliant Health Plans", "Ambetter from Peach State Health Plan", 27),
            cell("Alliant Health Plans", "Anthem Blue Cross and Blue Shield", 36),
            cell("Alliant Health Plans", "Antidote Health Plan", 3),
            cell("Alliant Health Plans", "CareSource Georgia Co.", None),
            cell("Anthem BCBS", "Alliant Health Plans, Inc.", None),
            cell("Anthem BCBS", "Ambetter from Peach State Health Plan", None),
            cell("Anthem BCBS", "Anthem Blue Cross and Blue Shield", 5974),
            cell("Anthem BCBS", "Antidote Health Plan", None),
            cell("Anthem BCBS", "CareSource Georgia Co.", None),
            cell("Centene-Ambetter", "Alliant Health Plans, Inc.", None),
            cell("Centene-Ambetter", "Ambetter from Peach State Health Plan", 15083),
            cell("Centene-Ambetter", "Anthem Blue Cross and Blue Shield", None),
            cell("Centene-Ambetter", "Antidote Health Plan", None),
            cell("Centene-Ambetter", "CareSource Georgia Co.", None),
        ]
        folder, payload = self.write(rows)
        workbook = load_workbook(folder / "weekly_enrollment_report.xlsx")
        self.assertEqual(tuple(workbook.sheetnames), MASTER_SHEETS)
        issuer_sheet = read_matrix_blocks(workbook["Issuer x Origination Platform"])[0]
        platform_sheet = read_matrix_blocks(workbook["Platform x Issuer"])[0]
        self.assertEqual(issuer_sheet["row_header"], "Issuer Name")
        self.assertEqual(platform_sheet["row_header"], "Origination Platform")
        self.assertEqual(matrix_value(issuer_sheet, "Alliant Health Plans, Inc.", "Alliant Health Plans"), 408)
        self.assertEqual(matrix_value(platform_sheet, "Alliant Health Plans", "Alliant Health Plans, Inc."), 408)
        self.assertEqual(matrix_value(issuer_sheet, "Ambetter from Peach State Health Plan", "Centene-Ambetter"), 15083)
        self.assertIsNone(matrix_value(issuer_sheet, "CareSource Georgia Co.", "Alliant Health Plans"))
        self.assertIsNone(issuer_sheet["row_totals"]["CareSource Georgia Co."])
        self.assertEqual(issuer_sheet["grand_total"], 408 + 27 + 36 + 3 + 5974 + 15083)
        self.assertFalse(reporting_failed(payload["validation"]))
        html = (folder / "weekly_enrollment_dashboard.html").read_text(encoding="utf-8")
        self.assertIn("Baseline snapshot — no previous snapshot available.", html)
        self.assertIn("Georgia Access", html)
        for phrase in FORBIDDEN:
            self.assertNotIn(phrase, html)

    def test_zero_stays_zero_and_all_missing_total_is_not_zero(self):
        rows = [
            cell("Platform Zero", "Issuer Zero", 0),
            cell("Platform Zero", "Issuer Missing", None),
            cell("Platform Empty", "Issuer Zero", None),
            cell("Platform Empty", "Issuer Missing", None),
        ]
        folder, payload = self.write(rows)
        workbook = load_workbook(folder / "weekly_enrollment_report.xlsx")
        block = read_matrix_blocks(workbook["Platform x Issuer"])[0]
        self.assertEqual(matrix_value(block, "Platform Zero", "Issuer Zero"), 0)
        self.assertIsNone(block["row_totals"]["Platform Empty"])
        self.assertEqual(block["row_totals"]["Platform Zero"], 0)
        self.assertIsNone(block["column_totals"]["Issuer Missing"])
        self.assertEqual(block["meta"]["Zero cells"], 1)
        self.assertEqual(block["meta"]["Source missing cells"], 3)
        self.assertEqual(block["meta"][TOTAL_LABEL], 0)
        self.assertFalse(reporting_failed(payload["validation"]))

    def test_string_plan_year_matches_and_years_stay_separate(self):
        rows = [
            cell("Platform", "Issuer", 408, year="2027"),
            cell("Platform", "Other", 1, year="2027"),
            cell("Platform", "Issuer", 9, year=2026, snapshot="snap-2026"),
            cell("Platform", "Other", 8, year=2026, snapshot="snap-2026"),
        ]
        folder, payload = self.write(rows)
        workbook = load_workbook(folder / "weekly_enrollment_report.xlsx")
        blocks = read_matrix_blocks(workbook["Issuer x Origination Platform"])
        self.assertEqual([block["plan_year"] for block in blocks], [2027, 2026])
        self.assertEqual(matrix_value(blocks[0], "Issuer", "Platform"), 408)
        self.assertEqual(matrix_value(blocks[1], "Issuer", "Platform"), 9)
        self.assertEqual(blocks[0]["grand_total"], 409)
        self.assertEqual(blocks[1]["grand_total"], 17)
        self.assertFalse(reporting_failed(payload["validation"]))

    def test_duplicate_key_is_rejected(self):
        rows = [cell("Platform", "Issuer", 5), cell("Platform", "Issuer", 6)]
        with self.assertRaises(DuplicateCellKey):
            index_cells(rows)
        with self.assertRaises(DuplicateCellKey):
            write_master(Path(tempfile.mkdtemp()), document(rows))

    def test_persisted_matrix_mismatch_fails_even_when_extraction_passed(self):
        folder, payload = self.write([
            cell("Platform", "Issuer A", 5),
            cell("Platform", "Issuer B", None),
        ])
        path = folder / "weekly_enrollment_report.xlsx"
        workbook = load_workbook(path)
        sheet = workbook["Issuer x Origination Platform"]
        found = False
        for row in sheet.iter_rows():
            for item in row:
                if item.value == 5:
                    item.value = "missing"
                    found = True
        self.assertTrue(found)
        workbook.save(path)
        checks = reporting_validation(payload, path, folder / "weekly_enrollment_dashboard.html")
        matrix = next(item for item in checks if item["check"] == "REPORTING_MATRIX_ISSUER_PLATFORM")
        self.assertEqual(matrix["status"], "FAIL")
        self.assertNotEqual(matrix["detail"], "0 mismatches against canonical source rows")
        self.assertTrue(any(item["layer"] == "extraction" and item["status"] == "PASS"
                            for item in payload["validation"]))
        self.assertTrue(reporting_failed(checks))


class DecemberBaselineTests(unittest.TestCase):
    def source_path(self):
        candidates = []
        override = os.environ.get("EDE_BASELINE_SOURCE_DATA")
        if override:
            candidates.append(Path(override))
        candidates.append(Path.home() / "Downloads" / "source_data.json")
        for path in candidates:
            if not path.is_file():
                continue
            document_on_disk = json.loads(path.read_text(encoding="utf-8"))
            if any(row.get("snapshot_id") == BASELINE_ID for row in document_on_disk.get("rows", [])):
                return path, document_on_disk
        return None, None

    def test_december_14_snapshot_matrices_match_source_rows(self):
        path, payload = self.source_path()
        if payload is None:
            self.skipTest("December 14 source_data.json is not on this machine")
        original = path.read_bytes()
        folder = Path(tempfile.mkdtemp())
        _write_validated_reports(folder, payload)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(reporting_failed(payload["validation"]))
        workbook = load_workbook(folder / "weekly_enrollment_report.xlsx")
        issuer_sheet = read_matrix_blocks(workbook["Issuer x Origination Platform"])
        platform_sheet = read_matrix_blocks(workbook["Platform x Issuer"])
        self.assertEqual(len(issuer_sheet), 1)
        self.assertEqual(len(platform_sheet), 1)
        issuer_block, platform_block = issuer_sheet[0], platform_sheet[0]
        self.assertEqual(issuer_block["row_header"], "Issuer Name")
        self.assertEqual(platform_block["row_header"], "Origination Platform")
        self.assertEqual(issuer_block["meta"]["Numeric cells"], 241)
        self.assertEqual(issuer_block["meta"]["Source missing cells"], 63)
        self.assertEqual(issuer_block["meta"]["Zero cells"], 0)
        self.assertEqual(issuer_block["meta"][TOTAL_LABEL], 409933)
        self.assertEqual(platform_block["meta"]["Numeric cells"], 241)
        self.assertEqual(platform_block["meta"]["Source missing cells"], 63)
        self.assertEqual(platform_block["grand_total"], 409933)
        self.assertEqual(len(issuer_block["cells"]), 304)
        self.assertEqual(len(platform_block["cells"]), 304)
        for platform, issuer, expected in EXAMPLES:
            self.assertEqual(matrix_value(issuer_block, issuer, platform), expected)
            self.assertEqual(matrix_value(platform_block, platform, issuer), expected)
        html = (folder / "weekly_enrollment_dashboard.html").read_text(encoding="utf-8")
        self.assertIn("Baseline snapshot — no previous snapshot available.", html)
        self.assertIn("Weekly EDE Enrollment Origination Report", html)
        self.assertIn("Snapshot date: 2026-12-14", html)
        self.assertIn("Plan year: 2027", html)
        self.assertIn("Source: Sisense", html)
        for phrase in FORBIDDEN:
            self.assertNotIn(phrase, html)
            for sheet in workbook.worksheets:
                for row in sheet.iter_rows():
                    for item in row:
                        if isinstance(item.value, str):
                            self.assertNotIn(phrase, item.value)


if __name__ == "__main__":
    unittest.main()
