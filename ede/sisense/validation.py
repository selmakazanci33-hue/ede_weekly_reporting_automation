"""Validation of outgoing JAQL payloads and generic response parsing."""

from __future__ import annotations

import json
from typing import Any, Mapping

from ede.sisense.models import InvalidJaqlPayloadError, ResponseValidationError


def payload_datasource_names(body: Mapping[str, Any]) -> set[str]:
    datasource = body.get("datasource")
    if isinstance(datasource, str):
        return {datasource}
    if isinstance(datasource, Mapping):
        return {str(datasource[key]) for key in ("title", "fullname", "id") if datasource.get(key)}
    return set()


def validate_jaql_payload(body: Any, expected_datasource: str | None = None) -> None:
    """Structural checks; when ``expected_datasource`` is given the payload must name it."""
    if not isinstance(body, Mapping):
        raise InvalidJaqlPayloadError("JAQL payload must be a JSON object")
    names = payload_datasource_names(body)
    if not names:
        raise InvalidJaqlPayloadError("Payload is missing a datasource identity")
    if expected_datasource is not None and expected_datasource not in names:
        raise InvalidJaqlPayloadError(
            f"Payload datasource {sorted(names)} does not include the endpoint datasource {expected_datasource!r}"
        )
    metadata = body.get("metadata")
    if not isinstance(metadata, list) or not metadata:
        raise InvalidJaqlPayloadError("Payload metadata must be a non-empty list")
    if not all(isinstance(item, Mapping) for item in metadata):
        raise InvalidJaqlPayloadError("Every payload metadata item must be an object")


def parse_json_body(text: str) -> dict[str, Any]:
    try:
        body = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ResponseValidationError(
            "JAQL response is not valid JSON (an HTML login page would also cause this)"
        ) from exc
    if not isinstance(body, dict):
        raise ResponseValidationError(f"JAQL response must be a JSON object, got {type(body).__name__}")
    return body


def error_summary(text: str) -> str:
    try:
        body = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return "non-JSON error body"
    if isinstance(body, dict):
        detail = body.get("details") or body.get("error") or body.get("message")
        if isinstance(detail, (str, int, float)) and not isinstance(detail, bool):
            return str(detail)[:300]
        if isinstance(detail, dict) and isinstance(detail.get("message"), str):
            return detail["message"][:300]
    return "no error detail"
