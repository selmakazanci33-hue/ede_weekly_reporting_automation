# Windows Quickstart — EDE Widget Discovery

Goal of this run: **live discovery of the EDE dashboard widgets** on the corporate Windows laptop. Discovery is read-only: it watches the requests the dashboard itself makes and sends no JAQL queries of its own. The production parser is written only after the discovery output has been reviewed.

All commands are for Windows PowerShell. They call the virtual environment's `python.exe` directly, so script activation (and its execution-policy prompt) is not needed.

## 1. Prerequisites

| Requirement | Check |
|---|---|
| Python 3.11–3.14, 64-bit | `py -0p` |
| Microsoft Edge (default) or Google Chrome | `Test-Path "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"` |
| Access to PyPI or the IT-approved package mirror | `py -3 -m pip --version` |
| Sisense access to the EDE dashboard in a normal browser | Open the dashboard manually once |
| Code from the **organization-approved repository** | — |

Do **not** run `playwright install`. The tool drives the installed Edge/Chrome and never downloads a browser.

## 2. Install

```powershell
cd <path-to>\ede_weekly_reporting_automation
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Behind a corporate proxy or mirror, add the options IT provides, for example `--proxy http://<proxy>:<port>` or `--index-url <mirror-url>`.

Run the offline unit tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

Expected: `Ran 292 tests ... OK (skipped=2)`. The tests block network access and use synthetic data only. `skipped=2` is expected. These are the two groups of tests (7 in total) that run the scroll scripts and the DOM structure probe in a local headless browser; unittest reports each group as a single skip. They run only when `EDE_TEST_BROWSER_CHANNEL` is set; leave it unset on the corporate laptop.

## 3. Configure

```powershell
Copy-Item .env.example .env
notepad .env
```

Set the one required value:

```
EDE_DASHBOARD_URL=<exact EDE dashboard URL copied from the Edge address bar>
```

Optional values:

- `PLAYWRIGHT_BROWSER_CHANNEL=chrome`: use Chrome instead of Edge.
- `SISENSE_EMAIL=...`: needed only if Sisense shows its own username/password form. It is not used with corporate SSO.
- `SISENSE_SSO_WAIT_SECONDS=600`: allows more time to complete MFA.

Keep `SISENSE_HEADLESS=false`, because SSO/MFA needs a visible browser. Never put a password, token, or cookie in `.env`.

### Upgrading an existing `.env` (Phase 2A)

An existing `.env` from Phase 1–2 keeps working unchanged. Phase 2A added 13 optional variables, and no variable was renamed or removed. Every new one has a built-in default, so nothing has to be added. To see or tune the values, append this block to the end of your existing `.env`:

```
# --- Phase 2A (all optional; values shown are the defaults) ---
EDE_INITIAL_OBSERVATION_MS=10000
EDE_SCROLL_MIN_WAIT_MS=3000
EDE_FINAL_OBSERVATION_MS=5000
EDE_INTERACTIVE_TIMEOUT_SECONDS=600
EDE_WIDGET_SCROLL_ENABLED=true
EDE_HSCROLL_MAX_STEPS=20
EDE_HSCROLL_STEP_PIXELS=400
EDE_HSCROLL_MIN_WAIT_MS=2000
EDE_WIDGET_VSCROLL_MAX_STEPS=10
EDE_WIDGET_MAX_SCROLL_CONTAINERS=4
EDE_WIDGET_SCROLL_MAX_SECONDS=240
EDE_EXPECTED_PLAN_YEAR=
EDE_EXPECTED_PERMISSION_STATUS=ACTIVE
```

Recommended: set `EDE_EXPECTED_PLAN_YEAR` to the plan year the report should cover (for example `2026`). The business filter review then flags a different year. Blank means years are reported without comparing. Existing values such as `EDE_SCROLL_QUIET_MS=2500` keep their meaning, and are now actually enforced.

## 4. Authenticate and check the connection

```powershell
.\.venv\Scripts\python.exe -m ede check-connection
```

An Edge window opens. Complete corporate sign-in and MFA in that window. The browser session is then saved under `runtime\auth\` for reuse. That file is private, git-ignored, and must never be copied or shared.

### Password prompt (only when Sisense shows its own login form)

The terminal shows:

```
Sisense password (paste or type, then press Enter):
```

Type or paste the password, then press Enter. Nothing is echoed. The prompt submits only when you press Enter on a non-empty entry. An empty Enter, including a line break at the start of a paste, shows `Password cannot be empty. Please try again.` and keeps waiting. Any keys pressed before the prompt appeared are discarded. Ctrl+C cancels the run cleanly (exit code 130). After five empty entries the run stops.

Manual validation (do this once on the corporate laptop in the PyCharm Terminal tab, with a deliberately wrong password so no real credential is used):

1. Copy a test string such as `wrong-Password 1` to the clipboard.
2. Run `.\.venv\Scripts\python.exe -m ede check-connection` and wait for the password prompt.
3. Press Enter once without typing: the empty-password message must appear and the prompt must wait again.
4. Press Ctrl+V: nothing appears, and the prompt must still be waiting (not submitted).
5. Press Enter: the browser fills the form and Sisense rejects the password (the run then stops with `EDE dashboard did not load after login`). Nothing pasted may appear in the terminal afterwards. If your account locks after few failed attempts, use the real password instead; it is equally never shown or stored.
6. Run it again and press Ctrl+C at the prompt: `Cancelled by the operator (Ctrl+C).` and the browser closes.

If step 4 shows `Ctrl+V reached the prompt as a key instead of a paste`, paste with right-click or Shift+Insert, or enable Ctrl+V paste in the terminal settings. If the run stops with `Hidden password input is not available in this console`, use the PyCharm Terminal tab, PowerShell, or Windows Terminal (for a PyCharm Run configuration, enable **Emulate terminal in output console**). The password is never read with visible input.

Expected output:

```
Connection check
  Session reused from saved state: False
  Dashboard id loaded: <24-character id>
  Dashboard JAQL requests observed: <n>
  JAQL endpoints observed: ['/api/datasources/<datasource>/jaql']
  Successful dashboard JAQL observed: True
  Request metadata header names: [...]
  CSRF header matches session cookie: True
  Result: PASS
```

## 5. Run discovery

First update to the Phase 3A.1 code from the approved repository (`git pull`). Dependencies and `.env` variables are unchanged, so no reinstall or configuration change is needed.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .      # expect: Ran 292 tests ... OK (skipped=2)
.\.venv\Scripts\python.exe -m ede discover
```

The tool waits through each phase in a bounded way:
1. It observes the dashboard for at least 10 seconds (`EDE_INITIAL_OBSERVATION_MS`).
2. It reads the dashboard definition and scrolls each target widget into view if it can find it.
3. It scrolls the dashboard's scroll container step by step, dwelling at least 3 seconds per step (`EDE_SCROLL_MIN_WAIT_MS`).
4. It sweeps inside the Breakdown pivot widget. It scrolls each nested horizontal container left to right in steps (`EDE_HSCROLL_STEP_PIXELS`, at most 80% of the visible width), then each nested vertical container top to bottom, dwelling at least 2 seconds per step (`EDE_HSCROLL_MIN_WAIT_MS`). The left and right ends and the top and bottom ends are detected separately. The whole sweep is bounded by `EDE_WIDGET_SCROLL_MAX_SECONDS` (240).
5. It does a final 5-second observation (`EDE_FINAL_OBSERVATION_MS`), then writes the reports and closes the browser.

Network recording stays active through all of these steps. A run normally takes 1–3 minutes; a run that finishes in about one second indicates a problem. Leave the browser alone while it runs, and **do not change dashboard filters**.

If the Breakdown widget is still not observed, run the interactive mode:

```powershell
.\.venv\Scripts\python.exe -m ede discover --interactive --max-scroll-steps 25
```

When the prompt appears, scroll the dashboard in the browser until the Breakdown table shows data, then press Enter in PowerShell. Network events keep being recorded while the prompt waits, up to `EDE_INTERACTIVE_TIMEOUT_SECONDS` (default 600).

Optional: set `EDE_EXPECTED_PLAN_YEAR=<year>` in `.env` to have the report flag filters whose plan year differs. This only adds review flags; filters are never changed.

Options:

| Option | Use |
|---|---|
| `--interactive` | After automatic scrolling, keeps observing while you scroll manually; press Enter in PowerShell to finish (bounded by `EDE_INTERACTIVE_TIMEOUT_SECONDS`) |
| `--max-scroll-steps 25` | The dashboard is long and a target widget was not reached |
| `--save-aggregate-response` | Also saves the aggregate Breakdown counts to `runtime\private\` (internal data; do not share) |

Exit codes: `0` complete or partial, `1` blocked or error, `2` configuration missing, `3` command pending (`extract`, `reconcile-csv`, `snapshot`, and `reports` only), `130` cancelled with Ctrl+C. The weekly command is `python -m ede run` in the next section.

## Final command sequence (Phase 3A.1)

```powershell
cd <path-to>\ede_weekly_reporting_automation
git pull                                                            # organization-approved repository only
.\.venv\Scripts\python.exe -m unittest discover -s tests -t .      # Ran 292 tests ... OK (skipped=2)
.\.venv\Scripts\python.exe -m ede check-connection                  # Result: PASS
.\.venv\Scripts\python.exe -m ede discover                          # 1-3 minutes; do not touch filters
# Only if needed:
.\.venv\Scripts\python.exe -m ede discover --interactive --max-scroll-steps 25
```

Send back the console summary, or `reports\discovery\ede_widget_discovery.html`. Never send anything from `runtime\`. For Phase 3A, the lines to review are `Response schema:`, `Schema profile ...:`, `Extraction:`, `Approval fingerprint:` and `Plan-year filters:`.

## Weekly report

Install once if this checkout does not yet have the Excel library:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Approval, once per definition

1. Run discovery (section 5) and open `reports\discovery\ede_widget_discovery.html`.
2. In the Breakdown section, copy the definition fingerprint and the widget id.
3. Create `runtime\verified\pivot2_extraction_approval.json` (this directory is git-ignored):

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

4. Set `business_scope_approved` to `true` only after the business confirms the observed scope. The live query has used Enrollment Status and Enrollee Status values Enrolled and Pending, and Partner Permission Status with a nested exclusion. The reports are not labeled completed-only or active-only even after this flag is set.
5. In `.env`, set the plan year. For the current delivery:

```
EDE_REPORT_PLAN_YEARS=2027
```

Use `EDE_REPORT_PLAN_YEARS=2027,2026` when both years should be extracted in one run. The first year is extracted first. Years are never added together.

### Run

```powershell
.\.venv\Scripts\python.exe -m ede run
```

This logs in with the saved session (or prompts for the Sisense password), observes the dashboard, checks the approved query, and writes the reports. It does not send its own query and it does not read EDE Details.

If the dashboard is not already on the requested plan year, the terminal says so. In the browser, set Benefit Effective Year to that year for this session only. Do not save the shared dashboard. When the Breakdown has refreshed, press Enter in the terminal.

Optional CSV control (not the data source). A mismatch still writes the reports and then exits 1:

```powershell
.\.venv\Scripts\python.exe -m ede run --reconcile-csv 2027=exports\PY2027.csv
```

### Outputs

Under `reports\weekly\<timestamp>\`, which is git-ignored and must stay on the corporate laptop:

| File | Contents |
|---|---|
| `weekly_enrollment_dashboard.html` | Internal dashboard: KPIs, filters, platform chart, partner-by-issuer heatmap, searchable table, validation, Georgia Access Direct status |
| `weekly_enrollment_report.xlsx` | Executive Summary, Issuer x Origination Platform, Platform x Issuer, Source Data, Validation Summary |
| `issuers\<issuer>.html` and `.xlsx` | That issuer only. No other issuer's names or counts |
| `source_data.json` | The same dataset the reports use |

Snapshots are written once under `runtime\private\snapshots\PY<year>\` and are never overwritten. The console names the previous snapshot when one exists. Georgia Access Direct is printed as `NOT_VERIFIED`. It is not zero and it is not a subtraction from another total.

Exit codes: `0` reports written, `1` extraction or CSV control failed, `2` configuration missing, `130` Ctrl+C. `python -m ede extract` is still pending and is not the weekly command.

## 6. Expected outputs

| Path | Contents | Share for review? |
|---|---|---|
| Console summary | Status, widget ids, endpoint, datasource, dimensions, measures, filters, response structure, network diagnostics, JAQL attribution, dashboard-definition metadata, pivot2 WebSocket transport, business filter review, blockers | **Yes** |
| `reports\discovery\ede_widget_discovery.html` | Same content as the console summary, formatted for reading | **Yes** |
| `reports\discovery\ede_widget_discovery.json` | Same content, machine-readable | **Yes** |
| `runtime\verified\breakdown_widget.json` | The observed Breakdown request, marked `OBSERVED_PENDING_USER_REVIEW` | No (keep local) |
| `runtime\private\breakdown_aggregate_response.json` | Aggregate counts (only with `--save-aggregate-response`) | No |
| `runtime\auth\sisense_state.json` | Browser session | **Never** |
| `runtime\logs\ede_YYYYMMDD.log` | Run log, with secrets redacted | Only if asked |

Report status values:

- `DISCOVERY_COMPLETE_PENDING_REVIEW`: both widgets were found, and the Breakdown definition and response structure were captured.
- `DISCOVERY_PARTIAL`: the Breakdown was captured but something is still pending: EDE Details was not observed, or the Breakdown query was captured on the pivot2 WebSocket (`BREAKDOWN_TRANSPORT_PIVOT2_WEBSOCKET`), in which case nothing is saved under `runtime\verified\` yet.
- `DISCOVERY_BLOCKED`: a required item is missing. The report names the exact blocker, and nothing is saved under `runtime\verified\`.

The network diagnostics show URL patterns (ids and tokens replaced, query strings dropped), methods, statuses, counts, and websocket frame counts and categories (packet type, namespace, event kind, hashed query id). They never include headers, cookies, request or response bodies, or frame contents.

What the reports never contain: response values from EDE Details, identifier filter values (household, application, enrollment, member and similar, shown only as counts), cookies, tokens, or header values.

**Next step:** send the console summary or the HTML report for review. Do not set `EDE_BREAKDOWN_APPROVED_FINGERPRINT` until the definition has been reviewed.

## 7. Troubleshooting

### Setup and sign-in

| Symptom | Action |
|---|---|
| `STOP: Missing verified information: EDE_DASHBOARD_URL` | Set it in `.env` (step 3). |
| `EDE_DASHBOARD_URL must be an https URL on gahixreports.getinsured.com` | Copy the URL from the address bar exactly, not a link from email or a bookmark that redirects. |
| `EDE_DASHBOARD_ID ... does not match` | Clear `EDE_DASHBOARD_ID` or correct it. |
| `CONFIGURED_BROWSER_NOT_AVAILABLE` | Edge (or Chrome) is not installed in the standard location. Set `PLAYWRIGHT_BROWSER_CHANNEL` to an installed browser. Do not run `playwright install`. |
| pip SSL, proxy, or 403 errors | Use the IT-provided proxy or package mirror (step 2). |
| `Single sign-on page detected while SISENSE_HEADLESS=true` | Set `SISENSE_HEADLESS=false`. |
| `Sign-in was not completed within N sec` | Increase `SISENSE_SSO_WAIT_SECONDS` and complete MFA in the opened window. |
| Corporate sign-in says the device or browser is not compliant / access blocked | Playwright starts a clean browser profile, which conditional-access policy may reject. Stop and report this exact message as a blocker; do not work around the policy. |
| `SISENSE_LOGIN_EMAIL_SELECTOR` or `SISENSE_EMAIL` requested | Sisense showed its own login form instead of SSO. Set `SISENSE_EMAIL`; the password is prompted in PowerShell and never stored. |
| `Neither the EDE dashboard nor a sign-in page was detected` | Confirm that the URL opens in a normal browser and that your account can see the dashboard. Increase `SLOW_TIMEOUT` / `VERY_SLOW_TIMEOUT` on a slow network. |
| Password prompt submits immediately or pasted text appears in the terminal afterwards | Fixed in Phase 3A.2. Confirm the prompt reads `Sisense password (paste or type, then press Enter):`; if it shows the old `Sisense password:` text, update the code. |
| `Hidden password input is not available in this console` | The console cannot hide input (for example a PyCharm Run window). Use the PyCharm Terminal tab, PowerShell, or Windows Terminal, or enable **Emulate terminal in output console**. |
| `Terminal input is already in use` | Another prompt still owns the terminal (for example an unanswered interactive Enter prompt). Rerun the command. |
| Saved session expired | The tool discards it and asks you to sign in again. To force a fresh sign-in: `Remove-Item -Recurse -Force runtime\auth` |
| `check-connection` shows `CSRF header matches session cookie: False` | Discovery can still run. Note it in the review; it matters later for extraction. |

### Observation checks (Phase 2A)

The console line `Breakdown widget scrolling ... horizontal effect X` answers whether scrolling right inside the pivot loads new data:

| Horizontal effect | Meaning |
|---|---|
| `TRIGGERED_JAQL` | Scrolling right issued additional JAQL requests (the pivot loads columns on demand). The report lists every Breakdown definition seen; send it for review. |
| `TRIGGERED_OTHER_REQUESTS` / `TRIGGERED_WEBSOCKET_QUERY_FRAMES` | Scrolling right caused non-JAQL traffic; the network diagnostics show the URL patterns or websocket path. Report it; the allow-list is not expanded automatically. |
| `WEBSOCKET_FRAMES_ONLY` | Only websocket frames were sent, without mentioning the widget (often keep-alives). Treat as no new data unless other evidence appears. Since Phase 2B, the `Frame categories` line under the WebSocket shows whether they were `engineio_ping`/`engineio_pong` or `pivot_query`. |
| `NO_NEW_REQUESTS` | Scrolling right only rendered data that was already loaded. |
| `CONTAINER_DID_NOT_MOVE` / `NO_SCROLLABLE_CONTAINER` | The pivot was not horizontally scrollable this way. Use `--interactive` and scroll right manually; the interactive window still records requests. |

| Symptom in the console summary | Meaning / action |
|---|---|
| `Breakdown widget scrolling: not performed (TARGET_WIDGET_ELEMENT_NOT_FOUND)` | The widget element was found neither by id nor by its exact title. Use `--interactive`. The page-level scroll containers listed show what was found. |
| `... candidate element(s) rejected because they contain EDE Details` | A candidate element for the Breakdown also contained the EDE Details widget, so it was skipped to protect consumer data. This is expected behavior. If the Breakdown was not swept as a result, use `--interactive` and scroll the pivot manually. |
| `TIME_LIMIT` in a widget sweep | The 240-second widget-scroll bound was reached. Raise `EDE_WIDGET_SCROLL_MAX_SECONDS` or lower `EDE_HSCROLL_MIN_WAIT_MS`. |
| Discovery takes much longer than 3 minutes | Lower `EDE_WIDGET_MAX_SCROLL_CONTAINERS` to `2`, or set `EDE_WIDGET_SCROLL_ENABLED=false` temporarily to isolate the page-level scroll. |
| `Scrolling: ... in 0.x sec` | Waits are not taking effect. Confirm the current code is installed (292 tests). |
| `events ignored after stop` greater than 0 | Requests were still arriving when observation ended. Raise `EDE_FINAL_OBSERVATION_MS` (e.g. 15000). |
| `JAQL started/finished` very different | Queries were still running. Raise `EDE_SCROLL_MAX_WAIT_MS` / `EDE_FINAL_OBSERVATION_MS`. |
| `scroll_mode mouse_wheel` | The dashboard scroll container could not be scrolled directly; use `--interactive`. |
| `JAQL attribution` shows `payload_has_no_widget_field` or `widget_field_not_recognized` | Requests were captured but could not be tied to a widget; report the listed payload keys. |
| `PERMISSION_STATUS_INCLUDES_NON_ACTIVE` / `PERMISSION_FILTER_TURNED_OFF` / `PLAN_YEAR_MISMATCH` | Business filter review flags. Report them; they do not block discovery and nothing was changed. |

### Pivot2 transport (Phase 2B)

The console section `Pivot2 WebSocket transport: <status>` reports the Breakdown widget's own pivot2 query:

| Status | Meaning / action |
|---|---|
| `PIVOT2_WEBSOCKET_QUERY_CONFIRMED` | The Breakdown's pivot query was observed and matched to the widget. The report status is `DISCOVERY_PARTIAL` with the non-critical blocker `BREAKDOWN_TRANSPORT_PIVOT2_WEBSOCKET`. This is the expected result. Send the console summary or HTML report for review: it shows the query's dimensions, measures, filters, identifier usage, and response message structure (no values). |
| `PIVOT2_WEBSOCKET_QUERY_PROBABLE` | A pivot query shares fields with the Breakdown but differs from its definition (for example a different aggregation). `BREAKDOWN_WIDGET_NOT_OBSERVED` remains. Send the summary; do not change filters. |
| `PIVOT2_QUERIES_NOT_ATTRIBUTED` | Pivot queries were seen, but none match the Breakdown definition. Send the summary. |
| `PIVOT2_QUERY_NOT_OBSERVED` | No pivot query was seen. Check that the `/gateway/` WebSocket line shows `namespaces={'/pivot2': ...}`. If the Breakdown showed data but no query was seen, the dashboard may have served cached results; rerun once in a new PowerShell window. Do not clear `runtime\auth` for this. |

Below the query, `Response attribution: <state>` reports whether the query's own response was matched (Phase 2C):

| Response state | Meaning / action |
|---|---|
| `RESPONSE_ATTRIBUTED_COMPLETE` | The response was matched by its correlation id and finished. The report shows its message order and type structure (no values). Send the summary for review. |
| `RESPONSE_ATTRIBUTED_INCOMPLETE` | Matched, but no `finish` message arrived before observation ended. Rerun with `EDE_FINAL_OBSERVATION_MS=15000`. |
| `RESPONSE_ATTRIBUTED_ERROR` | Sisense returned an error message for the query. Send the summary. |
| `RESPONSE_NOT_OBSERVED` | No response with the query's id was seen. Send the `Namespace /pivot2` line and the `Response chains` line. |
| `RESPONSE_NOT_CORRELATABLE_QUERY_HAS_NO_ID` / `RESPONSE_AMBIGUOUS_*` | Responses cannot be tied safely to the query; nothing is assumed. Send the summary. |

`Namespace /pivot2: {...}` counts messages per Socket.IO namespace. After Phase 2C, `received:event:other` should be absent or small on `/pivot2`; the pivot responses appear as `received:pivot_headers`, `received:pivot_data`, `received:pivot_finish`, and so on. `Plan years in ...` lists the year filter members per source; `EDE_EXPECTED_PLAN_YEAR` stays unset until the business scope is confirmed.

`Pivot DOM structure before_widget_scroll / after_horizontal_scroll` lines show element counts and row/column index ranges inside the Breakdown pivot (no cell text). When the column index range moves after scrolling, the pivot renders columns on demand (virtualization). Send these lines with the summary.

In `Frame categories`, `security_handshake` counts the Socket.IO CSRF/authentication messages (their contents are never parsed or recorded) and `event:other` counts events outside the fixed label list. Reports refuse to be written if a WebSocket label is not on that list or a count is not a non-negative integer (`SensitiveOutputError`); report that message if it appears.

`WebSocket frames after stop` counts keep-alive frames that arrived after observation ended. Unlike `events ignored after stop`, a non-zero value here is normal.

### Response schema and extraction readiness (Phase 3A)

Phase 3A adds three lines under the Breakdown query. None of them contains partner names, issuer names or counts.

| Line | Meaning / action |
|---|---|
| `Response schema: SCHEMA_MATCHES_SUPPORTED_LAYOUT` | The live response matches the layout the parser supports: one partner level and one issuer level. Every row has exactly one position per issuer. Cells are canonical integer strings, integers or empty, the row counts match, and the response is complete. Send the summary; the schema still needs review before approval. |
| `rejected-cell-formats={...}` (on the `Response schema` line) | Count of cells per rejected format, for example `string_formatted_integer` (`"27,563"`), `string_integral_decimal` (`"12.0"`) or `string_surrounding_whitespace`. Values are never shown. Send the line; a format is supported only after it is verified and approved. |
| `truncation-check=ROW_COUNTS_COMPARED` and `LIMIT_REACHED_NOT_REPORTED` | `dataFinish` and `totalRows` both reported row counts and they matched. Sisense did not send `limitReached`, so its absence is reported, not read as false. |
| `Response schema: SCHEMA_UNSUPPORTED issues=[...]` | The live layout differs from the published client contract. Typical issue codes are `NESTED_COLUMN_HEADERS`, `UNSUPPORTED_CELL_KINDS`, `ROW_COUNT_MISMATCH` and `RESPONSE_TRUNCATED_LIMIT_REACHED`. Nothing is extracted. Send the summary and the `Schema profile` lines. |
| `Schema profile <type>: {...}` | Counts only: nodes, labels present, indexes, the shortest and longest row, chunk forms, cell kinds (`integer`, `null`, `string`, ...) and cell formats (`string_ascii_unsigned_integer`, ...). `row-totals-source=False` and `column-totals-source=False` (the live result) mean Sisense sent no totals, so every total is a `CALCULATED_CELL_SUM`. |
| `Extraction: DISABLED_PENDING_APPROVAL (eligible for approval: True/False)` | Extraction is off in this version. `True` means the query is confirmed by widget id, the response is complete, and the schema is supported. |
| `Approval fingerprint: sha256:...` | This value goes in the approval record after review. It changes if any filter, field or layout option changes. Plan-year members are the only exception, because the year is checked separately. |
| `Plan-year filters: [...]` | The year the dashboard query selected (currently `2025`). |

Do not create `runtime\verified\pivot2_extraction_approval.json` until the review is complete; the README shows its format. `python -m ede extract` still exits with code 3 (`PENDING`).

### Discovery blockers

| Blocker code | Action |
|---|---|
| `NO_DASHBOARD_QUERY_TRAFFIC` | The dashboard made no JAQL requests. Confirm that it renders data in the opened window. If the report lists `websocket_paths` or `unrecognized_query_endpoints`, report them; the dashboard may use a different query channel. |
| `BREAKDOWN_TRANSPORT_PIVOT2_WEBSOCKET` (non-critical) | The Breakdown query was captured on the pivot2 WebSocket. Nothing was saved and no response values were read. Send the report for review; an extraction method is chosen only after that review. |
| `BREAKDOWN_WIDGET_NOT_OBSERVED` | Check the `Pivot2 WebSocket transport` status above first. Otherwise rerun with `--interactive --max-scroll-steps 25` and scroll until the Breakdown shows data. Then send the console summary. Its blocker details list the widget's type from the dashboard definition (for example `pivot2`) and the JAQL attribution counts. Its network diagnostics list any `EXCLUDED-BY-ALLOWLIST` POST patterns and websocket paths with `sent-frames-mentioning-targets`. These show whether the widget uses another query channel. Do not change filters, and do not expand the endpoint allow-list. |
| `BREAKDOWN_NOT_SUCCESSFUL` | The widget request failed (see `http_statuses`). A 403 means the account lacks access to that datasource. |
| `MULTIPLE_BREAKDOWN_DEFINITIONS` | Rerun without touching filters. If it persists, the widget may issue separate data and total queries; report both definitions for review. |
| `DUPLICATE_TARGET_TITLE` | Two widgets share the target title. Report the widget ids listed. |
| `WRONG_DASHBOARD` | The URL points to a different dashboard. Recopy `EDE_DASHBOARD_URL`. |
| `BREAKDOWN_HAS_IDENTIFIER_DIMENSION` / `BREAKDOWN_PAYLOAD_CONTAINS_IDENTIFIER_VALUES` | The Breakdown widget is consumer-level or filters identifier values. Nothing was read or saved. Stop and report. |
| `BREAKDOWN_RESPONSE_UNPARSEABLE` / `..._UNAVAILABLE` | Usually the session expired mid-run. Rerun discovery. |
| `EDE_DETAILS_NOT_OBSERVED` (partial) | The Breakdown is still usable. Rerun with `--interactive` to capture the EDE Details definition, if needed. |

For structured logs, set `EDE_LOG_FORMAT=json`. Logs are written to `runtime\logs\`.
