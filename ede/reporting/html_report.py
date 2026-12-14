"""Self-contained HTML reports. The internal dashboard embeds the whole extract.

An issuer report is built from that issuer's rows only, so the file does not
contain another issuer's names or counts. Nothing is loaded from a network.
Filtered cards, charts, and the table all read the same embedded rows.
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any, Mapping

from ede.reporting.model import DATASET_FIELDS, DATASET_LABELS, first_seen

_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { color-scheme: light; --ink: #1b2838; --muted: #5c6b7a; --line: #d5dee7; --navy: #1a3a5c; --bg: #f4f7fa; --card: #ffffff; }
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.45 Calibri, "Segoe UI", sans-serif; color: var(--ink); background: var(--bg); }
header { background: var(--navy); color: white; padding: 28px 32px 22px; }
header .eyebrow { margin: 0 0 4px; letter-spacing: 0.04em; text-transform: uppercase; font-size: 12px; color: #d5e3f0; }
header h1 { margin: 0 0 8px; font-size: 28px; font-weight: 650; }
header p { margin: 0; color: #d5e3f0; }
main { padding: 24px 32px 48px; max-width: 1440px; }
.banner { background: #fff8e8; border: 1px solid #e6d3a1; padding: 12px 14px; margin: 0 0 18px; }
.kpis { display: flex; flex-wrap: wrap; gap: 12px; margin: 0 0 8px; }
.year-block { margin: 0 0 16px; }
.year-block h3 { margin: 0 0 8px; font-size: 15px; color: var(--navy); }
.kpi { background: var(--card); border: 1px solid var(--line); border-top: 3px solid var(--navy); min-width: 170px; padding: 12px 14px; }
.kpi b { display: block; font-size: 22px; font-variant-numeric: tabular-nums; }
.kpi span { color: var(--muted); font-size: 13px; }
.filters { display: flex; flex-wrap: wrap; gap: 12px; align-items: end; margin: 0 0 18px; }
label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--muted); }
select, input, button { font: inherit; color: var(--ink); padding: 6px 8px; border: 1px solid var(--line); background: white; min-width: 180px; }
button { min-width: 0; background: var(--navy); color: white; cursor: pointer; }
section { background: white; border: 1px solid var(--line); padding: 16px 18px; margin: 0 0 16px; }
h2 { margin: 0 0 10px; font-size: 18px; color: var(--navy); }
.scroll { overflow: auto; max-width: 100%; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { border: 1px solid var(--line); padding: 6px 8px; text-align: left; vertical-align: top; }
th { background: var(--navy); color: white; font-weight: 600; }
th.sortable { cursor: pointer; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
.missing { color: var(--muted); background: #eef1f4; font-style: italic; }
.zero { background: #f7f9fb; }
.note { color: var(--muted); font-size: 13px; }
.bar-row { display: grid; grid-template-columns: minmax(160px, 240px) 1fr 180px; gap: 8px; align-items: center; margin: 4px 0; }
.bar { height: 16px; background: var(--navy); }
footer { color: var(--muted); font-size: 13px; padding: 0 32px 28px; }
</style>
</head>
<body>
<header>
<p class="eyebrow">Georgia Access</p>
<h1>__TITLE__</h1>
<p>Snapshot date: __DATE__ · Plan year: __YEARS__ · Source: Sisense</p>
<p>Internal use only. Do not distribute outside the authorized environment.</p>
</header>
<main>
<div class="banner" id="ga"></div>
<div class="filters">
<label>Plan year<select id="year"></select></label>
<label>Issuer<select id="issuer"></select></label>
<label>Origination platform<select id="platform"></select></label>
<label>Search<input id="q" type="search" placeholder="Issuer or platform"></label>
<button type="button" id="reset">Reset filters</button>
</div>
<div id="kpis"></div>
<section><h2>Enrollment observed-cell sums by EDE platform</h2><div id="chart"></div>
<p class="note">Bar length uses the sum of observed cells. Missing cells are excluded from the sum. If every cell for a platform is missing, the sum is missing rather than zero. Plan years are not combined. This sum is not a verified distinct-enrollment count.</p></section>
<section><h2>Enrollment observed-cell sums by issuer</h2><div id="issuer-chart"></div>
<p class="note">The same observed-cell rule applies to issuers. A numeric zero is a reported zero. Missing is a source null.</p></section>
<section><h2>Issuer and platform heatmap</h2><div id="heat"></div>
<p class="note">Each cell is one issuer and origination platform. Gray italic text is a source missing cell. A displayed 0 is a numeric zero.</p></section>
<section><h2>Enrollment breakdown</h2><p class="note">Select a column heading to sort. Filters above apply to this table and to the cards and charts.</p><div id="table" class="scroll"></div></section>
<section><h2>Data validation</h2><div id="validation"></div></section>
<section><h2>Scope</h2><div id="scope"></div></section>
<section><h2>Comparison with the previous snapshot</h2><div id="compare"></div></section>
</main>
<footer>Generated for internal use. Source: Sisense. Georgia Access Direct is stated in the banner and is not an enrollment count.</footer>
<script>
const DATA = __DATA__;
const fields = DATA.fields;
const labels = DATA.labels;
let sortKey = "issuer_name";
let sortDir = 1;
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
function yearsOf(rows) {
  const years = [];
  rows.forEach(function (row) { if (years.indexOf(row.plan_year) < 0) years.push(row.plan_year); });
  return years;
}
function distinct(rows, field) {
  const values = [];
  rows.forEach(function (row) { if (values.indexOf(row[field]) < 0) values.push(row[field]); });
  return values;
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
function observedSum(values) {
  const known = values.filter(function (value) { return typeof value === "number"; });
  if (!known.length) return null;
  return known.reduce(function (total, value) { return total + value; }, 0);
}
function formatCount(value) {
  if (value === null || value === undefined) return "missing";
  return Number(value).toLocaleString("en-US");
}
function text(value) { return value === null || value === undefined ? "missing" : String(value); }
function compareValues(left, right) {
  const leftMissing = left === null || left === undefined;
  const rightMissing = right === null || right === undefined;
  if (leftMissing && rightMissing) return 0;
  if (leftMissing) return 1;
  if (rightMissing) return -1;
  if (typeof left === "number" && typeof right === "number") return left - right;
  return String(left).localeCompare(String(right));
}
function table(columns, records, sortable) {
  const element = document.createElement("table");
  const head = document.createElement("tr");
  columns.forEach(function (column) {
    const cell = document.createElement("th");
    cell.textContent = labels[column] || column;
    const numeric = column === "enrollment_count" || column === "current" || column === "prior" || column === "delta";
    if (numeric) cell.className = "num";
    if (sortable) {
      cell.className = (cell.className ? cell.className + " " : "") + "sortable";
      cell.addEventListener("click", function () {
        sortDir = sortKey === column ? -sortDir : 1;
        sortKey = column;
        render();
      });
    }
    head.appendChild(cell);
  });
  element.appendChild(head);
  records.forEach(function (record) {
    const line = document.createElement("tr");
    columns.forEach(function (column) {
      const cell = document.createElement("td");
      const value = record[column];
      const numeric = column === "enrollment_count" || column === "current" || column === "prior" || column === "delta";
      cell.textContent = numeric ? formatCount(value) : text(value);
      if (numeric) {
        cell.className = value === null || value === undefined ? "num missing" : (value === 0 ? "num zero" : "num");
      }
      line.appendChild(cell);
    });
    element.appendChild(line);
  });
  return element;
}
function card(host, caption, value) {
  const item = document.createElement("div");
  item.className = "kpi";
  const amount = document.createElement("b");
  amount.textContent = typeof value === "number" ? formatCount(value) : String(value);
  const label = document.createElement("span");
  label.textContent = caption;
  item.appendChild(amount);
  item.appendChild(label);
  host.appendChild(item);
}
function bars(host, rows, field) {
  const names = distinct(rows, field);
  const entries = names.map(function (name) {
    const matched = rows.filter(function (row) { return row[field] === name; });
    return {name: name, sum: observedSum(matched.map(function (row) { return row.enrollment_count; })),
            missing: matched.filter(function (row) { return typeof row.enrollment_count !== "number"; }).length};
  });
  const knownSums = entries.map(function (item) { return item.sum; }).filter(function (value) { return typeof value === "number"; });
  const max = knownSums.reduce(function (value, item) { return Math.max(value, item); }, 0) || 1;
  entries.forEach(function (item) {
    const line = document.createElement("div");
    line.className = "bar-row";
    const name = document.createElement("div");
    name.textContent = item.name;
    const track = document.createElement("div");
    const bar = document.createElement("div");
    bar.className = "bar";
    bar.style.width = item.sum === null ? "0%" : Math.max(2, Math.round(100 * item.sum / max)) + "%";
    track.appendChild(bar);
    const value = document.createElement("div");
    value.textContent = item.sum === null ? "missing" : formatCount(item.sum) + (item.missing ? " (" + item.missing + " missing)" : "");
    if (item.sum === null) value.className = "missing";
    line.appendChild(name); line.appendChild(track); line.appendChild(value);
    host.appendChild(line);
  });
}
function render() {
  const rows = visible();
  const kpis = document.getElementById("kpis");
  kpis.innerHTML = "";
  const years = yearsOf(rows);
  if (!years.length) {
    const empty = document.createElement("p");
    empty.className = "note";
    empty.textContent = "No rows match the current filters.";
    kpis.appendChild(empty);
  }
  years.forEach(function (year) {
    const subset = rows.filter(function (row) { return row.plan_year === year; });
    const counts = subset.map(function (row) { return row.enrollment_count; });
    const known = counts.filter(function (value) { return typeof value === "number"; });
    const block = document.createElement("div");
    block.className = "year-block";
    const heading = document.createElement("h3");
    heading.textContent = "Plan year " + year;
    block.appendChild(heading);
    const wrap = document.createElement("div");
    wrap.className = "kpis";
    const sum = observedSum(counts);
    card(wrap, "Observed enrollment cell sum", sum === null ? "missing" : sum);
    card(wrap, "EDE platform count", distinct(subset, "origination_platform").length);
    card(wrap, "Issuer count", distinct(subset, "issuer_name").length);
    card(wrap, "Issuer/platform combinations", subset.length);
    card(wrap, "Numeric cell count", known.length);
    card(wrap, "Source missing-cell count", subset.length - known.length);
    block.appendChild(wrap);
    kpis.appendChild(block);
  });
  ["chart", "issuer-chart"].forEach(function (id, index) {
    const host = document.getElementById(id);
    host.innerHTML = "";
    years.forEach(function (year) {
      const heading = document.createElement("h3");
      heading.textContent = "Plan year " + year;
      host.appendChild(heading);
      bars(host, rows.filter(function (row) { return row.plan_year === year; }),
           index === 0 ? "origination_platform" : "issuer_name");
    });
  });
  const heat = document.getElementById("heat");
  heat.innerHTML = "";
  years.forEach(function (year) {
    const subset = rows.filter(function (row) { return row.plan_year === year; });
    const platforms = distinct(subset, "origination_platform");
    const issuers = distinct(subset, "issuer_name");
    const lookup = {};
    subset.forEach(function (row) {
      lookup[row.origination_platform + "\n" + row.issuer_name] = row.enrollment_count;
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
    const corner = document.createElement("th");
    corner.textContent = "Origination Platform";
    head.appendChild(corner);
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
        const value = lookup[platform + "\n" + issuer];
        if (typeof value !== "number") { cell.textContent = "missing"; cell.className = "missing"; }
        else {
          cell.textContent = formatCount(value);
          cell.className = value === 0 ? "num zero" : "num";
          if (value !== 0) {
            const shade = Math.round(255 - 140 * value / max);
            cell.style.background = "rgb(" + shade + "," + (shade + 12) + "," + (shade + 28) + ")";
          }
        }
        line.appendChild(cell);
      });
      grid.appendChild(line);
    });
    const scroller = document.createElement("div");
    scroller.className = "scroll";
    scroller.appendChild(grid);
    heat.appendChild(scroller);
  });
  const holder = document.getElementById("table");
  holder.innerHTML = "";
  const columns = fields.filter(function (field) { return field !== "snapshot_id"; }).concat(["snapshot_id"]);
  const sorted = rows.slice().sort(function (left, right) { return compareValues(left[sortKey], right[sortKey]) * sortDir; });
  holder.appendChild(table(columns, sorted, true));
}
function fill(id, node) { const host = document.getElementById(id); host.innerHTML = ""; host.appendChild(node); }
const reportYears = yearsOf(DATA.rows);
const ga = DATA.georgia_access_direct;
document.getElementById("ga").textContent = ga.origination_platform + ": " + ga.status + ". " + ga.note;
options(document.getElementById("year"), reportYears, DATA.issuer_report ? "This report" : "All plan years in this report");
options(document.getElementById("issuer"), DATA.issuers, DATA.issuer_report ? "This issuer" : "All issuers");
options(document.getElementById("platform"), DATA.platforms, "All platforms");
["year", "issuer", "platform", "q"].forEach(function (id) {
  document.getElementById(id).addEventListener("input", render);
});
document.getElementById("reset").addEventListener("click", function () {
  document.getElementById("year").value = "";
  document.getElementById("issuer").value = "";
  document.getElementById("platform").value = "";
  document.getElementById("q").value = "";
  sortKey = "issuer_name";
  sortDir = 1;
  render();
});
render();
fill("validation", table(["layer", "check", "status", "detail"], DATA.validation.map(function (item) {
  return {layer: item.layer || "extraction", check: item.check, status: item.status, detail: item.detail};
}), false));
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
  }), false));
fill("scope", scope);
const compare = document.createElement("div");
DATA.comparisons.forEach(function (item) {
  const heading = document.createElement("h3");
  heading.textContent = item.compared
    ? "Plan year " + item.plan_year + " compared with snapshot " + item.prior_snapshot_id
    : "Baseline snapshot — no previous snapshot available.";
  compare.appendChild(heading);
  if (item.compared) compare.appendChild(table(
    ["issuer_name", "origination_platform", "current", "prior", "delta", "change"], item.lines, false));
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
    dates = first_seen([str(row["snapshot_date"]) for row in document["rows"]])
    years = first_seen([str(row["plan_year"]) for row in document["rows"]])
    page = (_PAGE.replace("__TITLE__", escape(title))
            .replace("__DATE__", escape(", ".join(dates) or "—"))
            .replace("__YEARS__", escape(", ".join(years) or "—"))
            .replace("__DATA__", _document_json(document)))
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
        year_rows = [row for row in rows if row["plan_year"] == snap["plan_year"]
                     and str(row["snapshot_id"]) == str(snap["snapshot_id"])]
        if not year_rows:
            continue
        snapshots.append({
            "snapshot_id": snap["snapshot_id"],
            "plan_year": snap["plan_year"],
            "snapshot_timestamp": snap["snapshot_timestamp"],
            "reconciliation_status": snap["reconciliation_status"],
            "partner_count": len(first_seen([row["origination_platform"] for row in year_rows])),
            "issuer_count": 1,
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
        "validation": [dict(check) for check in document["validation"] if check.get("layer") != "reporting"],
        "comparisons": comparisons,
        "snapshots": snapshots,
        "issuer_report": True,
    }


def write_dashboard(directory: Path, document: Mapping[str, Any]) -> Path:
    payload = dict(document)
    payload["issuer_report"] = False
    return _write(directory / "weekly_enrollment_dashboard.html", "Weekly EDE Enrollment Origination Report", payload)


def write_issuer_pages(directory: Path, document: Mapping[str, Any], filenames: Mapping[str, str]) -> dict[str, Path]:
    written = {}
    for issuer, stem in filenames.items():
        written[issuer] = _write(directory / "issuers" / f"{stem}.html", f"Enrollment origination — {issuer}",
                                 _issuer_view(document, issuer))
    return written
