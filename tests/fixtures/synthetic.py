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


def details_payload_with_business_filters() -> dict[str, Any]:
    """EDE Details request shape with the filter kinds seen live (values invented/generic)."""
    payload = details_payload()
    payload["metadata"] = payload["metadata"][:2] + [
        {"jaql": {"table": "synthetic_enrollment", "column": "benefit_effective_date",
                  "dim": "[synthetic_enrollment.benefit_effective_date (Calendar)]", "datatype": "datetime",
                  "level": "years", "title": "Benefit Effective Date",
                  "filter": {"explicit": True, "multiSelection": True, "members": ["2025-01-01T00:00:00"]}},
         "panel": "scope"},
        {"jaql": {"table": "synthetic_enrollment", "column": "enrollment_status",
                  "dim": "[synthetic_enrollment.enrollment_status]", "datatype": "text", "title": "Enrollment Status",
                  "filter": {"explicit": True, "multiSelection": True, "members": ["Enrolled", "Pending"]}},
         "panel": "scope"},
        {"jaql": {"table": "synthetic_enrollment", "column": "insurance_type",
                  "dim": "[synthetic_enrollment.insurance_type]", "datatype": "text", "title": "Insurance Type",
                  "filter": {"explicit": True, "multiSelection": True, "members": ["Dental", "Health"]}},
         "panel": "scope"},
        {"jaql": {"table": "synthetic_partner", "column": "permission_status",
                  "dim": "[synthetic_partner.permission_status]", "datatype": "text",
                  "title": "Partner Permission Status",
                  "filter": {"explicit": True, "multiSelection": True, "members": ["ACTIVE", "INACTIVE"],
                             "filter": {"turnedOff": True, "members": ["ACTIVE", "INACTIVE"]}}},
         "panel": "scope"},
    ]
    return payload


def dashboard_definition(breakdown_type: str = "pivot2") -> dict[str, Any]:
    """Dashboard-definition response shape (``/api/v1/dashboards/<id>``) with widget panels."""
    return {
        "oid": DASHBOARD_ID,
        "title": "Synthetic EDE Dashboard",
        "filters": [
            {"jaql": {"table": "synthetic_partner", "column": "permission_status",
                      "dim": "[synthetic_partner.permission_status]", "datatype": "text",
                      "title": "Partner Permission Status",
                      "filter": {"explicit": True, "multiSelection": True, "members": ["ACTIVE"]}}},
        ],
        "widgets": [
            {"oid": BREAKDOWN_ID, "title": "Breakdown of Enrollments by EDE and Issuer", "type": breakdown_type,
             "subtype": "pivot", "datasource": {"title": "MAIN", "fullname": "localhost/MAIN"},
             "metadata": {"panels": [
                 {"name": "rows", "items": [{"jaql": {"dim": "[synthetic_partner.partner_name]",
                                                     "title": "EDE Partner", "datatype": "text"}},
                                            {"jaql": {"dim": "[synthetic_issuer.issuer_name]",
                                                     "title": "Issuer", "datatype": "text"}}]},
                 {"name": "values", "items": [{"jaql": {"type": "measure", "formula": "COUNT([k1])",
                                                       "title": "Enrollments",
                                                       "context": {"[k1]": {"dim": "[synthetic_enrollment.row_key]"}}}}]},
                 {"name": "filters", "items": [{"jaql": {"dim": "[synthetic_enrollment.plan_year]",
                                                        "title": "Plan Year", "datatype": "numeric",
                                                        "filter": {"explicit": True, "members": [2099]}}}]},
             ]}},
            {"oid": DETAILS_ID, "title": "EDE Details", "type": "tablewidget",
             "metadata": {"panels": [
                 {"name": "columns", "items": [{"jaql": {"dim": "[synthetic_enrollment.enrollment_id]",
                                                        "column": "enrollment_id", "title": "Enrollment ID"}}]},
                 {"name": "filters", "items": [{"jaql": {"dim": "[synthetic_household.household_id]",
                                                        "column": "household_id", "title": "Household",
                                                        "filter": {"explicit": True, "members": [900001, 900002]}}}]},
             ]}},
        ],
    }


def dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))
