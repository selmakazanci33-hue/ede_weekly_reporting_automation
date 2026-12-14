# Georgia Access — EDE Partner–Issuer Weekly Reporting Automation

This project extracts the weekly **"Breakdown of Enrollments by EDE and Issuer"** aggregate from the Sisense EDE dashboard. Sisense is the source of truth. The project reuses the Sisense integration that was proven in `oe_trend_pipeline`; the code was copied and adapted here, and the OE project itself is unchanged.

## Current status

| Phase | Status |
|---|---|
| 1. Setup and Sisense integration | Built and unit-tested on the Mac with mocks. **Not yet run against live Sisense.** |
| 2. Discovery command | Built and run live on the corporate laptop: sign-in, session reuse, endpoint observation and EDE Details identification worked, but the Breakdown widget was not captured. The Phase 2A rerun scrolled correctly but still did not capture the Breakdown; **Phase 2B (below) needs a live rerun.** |
| 3. Breakdown parser | **Pending.** It is written only after the live discovery output has been reviewed. |
| 4–7. Validation, snapshots, reports, automation | **Pending.** The CLI commands exist but exit with code 3 (`PENDING`). |

Nothing in this repository has been tested against live Sisense yet. No widget definitions, endpoints, datasources, formulas, or filters are assumed. Discovery records them from the dashboard's own requests.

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

## Security rules built into the code

- **No stored credentials.** The password is prompted with `getpass` and never stored. The browser session lives under `runtime/auth/` with owner-only permissions on macOS and is git-ignored. Never copy it between machines or users.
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
| Phase 2B: pivot2 WebSocket frame classification, attribution, filter inheritance, DOM structure probe (synthetic frames; probe in local headless Chrome) | Tested (166 test methods total, including the Phase 2B.1 end-to-end artifact tests and cross-platform path tests) | **Pending live rerun** |
| Python 3.13 and 3.14 test runs | Tested: 159 run + 2 skipped groups by default; 166 with `EDE_TEST_BROWSER_CHANNEL=chrome` | 81 passed on the corporate laptop before Phase 2A |
| Real SSO/MFA login, session reuse, Edge launch, actual dashboard traffic | Not testable on the Mac | **Pending** |

Live extraction has not been run. It will not be reported as successful until it has been executed and validated on the corporate laptop.

## Layout

```
ede/
  cli.py, config.py, logging_setup.py, sanitize.py, files.py
  sisense/    auth, browser, observer, endpoints, request_metadata, client, retry, fingerprint, validation, models
  discovery/  runner, check_connection, evaluate, structure, response_shape, scroll, payload_store, report
tests/        offline unit tests (outbound network blocked), synthetic fixtures
```
