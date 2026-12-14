"""Storage of the observed aggregate Breakdown payload.

The payload is saved exactly as the dashboard sent it, with a hash of the raw
text and its definition fingerprint, and is marked pending review. Extraction
only loads it after a reviewer copies that fingerprint into
``EDE_BREAKDOWN_APPROVED_FINGERPRINT``. The EDE Details payload is never saved.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from ede.discovery.structure import identifier_dimensions, identifier_filters_with_values
from ede.files import write_private_json
from ede.sanitize import SensitiveOutputError, assert_no_secret_keys
from ede.sisense.endpoints import parse_jaql_endpoint
from ede.sisense.fingerprint import definition_fingerprint, request_settings, sha256_text, split_reference
from ede.sisense.models import InvalidJaqlPayloadError, JaqlQuery, VerifiedPayloadNotApproved

PAYLOAD_FILENAME = "breakdown_widget.json"
RESPONSE_FILENAME = "breakdown_aggregate_response.json"
PENDING_STATUS = "OBSERVED_PENDING_USER_REVIEW"


def build_payload_record(*, raw_body: str, url: str, host: str, title: str,
                         now: datetime | None = None) -> dict[str, Any]:
    payload = json.loads(raw_body)
    if not isinstance(payload, Mapping):
        raise InvalidJaqlPayloadError("Observed payload is not a JSON object")
    endpoint = parse_jaql_endpoint(url, host)
    if endpoint is None:
        raise InvalidJaqlPayloadError("Observed payload was not sent to an allow-listed JAQL endpoint")
    leaked = identifier_filters_with_values(payload)
    if leaked:
        raise SensitiveOutputError(f"Refusing to save a payload with identifier filter values: {leaked}")
    identifier_dims = identifier_dimensions(payload)
    if identifier_dims:
        raise SensitiveOutputError(f"Refusing to save a payload grouped by identifier fields: {identifier_dims}")
    assert_no_secret_keys(payload)
    from ede.discovery.evaluate import widget_reference

    dashboard = split_reference(payload.get("dashboard"))
    widget = widget_reference(payload.get("widget"))
    return {
        "status": PENDING_STATUS,
        "discovered_at_utc": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "widget_title_expected": title,
        "dashboard_id": dashboard[0] if dashboard else None,
        "dashboard_title": dashboard[1] if dashboard else None,
        "widget_id": widget[0] if widget else None,
        "widget_title": widget[1] if widget else None,
        "endpoint": endpoint.url,
        "datasource": endpoint.datasource,
        "definition_fingerprint": definition_fingerprint(payload),
        "raw_body_sha256": sha256_text(raw_body),
        "request_settings": request_settings(payload),
        "raw_body": raw_body,
    }


def save_breakdown_payload(verified_dir: Path, record: Mapping[str, Any]) -> Path:
    return write_private_json(verified_dir / PAYLOAD_FILENAME, dict(record))


def save_aggregate_response(private_dir: Path, body: Mapping[str, Any], fingerprint: str,
                            now: datetime | None = None) -> Path:
    document = {
        "definition_fingerprint": fingerprint,
        "captured_at_utc": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "note": "Aggregate Breakdown widget response (partner x issuer counts). Internal data: do not commit or share.",
        "body": dict(body),
    }
    return write_private_json(private_dir / RESPONSE_FILENAME, document)


def load_breakdown_payload(verified_dir: Path, approved_fingerprint: str | None, host: str) -> JaqlQuery:
    path = verified_dir / PAYLOAD_FILENAME
    if not path.is_file():
        raise VerifiedPayloadNotApproved("No discovered Breakdown payload; run `python -m ede discover` first")
    record = json.loads(path.read_text(encoding="utf-8"))
    raw_body = record.get("raw_body")
    if not isinstance(raw_body, str):
        raise InvalidJaqlPayloadError("Stored Breakdown payload has no raw body")
    if sha256_text(raw_body) != record.get("raw_body_sha256"):
        raise InvalidJaqlPayloadError("Stored Breakdown payload hash mismatch; the file was modified")
    body = json.loads(raw_body)
    fingerprint = definition_fingerprint(body)
    if fingerprint != record.get("definition_fingerprint"):
        raise InvalidJaqlPayloadError("Stored Breakdown definition fingerprint does not match its payload")
    if not approved_fingerprint:
        raise VerifiedPayloadNotApproved(
            "EDE_BREAKDOWN_APPROVED_FINGERPRINT is not set; review the discovery report and approve the definition"
        )
    if approved_fingerprint != fingerprint:
        raise VerifiedPayloadNotApproved(
            "EDE_BREAKDOWN_APPROVED_FINGERPRINT does not match the stored Breakdown definition (schema drift?)"
        )
    if parse_jaql_endpoint(record.get("endpoint", ""), host) is None:
        raise InvalidJaqlPayloadError("Stored Breakdown endpoint is outside the allow-list")
    return JaqlQuery(name="breakdown_by_ede_and_issuer", endpoint=record["endpoint"], body=body, raw_body=raw_body)
