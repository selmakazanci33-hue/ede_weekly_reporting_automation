import copy
import random
import unittest

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from ede.config import Timeouts
from ede.sisense.client import SisenseJaqlClient
from ede.sisense.endpoints import (
    assert_allowed_endpoint,
    is_dashboard_definition,
    parse_jaql_endpoint,
    unrecognized_query_path,
)
from ede.sisense.fingerprint import definition_fingerprint, request_settings
from ede.sisense.models import (
    AuthenticationError,
    AuthorizationError,
    InvalidJaqlPayloadError,
    JaqlQuery,
    TransientSisenseError,
    UnverifiedEndpointError,
)
from ede.sisense.request_metadata import (
    ForwardedHeaders,
    RequestMetadataUnavailable,
    csrf_header_matches_context_cookie,
    headers_from_requests,
)
from ede.sisense.retry import RetryPolicy, is_transient, run_with_retry
from tests.fakes import FakeRequest, FakeResponse
from tests.fixtures.synthetic import BASE, DASHBOARD_ID, ENDPOINT, HOST, breakdown_payload, dumps


class EndpointTests(unittest.TestCase):
    def test_parse_jaql_endpoint(self):
        endpoint = parse_jaql_endpoint(ENDPOINT, HOST)
        self.assertEqual(endpoint.datasource, "SyntheticEDE")
        self.assertEqual(parse_jaql_endpoint(f"{BASE}/api/datasources/Some%20DS/jaql", HOST).datasource, "Some DS")
        for url in (ENDPOINT.replace("https", "http"), "https://evil.example.com/api/datasources/X/jaql",
                    ENDPOINT + "?x=1", f"{BASE}/api/datasources/X/jaql/extra", f"{BASE}/api/v1/elasticubes"):
            with self.subTest(url=url):
                self.assertIsNone(parse_jaql_endpoint(url, HOST))

    def test_pinned_endpoint(self):
        assert_allowed_endpoint(ENDPOINT, host=HOST, pinned=ENDPOINT)
        with self.assertRaises(UnverifiedEndpointError):
            assert_allowed_endpoint(f"{BASE}/api/datasources/MAIN/jaql", host=HOST, pinned=ENDPOINT)
        with self.assertRaises(UnverifiedEndpointError):
            assert_allowed_endpoint("https://evil.example.com/api/datasources/SyntheticEDE/jaql", host=HOST,
                                    pinned=ENDPOINT)

    def test_definition_and_unrecognized_paths(self):
        self.assertTrue(is_dashboard_definition(f"{BASE}/api/v1/dashboards/{DASHBOARD_ID}", HOST, DASHBOARD_ID))
        self.assertTrue(is_dashboard_definition(f"{BASE}/api/dashboards/{DASHBOARD_ID}/widgets", HOST, DASHBOARD_ID))
        self.assertFalse(is_dashboard_definition(f"{BASE}/api/v1/dashboards/{'e' * 24}", HOST, DASHBOARD_ID))
        self.assertEqual(unrecognized_query_path(f"{BASE}/api/datasources/X/pivot", HOST), "/api/datasources/X/pivot")
        self.assertIsNone(unrecognized_query_path(ENDPOINT, HOST))
        self.assertIsNone(unrecognized_query_path(f"{BASE}/api/v1/settings", HOST))


class FingerprintTests(unittest.TestCase):
    def test_volatile_fields_ignored(self):
        a = breakdown_payload()
        b = breakdown_payload(queryGuid="other", count=10, offset=5, isMaskedResult=False)
        b["metadata"][2]["format"] = {"mask": {"type": "currency"}}
        b["metadata"][0]["instanceid"] = "zzz"
        self.assertEqual(definition_fingerprint(a), definition_fingerprint(b))
        self.assertTrue(definition_fingerprint(a).startswith("sha256:"))

    def test_semantic_changes_detected(self):
        base = definition_fingerprint(breakdown_payload())
        changed_filter = breakdown_payload()
        changed_filter["metadata"][3]["jaql"]["filter"]["members"] = [2098]
        changed_formula = breakdown_payload()
        changed_formula["metadata"][2]["jaql"]["formula"] = "DUPCOUNT([ab12])"
        reordered = breakdown_payload()
        reordered["metadata"][0], reordered["metadata"][1] = reordered["metadata"][1], reordered["metadata"][0]
        disabled = breakdown_payload()
        disabled["metadata"][3]["disabled"] = True
        other_widget = breakdown_payload(widget="eeeeeeeeeeeeeeeeeeeeeeee;Breakdown of Enrollments by EDE and Issuer")
        for name, payload in (("filter", changed_filter), ("formula", changed_formula), ("order", reordered),
                              ("disabled", disabled), ("widget", other_widget)):
            with self.subTest(name=name):
                self.assertNotEqual(definition_fingerprint(payload), base)

    def test_context_key_renaming_is_not_a_change(self):
        renamed = breakdown_payload()
        measure = renamed["metadata"][2]["jaql"]
        measure["formula"] = "COUNT([zz99])"
        measure["context"] = {"[zz99]": measure["context"]["[ab12]"]}
        self.assertEqual(definition_fingerprint(renamed), definition_fingerprint(breakdown_payload()))

    def test_request_settings(self):
        self.assertEqual(request_settings(breakdown_payload())["count"], 50000)


class RetryTests(unittest.TestCase):
    def test_retries_transient_then_succeeds(self):
        calls, sleeps = [], []

        def op(attempt):
            calls.append(attempt)
            if attempt < 3:
                raise TransientSisenseError("503")
            return "ok"

        result = run_with_retry(op, policy=RetryPolicy(3, (1, 2), 0), description="t", sleep=sleeps.append)
        self.assertEqual(result, "ok")
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(sleeps, [1, 2])

    def test_non_transient_not_retried(self):
        calls = []

        def op(attempt):
            calls.append(attempt)
            raise AuthenticationError("401")

        with self.assertRaises(AuthenticationError):
            run_with_retry(op, policy=RetryPolicy(3, (0,), 0), description="t", sleep=lambda _: None)
        self.assertEqual(calls, [1])

    def test_classification_and_jitter(self):
        self.assertTrue(is_transient(PlaywrightTimeoutError("x")))
        self.assertFalse(is_transient(ValueError("x")))
        delay = RetryPolicy(3, (10,), 0.2).delay_for(1, random.Random(1))
        self.assertTrue(8 <= delay <= 12)


class FakeApiResponse:
    def __init__(self, status, text):
        self.status = status
        self._text = text
        self.disposed = False

    def text(self):
        return self._text

    def dispose(self):
        self.disposed = True


class FakeApi:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


class FakeContext:
    def __init__(self, responses, cookies=()):
        self.request = FakeApi(responses)
        self._cookies = list(cookies)

    def cookies(self, urls):
        return list(self._cookies)


def make_client(context, retry=RetryPolicy(3, (0,), 0)):
    return SisenseJaqlClient(context, host=HOST, endpoint=ENDPOINT, timeouts=Timeouts(), retry_policy=retry,
                             request_metadata=ForwardedHeaders({"x-xsrf-token": "t"}), sleep=lambda _: None)


class ClientTests(unittest.TestCase):
    def query(self, payload=None, endpoint=ENDPOINT):
        payload = payload or breakdown_payload()
        return JaqlQuery(name="breakdown", endpoint=endpoint, body=payload, raw_body=dumps(payload))

    def test_sends_raw_body_with_forwarded_headers(self):
        context = FakeContext([FakeApiResponse(200, '{"values": []}')])
        response = make_client(context).execute(self.query())
        url, kwargs = context.request.calls[0]
        self.assertEqual(url, ENDPOINT)
        self.assertEqual(kwargs["data"], dumps(breakdown_payload()))
        self.assertEqual(kwargs["headers"]["x-xsrf-token"], "t")
        self.assertEqual(kwargs["max_redirects"], 0)
        self.assertEqual(response.body, {"values": []})

    def test_status_mapping(self):
        for status, error in ((401, AuthenticationError), (302, AuthenticationError), (403, AuthorizationError),
                              (400, InvalidJaqlPayloadError)):
            with self.subTest(status=status), self.assertRaises(error):
                make_client(FakeContext([FakeApiResponse(status, "{}")])).execute(self.query())

    def test_transient_status_retried(self):
        context = FakeContext([FakeApiResponse(503, ""), FakeApiResponse(200, "{}")])
        response = make_client(context).execute(self.query())
        self.assertEqual(response.attempts, 2)

    def test_rejects_other_endpoint_and_datasource(self):
        client = make_client(FakeContext([]))
        with self.assertRaises(UnverifiedEndpointError):
            client.execute(self.query(endpoint=f"{BASE}/api/datasources/MAIN/jaql"))
        payload = breakdown_payload(datasource={"title": "MAIN"})
        with self.assertRaises(InvalidJaqlPayloadError):
            client.execute(self.query(payload))

    def test_raw_body_must_match(self):
        payload = breakdown_payload()
        tampered = copy.deepcopy(payload)
        tampered["count"] = 1
        with self.assertRaises(InvalidJaqlPayloadError):
            make_client(FakeContext([])).execute(
                JaqlQuery(name="b", endpoint=ENDPOINT, body=payload, raw_body=dumps(tampered)))

    def test_metadata_type_required(self):
        with self.assertRaises(TypeError):
            SisenseJaqlClient(FakeContext([]), host=HOST, endpoint=ENDPOINT, timeouts=Timeouts(),
                              retry_policy=RetryPolicy(), request_metadata={"x-xsrf-token": "t"})


class RequestMetadataTests(unittest.TestCase):
    def test_takes_allow_listed_headers_from_successful_request(self):
        failed = FakeRequest(ENDPOINT, response=FakeResponse(500), headers={"x-xsrf-token": "old"})
        ok = FakeRequest(ENDPOINT, response=FakeResponse(200),
                         headers={"X-XSRF-TOKEN": "S3CR3T", "Cookie": "sid=1", "x-tenant-id": "t1"})
        forwarded = headers_from_requests([failed, ok])
        self.assertEqual(forwarded.names(), ["x-tenant-id", "x-xsrf-token"])
        self.assertEqual(forwarded.get("x-xsrf-token"), "S3CR3T")
        self.assertNotIn("S3CR3T", repr(forwarded))

    def test_requires_csrf_header(self):
        with self.assertRaises(RequestMetadataUnavailable):
            headers_from_requests([FakeRequest(ENDPOINT, response=FakeResponse(200), headers={"origin": BASE})])

    def test_rejects_unlisted_header(self):
        with self.assertRaises(ValueError):
            ForwardedHeaders({"cookie": "x"})

    def test_csrf_cookie_match(self):
        forwarded = ForwardedHeaders({"x-xsrf-token": "abc%3D"})
        self.assertTrue(csrf_header_matches_context_cookie(
            forwarded, FakeContext([], [{"name": "XSRF-TOKEN", "value": "abc="}]), BASE))
        self.assertFalse(csrf_header_matches_context_cookie(
            forwarded, FakeContext([], [{"name": "XSRF-TOKEN", "value": "zzz"}]), BASE))


if __name__ == "__main__":
    unittest.main()
