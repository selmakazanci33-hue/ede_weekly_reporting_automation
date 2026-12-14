# Georgia Access — EDE Partner–Issuer Weekly Reporting Automation

This project extracts the weekly **"Breakdown of Enrollments by EDE and Issuer"** aggregate from the Sisense EDE dashboard. Sisense is the source of truth. The project reuses the Sisense integration that was proven in `oe_trend_pipeline`; the code was copied and adapted here, and the OE project itself is unchanged.

## Current status

| Phase | Status |
|---|---|
| 1. Setup and Sisense integration | Built and unit-tested on the Mac with mocks. **Not yet run against live Sisense.** |
| 2. Discovery command | Built and run live on the corporate laptop: sign-in, session reuse, endpoint observation and EDE Details identification worked, but the Breakdown widget was not captured. The Phase 2B live run confirmed the Breakdown's own pivot2 query (`CONFIRMED_BY_WIDGET_ID`) but attributed no response; **Phase 2C (below) needs a live rerun.** |
| 3. Breakdown parser and weekly extract | Parser, approval gate, and `python -m ede run` are built. The December 14, 2026 snapshot `9eee764aea29` is the live baseline. This closeout regenerated the HTML and Excel from that file and did not start a new Sisense session. |
| 4–7. Validation, snapshots, reports | `run` writes an immutable snapshot per plan year, an internal HTML dashboard, a master workbook, and one HTML and Excel report per issuer. `extract` and the other old commands still exit with code 3. Scheduling is not installed. |

Live discovery has run on the corporate laptop (sign-in, session reuse, dashboard observation, the Breakdown's pivot2 query and its filters). The December 14, 2026 weekly reports below were built from snapshot `9eee764aea29`. This closeout did not change extraction or run Sisense again.

## Weekly reports

The weekly report is an internal enrollment-origination view of the approved Sisense widget **Breakdown of Enrollments by EDE and Issuer**. Sisense remains the source. The approved query is datasource `MAIN`, rows `[enrollment_partners.business_name]`, columns `[enrollment.insurer_name]`, and measure `[enrollment.id]` with aggregation `count`. That aggregation is kept as observed. The report does not substitute another aggregation, and it does not read EDE Details or consumer-level records.

The December 14, 2026 snapshot (`9eee764aea29`, plan year 2027) observed these filters:

- Enrollment Status: Enrolled and Pending
- Enrollee Status: Enrolled and Pending
- Insurance Type: Health and Dental
- Benefit Effective Date: 2027-01-01
- Partner Permission Status: nested exclusion with `turnedOff`, members ACTIVE and INACTIVE, still unresolved

The report is not labeled completed-only, active-only, or a distinct enrollment total. Enrolled and Pending are not split, because this dataset has no separate counts for them.

`python -m ede run` signs in, lets the operator select the plan year in the browser for that session only, observes the dashboard's own query, checks the approval gate, writes an immutable snapshot under `runtime/private/snapshots/`, and then writes the reports. Plan years are never added together. A manual CSV, when supplied with `--reconcile-csv`, is a reconciliation control only.

Reports for one run live in a git-ignored folder `reports/weekly/<UTC stamp>/`:

- `source_data.json` is the canonical row set: snapshot date, plan year, issuer, origination type, origination platform, enrollment count, source system, and snapshot id.
- `weekly_enrollment_dashboard.html` is a self-contained internal dashboard. It shows the snapshot date, plan year, and Sisense source; KPI cards; observed-cell sums by platform and by issuer; an issuer-by-platform heatmap; a sortable breakdown; plan year, issuer, platform, and search filters; and a reset control. Filtered cards, charts, and the table all use the filtered rows.
- `weekly_enrollment_report.xlsx` has five sheets: Executive Summary, Issuer x Origination Platform, Platform x Issuer, Source Data, and Validation Summary. Issuer x Origination Platform has issuers on the rows and platforms on the columns. Platform x Issuer is the other way around. Each matrix shows the snapshot date, plan year, snapshot id, numeric and missing counts, and observed-cell row, column, and grand totals. Counts use thousands separators. One HTML file and one workbook are also written per issuer, containing only that issuer.

The observed cell sum adds numeric cells only. It is not a verified distinct-enrollment count. A source null is shown as `missing` and is not stored or totaled as zero. A numeric zero stays zero. If every cell in a row or column is missing, that total stays missing.

Georgia Access Direct is **NOT VERIFIED**. No enrollment count is reported for it, and it is not calculated by subtracting EDE counts from another total.

When the plan year has no earlier snapshot, the comparison says "Baseline snapshot — no previous snapshot available." A later week compares cell by cell with the previous snapshot for that same plan year. A missing count is not compared as zero, and snapshots with different definitions are not combined.

Validation Summary separates the layers. Extraction checks cover the approval gate, the preserved measure, plan-year separation, EDE Details not being read, and the optional CSV control. Reporting checks reopen the HTML and the workbook and compare them with the canonical rows: both matrices, platform totals, issuer totals, the observed cell sum, numeric, missing, and zero counts, duplicate keys, orientation, and plan-year separation. A reporting mismatch is `FAIL`. `python -m ede run` then exits 1 after the files are written.

### Matrix lookup correction

The first Excel matrices keyed each cell as `(platform, issuer)` and looked it up as `(issuer, platform)`. Every lookup missed, so both sheets showed all 304 December 14 cells as `missing`, including 241 cells that have numbers in the source. The sheet names were also reversed relative to their rows and columns. The writer now looks up snapshot id, plan year, issuer, and platform, and the sheet names match that orientation. Duplicate keys raise instead of overwriting a cell. The December 14 files now have 0 cross-output mismatches, 241 numeric cells and 63 missing cells on each matrix, and an observed cell sum of 409,933.

### Regenerate HTML and Excel from an existing snapshot

This rewrites the dashboard and workbook next to an existing `source_data.json`. It does not sign in, query Sisense, or replace the snapshot file. Do not write the JSON back out; leave that file unchanged.

```python
import json
from pathlib import Path
from ede.reporting.pipeline import _write_validated_reports

folder = Path("reports/weekly/20261214_baseline")
document = json.loads((folder / "source_data.json").read_text(encoding="utf-8"))
_write_validated_reports(folder, document)
```

## Phase 2A: live discovery fix

The first live run returned `DISCOVERY_BLOCKED` / `BREAKDOWN_WIDGET_NOT_OBSERVED`, with only one JAQL request recorded.

The root cause, confirmed by reading the code: Playwright's sync API delivers browser events only while Python is inside a Playwright call. Discovery waited with `time.sleep` and a blocking `input()`, so network events were held back. The observer was then stopped before they were delivered, and the late events were discarded. The same stale state made every "quiet" wait succeed instantly (six scroll steps in about 235 ms). The OE automation does not have this problem because it waits with `context.wait_for_event`.

Fixes:
- Every wait in a session (sign-in polling, quiet periods, scroll dwell, interactive window, final drain) now goes through `page.wait_for_timeout`.
- Bounded observation periods were added: initial observation, a minimum dwell per scroll step, and final observation.
- Scrolling targets the dashboard's scroll container, and scrolls a target widget element into view when its id is known from the dashboard definition.
- The interactive Enter prompt runs on a helper thread while the main thread keeps processing events.
- Scrolling also covers the inside of the Breakdown pivot widget. The tool finds the widget's nested scroll containers on both axes and sweeps them left to right, then top to bottom, in bounded steps. Each axis's end is detected separately. The request counts before and after each sweep show whether horizontal scrolling triggers new JAQL requests or only renders data that was already loaded. Only element geometry and CSS class names are reported, never cell text. The EDE Details widget is excluded explicitly: any candidate element that contains it (by id or title) is rejected, so its table is never swept.
- Attribution also accepts a bare widget id and the dashboard-definition title.
- Reports now include sanitized network diagnostics, JAQL attribution reasons, the target widgets' definition metadata, and a business filter review.

The extraction endpoint allow-list is unchanged. Discovery still sends no request of its own, and it never clicks, types, or submits anything (a static test enforces this), so dashboard filters cannot be changed.

Configuration: Phase 2A adds 13 optional variables with defaults (see `.env.example` and the upgrade block in `WINDOWS_QUICKSTART.md`). No variable was renamed or removed, so existing `.env` files remain valid.

## Phase 2B: pivot2 query transport

The Phase 2A rerun showed that the Breakdown widget is a Sisense `pivot2` widget, that the only REST JAQL request belonged to EDE Details, and that horizontal scrolling produced only WebSocket frames on `/gateway/`.

Confirmed from Sisense's published pivot client (`@sisense/sdk-pivot-query-client`): pivot2 widgets do not use the REST JAQL endpoint. They send their JAQL as a Socket.IO `pivot` message over the `/gateway` WebSocket (namespace `/pivot2`). Results come back as `headers`, `metadata`, `data`, `grand`, and `finish` messages tied to the query by a query id. The REST allow-list therefore never sees the Breakdown query. A second, confirmed defect: the widget id was used to match WebSocket frames only after the initial observation, so the query sent at page load was never counted.

Not yet confirmed (verified only by the next live run): that this dashboard's pivot2 matches the published client, that the pivot query lacks a widget id (so field-signature attribution is needed), that the scrolling frames are keep-alives, and what the nested `turnedOff` flag means.

What Phase 2B adds (passive only):
- WebSocket frames are classified by structure: direction, size, Engine.IO/Socket.IO packet type, namespace, and event category. Frame text is never stored. Open/connect packets (session ids) and the `csrf` event (XSRF token) are classified without being parsed. Query ids are replaced with a one-way hash.
- The dashboard's own `pivot` queries are kept in memory from the first moment. At evaluation they are attributed to the Breakdown by widget reference, or by an exact match of rows, columns, and measures (including the aggregation) with the dashboard definition. A query that only partly matches is reported as `PROBABLE` and does not clear the blocker.
- For the attributed query, the report shows the sanitized definition, how identifier fields are used (`COUNT` of `[enrollment.id]` is an `AGGREGATE_MEASURE`, not consumer-level output), the response message order and completion, and the response type structure. Key names are shown only when they look like protocol keys; response values are never read.
- The business filter review uses the Breakdown's own pivot query filters when attributed, and lists for each dashboard filter whether the widget definition expects to inherit or ignore it.
- A structure-only DOM probe of the Breakdown pivot, run only when the widget is located by its verified id. It counts tags, CSS classes, attribute names, and row/column index ranges before and after the horizontal sweep, as evidence for the UI-extraction fallback assessment. It reads no cell text.

Phase 2B.1 hotfix: the first live run failed while writing reports (`SensitiveOutputError ... categories.received:csrf`). The category counter used the Socket.IO event name `csrf` as part of a key; the value was only a message count. Security events are now labelled `security_handshake`, every label comes from a fixed allowlist, and the report writer validates labels and integer counts before the unchanged secret-key guard runs.

Discovery still sends no query of its own, never modifies filters or authentication state, and does not expand the extraction allow-list. No parser exists for pivot2 responses; Phase 3 waits for review of the live structure.

## Phase 2C: pivot2 response attribution

**Confirmed by the Phase 2B live run:** the Breakdown's pivot2 query is attributed by widget id (`CONFIRMED_BY_WIDGET_ID`) on `/gateway/`, namespace `/pivot2`, two queries; datasource MAIN, format pivot, count -1, offset 0, grand totals on; rows `[enrollment_partners.business_name]`, columns `[enrollment.insurer_name]`, measure `[enrollment.id]` with JAQL `"agg": "count"` (see the aggregation note under Phase 3A); 11 filters. EDE Details was not read. No response was attributed, and 14 received events were classified as `event:other`.

**Confirmed from the Sisense pivot client source:** responses are events named `<type>-<queryGuid>`, and the query takes any `queryGuid` already present in the widget JAQL in preference to a generated UUID. Phase 2B only recognised a strict UUID after the type, so a dashboard-supplied id in another format would leave every response unrecognised. The same synthetic traffic with non-UUID ids reproduces the live symptom exactly on the Phase 2B code (query confirmed, `received=False`) and is attributed after the fix.

**Hypothesis until the next live run:** that the 14 events are the two queries' 7 response messages each (`headers`, `grand`, `metadata`, `data`, `dataFinish`, `totalRows`, `finish`). The new per-namespace counts will show it directly.

What Phase 2C adds (passive only):
- Response envelopes inside `/pivot2` only: `<type>-<id>` with an opaque id (UUID or not), the same name wrapped in a `{"eventName": ...}` JSON string, Socket.IO binary events (attachment count and bytes only, never decoded), and generic events whose payload has a known type key and correlation key (only those keys are read). Security events are never inspected. Unknown event names are never stored; an unknown type with a correlation id is counted as `unknown_type`, without structure.
- Per-namespace category counts (`Namespace /pivot2: {...}`), from the same fixed label list.
- Response attribution by correlation id only, never by timing or order. States: `RESPONSE_ATTRIBUTED_COMPLETE`, `RESPONSE_ATTRIBUTED_INCOMPLETE`, `RESPONSE_ATTRIBUTED_ERROR`, `RESPONSE_NOT_OBSERVED`, `RESPONSE_NOT_CORRELATABLE_QUERY_HAS_NO_ID`, `RESPONSE_AMBIGUOUS_SHARED_CORRELATION_ID`, `RESPONSE_AMBIGUOUS_QUERY_NOT_CONFIRMED`. A response counts as attributed only when the query is confirmed for the widget and its id is unique among observed queries. Flags show headers, data structure, grand-total structure, and completion separately.
- When several confirmed queries are observed, the latest one with a complete response is selected; the others are listed with their response state and whether their definition is identical.
- Business filter review: a `PERMISSION_FILTER_NESTED_EXCLUSION` flag, and the plan years found in each source's year filter. Nothing is compared against a plan year unless `EDE_EXPECTED_PLAN_YEAR` is set, and it is deliberately left unset.

**DOM fallback assessment (not activated).** The live structure probe found 2,286 elements, 390 text leaves, 4 tables, `table-grid__cell`/`table-grid__content` classes, and 4,382 px of content width, unchanged before and after the full horizontal sweep. That indicates the pivot renders all columns at once (no horizontal virtualization), which makes a DOM read technically feasible. It remains the second choice: it depends on rendered formatting (thousands separators, truncation, hidden totals), would need row/column header mapping across the 4 tables, and must be reconciled against a manual CSV export. The pivot2 response, once attributed, carries the dashboard's own data and is the recommended source.

## Phase 3A: guarded Pivot2 aggregate parser

**Confirmed live (Phase 2C rerun):** the Breakdown query is `CONFIRMED_BY_WIDGET_ID` with `RESPONSE_ATTRIBUTED_COMPLETE` on `/gateway/`, namespace `/pivot2`, datasource MAIN. The response used opaque correlation ids and the `event_name` envelope, and arrived as 6 frames, 4,669 bytes, in the order `headers, metadata, data, dataFinish, totalRows, finish`. There were 0 unknown types and 0 unmatched chains, and no `grand` message. A second query is only `PROBABLE_BY_FIELD_OVERLAP` with a different definition; it is never extracted or merged.

**Response schema: contract versus confirmed.** The schema below comes from Sisense's published pivot client (`@sisense/sdk-pivot-query-client` 2.37.0, `DataService`, `AbstractDataLoadService`, `tree-structure`). It is a **contract assumption**. The live message order and completion are confirmed; the node layout, cell types and total markers are not. The next discovery run prints a value-free schema profile that confirms or rejects it.

| Message | Contract (assumed until the live profile confirms it) |
|---|---|
| `headers` | Column tree. Leaf `value` is the issuer label and leaf `index` is the cell position. A numeric `index` on the root means a server-side row total at that position. |
| `data` | Wrapped in `{data: ...}`, holding one row node, a list of nodes, or a root wrapper. Each row node is `{value: partner, data: [cells]}`, and the cell for an issuer is `data[leaf.index]`. `{data: []}` only marks the end of a chunk. |
| `grand` | One rows grand-total node (source column totals). It is absent in the live response. |
| `dataFinish` / `totalRows` | `rowsCount`; `totalRows` also has `limitReached` (truncated result). |

**Aggregation note.** In Sisense JAQL, `"agg": "count"` is documented as a count of *unique* values, and `"countduplicates"` counts every row. The widget's measure title `# of unique id` is Sisense's default title for that aggregation. The earlier description "COUNT, not COUNT DISTINCT" therefore needs business confirmation. Nothing is substituted: the approval record pins the aggregation exactly as observed, and any other value fails the gate. If `[enrollment.id]` is unique per enrollment row, both aggregations give the same numbers. CSV reconciliation against the widget's own export will show that.

What Phase 3A adds (package `ede/extraction/`, no network access, no WebSocket sends):
- `schema`: a value-free profile of each response message, computed by the observer as messages arrive. It records node counts, label and index presence, chunk forms and cell kinds (integer, null, fractional, string, object...), never labels or values. A conformance check returns `SCHEMA_MATCHES_SUPPORTED_LAYOUT` or `SCHEMA_UNSUPPORTED` with issue codes. Discovery prints it as `Response schema:` and `Schema profile <type>:`.
- `parser`: parses one confirmed response into partner × issuer counts. It supports exactly one row level and one column level and fails closed (`ParseError` with a code, never values) on:
  - nested or partial nodes;
  - text, fractional, negative or boolean cells;
  - duplicate labels, rows or chunks;
  - unmapped cell positions;
  - an error message, missing `finish`/`dataFinish`, or data after `dataFinish`;
  - a `rowsCount` mismatch or `limitReached`.

  A missing cell stays missing; it is never turned into zero. Each total is labelled `SOURCE_REPORTED`, `CALCULATED_CELL_SUM` or `UNAVAILABLE`. Calculated totals are not assumed to equal Sisense totals; with a distinct-count measure, a cell sum is not a verified distinct enrollment total.
- `approval`: the extraction gate. Every check is evaluated and reported, and all must pass:
  - operator approval;
  - an approval record;
  - `CONFIRMED_BY_WIDGET_ID` and the widget id;
  - datasource, rows, columns, and the measure with its exact aggregation;
  - the definition fingerprint;
  - business approval of the filter scope;
  - the exact plan year;
  - a complete response;
  - no consumer-level output;
  - zero EDE Details body reads;
  - a supported response schema.

  The fingerprint covers every filter exactly except the plan-year members, so one approval covers each plan year while the year is checked separately.
- `plan_years`: parses `EDE_REPORT_PLAN_YEARS` (for example `2026,2027`). It is **not read by `load_settings`** and stays inactive until the year-selection workflow is verified.
- `dataset`: builds one snapshot per plan year with the business fields `snapshot_id, snapshot_timestamp, plan_year, ede_partner_name, issuer_name, enrollment_count`, plus a separate lineage file (fingerprint, gate checks, totals availability, missing/zero counts, no credentials or query ids). Snapshots are written once to `runtime/private/snapshots/PY<year>/` and are never overwritten. Their status is `PENDING_RECONCILIATION`. A snapshot can only be built from an approved authorization for the same plan year.
- `reconcile`: compares a parsed plan year with the same widget's manual CSV export, in long or wide pivot layout. It checks partner and issuer coverage, every cell, missing-versus-zero, duplicate and missing combinations, and row, column and grand totals. Totals the export lacks are marked `NOT_COMPARED`. No snapshot is approved for production use until reconciliation passes.
- Discovery adds an `Extraction:` block to the Breakdown query. It shows `DISABLED_PENDING_APPROVAL`, whether the query is eligible for approval, the approval fingerprint, the plan-year filters, and the preserved filter count.

### Phase 3A.1: numeric string cells

**Confirmed live:** the response arrived complete, with the expected sequence, and was profiled:
- **Headers:** 16 issuer leaves with distinct integer indexes; no root total index.
- **Data:** 19 partner rows with no nested or partial nodes; maximum row length 16.
- **Cells:** 304 in total (243 strings, 61 nulls). Both row counts were 19, and `limitReached` was absent.

The only issue was `UNSUPPORTED_CELL_KINDS`, because Phase 3A accepted JSON numbers only.

**Confirmed from the client source:** `DataService.postProcessData` wraps each raw cell as `{value}` without parsing it, and leaves formatting to the widget's format handlers. The client therefore neither establishes nor normalizes the string format. **Not yet known:** whether all 243 strings are canonical integers. The next run reports their categories.

Shared rule (`ede/extraction/numeric.py`), used by both the schema profile and the parser:

| Accepted | Rejected (category reported, value never recorded) |
|---|---|
| `"0"`, `"123"`, `"27563"`: ASCII digits, no sign, no leading zero, no whitespace or separators, at most `999999999` (`MAX_COUNT`) | Leading zeros (`"007"`) |
| JSON integers and integral floats from 0 to `MAX_COUNT` | Grouped integers (`"27,563"`, `"1.234.567"`) |
| `null`: a missing cell, never zero | Decimals (`"12.0"`, `"12.5"`), negatives (`"-5"`), signed positives (`"+5"`) |
| | Scientific notation (`"1e3"`) and non-finite values (`"NaN"`, `"Infinity"`) |
| | Empty, whitespace-only and padded strings (`""`, `" "`, `" 12"`) |
| | Non-ASCII digits, other strings (`"N/A"`, `"12abc"`, `"1_000"`), out-of-range values, booleans and objects |

Characters are never stripped. A grouped or decimal format would be supported only after it is verified and explicitly approved.

Matrix integrity:
- Column indexes must be unique and contiguous.
- Every row must have exactly the header's number of cell positions. Short and long rows are both rejected, even when the maximum row length looks right.
- The `totalRows` message and both row counts are required, and the row counts must match. An absent `limitReached` is reported as `LIMIT_REACHED_NOT_REPORTED` and never read as false; the client itself detects truncation by comparing the row counts.
- Unknown or unsupported message types (`dataBars`, `rangeMinMax`), and any message after `finish`, make the schema unsupported.

Totals: the live response has no `grand` message and no root total index, so every total is `CALCULATED_CELL_SUM`, and none comes from the probable second query.

`python -m ede extract` still exits `PENDING`. The weekly path is `python -m ede run`, which keeps the confirmed query's response in memory only long enough to parse it, then discards it. Response values are still never written by discovery. The December 14, 2026 snapshot is the live baseline used by the weekly reports section above.

**Approval record (after the live schema review).** The operator writes `runtime/verified/pivot2_extraction_approval.json`, a git-ignored file:

```json
{
  "widget_id": "<Breakdown widget id from the discovery report>",
  "datasource": "MAIN",
  "rows_dimension": "[enrollment_partners.business_name]",
  "columns_dimension": "[enrollment.insurer_name]",
  "measure_dimension": "[enrollment.id]",
  "measure_aggregation": "count",
  "definition_fingerprint": "<Approval fingerprint from the discovery report>",
  "business_scope_approved": false
}
```

`business_scope_approved` stays `false` until the business approves the permission scope (`PERMISSION_FILTER_NESTED_EXCLUSION`, `turnedOff`) and Application Status has been reviewed in the authorized UI.

**Year-selection workflow (design, not active).**
1. An operator first confirms manually, in the Sisense UI, that 2026 and 2027 are available in the Benefit Effective Date year filter.
2. Each plan year is selected by a person through the authorized dashboard UI, as a session-only filter change. The shared dashboard definition is never modified or saved.
3. The dashboard then sends its own pivot query. The tool observes it passively and never replays or composes queries.
4. The gate requires the observed year filter to select exactly the requested year (one filter, one member, not turned off, not an exclusion). Each year is extracted, stored and reconciled independently, and years are never combined.

Plan year (the coverage year selected by the Benefit Effective Date filter), benefit effective date, enrollment activity date (not available from this widget; no activity month is inferred) and snapshot timestamp are kept distinct.

## Requirements: multi-plan-year reporting

Business scope: PY2026 (current year, including the final months of 2026), PY2027 (upcoming year, including Open Enrollment activity in November–December 2026), PY2025 optional historical. Future plan years must not need code changes.

1. No hardcoded plan year. `python -m ede run` reads `EDE_REPORT_PLAN_YEARS` (for example `2027` or `2027,2026`).
2. Separate snapshots per plan year, never overwritten: each weekly result is kept with its snapshot timestamp.
3. Plan year, benefit effective date, enrollment activity date, and snapshot timestamp are distinct fields. Enrollment activity month and benefit effective month are not assumed to be equal.
4. PY2026 and PY2027 counts are never combined.
5. The year in the actual Sisense query is validated against the requested plan year before any result is labelled; a mismatch fails the run.
6. Year-end and Open Enrollment overlap are supported (both years reported in the same weekly run).
7. Issuer reports have a separate section per plan year.
8. Each plan year is reconciled independently against its own Sisense manual CSV export.

`python -m ede run` reads `EDE_REPORT_PLAN_YEARS`. For the current delivery set `2027`. Add `2026` only when that year should be extracted in the same run (`2027,2026`). If the open dashboard is already on the requested year, extraction starts. If it is not, the terminal asks the operator to set Benefit Effective Year in the browser for this session only and not to save the shared dashboard. The tool does not change filters itself. Discovery never changes filters either.

Georgia Access Direct is reported as **NOT VERIFIED**. No count is filled in, and it is not calculated by subtracting EDE counts from another enrollment total. A dashboard widget whose title mentions Georgia Access is listed as a candidate only.

The reports keep the Sisense measure and the observed filters. They are not labeled completed-only or active-only. Enrollment Status and Enrollee Status are shown as observed (the live query has used Enrolled and Pending). Partner Permission Status is shown with its nested exclusion or turnedOff flag and stays unresolved until the business confirms it. `business_scope_approved` must be true before extraction runs; that flag records the confirmation and does not change those labels.

## Weekly command

```
python -m ede run
```

Order: Sisense login, plan-year selection, live extraction, validation, immutable snapshot, internal HTML dashboard, master Excel workbook, individual issuer HTML and Excel reports. Reports are written under `reports/weekly/` and are git-ignored. Nothing is emailed or uploaded.

Optional control, not a data source: `python -m ede run --reconcile-csv 2027=exports\PY2027.csv`. A mismatch exits 1 after the reports are written. The snapshot file is not rewritten.

## Roadmap

| Step | Scope | Gate |
|---|---|---|
| 2C live rerun | Confirm response attribution and the response structure | Done: `RESPONSE_ATTRIBUTED_COMPLETE` |
| 3A | Guarded parser, extraction gate, plan-year snapshots, reconciliation (offline, synthetic) | Done; extraction disabled |
| 3A live rerun | Live `Response schema:` profile reviewed; approval fingerprint recorded | Review of the discovery report |
| 3B–6 | `python -m ede run`: in-memory capture, gate, parser, snapshots, HTML, Excel, issuer reports, optional CSV control | Approval record and a live Windows run |
| 7 | Scheduling | Measured session lifetime on the corporate laptop |

## Security rules built into the code

- **No stored credentials.** The password is read with hidden input only (`ede/console.py`) and never stored, logged, or echoed. Empty entries are refused and the prompt asks again; the clipboard is never read. If hidden input is unavailable the run stops instead of reading visibly. Only one reader owns the terminal at a time. The browser session lives under `runtime/auth/` with owner-only permissions on macOS and is git-ignored. Never copy it between machines or users.
- **No session material in outputs.** Headers forwarded to Sisense come from an allow-list and are taken from the dashboard's own successful request. They are held in memory only. Reports list header *names*, never values. Report writers refuse any key that looks like a cookie, token, or session, and log output is redacted.
- **EDE Details is consumer-level.** Its response bodies are never read or saved. Only its request definition is described. Filter values on identifier fields (household, application, enrollment, member, SSN, DOB, contact fields) are replaced with counts.
- **Breakdown safety checks.** The Breakdown response is read only when the widget has a single successful definition and does not group by an identifier field. Its payload is not saved if any identifier filter carries values.
- **Failure screenshots are off by default** (`EDE_FAILURE_SCREENSHOTS=false`), because a screenshot could capture the EDE Details table.
- **Pinned endpoint.** Extraction can only call the exact JAQL endpoint recorded by discovery, on the verified host `https://gahixreports.getinsured.com`.
- **Human approval gate.** A discovered payload is saved as `OBSERVED_PENDING_USER_REVIEW`. It is used only after a reviewer copies its definition fingerprint into `EDE_BREAKDOWN_APPROVED_FINGERPRINT`. If the definition changes later (schema drift), the fingerprint no longer matches and extraction stops.

Use only an organization-approved repository and deployment mechanism. `.gitignore` excludes `.env`, auth state, `runtime/`, `reports/`, logs, CSV/Excel exports, databases, HAR files, traces, and screenshots.

## Windows setup (PowerShell, corporate laptop)

For the step-by-step deployment guide, including expected outputs and troubleshooting, see [WINDOWS_QUICKSTART.md](WINDOWS_QUICKSTART.md).

Prerequisites: Python 3.11–3.14, and Microsoft Edge or Google Chrome installed. Dependencies are pinned to the tested versions (`playwright==1.66.0`, `python-dotenv==1.2.4`). Playwright drives the installed browser and never downloads one, so **do not** run `playwright install`.

```powershell
cd $HOME\Desktop\playwright-automation\ede_weekly_reporting_automation
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
# If script execution is blocked for this session only:
#   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

In `.env`, set `EDE_DASHBOARD_URL` to the exact EDE dashboard URL copied from the browser address bar. The dashboard id is read from that URL. Set `SISENSE_EMAIL` only if Sisense shows its own username/password form; it is not needed for external SSO.

Run the offline unit tests:

```powershell
python -m unittest discover -s tests -t .
```

## Running discovery (corporate laptop only)

```powershell
python -m ede check-connection
python -m ede discover
```

- `check-connection` opens a headed browser. Complete SSO/MFA in the browser window if prompted (default wait: `SISENSE_SSO_WAIT_SECONDS=300`). It then confirms that the dashboard made a successful JAQL request and that the CSRF header matches the session cookie. It sends no JAQL request of its own.
- `discover` loads the dashboard, observes it, scrolls the page vertically, then sweeps inside the Breakdown pivot (horizontally, then nested vertically), and records the dashboard's own requests throughout. It writes:
  - `reports/discovery/ede_widget_discovery.json` and `.html`: dashboard id, widget ids, endpoint, datasource, dimensions, measures, filters, and the Breakdown response structure (keys, headers, counts, and types only; no values).
  - `runtime/verified/breakdown_widget.json`: the observed Breakdown payload, pending review.

Options:
- `--interactive` keeps recording after automatic scrolling while you scroll manually; press Enter to finish (bounded by `EDE_INTERACTIVE_TIMEOUT_SECONDS`). Do not change filters during this window.
- `--max-scroll-steps N` changes the scroll limit.
- `--save-aggregate-response` also saves the aggregate Breakdown response to `runtime/private/`. Treat that file as internal data.

Exit codes: `0` complete or partial; `1` blocked or failed; `2` configuration missing; `3` pending phase.

If a required widget is not found, the report status is `DISCOVERY_BLOCKED` with an exact blocker code. For example, `BREAKDOWN_WIDGET_NOT_OBSERVED` comes with hints such as websocket or pivot endpoints seen, or the widget appearing in the dashboard definition without issuing a JAQL request. Nothing is saved in that case.

**Next step:** send the console summary or HTML report for review. It contains no consumer data or credentials. The Phase 3 parser will be written against that observed definition.

## Scheduling prerequisites (not yet verified)

- **Unattended runs** work only while the saved browser session in `runtime/auth/` remains valid. Session lifetime is set by the identity provider and Sisense, and has not been measured.
- **When the session expires**, SSO/MFA needs a person at a headed browser. Headless mode refuses an SSO page by design. A scheduled job will fail clearly with an authentication error instead of hanging.
- **A Windows Task Scheduler job** must run as the signed-in user ("Run only when user is logged on") so a browser window can appear and the per-user session file is readable.
- **Before scheduling**, verify on the corporate laptop how long a saved session survives between runs. Until then, treat weekly runs as operator-attended.

## Tested so far

| Component | Mac (unit tests, mocks, synthetic fixtures) | Corporate laptop (live) |
|---|---|---|
| Configuration, redaction, logging | Tested | Pending |
| Endpoint allow-list, retry, JAQL client status mapping, header forwarding | Tested | Pending |
| Definition fingerprint, payload store, approval gate, tamper check | Tested | Pending |
| Traffic observer, evaluation, blockers, response shape, reports | Tested with fake Playwright objects | Pending |
| Scroll control, auth page classification, CLI dispatch | Tested with fakes | Pending |
| Discovery is read-only (static check, plus a full run with fake browser objects that fail on any API request) | Tested | Pending |
| Phase 2A: event delivery during waits, delayed widget requests, scroll dwell, interactive event processing, attribution, safe diagnostics, business filter review | Tested (125 test methods total) | **Pending live rerun** |
| Phase 2A: horizontal and nested widget scrolling (fake DOM, plus a real headless Chrome run on a synthetic page with all requests blocked; that browser test is skipped unless `EDE_TEST_BROWSER_CHANNEL` is set) | Tested | **Pending live rerun** |
| Phase 2B: pivot2 WebSocket frame classification, attribution, filter inheritance, DOM structure probe (synthetic frames; probe in local headless Chrome) | Tested (166 test methods total, including the Phase 2B.1 end-to-end artifact tests and cross-platform path tests) | Query and filters confirmed live; reports written; response not attributed (addressed in 2C) |
| Phase 2C: response envelope variants, response attribution states, concurrent and out-of-order responses, live-like end-to-end artifacts | Tested (190 test methods total) | Response attributed complete (6 frames, no unknown types) |
| Phase 3A: schema profile and conformance, parser (mapping, chunks, missing vs zero, totals, fail-closed cases), extraction gate, plan-year parsing, per-year snapshots, CSV reconciliation, scope safety | Tested with synthetic SDK-contract responses (235 test methods total) | Live profile: structure supported; string cells rejected (addressed in 3A.1) |
| Phase 3A.1: numeric string categories, profiler/parser agreement, live-shaped 19 x 16 matrix, short/long rows, row counts, truncation indicators, full report generation without values | Tested (258 test methods total) | **Pending live rerun** |
| Phase 3A.2: hidden password prompt (empty-entry reprompt, type-ahead discard, paste beginning with a line end, no trimming, Ctrl+C, no visible fallback, single terminal reader, expired-session recovery); simulated keystrokes, not a real Windows clipboard | Tested (286 test methods total) | **Pending manual Windows check** (WINDOWS_QUICKSTART step 4) |
| Weekly `run`: approved in-memory extract, operator plan-year selection, immutable snapshots, internal HTML dashboard, master workbook, per-issuer HTML and Excel, missing cells kept missing, Georgia Access Direct left NOT VERIFIED | Tested with synthetic frames | December 14, 2026 snapshot `9eee764aea29` reviewed; reports regenerated from that snapshot without a new Sisense session |
| Reporting-layer matrix lookup, persisted Excel and HTML checks, and a reporting `FAIL` exiting 1 | Tested. Default suite: 298 tests, 2 skipped (`WidgetScrollRealBrowserTests` and `DomProbeRealBrowserTests` when no local headless browser is available) | Same snapshot; both matrices match the source rows |
| Python 3.13 and 3.14 test runs | Tested: 298 tests with 2 skipped browser classes by default; the browser classes run when a local browser is available (`EDE_TEST_BROWSER_CHANNEL=chrome` on earlier runs) | 81 passed on the corporate laptop before Phase 2A |
| Real SSO/MFA login, session reuse, Edge launch, actual dashboard traffic | Not testable on the Mac | **Pending** |

The December 14, 2026 reports were regenerated from snapshot `9eee764aea29` without another Sisense session. A later live week still requires the approval record, including business confirmation of the filter scope, on the corporate laptop.

## Layout

```
ede/
  cli.py, config.py, logging_setup.py, sanitize.py, files.py
  sisense/    auth, browser, observer, endpoints, request_metadata, client, retry, fingerprint, validation, models
  discovery/  runner, check_connection, evaluate, structure, response_shape, scroll, payload_store, report
  extraction/ schema, parser, approval, plan_years, dataset, reconcile
  reporting/  matrix, excel, html, validation, weekly publish
tests/        offline unit tests (outbound network blocked), synthetic fixtures
```
