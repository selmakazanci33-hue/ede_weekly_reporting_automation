"""Self-contained HTML reports. The internal dashboard embeds the whole extract.

An issuer report is built from that issuer's rows only, so the file does not
contain another issuer's names or counts. Nothing is loaded from a network.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any, Mapping

from ede.reporting.model import DATASET_FIELDS, DATASET_LABELS, first_seen

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { color-scheme: light; --ink: #1b2838; --muted: #5c6b7a; --line: #d5dee7; --navy: #1a3a5c; --bg: #f4f7fa; }
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.45 "Segoe UI", Calibri, sans-serif; color: var(--ink); background: var(--bg); }
header { background: var(--navy); color: white; padding: 28px 32px 22px; }
header h1 { margin: 0 0 6px; font-size: 26px; font-weight: 650; }
header p { margin: 0; color: #d5e3f0; }
main { padding: 24px 32px 48px; max-width: 1280px; }
.banner { background: #fff8e8; border: 1px solid #e6d3a1; padding: 12px 14px; margin: 0 0 18px; }
.kpis { display: flex; flex-wrap: wrap; gap: 12px; margin: 0 0 18px; }
.kpi { background: white; border: 1px solid var(--line); min-width: 160px; padding: 12px 14px; }
.kpi b { display: block; font-size: 22px; }
.kpi span { color: var(--muted); font-size: 13px; }
.filters { display: flex; flex-wrap: wrap; gap: 12px; margin: 0 0 18px; }
label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--muted); }
select, input { font: inherit; color: var(--ink); padding: 6px 8px; border: 1px solid var(--line); background: white; min-width: 180px; }
section { background: white; border: 1px solid var(--line); padding: 16px 18px; margin: 0 0 16px; }
h2 { margin: 0 0 10px; font-size: 18px; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { border: 1px solid var(--line); padding: 6px 8px; text-align: left; vertical-align: top; }
th { background: #e8eef4; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
.missing { color: #8a5a00; background: #fff6e0; }
.note { color: var(--muted); font-size: 13px; }
footer { color: var(--muted); font-size: 13px; padding: 0 32px 28px; }
</style>
</head>
<body>
<header>
<h1>__TITLE__</h1>
<p>Internal weekly enrollment origination report. Sisense is the source. Do not distribute outside the authorized environment.</p>
</header>
<main>
<div class="banner" id="ga"></div>
<div class="kpis" id="kpis"></div>
<div class="filters">
<label>Plan year<select id="year"></select></label>
<label>Issuer<select id="issuer"></select></label>
<label>Origination platform<select id="platform"></select></label>
<label>Search<input id="q" type="search" placeholder="Issuer or platform"></label>
</div>
<section><h2>Enrollment by origination platform</h2><div id="chart"></div>
<p class="note">Bar length uses the sum of observed cells for that platform. Missing cells are excluded from the sum and counted beside it. Plan years are not combined. This sum is not a verified distinct-enrollment total.</p></section>
<section><h2>Partner by issuer</h2><div id="heat"></div></section>
<section><h2>Enrollment breakdown</h2><div id="table"></div></section>
<section><h2>Data validation</h2><div id="validation"></div></section>
<section><h2>Scope</h2><div id="scope"></div></section>
<section><h2>Comparison with the previous snapshot</h2><div id="compare"></div></section>
</main>
<footer>Generated for internal use. Georgia Access Direct coverage is stated in the banner and is not an enrollment count.</footer>
<script>
const DATA = __DATA__;
const fields = DATA.fields;
const labels = DATA.labels;
function options(select, values, allLabel) {
  select.innerHTML = "";
  const all = document.createElement("option");
  all.value = "";
  all.textContent = allLabel;
  select.appendChild(all);
  values.forEach(function (value) {
    const option = document.createElement("option");
    option.value = String(value);
    option.textContent = String(value);
    select.appendChild(option);
  });
}
function visible() {
  const year = document.getElementById("year").value;
  const issuer = document.getElementById("issuer").value;
  const platform = document.getElementById("platform").value;
  const query = document.getElementById("q").value.trim().toLowerCase();
  return DATA.rows.filter(function (row) {
    if (year && String(row.plan_year) !== year) return false;
    if (issuer && row.issuer_name !== issuer) return false;
    if (platform && row.origination_platform !== platform) return false;
    if (query && (row.issuer_name + " " + row.origination_platform).toLowerCase().indexOf(query) < 0) return false;
    return true;
  });
}
function text(value) { return value === null || value === undefined ? "missing" : String(value); }
function table(columns, records) {
  const element = document.createElement("table");
  const head = document.createElement("tr");
  columns.forEach(function (column) {
    const cell = document.createElement("th");
    cell.textContent = labels[column] || column;
    if (column === "enrollment_count" || column === "current" || column === "prior" || column === "delta") cell.className = "num";
    head.appendChild(cell);
  });
  element.appendChild(head);
  records.forEach(function (record) {
    const line = document.createElement("tr");
    columns.forEach(function (column) {
      const cell = document.createElement("td");
      const value = record[column];
      cell.textContent = text(value);
      if (column === "enrollment_count" || column === "current" || column === "prior" || column === "delta") {
        cell.className = value === null || value === undefined ? "num missing" : "num";
      }
      line.appendChild(cell);
    });
    element.appendChild(line);
  });
  return element;
}
function yearsOf(rows) {
  const years = [];
  rows.forEach(function (row) { if (years.indexOf(row.plan_year) < 0) years.push(row.plan_year); });
  return years;
}
function render() {
  const rows = visible();
  const kpis = document.getElementById("kpis");
  kpis.innerHTML = "";
  yearsOf(rows).forEach(function (year) {
    const subset = rows.filter(function (row) { return row.plan_year === year; });
    const known = subset.filter(function (row) { return typeof row.enrollment_count === "number"; });
    const sum = known.reduce(function (total, row) { return total + row.enrollment_count; }, 0);
    const missing = subset.length - known.length;
    const platforms = [];
    const issuers = [];
    subset.forEach(function (row) {
      if (platforms.indexOf(row.origination_platform) < 0) platforms.push(row.origination_platform);
      if (issuers.indexOf(row.issuer_name) < 0) issuers.push(row.issuer_name);
    });
    [["PY" + year + " cell sum", sum], ["Missing cells", missing], ["Platforms", platforms.length],
     ["Issuers", issuers.length]].forEach(function (pair) {
      const card = document.createElement("div");
      card.className = "kpi";
      const value = document.createElement("b");
      value.textContent = String(pair[1]);
      const caption = document.createElement("span");
      caption.textContent = pair[0];
      card.appendChild(value);
      card.appendChild(caption);
      kpis.appendChild(card);
    });
  });
  const chart = document.getElementById("chart");
  chart.innerHTML = "";
  yearsOf(rows).forEach(function (year) {
    const subset = rows.filter(function (row) { return row.plan_year === year; });
    const totals = [];
    subset.forEach(function (row) {
      let entry = null;
      totals.forEach(function (item) { if (item.name === row.origination_platform) entry = item; });
      if (!entry) { entry = {name: row.origination_platform, sum: 0, missing: 0}; totals.push(entry); }
      if (typeof row.enrollment_count === "number") entry.sum += row.enrollment_count;
      else entry.missing += 1;
    });
    const max = totals.reduce(function (value, item) { return Math.max(value, item.sum); }, 0) || 1;
    const heading = document.createElement("h3");
    heading.textContent = "Plan year " + year;
    chart.appendChild(heading);
    totals.forEach(function (item) {
      const line = document.createElement("div");
      line.style.display = "grid";
      line.style.gridTemplateColumns = "220px 1fr 140px";
      line.style.gap = "8px";
      line.style.alignItems = "center";
      line.style.margin = "4px 0";
      const name = document.createElement("div");
      name.textContent = item.name;
      const bar = document.createElement("div");
      bar.style.height = "16px";
      bar.style.background = "#1a3a5c";
      bar.style.width = Math.max(2, Math.round(100 * item.sum / max)) + "%";
      const value = document.createElement("div");
      value.textContent = item.sum + (item.missing ? " (" + item.missing + " missing)" : "");
      line.appendChild(name); line.appendChild(bar); line.appendChild(value);
      chart.appendChild(line);
    });
  });
  const heat = document.getElementById("heat");
  heat.innerHTML = "";
  yearsOf(rows).forEach(function (year) {
    const subset = rows.filter(function (row) { return row.plan_year === year; });
    const platforms = [];
    const issuers = [];
    const lookup = {};
    subset.forEach(function (row) {
      if (platforms.indexOf(row.origination_platform) < 0) platforms.push(row.origination_platform);
      if (issuers.indexOf(row.issuer_name) < 0) issuers.push(row.issuer_name);
      lookup[row.origination_platform + "\\n" + row.issuer_name] = row.enrollment_count;
    });
    const numbers = subset.map(function (row) { return row.enrollment_count; }).filter(function (value) {
      return typeof value === "number";
    });
    const max = numbers.reduce(function (value, item) { return Math.max(value, item); }, 0) || 1;
    const heading = document.createElement("h3");
    heading.textContent = "Plan year " + year;
    heat.appendChild(heading);
    const grid = document.createElement("table");
    const head = document.createElement("tr");
    head.appendChild(document.createElement("th"));
    issuers.forEach(function (issuer) {
      const cell = document.createElement("th");
      cell.textContent = issuer;
      head.appendChild(cell);
    });
    grid.appendChild(head);
    platforms.forEach(function (platform) {
      const line = document.createElement("tr");
      const label = document.createElement("th");
      label.textContent = platform;
      line.appendChild(label);
      issuers.forEach(function (issuer) {
        const cell = document.createElement("td");
        const value = lookup[platform + "\\n" + issuer];
        if (typeof value !== "number") { cell.textContent = "missing"; cell.className = "missing"; }
        else {
          cell.textContent = String(value);
          cell.className = "num";
          const shade = Math.round(255 - 140 * value / max);
          cell.style.background = "rgb(" + shade + "," + (shade + 12) + "," + (shade + 28) + ")";
        }
        line.appendChild(cell);
      });
      grid.appendChild(line);
    });
    heat.appendChild(grid);
  });
  const holder = document.getElementById("table");
  holder.innerHTML = "";
  holder.appendChild(table(fields.filter(function (field) { return field !== "snapshot_id"; }).concat(["snapshot_id"]), rows));
}
function fill(id, node) { const host = document.getElementById(id); host.innerHTML = ""; host.appendChild(node); }
const ga = DATA.georgia_access_direct;
document.getElementById("ga").textContent = ga.origination_platform + ": " + ga.status + ". " + ga.note;
options(document.getElementById("year"), yearsOf(DATA.rows), DATA.issuer_report ? "This report" : "All plan years in this report");
options(document.getElementById("issuer"), DATA.issuers, DATA.issuer_report ? "This issuer" : "All issuers");
options(document.getElementById("platform"), DATA.platforms, "All platforms");
["year", "issuer", "platform", "q"].forEach(function (id) {
  document.getElementById(id).addEventListener("input", render);
});
render();
fill("validation", table(["check", "status", "detail"], DATA.validation));
const scope = document.createElement("div");
const statement = document.createElement("p");
statement.textContent = DATA.scope.statement;
scope.appendChild(statement);
scope.appendChild(table(["title", "dim", "members", "member_count", "turned_off", "exclusion", "plan_year_filter"],
  DATA.scope.filters.map(function (filter) {
    return {title: filter.title, dim: filter.dim,
            members: filter.identifier_field ? "[identifier members not shown]" : (filter.members || []).join(", "),
            member_count: filter.member_count, turned_off: filter.turned_off, exclusion: filter.exclusion,
            plan_year_filter: filter.plan_year_filter};
  })));
fill("scope", scope);
const compare = document.createElement("div");
DATA.comparisons.forEach(function (item) {
  const heading = document.createElement("h3");
  heading.textContent = item.compared
    ? "Plan year " + item.plan_year + " compared with snapshot " + item.prior_snapshot_id
    : "Plan year " + item.plan_year + " has no previous snapshot";
  compare.appendChild(heading);
  if (item.compared) compare.appendChild(table(
    ["issuer_name", "origination_platform", "current", "prior", "delta", "change"], item.lines));
});
fill("compare", compare);
</script>
</body>
</html>
"""


def _document_json(document: Mapping[str, Any]) -> str:
    return json.dumps(document, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def _write(path: Path, title: str, document: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    page = _PAGE.replace("__TITLE__", escape(title)).replace("__DATA__", _document_json(document))
    path.write_text(page, encoding="utf-8")
    return path


def _issuer_view(document: Mapping[str, Any], issuer: str) -> dict[str, Any]:
    rows = [dict(row) for row in document["rows"] if row["issuer_name"] == issuer]
    comparisons = []
    for item in document["comparisons"]:
        lines = [dict(line) for line in item.get("lines", []) if line.get("issuer_name") == issuer]
        view = dict(item)
        view["lines"] = lines
        if item.get("compared"):
            view["increased"] = sum(1 for line in lines if line["change"] == "INCREASED")
            view["decreased"] = sum(1 for line in lines if line["change"] == "DECREASED")
            view["added"] = sum(1 for line in lines if line["change"] == "ADDED")
            view["removed"] = sum(1 for line in lines if line["change"] == "REMOVED")
            view["missing_not_compared"] = sum(1 for line in lines if line["change"] == "MISSING")
        comparisons.append(view)
    snapshots = []
    for snap in document["snapshots"]:
        year_rows = [row for row in rows if row["plan_year"] == snap["plan_year"]]
        snapshots.append({
            "snapshot_id": snap["snapshot_id"],
            "plan_year": snap["plan_year"],
            "snapshot_timestamp": snap["snapshot_timestamp"],
            "reconciliation_status": snap["reconciliation_status"],
            "partner_count": len(first_seen([row["origination_platform"] for row in year_rows])),
            "issuer_count": 1 if year_rows else 0,
            "missing_cells": sum(1 for row in year_rows if row["enrollment_count"] is None),
            "zero_cells": sum(1 for row in year_rows if row["enrollment_count"] == 0),
        })
    return {
        "fields": list(DATASET_FIELDS),
        "labels": dict(DATASET_LABELS),
        "rows": rows,
        "issuers": [issuer],
        "platforms": first_seen([row["origination_platform"] for row in rows]),
        "scope": document["scope"],
        "georgia_access_direct": document["georgia_access_direct"],
        "validation": document["validation"],
        "comparisons": comparisons,
        "snapshots": snapshots,
        "issuer_report": True,
    }


def write_dashboard(directory: Path, document: Mapping[str, Any]) -> Path:
    payload = dict(document)
    payload["issuer_report"] = False
    return _write(directory / "weekly_enrollment_dashboard.html", "Weekly enrollment origination", payload)


def write_issuer_pages(directory: Path, document: Mapping[str, Any], filenames: Mapping[str, str]) -> dict[str, Path]:
    written = {}
    for issuer, stem in filenames.items():
        written[issuer] = _write(directory / "issuers" / f"{stem}.html", f"Enrollment origination — {issuer}",
                                 _issuer_view(document, issuer))
    return written
