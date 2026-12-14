"""Normalized plan-year snapshot and its separate lineage record.

A snapshot holds exactly one plan year. Business rows carry only
``BUSINESS_FIELDS``; a missing cell keeps ``enrollment_count = None`` (it is not
zero). Lineage (definition fingerprint, extraction gate checks, response order,
totals availability, filter summary) is kept in a separate document with no
credentials, query ids or consumer identifiers. Snapshots are written once
under the private runtime directory and start as ``PENDING_RECONCILIATION``.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from ede.extraction.approval import Authorization, ExtractionNotAuthorized
from ede.extraction.parser import ParsedAggregate, totals_availability
from ede.files import ensure_private_dir, make_private
from ede.sanitize import assert_no_secret_keys

BUSINESS_FIELDS = ("snapshot_id", "snapshot_timestamp", "plan_year", "ede_partner_name", "issuer_name",
                   "enrollment_count")
PENDING_RECONCILIATION = "PENDING_RECONCILIATION"
SNAPSHOT_DIRNAME = "snapshots"

_SNAPSHOT_ID = re.compile(r"^[0-9a-f]{12}$")


class SnapshotError(ValueError):
    pass


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    snapshot_timestamp: str
    plan_year: int
    rows: tuple[dict[str, Any], ...]
    lineage: dict[str, Any]


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise SnapshotError("snapshot timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_snapshot(parsed: ParsedAggregate, authorization: Authorization, *, plan_year: int,
                   observed_at: datetime, lineage: Mapping[str, Any] | None = None,
                   snapshot_id: str | None = None) -> Snapshot:
    """Only an approved authorization for this exact plan year produces business rows."""
    if not authorization.approved:
        raise ExtractionNotAuthorized("extraction not authorized: " + ", ".join(authorization.failed))
    if authorization.plan_year != plan_year:
        raise SnapshotError(f"authorization is for plan year {authorization.plan_year}, not {plan_year}")
    snapshot_id = snapshot_id or uuid.uuid4().hex[:12]
    if not _SNAPSHOT_ID.match(snapshot_id):
        raise SnapshotError("snapshot id must be 12 lowercase hex characters")
    stamp = _timestamp(observed_at)
    keys = [(c.ede_partner_name, c.issuer_name) for c in parsed.cells]
    if len(set(keys)) != len(keys):
        raise SnapshotError("duplicate partner-issuer combination")
    rows = tuple({"snapshot_id": snapshot_id, "snapshot_timestamp": stamp, "plan_year": plan_year,
                  "ede_partner_name": c.ede_partner_name, "issuer_name": c.issuer_name,
                  "enrollment_count": c.enrollment_count} for c in parsed.cells)
    record = {
        "snapshot_id": snapshot_id,
        "snapshot_timestamp": stamp,
        "plan_year": plan_year,
        "status": PENDING_RECONCILIATION,
        "definition_fingerprint": authorization.fingerprint,
        "extraction_gate_checks": [dict(c) for c in authorization.checks],
        "response_message_order": parsed.message_order,
        "partners": len(parsed.partners),
        "issuers": len(parsed.issuers),
        "cells": len(parsed.cells),
        "missing_cells": parsed.missing_cells,
        "zero_cells": parsed.zero_cells,
        "rows_count_reported": parsed.rows_count_reported,
        "totals_availability": totals_availability(parsed),
        "calculated_totals_note": "CALCULATED_CELL_SUM totals add issuer cells and are not verified distinct "
                                  "enrollment totals",
        "parser_observations": list(parsed.observations),
        **dict(lineage or {}),
    }
    assert_no_secret_keys(record)
    return Snapshot(snapshot_id, stamp, plan_year, rows, record)


def assert_single_plan_year(rows: Sequence[Mapping[str, Any]]) -> int:
    years = {row.get("plan_year") for row in rows}
    if len(years) != 1:
        raise SnapshotError(f"rows span {len(years)} plan years; plan years are never combined")
    return next(iter(years))


def _write_once(path: Path, document: Any) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError as exc:
        raise SnapshotError(f"refusing to overwrite existing snapshot file {path.name}") from exc
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    make_private(path)


def write_snapshot(private_dir: Path, snapshot: Snapshot) -> tuple[Path, Path]:
    """``<private>/snapshots/PY<year>/<UTC stamp>_<id>.json`` plus a separate ``..._lineage.json``."""
    for row in snapshot.rows:
        if tuple(row) != BUSINESS_FIELDS:
            raise SnapshotError("snapshot rows may only carry the business output fields")
    if snapshot.rows and assert_single_plan_year(snapshot.rows) != snapshot.plan_year:
        raise SnapshotError("snapshot rows do not match the snapshot plan year")
    directory = ensure_private_dir(private_dir / SNAPSHOT_DIRNAME / f"PY{snapshot.plan_year}")
    stem = snapshot.snapshot_timestamp.replace(":", "").replace("-", "") + "_" + snapshot.snapshot_id
    data_path, lineage_path = directory / f"{stem}.json", directory / f"{stem}_lineage.json"
    _write_once(data_path, {"fields": list(BUSINESS_FIELDS), "rows": [dict(r) for r in snapshot.rows]})
    _write_once(lineage_path, snapshot.lineage)
    return data_path, lineage_path
