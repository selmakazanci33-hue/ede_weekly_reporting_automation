"""Redaction rules shared by discovery, reports, logs, and stored payloads.

Field names are not secrets; identifier *values* and session material are.
A filter on an identifier column keeps its structure, but its members and
scalar values are replaced with counts.
"""

from __future__ import annotations

from typing import Any, Mapping

MAX_LISTED_MEMBERS = 50
REDACTED = "[REDACTED]"

IDENTIFIER_MARKERS = (
    "household",
    "application_id",
    "applicationid",
    "app_id",
    "ssap_application",
    "enrollment_id",
    "enrollmentid",
    "enrollee_id",
    "enrolleeid",
    "member_id",
    "exchg_indiv",
    "exchange_indiv",
    "individual_id",
    "subscriber_id",
    "consumer_id",
    "person_id",
    "policy_id",
    "ssn",
    "social_security",
    "birth",
    "dob",
    "email",
    "phone",
    "address",
    "first_name",
    "last_name",
    "middle_name",
    "full_name",
    "zip",
)
IDENTIFIER_TABLES = frozenset({
    "enrollment", "enrollments", "enrollee", "enrollees", "household", "households",
    "ssap_applications", "ssap_application", "applications", "application",
    "consumer", "consumers", "member", "members", "person", "persons",
})
SECRET_KEY_MARKERS = (
    "cookie", "token", "password", "passwd", "secret", "authorization",
    "xsrf", "csrf", "session", "apikey", "api-key", "api_key", "bearer",
)
_STRUCTURAL_FILTER_KEYS = frozenset({"explicit", "multiSelection", "turnedOff", "all", "isCondition"})


class SensitiveOutputError(ValueError):
    """An artifact would contain session material or identifier values."""


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().strip("[]").lower().replace(" ", "_")


def is_identifier_field(table: Any = None, column: Any = None, dim: Any = None) -> bool:
    """True when a table/column/dim names a consumer-level identifier or PII field."""
    table_name = _clean(table)
    column_name = _clean(column)
    dim_name = _clean(dim).replace(".", "_")
    candidates = [column_name, dim_name, f"{table_name}_{column_name}" if table_name and column_name else ""]
    for text in candidates:
        if text and any(marker in text for marker in IDENTIFIER_MARKERS):
            return True
    if column_name in {"id", "oid", "_id"} and table_name in IDENTIFIER_TABLES:
        return True
    if dim_name:
        parts = dim_name.split("_")
        if parts[-1] == "id" and "_".join(parts[:-1]) in IDENTIFIER_TABLES:
            return True
    return False


def is_secret_key(key: Any) -> bool:
    folded = str(key).casefold()
    return any(marker in folded for marker in SECRET_KEY_MARKERS)


def summarize_filter(filter_obj: Any, *, identifier: bool) -> Any:
    """Copy a Sisense filter. Members are listed (bounded) unless the field is an identifier."""
    if isinstance(filter_obj, Mapping):
        out: dict[str, Any] = {}
        for key, value in filter_obj.items():
            if key == "members" and isinstance(value, list):
                out[key] = _members(value, identifier)
            elif identifier and key not in _STRUCTURAL_FILTER_KEYS:
                out[key] = summarize_filter(value, identifier=True) if isinstance(value, (Mapping, list)) else _scalar(value)
            else:
                out[key] = summarize_filter(value, identifier=identifier)
        return out
    if isinstance(filter_obj, list):
        if identifier:
            return {"redacted_list_length": len(filter_obj)}
        return [summarize_filter(item, identifier=False) for item in filter_obj[:MAX_LISTED_MEMBERS]]
    return _scalar(filter_obj) if identifier else filter_obj


def _scalar(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    return REDACTED


def _members(values: list, identifier: bool) -> Any:
    if identifier:
        return {"redacted": True, "member_count": len(values)}
    listed = list(values[:MAX_LISTED_MEMBERS])
    if len(values) > MAX_LISTED_MEMBERS:
        return {"members": listed, "member_count": len(values), "truncated": True}
    return listed


def filter_has_values(filter_obj: Any) -> bool:
    """True when a filter carries any member or scalar selection value."""
    if isinstance(filter_obj, Mapping):
        for key, value in filter_obj.items():
            if key in _STRUCTURAL_FILTER_KEYS:
                continue
            if filter_has_values(value):
                return True
        return False
    if isinstance(filter_obj, list):
        return bool(filter_obj)
    return filter_obj is not None and not isinstance(filter_obj, bool)


def assert_no_secret_keys(value: Any, path: str = "$") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if is_secret_key(key):
                raise SensitiveOutputError(f"Artifact refuses session-like key at {path}.{key}")
            assert_no_secret_keys(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_no_secret_keys(item, f"{path}[{index}]")
    elif isinstance(value, (bytes, bytearray)):
        raise SensitiveOutputError(f"Artifact refuses binary value at {path}")
