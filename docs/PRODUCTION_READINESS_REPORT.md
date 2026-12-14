# Production Readiness Report

Status: **not yet declared production-ready.** The evidence below is verified. Section 4 lists what is unverified or still open.

Measured 2026-12-04/05 on one machine: macOS 27.2.1, arm64, 10 CPUs, Python 3.12.13. The API ran as uvicorn with 4 workers, plus 1 RQ worker and local Postgres 16 and Redis 7. Data used local encrypted storage.

## 1. Verified: quality gates

| Gate | Result |
|---|---|
| Backend tests (pytest, real Postgres + Redis) | **200 passed, 0 failed** |
| Engine + security + connector coverage (`app/engine`, `app/security`, `app/connectors`) | **91%** (CI gate: 80%) |
| ruff / mypy (backend) | clean / clean (78 files) |
| Frontend unit tests (Vitest) | **25 passed** |
| Frontend `tsc --noEmit`, ESLint, production build | clean |
| E2E 16-step journey (Chromium vs. dev stack) | passed |
| E2E two-factor sign-in (`mfa.spec.ts`), sales / inventory / finance intelligence (`intelligence`, `inventory`, `finance` specs), AI analyst UI (`analyst.spec.ts`; answer rendering uses mocked API responses), forecasting (in `intelligence.spec.ts`), data connections (`connections.spec.ts`, against a local mock REST API), approved actions (`actions.spec.ts`, incl. CSV export) vs. dev stack | passed |
| E2E 16-step journey (Chromium vs. **docker compose production image**) | passed (15.0 s) on the final image; 0 worker errors |
| `docker compose up --wait` (all services healthy, incl. worker/beat healthchecks) | exit 0 |
| Email delivery in compose (Mailpit) | verification + invitation emails delivered |
| Container log scan for passwords / session cookies / tokens | no matches |

**Defects found and fixed during verification:**

1. **Read-after-write race across API workers.**
   - Symptom: 37 of 40 register→`/me` sequences returned 401 with 4 uvicorn workers.
   - Cause: FastAPI's request-scoped `yield` dependency committed *after* sending the response.
   - Fix: `get_db` is now `scope="function"` everywhere. Result: 0 of 200 failures.
   - Regression guard: `test_every_db_dependency_commits_before_response`.
   - This was invisible to TestClient and to the single-worker E2E run.
2. **Version-number collision on concurrent appends to one dataset** (it caused a UniqueViolation).
   - Fixed by locking the dataset row while a version number is allocated.
   - Ingestion of each dataset is serialised with a Postgres advisory lock.
   - Test: `test_concurrent_uploads_and_appends`.
3. **DuckDB thread pool did not survive RQ's fork.** Ingestion hung at 5%. Fixed by closing the connection before the fork and resetting it in the child after the fork.
4. **Jobs orphaned by a dead worker** stayed "processing" forever. A reaper in `beat` now marks them failed (with a test).
5. **Docker build:** the DuckDB home directory was missing at build time. Fixed; the image now builds and runs.
6. **PDF/PPTX/PNG export crashed for charts with a target line.** The editor stores the target as a number; the renderer expected a dict. The renderer now accepts both. Test: `test_export_renders_editor_target_lines`.
7. **False capability claims in the UI.** The upload page said files are "scanned" and the landing page said "malware scanning" and "tamper-evident" even with no scanner configured. The upload text now follows the server's `malware_scan` capability, the landing copy says "optional malware scanning" and "append-only", and the Team page no longer mentions billing (there is none). Test: `test_org_reports_capabilities_honestly`.
8. **Static serving:** a missing hashed asset (a stale bundle after a deploy) returned `index.html` with 200; it is now a 404, so the SPA's "new version, reload" handler triggers. The path-containment check now uses `is_relative_to` instead of a string prefix. Test: `test_spa_serving_assets_and_traversal`.
9. **`docker compose up --wait` failed** (exit 1) because worker and beat had no healthchecks, which would have broken the CI e2e job. Added `python -m app.cli healthcheck worker|beat` (RQ registration / beat heartbeat). Test: `test_container_healthchecks`.
10. **`/metrics` was protected only by a code comment.** It now requires a `METRICS_TOKEN` bearer token when one is set, and returns 404 in production without one. Test: `test_metrics_endpoint_is_protected`.

## 2. Verified: performance (NFR-PERF)

Sample data was synthetic sales data from `backend/scripts/make_sample_data.py`.

- Server numbers come from `backend/scripts/benchmark.py`, measured over HTTP.
- Browser numbers come from `web/e2e/perf.spec.ts`: Chromium against the production SPA build served by the API.
- "Uncached" means the server reported `cached:false` on every request; the benchmark checks this flag. The OS page cache was warm.

| Target | Measured | Verdict |
|---|---|---|
| NFR-PERF-01: ≤50k rows ready in ≤3 s P95 | CSV 50k: P95 **1.59 s** (n=20); XLSX 50k: P95 **2.37 s** (n=20). Upload + ingest end-to-end. | Met on this machine |
| NFR-PERF-01: 1M rows / 100 MB ≤20 s P95 | 1M-row 101 MB CSV: P95 **6.48 s** (n=10) | Met on this machine |
| NFR-PERF-02: dashboard TTI ≤2 s P95 (≤12 widgets) | 12 widgets, 250k rows: P95 **631 ms** (n=20, server cache warm); first open uncached 606 ms. At 1M rows: P95 560 ms; first open 644 ms. | Met (localhost: no network latency included) |
| NFR-PERF-03: filter re-query + re-render ≤300 ms P95 at 250k rows | P95 **187 ms** (n=9; 3 samples answered from the client cache, excluded). At 1M rows: P95 288 ms. | Met on this machine |

**Other measurements:**

- Single widget query, uncached, P95: 12.5 ms at 50k rows, 19.3 ms at 250k, 34.4 ms at 1M.
- Cached widget query: about 4 ms.
- 8 concurrent users each opening a 12-widget dashboard, uncached, P95: 183 ms at 50k rows, 325 ms at 250k, 843 ms at 1M.

## 3. Verified: security

These are covered by automated tests:

- tenant isolation and IDOR
- CSRF
- Viewer write → 403 (also checked in the E2E)
- open-redirect protection on OIDC `next`
- share password, expiry and revocation
- zip-bomb and macro stripping
- upload type and size limits (413)
- rate limiting
- calculated fields: formula parser with no `eval` or code execution

Data security:

- Data at rest uses per-tenant encrypted Parquet.
- Secrets come only from environment variables or Secrets Manager.
- The API refuses to boot in production with insecure keys.

## 4. Not verified, or open (do not treat as done)

- **NFR-SCAL-02 (1,000 concurrent users):** not load-tested. Only 8 concurrent users on a single laptop were measured.
- **Availability 99.9%, RPO ≤1 h, RTO ≤4 h:**
  - These depend on AWS setup: RDS PITR, Multi-AZ and S3 versioning.
  - The setup is described but has not been exercised.
  - No restore drill has been performed.
- **AWS deployment path:**
  - `deploy/aws/deploy.sh`, `rollback.sh` and `taskdef.json` are syntax-checked only. They have never been run against AWS.
  - The CI `image`/`deploy` jobs have not run, because no GitHub repository or AWS account is configured.
- **CI workflow** (`.github/workflows/ci.yml`):
  - Its YAML and each step's commands were validated locally.
  - It has not run on GitHub Actions.
- **External integrations** need credentials; each shows a disabled state until configured:
  - Google Drive / OneDrive / SharePoint, Slack and OIDC sign-in need OAuth credentials.
  - AI narrative needs `ANTHROPIC_API_KEY`. Without it, insights stay statistical.
  - The AI analyst needs `ANTHROPIC_API_KEY` plus an admin opt-in. It has not been run against the live model.
  - Data connectors have been tested only against local mock APIs and a local Postgres. No real vendor APIs and no TLS database were used.
  - Email needs SMTP. Without it, emails are recorded as "skipped" and admins get copyable invite links.
- **ClamAV scanning** is optional (compose profile `scan`) and was not exercised in this run.
- **Feature gaps** (details in IMPLEMENTATION_PLAN.md):
  - cloud connectors untested against the real providers;
  - no in-place `DATA_ENCRYPTION_KEY` rotation;
  - no SAML/SCIM.
- **Product expansion:** the semantic layer and Sales, Inventory and Financial intelligence are implemented. The AI analyst is *experimental*: its loop and grounding are tested with a scripted model, but it has **not been run against the live model** (no API key here). Also implemented:

  - evidence-backed recommendations (rule-based);
  - statistical forecasting with backtests;
  - the data-connector framework, with REST/JSON and PostgreSQL connectors;
  - approved business actions: drafts, then admin approval, then export. Nothing executes externally.

  Named vendor connectors are *planned*: Shopify, QuickBooks, Xero, Salesforce, HubSpot and others. They are labelled that way in Settings, and the API refuses to configure them.

  Not verified against real third-party systems:

  - The REST connector was tested against local mock APIs.
  - The PostgreSQL connector was tested against the local Postgres, which has no TLS. The `sslmode=require` and `verify-full` paths have not been exercised.
- The re-run after the MFA and intelligence changes covered the dev stack. The docker-compose production-image journey (above) was not repeated.
- **No external penetration test** has been performed.
- **UI review** of the remaining screenshots is not finished:
  - Reviewed and fixed: overview, settings, calculated-field error, editor, dataset, cleaning, dashboard.
  - Still to review: landing (only a spinner was captured), upload, versions, alerts, reports, team.
