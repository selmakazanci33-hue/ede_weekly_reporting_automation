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

Expected: `Ran 81 tests ... OK`. The tests block network access and use synthetic data only.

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

## 4. Authenticate and check the connection

```powershell
.\.venv\Scripts\python.exe -m ede check-connection
```

An Edge window opens. Complete corporate sign-in and MFA in that window. The browser session is then saved under `runtime\auth\` for reuse. That file is private, git-ignored, and must never be copied or shared.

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

```powershell
.\.venv\Scripts\python.exe -m ede discover
```

The tool loads the dashboard and scrolls in steps until both target widgets have issued their queries. It then writes the reports and closes the browser. Leave the browser alone while it runs, and **do not change dashboard filters**.

Options:

| Option | Use |
|---|---|
| `--interactive` | Pauses after automatic scrolling so you can scroll manually; press Enter in PowerShell to finish |
| `--max-scroll-steps 25` | The dashboard is long and a target widget was not reached |
| `--save-aggregate-response` | Also saves the aggregate Breakdown counts to `runtime\private\` (internal data; do not share) |

Exit codes: `0` complete or partial, `1` blocked or error, `2` configuration missing, `3` command pending (not yet implemented).

## 6. Expected outputs

| Path | Contents | Share for review? |
|---|---|---|
| Console summary | Status, widget ids, endpoint, datasource, dimensions, measures, filters, response structure, blockers | **Yes** |
| `reports\discovery\ede_widget_discovery.html` | Same content as the console summary, formatted for reading | **Yes** |
| `reports\discovery\ede_widget_discovery.json` | Same content, machine-readable | **Yes** |
| `runtime\verified\breakdown_widget.json` | The observed Breakdown request, marked `OBSERVED_PENDING_USER_REVIEW` | No (keep local) |
| `runtime\private\breakdown_aggregate_response.json` | Aggregate counts (only with `--save-aggregate-response`) | No |
| `runtime\auth\sisense_state.json` | Browser session | **Never** |
| `runtime\logs\ede_YYYYMMDD.log` | Run log, with secrets redacted | Only if asked |

Report status values:

- `DISCOVERY_COMPLETE_PENDING_REVIEW`: both widgets were found, and the Breakdown definition and response structure were captured.
- `DISCOVERY_PARTIAL`: the Breakdown was captured, but EDE Details was not observed.
- `DISCOVERY_BLOCKED`: a required item is missing. The report names the exact blocker, and nothing is saved under `runtime\verified\`.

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
| Saved session expired | The tool discards it and asks you to sign in again. To force a fresh sign-in: `Remove-Item -Recurse -Force runtime\auth` |
| `check-connection` shows `CSRF header matches session cookie: False` | Discovery can still run. Note it in the review; it matters later for extraction. |

### Discovery blockers

| Blocker code | Action |
|---|---|
| `NO_DASHBOARD_QUERY_TRAFFIC` | The dashboard made no JAQL requests. Confirm that it renders data in the opened window. If the report lists `websocket_paths` or `unrecognized_query_endpoints`, report them; the dashboard may use a different query channel. |
| `BREAKDOWN_WIDGET_NOT_OBSERVED` | Rerun with `--interactive` or `--max-scroll-steps 25` and scroll to the widget. If the report says the widget is in the dashboard definition but issued no JAQL request, or lists pivot/websocket paths, stop and report. |
| `BREAKDOWN_NOT_SUCCESSFUL` | The widget request failed (see `http_statuses`). A 403 means the account lacks access to that datasource. |
| `MULTIPLE_BREAKDOWN_DEFINITIONS` | Rerun without touching filters. If it persists, the widget may issue separate data and total queries; report both definitions for review. |
| `DUPLICATE_TARGET_TITLE` | Two widgets share the target title. Report the widget ids listed. |
| `WRONG_DASHBOARD` | The URL points to a different dashboard. Recopy `EDE_DASHBOARD_URL`. |
| `BREAKDOWN_HAS_IDENTIFIER_DIMENSION` / `BREAKDOWN_PAYLOAD_CONTAINS_IDENTIFIER_VALUES` | The Breakdown widget is consumer-level or filters identifier values. Nothing was read or saved. Stop and report. |
| `BREAKDOWN_RESPONSE_UNPARSEABLE` / `..._UNAVAILABLE` | Usually the session expired mid-run. Rerun discovery. |
| `EDE_DETAILS_NOT_OBSERVED` (partial) | The Breakdown is still usable. Rerun with `--interactive` to capture the EDE Details definition, if needed. |

For structured logs, set `EDE_LOG_FORMAT=json`. Logs are written to `runtime\logs\`.
