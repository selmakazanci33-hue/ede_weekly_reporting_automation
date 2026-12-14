import tempfile
import unittest
from pathlib import Path

from ede.config import (
    ConfigurationError,
    MissingVerifiedInformation,
    dashboard_id_from_url,
    load_settings,
)
from tests.fixtures.synthetic import DASHBOARD_ID, DASHBOARD_URL


def env(**overrides):
    base = {"EDE_DASHBOARD_URL": DASHBOARD_URL}
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def load(self, **overrides):
        return load_settings(environ=env(**overrides), project_root=self.root)

    def test_missing_dashboard_url_stops(self):
        with self.assertRaises(MissingVerifiedInformation) as ctx:
            load_settings(environ={}, project_root=self.root)
        self.assertIn("EDE_DASHBOARD_URL", str(ctx.exception))

    def test_dashboard_id_parsed_from_url(self):
        settings = self.load()
        self.assertEqual(settings.dashboard_id, DASHBOARD_ID)
        self.assertEqual(settings.host, "gahixreports.getinsured.com")
        self.assertFalse(settings.headless)
        self.assertFalse(settings.failure_screenshots)
        self.assertIsNone(settings.email)

    def test_dashboard_url_with_query_string(self):
        self.assertEqual(dashboard_id_from_url(DASHBOARD_URL + "?embed=true"), DASHBOARD_ID)
        self.assertIsNone(dashboard_id_from_url("https://gahixreports.getinsured.com/app/main/home"))

    def test_dashboard_id_mismatch_rejected(self):
        with self.assertRaises(ConfigurationError):
            self.load(EDE_DASHBOARD_ID="f" * 24)

    def test_dashboard_url_must_be_on_verified_host(self):
        with self.assertRaises(ConfigurationError):
            self.load(EDE_DASHBOARD_URL=f"https://example.com/app/main/dashboards/{DASHBOARD_ID}")
        with self.assertRaises(ConfigurationError):
            self.load(EDE_DASHBOARD_URL=DASHBOARD_URL.replace("https", "http"))

    def test_base_url_must_match(self):
        with self.assertRaises(ConfigurationError):
            self.load(SISENSE_BASE_URL="https://other.example.com")

    def test_url_without_id_needs_explicit_id(self):
        url = "https://gahixreports.getinsured.com/app/main/home"
        with self.assertRaises(MissingVerifiedInformation):
            self.load(EDE_DASHBOARD_URL=url)
        self.assertEqual(self.load(EDE_DASHBOARD_URL=url, EDE_DASHBOARD_ID=DASHBOARD_ID).dashboard_id, DASHBOARD_ID)

    def test_invalid_values(self):
        for key, value in (("PLAYWRIGHT_BROWSER_CHANNEL", "firefox"), ("SISENSE_HEADLESS", "maybe"),
                           ("DEFAULT_TIMEOUT", "abc"), ("JAQL_BACKOFF_SECONDS", "1,x"), ("EDE_LOG_FORMAT", "xml"),
                           ("EDE_SCROLL_MAX_STEPS", "0")):
            with self.subTest(key=key), self.assertRaises(ConfigurationError):
                self.load(**{key: value})

    def test_runtime_paths_under_project(self):
        settings = self.load()
        self.assertEqual(settings.storage_state_path, self.root / "runtime" / "auth" / "sisense_state.json")
        self.assertEqual(settings.reports_dir, self.root / "reports")
        self.assertEqual(settings.verified_dir, self.root / "runtime" / "verified")


if __name__ == "__main__":
    unittest.main()
