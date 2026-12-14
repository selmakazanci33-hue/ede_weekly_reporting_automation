import logging
import unittest

from ede.logging_setup import RedactionFilter, redact
from ede.sanitize import (
    SensitiveOutputError,
    assert_no_secret_keys,
    filter_has_values,
    is_identifier_field,
    summarize_filter,
)


class IdentifierTests(unittest.TestCase):
    def test_identifier_columns(self):
        for table, column, dim in (
            ("enrollment", "enrollment_id", None),
            ("x", "household_id", None),
            ("ssap_applications", "id", None),
            (None, None, "[enrollee.member_id]"),
            ("enrollee", "exchg_indiv_identifier", None),
            ("person", "birth_date", None),
            (None, None, "[households.id]"),
        ):
            with self.subTest(table=table, column=column, dim=dim):
                self.assertTrue(is_identifier_field(table, column, dim))

    def test_aggregate_columns_are_not_identifiers(self):
        for table, column in (("issuer", "issuer_name"), ("partner", "partner_name"),
                              ("enrollment", "hios_issuer_id"), ("enrollment", "plan_year"),
                              ("issuer", "id")):
            with self.subTest(column=column):
                self.assertFalse(is_identifier_field(table, column, None))


class FilterSummaryTests(unittest.TestCase):
    def test_identifier_members_redacted(self):
        out = summarize_filter({"explicit": True, "members": [101, 102, 103]}, identifier=True)
        self.assertEqual(out, {"explicit": True, "members": {"redacted": True, "member_count": 3}})

    def test_identifier_scalar_condition_redacted(self):
        out = summarize_filter({"equals": 12345}, identifier=True)
        self.assertEqual(out, {"equals": "[REDACTED]"})

    def test_aggregate_members_kept_and_bounded(self):
        self.assertEqual(summarize_filter({"members": ["A", "B"]}, identifier=False), {"members": ["A", "B"]})
        out = summarize_filter({"members": list(range(60))}, identifier=False)
        self.assertEqual(out["members"]["member_count"], 60)
        self.assertTrue(out["members"]["truncated"])

    def test_filter_has_values(self):
        self.assertTrue(filter_has_values({"explicit": True, "members": [1]}))
        self.assertFalse(filter_has_values({"explicit": False, "members": []}))
        self.assertFalse(filter_has_values({"all": True}))
        self.assertTrue(filter_has_values({"contains": "x"}))

    def test_secret_key_guard(self):
        assert_no_secret_keys({"a": [{"b": 1}], "headers": ["x-xsrf-token"]})
        for bad in ({"cookie": "v"}, {"a": {"X-XSRF-TOKEN": "v"}}, {"list": [{"authorization": "v"}]}):
            with self.subTest(bad=bad), self.assertRaises(SensitiveOutputError):
                assert_no_secret_keys(bad)


class RedactionTests(unittest.TestCase):
    def test_redact_patterns(self):
        text = redact("Authorization: Bearer abc.def cookie=sid123; x-xsrf-token=zzz person@example.org")
        for secret in ("abc.def", "sid123", "zzz", "person@example.org"):
            self.assertNotIn(secret, text)

    def test_filter_applies_to_args(self):
        record = logging.LogRecord("t", logging.INFO, __file__, 1, "token=%s", ("secretvalue",), None)
        RedactionFilter().filter(record)
        self.assertNotIn("secretvalue", record.getMessage())


if __name__ == "__main__":
    unittest.main()
