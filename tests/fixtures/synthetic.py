"""Synthetic Sisense traffic. All ids, names, and counts are invented test data.

The shapes follow the generic Sisense JAQL request/response format; they are
not the real EDE widget definition, which is unknown until live discovery.
"""

from __future__ import annotations

import copy
import json
from typing import Any

HOST = "gahixreports.getinsured.com"
BASE = f"https://{HOST}"
DASHBOARD_ID = "aaaaaaaaaaaaaaaaaaaaaaaa"
DASHBOARD_URL = f"{BASE}/app/main/dashboards/{DASHBOARD_ID}"
BREAKDOWN_ID = "bbbbbbbbbbbbbbbbbbbbbbbb"
DETAILS_ID = "cccccccccccccccccccccccc"
OTHER_ID = "dddddddddddddddddddddddd"
DATASOURCE = "SyntheticEDE"
ENDPOINT = f"{BASE}/api/datasources/{DATASOURCE}/jaql"

_DS = {"title": DATASOURCE, "fullname": f"LocalHost/{DATASOURCE}", "id": "localhost_aSyntheticEDE", "live": False}
_SCOPE = {
    "jaql": {"table": "synthetic_enrollment", "column": "plan_year", "dim": "[synthetic_enrollment.plan_year]",
             "datatype": "numeric", "title": "Plan Year", "filter": {"explicit": True, "multiSelection": True,
                                                                     "members": [2099]}},
    "panel": "scope", "isDashboardFilter": True, "disabled": False,
}


def breakdown_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "datasource": dict(_DS),
        "metadata": [
            {"jaql": {"table": "synthetic_partner", "column": "partner_name", "dim": "[synthetic_partner.partner_name]",
                      "datatype": "text", "title": "EDE Partner"}, "panel": "rows", "field": {"id": "f1", "index": 0}},
            {"jaql": {"table": "synthetic_issuer", "column": "issuer_name", "dim": "[synthetic_issuer.issuer_name]",
                      "datatype": "text", "title": "Issuer"}, "panel": "rows", "field": {"id": "f2", "index": 1}},
            {"jaql": {"type": "measure", "formula": "COUNT([ab12])", "title": "Enrollments",
                      "context": {"[ab12]": {"table": "synthetic_enrollment", "column": "row_key",
                                             "dim": "[synthetic_enrollment.row_key]", "datatype": "text",
                                             "title": "row_key"}}},
             "panel": "measures", "format": {"mask": {"type": "number"}}},
            copy.deepcopy(_SCOPE),
        ],
        "by": "widget",
        "queryGuid": "11111111-2222-3333-4444-555555555555",
        "dashboard": f"{DASHBOARD_ID};Synthetic EDE Dashboard",
        "widget": f"{BREAKDOWN_ID};Breakdown of Enrollments by EDE and Issuer",
        "count": 50000,
        "offset": 0,
        "isMaskedResult": True,
        "format": "json",
    }
    payload.update(overrides)
    return payload


def details_payload() -> dict[str, Any]:
    return {
        "datasource": dict(_DS),
        "metadata": [
            {"jaql": {"table": "synthetic_enrollment", "column": "enrollment_id",
                      "dim": "[synthetic_enrollment.enrollment_id]", "datatype": "numeric", "title": "Enrollment ID"},
             "panel": "rows"},
            {"jaql": {"table": "synthetic_enrollment", "column": "hios_issuer_id",
                      "dim": "[synthetic_enrollment.hios_issuer_id]", "datatype": "text", "title": "HIOS ID"},
             "panel": "rows"},
            {"jaql": {"table": "synthetic_household", "column": "household_id",
                      "dim": "[synthetic_household.household_id]", "datatype": "numeric", "title": "Household",
                      "filter": {"explicit": True, "members": [900001, 900002]}},
             "panel": "scope"},
        ],
        "dashboard": f"{DASHBOARD_ID};Synthetic EDE Dashboard",
        "widget": f"{DETAILS_ID};EDE Details",
        "count": 200,
        "offset": 0,
    }


def other_payload() -> dict[str, Any]:
    return {
        "datasource": dict(_DS),
        "metadata": [{"jaql": {"type": "measure", "formula": "COUNT([x1])", "title": "Total",
                               "context": {"[x1]": {"dim": "[synthetic_enrollment.row_key]"}}}}],
        "dashboard": f"{DASHBOARD_ID};Synthetic EDE Dashboard",
        "widget": f"{OTHER_ID};Synthetic KPI",
    }


def breakdown_response() -> dict[str, Any]:
    return {
        "headers": ["EDE Partner", "Issuer", "Enrollments"],
        "datasource": {"title": DATASOURCE},
        "metadata": [{"jaql": {"title": "EDE Partner"}}, {"jaql": {"title": "Issuer"}}, {"jaql": {"title": "Enrollments"}}],
        "values": [
            [{"data": "Partner Alpha", "text": "Partner Alpha"}, {"data": "Issuer One", "text": "Issuer One"},
             {"data": 120, "text": "120"}],
            [{"data": "Partner Alpha", "text": "Partner Alpha"}, {"data": "Issuer Two", "text": "Issuer Two"},
             {"data": 45, "text": "45"}],
            [{"data": "Partner Beta", "text": "Partner Beta"}, {"data": "Issuer One", "text": "Issuer One"},
             {"data": 7, "text": "7"}],
        ],
    }


def dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))
