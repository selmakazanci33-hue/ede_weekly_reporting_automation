"""JAQL client pinned to the endpoint recorded by discovery."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

from ede.config import Timeouts
from ede.sisense.endpoints import assert_allowed_endpoint
from ede.sisense.models import (
    AuthenticationError,
    AuthorizationError,
    InvalidJaqlPayloadError,
    JaqlQuery,
    JaqlResponse,
    TransientSisenseError,
    UnexpectedResponseError,
)
from ede.sisense.request_metadata import ForwardedHeaders
from ede.sisense.retry import TRANSIENT_HTTP_STATUSES, RetryPolicy, run_with_retry
from ede.sisense.validation import error_summary, parse_json_body, validate_jaql_payload

logger = logging.getLogger(__name__)


class SisenseJaqlClient:
    """Executes reviewed JAQL payloads through an authenticated Playwright context."""

    def __init__(
        self,
        context: Any,
        *,
        host: str,
        endpoint: str,
        timeouts: Timeouts,
        retry_policy: RetryPolicy,
        request_metadata: ForwardedHeaders,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._endpoint_info = assert_allowed_endpoint(endpoint, host=host, pinned=endpoint)
        if not isinstance(request_metadata, ForwardedHeaders):
            raise TypeError("request_metadata must come from the observed dashboard request")
        self._host = host
        self._context = context
        self._endpoint = endpoint
        self._timeouts = timeouts
        self._retry_policy = retry_policy
        self._request_metadata = request_metadata
        self._sleep = sleep

    def execute(self, query: JaqlQuery) -> JaqlResponse:
        if not isinstance(query, JaqlQuery):
            raise InvalidJaqlPayloadError("execute() only accepts JaqlQuery objects built from reviewed payloads")
        assert_allowed_endpoint(query.endpoint, host=self._host, pinned=self._endpoint)
        validate_jaql_payload(query.body, expected_datasource=self._endpoint_info.datasource)
        if query.raw_body is not None:
            if json.loads(query.raw_body) != query.body:
                raise InvalidJaqlPayloadError("Reviewed raw payload text does not match the validated payload")
            data = query.raw_body
        else:
            data = json.dumps(query.body)

        logger.info("JAQL query: %s", query.name)
        started = time.monotonic()
        attempts_used = 0

        def attempt_once(attempt: int) -> tuple[int, dict[str, Any]]:
            nonlocal attempts_used
            attempts_used = attempt
            return self._post_once(data, attempt)

        status, body = run_with_retry(attempt_once, policy=self._retry_policy,
                                      description=f"JAQL {query.name}", sleep=self._sleep)
        duration = time.monotonic() - started
        logger.info("JAQL %s completed in %.2f sec", query.name, duration)
        return JaqlResponse(status=status, body=body, duration_seconds=duration, attempts=attempts_used)

    def _post_once(self, data: str, attempt: int) -> tuple[int, dict[str, Any]]:
        timeout = self._timeouts.for_attempt(attempt)
        logger.info("JAQL attempt %d/%d (timeout %.0f sec)", attempt, self._retry_policy.max_attempts, timeout / 1000)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        headers.update(self._request_metadata.as_headers())
        logger.info("Forwarding observed request header names: %s", self._request_metadata.names())
        response = self._context.request.post(
            self._endpoint, data=data, headers=headers, timeout=timeout,
            fail_on_status_code=False, max_redirects=0,
        )
        try:
            status = response.status
            text = response.text()
        finally:
            response.dispose()

        logger.info("HTTP %d", status)
        if status == 200:
            return status, parse_json_body(text)
        if status in TRANSIENT_HTTP_STATUSES:
            raise TransientSisenseError(f"HTTP {status} from JAQL endpoint")
        if status == 401 or 300 <= status < 400:
            raise AuthenticationError(f"HTTP {status}: JAQL request is not authenticated ({error_summary(text)})")
        if status == 403:
            raise AuthorizationError("HTTP 403: account is not authorized for this JAQL query")
        if status == 400:
            raise InvalidJaqlPayloadError(f"HTTP 400: Sisense rejected the payload ({error_summary(text)})")
        raise UnexpectedResponseError(f"HTTP {status} from JAQL endpoint ({error_summary(text)})")
