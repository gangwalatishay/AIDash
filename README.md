# AIDash

**Turn Excel and CSV files into live, interactive dashboards, then into evidence-backed business decisions.**

AIDash is a multi-tenant business-intelligence SaaS. You upload a spreadsheet, or connect a cloud drive, an API or a database. AIDash then:

1. checks and cleans the data;
2. builds a complete dashboard automatically;
3. explains what changed in plain English.

On top of the dashboards sits an intelligence layer:

- sales, inventory and financial analysis;
- statistical forecasts;
- rule-based recommendations, each showing its evidence;
- an approval workflow for the actions those recommendations suggest.

Every number shown traces back to a query that was actually run on your data.

> **Status:** feature-complete against the functional requirements, and verified locally (tests, end-to-end runs and benchmarks on one machine). It is **not yet declared production-ready**. See [What is verified and what is not](#what-is-verified-and-what-is-not) and [`docs/PRODUCTION_READINESS_REPORT.md`](docs/PRODUCTION_READINESS_REPORT.md).

---

## Contents

1. [Feature overview](#feature-overview)
2. [Feature status: implemented, experimental, planned](#feature-status-implemented-experimental-planned)
3. [Architecture at a glance](#architecture-at-a-glance)
4. [Repository layout](#repository-layout)
5. [Quick start with Docker Compose](#quick-start-with-docker-compose)
6. [Local development without Docker](#local-development-without-docker)
7. [Configuration](#configuration)
8. [Using the product](#using-the-product)
9. [The intelligence layer in detail](#the-intelligence-layer-in-detail)
10. [Data connectors](#data-connectors)
11. [Approved business actions](#approved-business-actions)
12. [Security model](#security-model)
13. [Testing](#testing)
14. [Performance and benchmarks](#performance-and-benchmarks)
15. [Observability and operations](#observability-and-operations)
16. [Deployment (AWS reference path)](#deployment-aws-reference-path)
17. [CLI reference](#cli-reference)
18. [API overview](#api-overview)
19. [What is verified and what is not](#what-is-verified-and-what-is-not)
20. [Troubleshooting](#troubleshooting)
21. [Further documentation](#further-documentation)

---

## Feature overview

### Data ingestion and preparation

- **Upload** `.xlsx`, `.xls` and `.csv` by drag-and-drop or file picker, up to 100 MB per file and 20 files at once.
- **Workbooks:**
  - list every sheet; ingest one, several separately, or several combined into one dataset;
  - choose the header row (including multi-row headers) and the table bounds;
  - merged cells are filled; subtotal rows can be skipped.
- **Schema inference:** dates and timestamps, currency, percentages, integers and floats, categories, geography (countries, states, cities, coordinates) and identifiers.
- **Data health:** missing values, duplicates and type mismatches, plus a 0–100 quality score.
- **Cleaning:**
  - one-click fixes, plus a recipe editor with a live preview;
  - recipes are re-applied to every new version.
- **Versioning:** each re-upload *replaces* or *appends*, producing an immutable version. Versions can be compared and restored.
- **Schema drift:** renamed, missing or new columns are flagged and resolved in a mapping dialog.
- **Other sources:**
  - Google Drive, OneDrive and SharePoint files, with hourly change detection;
  - email-to-ingest (a private address per dataset);
  - REST/JSON APIs and PostgreSQL tables (see [Data connectors](#data-connectors)).
- **Safe parsing:**
  - macro stripping, zip-bomb limits, formula-injection-safe exports;
  - optional ClamAV malware scanning.

### Automatic dashboards and insights

- **One-click dashboard,** generated right after the first ingest.
- **Chart choice by rules:**

  | Data shape | Chart |
  |---|---|
  | time + measure | line or area |
  | categories + measure | bar, column or donut |
  | two measures | scatter or combo |
  | single headline | KPI with period-over-period change |
  | geography | choropleth or bubble map |

- **Domain detection** (sales, finance, inventory, marketing, HR and others) adjusts KPIs and layouts.
- **Plain-English insights:** top and bottom performers, spikes and drops, anomalies, trend direction.
  - These are always computed statistically.
  - An optional AI narrative rewrites them, but only when every number in its output matches a computed value.

### Customization and exploration

- **Canvas:**
  - drag-and-drop grid with resize and reposition;
  - undo/redo;
  - drafts, then publish (with conflict detection).
- **Live widget editor:**
  - chart type, dimensions and breakdown;
  - aggregations: SUM, AVG, COUNT, COUNT DISTINCT, MIN, MAX, MEDIAN;
  - titles, axis labels, number formats, palettes.
- **Filters:**
  - controls: date ranges, multi-selects, numeric sliders, search;
  - scope: the whole dashboard or a single widget;
  - cross-filtering by clicking a data point;
  - drill-down: year → quarter → month → day.
- **Calculated fields** use Excel-like formulas, for example `(Revenue - Cost) / Revenue`. They are evaluated by a parser with a fixed set of operations; nothing is passed to `eval`.
- **Target lines:**
  - static (value + label);
  - data-driven (a quota column aggregated per category or period).

### Tracking, sharing and export

- **Alerts:** a threshold, or a % change, on any KPI. Delivered by email or Slack, and evaluated on every new snapshot.
- **Roles:** Admin, Editor and Viewer, enforced on the server for every route.
- **Sharing:**
  - authenticated workspace links;
  - public links, optionally password-protected and expiring;
  - iframe embeds with an origin allow-list.
- **Exports:**
  - whole dashboard to PDF or PowerPoint, respecting live filters;
  - single widget to PNG or cleaned CSV.
- **Scheduled digests:** cron + time zone, delivered by email or Slack.

### Accounts and teams

- Organizations, workspaces and invitations.
- Email verification and password reset.
- Optional Google and Microsoft sign-in (OIDC).
- **TOTP two-factor authentication:**
  - QR enrolment;
  - 10 single-use recovery codes;
  - replay protection.
- **Audit log:** append-only, enforced by a database trigger.

### Business intelligence layer (product expansion)

| Feature | What it does |
|---|---|
| Semantic layer | maps columns to business roles (revenue, cost, product, customer, on-hand, due date, …); you can override any mapping |
| Sales intelligence | KPIs, trend, breakdowns, movers, concentration, target attainment |
| Inventory intelligence | stock value, ageing, dead and slow stock, stock-out risk, overstock, reorder suggestions, turnover, ABC classes |
| Financial intelligence | P&L, expenses, budget vs actual, receivables/payables ageing |
| Forecasting | explainable statistical methods, chosen by backtest, with prediction intervals and a reliability rating |
| Recommendations | rule-based, each with finding, evidence, impact, action, confidence, assumptions and the records concerned |
| Actions | purchase requests, follow-ups and tasks with an approval workflow; **nothing is executed automatically** |
| AI business analyst *(experimental)* | answers questions using only sandboxed, validated queries; every number in an answer must trace to a query result |
| Data connectors | REST/JSON API and PostgreSQL, read-only, with scheduled and incremental refresh |

---

## Feature status: implemented, experimental, planned

AIDash keeps these labels in the documentation, in the API (`GET /api/orgs/{org}/intelligence/modules`, `GET /api/orgs/{org}/connectors`) and in the UI.

| Area | Status | Notes |
|---|---|---|
| Excel/CSV → dashboard (all FR-ING, FR-GEN, FR-CUST, FR-TRK, FR-COL requirements) | **Implemented** | FR-ING-03 cloud sync is implemented. It needs OAuth credentials and has not been verified against real Google/Microsoft tenants. |
| Semantic layer | **Implemented** | |
| Sales / Inventory / Financial intelligence | **Implemented** | |
| Evidence-backed recommendations | **Implemented** | deterministic rules, no AI |
| Forecasting | **Implemented (statistical)** | churn prediction and cash forecasting (which needs bank data) are not built |
| Data-connector framework, REST/JSON, PostgreSQL | **Implemented** | tested against a local mock API and a local Postgres only |
| Approved business actions | **Implemented** | records and approval only; no external execution |
| AI business analyst | **Experimental** | off by default; needs `ANTHROPIC_API_KEY` and an admin opt-in; **not yet run against the live model** |
| AI narrative for insights | Optional | needs `ANTHROPIC_API_KEY`; falls back to statistical text |
| Named vendor connectors: Shopify, Square, QuickBooks, Xero, Salesforce, HubSpot, MySQL/SQL Server | **Planned** | listed in Settings as *Planned*; the API refuses to configure them |
| SAML / SCIM, encryption-key rotation job | **Planned** | |

Integrations that need credentials (OAuth apps, SMTP, Slack, ClamAV, Anthropic) show a **disabled / "Not configured" state** until they are configured. They are never shown as connected when they are not.

---

## Architecture at a glance

```
                 ┌──────────────── Browser (React SPA) ────────────────┐
                 │ dashboards · editor · intelligence · actions · admin │
                 └──────────────────────────┬──────────────────────────┘
                                            │ HTTPS, cookie session + CSRF
┌───────────────────────────────────────────▼────────────────────────────────────────────┐
│ FastAPI (uvicorn, N workers)  — serves the API and the built SPA                       │
│  api/*  →  deps (auth, org-scoped RBAC)  →  services/*  →  engine/*                    │
│  engine/analytics: validated query specs → DuckDB over per-tenant encrypted Parquet    │
│  engine/intel: sales · inventory · finance · forecast · recommend · actions            │
│  engine/analyst: sandboxed tools + numeric grounding (experimental)                    │
└──────┬────────────────────┬──────────────────────┬─────────────────────────┬───────────┘
       │                    │                      │                         │
  PostgreSQL 16         Redis 7              Object storage            RQ worker(s) + beat
  metadata, RBAC,       queues, rate         (local disk or S3+KMS):   ingestion, exports,
  audit (append-only)   limits, caches       encrypted uploads &       alerts, digests,
                                             Parquet snapshots         sync polling
```

Key design choices (more in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)):

- **One image, three roles.** `api`, `worker` and `beat` all come from the same Docker image.
- **Analytics in DuckDB over Parquet.**
  - Each dataset version is stored as Parquet, encrypted with a key specific to that tenant.
  - Queries are JSON *specs* (`dimensions, breakdown, measures, filters, sort, limit, target`) validated by `engine/analytics/query.py`.
  - Neither users nor the LLM can send raw SQL.
- **Evidence first.** Intelligence modules run specs through an `Analysis` object, which records every query as evidence. Findings and recommendations cite those evidence ids.
- **Snapshot cache.** Results are cached per dataset version, roles and `ENGINE_VERSION`, so a new upload or a changed calculation invalidates the cache automatically.

---

## Repository layout

```
.
├── backend/                      Python 3.12 · FastAPI · SQLAlchemy 2 · Alembic · RQ · DuckDB
│   ├── app/
│   │   ├── api/                  HTTP routes (auth, orgs, datasets, dashboards, automation, integrations,
│   │   │                         intelligence, connections, actions, public shares)
│   │   ├── connectors/           data-connector framework: base, rest, postgres, catalog
│   │   ├── engine/
│   │   │   ├── ingest/           reader, file safety, inference, profiling, cleaning, geo, pipeline
│   │   │   ├── analytics/        query-spec validation and DuckDB execution
│   │   │   ├── autodash/         dashboard generator + statistical insights
│   │   │   ├── formula/          calculated-field parser/evaluator (no eval)
│   │   │   ├── exports/          PDF / PPTX / PNG / CSV rendering
│   │   │   ├── semantic/         business-role inference and overrides
│   │   │   ├── intel/            sales, inventory, finance, forecast, recommend, actions, registry
│   │   │   └── analyst/          AI-analyst tools and numeric grounding
│   │   ├── security/             crypto (AES-GCM, key derivation), passwords, TOTP, tokens
│   │   ├── services/             ingestion, analytics cache, analyst loop, connections, notifications …
│   │   ├── models.py             SQLAlchemy models
│   │   ├── main.py               app factory, middleware, SPA serving
│   │   ├── worker.py / beat.py   RQ worker and scheduler
│   │   └── cli.py                operational commands
│   ├── alembic/versions/         migrations 0001–0007 (expand-only)
│   ├── scripts/                  make_sample_data.py · benchmark.py · gen_api_routes.py
│   └── tests/                    pytest suite (real Postgres + Redis)
├── web/                          React 19 · Vite · TypeScript · Tailwind v4 · TanStack Query · ECharts
│   ├── src/pages/                screens (auth, home, upload, datasets, intelligence, dashboard, automation,
│   │                             actions, connections, team & settings, shares)
│   ├── src/dashboard/            canvas, editor store (undo/redo), filter/cross-filter model
│   ├── src/charts/               ECharts wrapper, widget bodies, theme
│   └── e2e/                      Playwright specs
├── deploy/aws/                   deploy.sh · rollback.sh · taskdef.json (ECS Fargate reference)
├── docs/                         architecture, database, API, security, deployment, plan, readiness
├── .github/workflows/ci.yml      lint · types · tests · coverage gate · build · E2E · image · deploy
├── Dockerfile                    multi-stage: SPA build → Python deps → slim non-root runtime
├── docker-compose.yml            postgres · redis · migrate · api · worker · beat · mailpit (+ clamav profile)
├── .env.example                  every setting, documented
├── functional_requirements_document.md
└── non_functional_requirements_document.md
```

---

## Quick start with Docker Compose

Prerequisites: Docker with Compose v2.

```bash
# 1. Configuration
cp .env.example .env
# Generate the two required secrets and paste them into .env:
python3 -c "import secrets;print('SECRET_KEY=' + secrets.token_urlsafe(48))"
python3 -c "import os,base64;print('DATA_ENCRYPTION_KEY=' + base64.b64encode(os.urandom(32)).decode())"
# For a local, plain-HTTP setup also set in .env:
#   ENV=development  APP_BASE_URL=http://localhost:8000  API_BASE_URL=http://localhost:8000
#   CORS_ORIGINS=http://localhost:8000  COOKIE_SECURE=false

# 2. Build and start everything (migrations run automatically, then api/worker/beat start)
docker compose up -d --build --wait

# 3. Optional: demo organization with sample data
docker compose run --rm api python -m app.cli seed --email you@example.com --password 'Choose-a-strong-pass1'
```

| URL | What |
|---|---|
| http://localhost:8000 | the app (the API serves the SPA) |
| http://localhost:8000/api/healthz | liveness |
| http://localhost:8000/api/readyz | readiness (database, Redis, storage, analytics) |
| http://localhost:8025 | Mailpit: catches every email (verification, invitations, digests) |

To enable malware scanning, run `docker compose --profile scan up -d` and set `CLAMAV_HOST=clamav`.

> **Without a `.env`,** compose falls back to development defaults. These include **insecure built-in keys**. Never expose that setup to anyone.
> **With `ENV=production`,** the API refuses to start unless real secrets are set.

Stop everything with `docker compose down`. Add `-v` to also delete the data volumes.

---

## Local development without Docker

Prerequisites:

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node 22+
- PostgreSQL 16+ and Redis 7+, running locally

After the one-time setup below, a single command starts the API, worker, scheduler and web app with prefixed output. Ctrl+C stops all four:

```bash
./scripts/dev.sh                     # API on 8000, web on http://localhost:5173
./scripts/reset-local.sh             # wipe local dev data (asks for confirmation; local DB only)
```

On macOS the worker restarts itself once with `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES`. Without it, macOS kills the process RQ forks for each job.

### Backend

```bash
cd backend
uv sync                                         # creates .venv with all deps (incl. dev)
uv run python -m app.cli install-duckdb-extensions
createdb aidash                                 # local Postgres database
uv run python -m app.cli migrate                # alembic upgrade head

# API (auto-reload)
uv run uvicorn app.main:app --reload --port 8000
# In separate terminals: background jobs and the scheduler
uv run python -m app.worker
uv run python -m app.beat
```

Development defaults (from `app/config.py`):

| Setting | Default |
|---|---|
| `DATABASE_URL` | `postgresql+psycopg://localhost:5432/aidash` |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `STORAGE_LOCAL_PATH` | `./var/storage` |
| `ANALYTICS_CACHE_DIR` | `./var/cache` |

To change any of them, put the variable in `backend/.env` or export it.

### Frontend

```bash
cd web
npm ci
npm run dev            # http://localhost:5173, proxies /api to http://localhost:8000 (override with API_URL)
```

### Serving the built SPA from the API (production-like)

```bash
cd web && npm run build
cd ../backend && WEB_DIST_DIR=../web/dist uv run uvicorn app.main:app --port 8000 --workers 4
```

> The API caches `index.html` at start-up. **Restart the API after every `npm run build`**, or the browser may load a bundle that no longer exists.

### Sample data

```bash
cd backend
uv run python scripts/make_sample_data.py ./samples              # realistic sales workbook, CSVs, edge cases
uv run python scripts/make_sample_data.py ./samples --large 1000000   # also a 1M-row CSV for benchmarks
```

---

## Configuration

All settings are environment variables. They are read by `backend/app/config.py` (pydantic-settings, with an optional `.env` file). [`.env.example`](.env.example) documents every one.

**Secrets belong in environment variables or a secret manager. Never commit `.env`.**

| Group | Key settings | Notes |
|---|---|---|
| Core | `ENV`, `APP_BASE_URL`, `API_BASE_URL`, `CORS_ORIGINS`, `DATABASE_URL`, `REDIS_URL` | `ENV=production` turns on strict start-up validation |
| Secrets | `SECRET_KEY` (≥32 chars), `DATA_ENCRYPTION_KEY` (base64 of 32 bytes) | **required in production** |
| Sessions | `COOKIE_SECURE`, `COOKIE_DOMAIN`, `SESSION_TTL_HOURS`, `REQUIRE_EMAIL_VERIFICATION` | |
| Storage | `STORAGE_BACKEND=local\|s3`, `STORAGE_LOCAL_PATH`, `S3_BUCKET`, `S3_REGION`, `S3_KMS_KEY_ID`, `S3_ENDPOINT_URL`, `ANALYTICS_CACHE_DIR` | |
| Limits | `MAX_UPLOAD_MB` (100), `MAX_ROWS` (1,000,000), `MAX_COLUMNS` (500), zip-bomb limits | |
| Query engine | `QUERY_TIMEOUT_S`, `DUCKDB_MEMORY_LIMIT`, `DUCKDB_THREADS`, `QUERY_CACHE_TTL_S` | |
| Malware scan | `CLAMAV_HOST`, `CLAMAV_PORT`, `MALWARE_SCAN_REQUIRED` | optional; uploads are still sanitised without it |
| Email | `SMTP_*`, `EMAIL_FROM` | without it, emails are logged as "skipped" and admins see invite links |
| Slack | `SLACK_DEFAULT_WEBHOOK_URL` | per-alert and per-schedule webhooks are also supported |
| Sign-in | `OIDC_GOOGLE_*`, `OIDC_MICROSOFT_*` | buttons appear only when configured |
| Cloud files | `GOOGLE_DRIVE_*`, `MICROSOFT_GRAPH_*`, `SYNC_POLL_INTERVAL_S` | shown as "Not configured" until set |
| Email-to-ingest | `INBOUND_EMAIL_DOMAIN`, `INBOUND_EMAIL_SECRET`, `MAILGUN_SIGNING_KEY` | |
| Data connectors | `CONNECTOR_ALLOW_PRIVATE_NETWORKS`, `CONNECTOR_MAX_ROWS`, `CONNECTOR_TIMEOUT_S` | private networks are refused in production by default (SSRF protection) |
| AI | `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` (default `claude-opus-5-5`) | optional; the analyst also needs an admin opt-in |
| Observability | `LOG_LEVEL`, `LOG_JSON`, `SENTRY_DSN`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `METRICS_TOKEN` | `/metrics` returns 404 in production without a token |
| Rate limits | `RATE_LIMIT_ENABLED`, `RATE_LIMIT_AUTH_PER_MIN`, `RATE_LIMIT_API_PER_MIN` | |
| SPA | `WEB_DIST_DIR` | set in the Docker image |

---

## Using the product

The intended path through the product:

1. **Register.** Create an organization; a default workspace is created with it.
2. **Upload.**
   - Drop an `.xlsx` or `.csv` file. For a workbook, choose the sheets and confirm the header row and table bounds.
   - Or import from Google Drive / OneDrive / SharePoint, or from a [data connection](#data-connectors).
   - Select **Import & build dashboard**.
3. **Review the dataset.** Its tabs:
   - **Overview:** quality score and per-column profiles.
   - **Data:** browse the rows.
   - **Cleaning:** one-click fixes and the recipe.
   - **Calculated fields**
   - **Versions:** compare and restore.
   - **Settings:** sync and the email-to-ingest address.
4. **Open the dashboard.**
   - It was generated automatically.
   - Edit widgets, add filters, cross-filter, drill down and set targets.
   - Save as a draft, then **Publish** for viewers.
5. **Use the Intelligence tab** (per dataset). Its parts:
   - **AI analyst** (experimental, only if enabled);
   - **Recommendations**, with Draft action / Accept / Dismiss / Mark done;
   - module reports: Sales, Inventory, Financial, Forecasting;
   - **Column roles**, to correct how columns are understood.

   For inventory, link a sales dataset as the demand source to get stock-out risk and reorder suggestions.
6. **Automate:**
   - **Alerts** on any KPI;
   - **Scheduled reports** (PDF/PPTX by email or Slack);
   - **Actions**: approval queue for purchase requests, follow-ups and tasks.
7. **Share and export:**
   - workspace links, public or password links, embeds;
   - PDF/PPTX of the whole dashboard, PNG/CSV per widget.
8. **Administer (Settings):**
   - General; Workspaces; Sharing & AI (AI narrative and the analyst opt-in);
   - Integrations (cloud files); **Data connections**; Audit log;
   - Your account (password, two-factor authentication).
9. **Manage the team:** invite people as Admin, Editor or Viewer.

### Roles

| Capability | Viewer | Editor | Admin |
|---|:-:|:-:|:-:|
| View dashboards, filter, drill, view insights and intelligence | ✓ | ✓ | ✓ |
| Upload data, edit dashboards, calculated fields, cleaning, alerts, schedules | | ✓ | ✓ |
| Decide on recommendations; draft, submit and complete actions; import from connections | | ✓ | ✓ |
| Approve or reject actions | | | ✓ |
| Manage members, workspaces, sharing policy, AI settings, integrations, data connections, audit log | | | ✓ |

---

## The intelligence layer in detail

### Principles

- **No invented numbers.** Every figure comes from a validated query against the dataset. Reports list each query, with its spec and rows, as *evidence*.
- **Stated assumptions.** Each report states:
  - the period compared (the latest **complete** period against the previous one; a partial latest period is detected and excluded);
  - filters and calculation definitions;
  - limitations.
- **You can correct the semantics.** Column → role mappings come with a confidence score and can be overridden. An override applies to every module.

### Modules

- **Sales:**
  - primary metric, orders, customers, units, average order value, profit and margin;
  - trend, breakdowns with biggest movers, top-20% concentration, target attainment.
- **Inventory:**
  - stock value and ageing buckets;
  - dead stock (over 180 days without movement) and slow stock (91–180 days);
  - negative stock.
  - With a linked sales dataset, also:
    - demand over 90 days and stock-out risk (cover below lead time, or at or below the reorder point);
    - reorder quantity = ⌈max(daily demand × (lead time + 30), reorder point) − on hand⌉, with a default lead time of 14 days;
    - overstock, turnover and ABC classes.
- **Finance:**
  - P&L KPIs, with cost polarity respected (a rise in costs is shown as bad);
  - expenses by category and budget vs actual (overspend above 10% flagged);
  - receivables/payables ageing as of the latest date in the data.
  - Cash flow is listed as a limitation; bank data is needed.
- **Forecasting:**
  - Methods: naive, seasonal naive, moving average, Holt linear trend, Holt-Winters seasonal.
  - The method is chosen by **rolling-origin backtest**. The 80% band comes from the backtest errors at each horizon.
  - Reliability: *good*, *moderate* or *low*. A method that does not beat "repeat the last value" is always *low*.
  - Refused with fewer than 8 complete periods. Unusual periods are flagged with a robust z-score.
- **Recommendations:** deterministic rules over the module reports. Each one has seven parts:
  1. finding
  2. evidence (the queries)
  3. business impact (a computed amount where possible)
  4. recommended action
  5. confidence, with its reasons
  6. assumptions and limitations
  7. the records concerned

  Decisions (accepted, dismissed, done) are stored and audited.
- **AI analyst** *(experimental)*:
  - Model: Claude, through a manual tool-use loop.
  - Tools: `run_query` (validated specs only), `field_values`, `calculate` and `business_findings`.
  - Limits: 12 queries per question, at most 60 rows sent to the model.
  - **Grounding check.** Every number in an answer must match a tool result at the precision shown. Otherwise the model gets one correction attempt, and then the answer is **withheld**.
  - Answers cite their evidence (`[e1]`, `[c1]`).
  - The question text is not written to the audit log.

---

## Data connectors

Configure connections in **Settings → Data connections** (admins). Import from them in **Upload → Import from a data connection** (editors).

| Connector | Status | Capabilities |
|---|---|---|
| REST API (JSON) | Implemented | bearer or API-key header auth; records path (e.g. `data.items`); page, offset or next-link pagination; incremental parameter + cursor field; one level of nesting flattened to `parent.child` columns |
| PostgreSQL | Implemented | lists readable tables and views; read-only session with a statement timeout; server-side cursor; incremental by cursor column |
| Shopify, Square, QuickBooks, Xero, Salesforce, HubSpot, MySQL/SQL Server | Planned | shown as *Planned*; cannot be configured |

How it works:

- A connector extracts a *stream* (an endpoint or a table) to CSV.
- That CSV goes through the **same ingestion pipeline** as an uploaded file: inference, profiling, cleaning recipe, versions.
- **Scheduled refresh** runs every 15 minutes up to every 7 days. Each refresh either *replaces* all rows or *adds new rows only*.
  - Adding new rows requires a cursor column, so the same rows are never appended twice.
  - An incremental pull that finds no new rows creates no version.
- **Secrets** are encrypted at rest and never returned by the API. When editing a connection, an empty secret field keeps the stored value.
- Saving a connection tests it. A connection is shown as *Connected* only if the last test passed.

---

## Approved business actions

Actions turn recommendations into accountable work. Approving an action **does not place orders, make payments, send messages or change other systems**.

- **Kinds:**
  - **purchase request:** lines with product, quantity, unit cost and totals, plus a supplier;
  - **collection follow-up:** accounts and amounts;
  - **task:** description, assignee and due date.
- **Drafting.** From a recommendation (*Draft action*) or by hand.
  - Reorder recommendations become purchase requests; overdue receivables become follow-ups; anything else becomes a task.
  - A draft from a recommendation keeps a **frozen copy** of it (finding, impact, confidence, assumptions, evidence ids, dataset version). It cannot be edited.
- **Lifecycle:** `draft → pending → approved | rejected → done`, plus *cancel* and *revise*.
  - Only drafts are editable.
  - Rejecting requires a reason.
- **Segregation of duties:**
  - Only admins approve.
  - The requester cannot approve their own request, unless they are the organization's only admin. Such approvals are flagged **self-approved**.
- **Export.** Approved purchase requests and follow-ups export as CSV, stamped with the approver, for your purchasing or collections process.
- **Record-keeping.** Every step goes into the action's history and the audit log.

---

## Security model

Full details are in [`docs/SECURITY.md`](docs/SECURITY.md).

- **Authentication:**
  - Argon2 password hashing.
  - HTTP-only, SameSite session cookies with CSRF tokens.
  - Rate limits per account and per IP.
  - Optional OIDC sign-in.
  - TOTP two-factor authentication, with replay protection and hashed recovery codes.
  - Failed sign-ins are audited, even when the request rolls back.
- **Tenant isolation:**
  - Every org-scoped route resolves the org through membership, and every object lookup is org-scoped (`get_owned`). A lookup across orgs returns 404.
  - An **automatic cross-tenant sweep test** calls every route in the OpenAPI schema with another tenant's ids.
- **Encryption:**
  - Uploads and Parquet snapshots use AES-256-GCM, with per-tenant keys derived from `DATA_ENCRYPTION_KEY`.
  - OAuth tokens, connection secrets and TOTP secrets are encrypted in the database.
  - With S3, SSE-KMS adds server-side encryption.
- **No code execution:**
  - Calculated fields use an operation-limited parser, never `eval`.
  - Queries are validated specs, never SQL.
  - Spreadsheet macros are stripped.
  - Exports neutralise formula injection.
- **Connector safety:**
  - Read-only by design.
  - SSRF guard: private, loopback, link-local and metadata addresses are refused in production.
  - HTTPS and SSL are required in production; redirects are not followed; pagination is pinned to the configured host.
  - Size, row and time caps.
- **AI safety:**
  - The LLM never sees arbitrary SQL or database access.
  - Answers that can't be grounded are withheld.
  - AI features are off until configured and enabled.
- **Web hardening:**
  - Content Security Policy, HSTS (in production) and other security headers.
  - Strict static-file path containment.
  - Embeds are limited to allow-listed origins.
- **Logging:**
  - Structured JSON logs with no secrets, tokens, passwords or row data.
  - The audit log is append-only, enforced by a database trigger.

---

## Testing

### Backend (pytest against real Postgres and Redis)

The tests need a **separate test database** and Redis DB 15. **The test run truncates every table and flushes that Redis DB**, so never point it at real data.

```bash
createdb aidash_test
cd backend
uv run pytest -q                                         # full suite (migrations are applied automatically)
uv run pytest -q --cov=app/engine --cov=app/security --cov=app/connectors --cov-report=term   # CI gate: 80%
uv run ruff check app tests scripts
uv run mypy app
```

Override the targets with `TEST_DATABASE_URL` and `TEST_REDIS_URL`.

Notable suites:

| File | Covers |
|---|---|
| `test_ingest_engine.py`, `test_analytics_engine.py`, `test_formula.py` | inference, profiling, cleaning, query specs, generator, insights, formulas |
| `test_api_flows.py` | upload → ingest → dashboard → versions → alerts → exports → shares → intelligence → recommendations |
| `test_security.py` | cross-tenant sweep, unauthenticated sweep, CSRF, rate limits, TOTP, migration ↔ model drift, metrics protection, SPA path traversal |
| `test_intel.py` | sales, inventory, finance, recommendations and forecasting, against hand-computed values |
| `test_analyst.py` | grounding parser, tool sandbox, query budget, analyst loop with a scripted model |
| `test_connectors.py` | REST connector against a local HTTP server, Postgres read-only check and injection attempts, SSRF hosts, secret lifecycle, incremental sync, isolation |
| `test_actions.py` | state machine, validation, frozen source vs forgery, segregation of duties, export gating, audit, isolation |

### Frontend

```bash
cd web
npx tsc --noEmit -p .
npm run lint
npm test            # Vitest: filter/cross-filter model, editor store, formatting
npm run build
```

### End-to-end (Playwright, against a running stack)

```bash
cd web && npx playwright install chromium
E2E_BASE_URL=http://localhost:8000 npx playwright test journey mfa intelligence inventory finance analyst connections actions
```

The specs read their input files from `backend/tests/fixtures/data`. Set `E2E_SAMPLES_DIR` to use another folder.

| Spec | Scenario |
|---|---|
| `journey.spec.ts` | the 16-step happy path: register → upload → clean → dashboard → edit → calculated field → filters → share → export → invite viewer → RBAC check … |
| `mfa.spec.ts` | two-factor enrolment, sign-in with a code and with a recovery code |
| `intelligence.spec.ts` | sales intelligence, evidence, role overrides, forecasting |
| `inventory.spec.ts` | inventory report, linking demand, reorder recommendation accept flow |
| `finance.spec.ts` | P&L and receivables ageing |
| `analyst.spec.ts` | honest disabled state; grounded and withheld answers (mocked API responses) |
| `connections.spec.ts` | add, test and edit a REST connection (local mock API); import with a schedule |
| `actions.spec.ts` | draft from a recommendation → edit → submit → approve → CSV export → done |
| `perf.spec.ts` | dashboard time-to-interactive and filter re-query timings |

---

## Performance and benchmarks

Measured on one machine (Apple silicon, 10 CPUs, local Postgres and Redis, 4 API workers). These are **local results, not production guarantees**. Methodology and raw numbers are in [`docs/PRODUCTION_READINESS_REPORT.md`](docs/PRODUCTION_READINESS_REPORT.md).

| Target (NFR) | Measured |
|---|---|
| ≤50k rows ready in ≤3 s P95 | CSV P95 1.59 s, XLSX P95 2.37 s |
| 1M rows / 100 MB ≤20 s P95 | P95 6.48 s |
| Dashboard TTI ≤2 s P95 (≤12 widgets) | P95 631 ms at 250k rows |
| Filter re-query + render ≤300 ms P95 (250k rows) | P95 187 ms |

Reproduce:

```bash
cd backend
uv run python scripts/make_sample_data.py /tmp/bench --large 1000000
uv run python scripts/benchmark.py /tmp/bench/*.csv --repeat 20 --base http://localhost:8000
cd ../web && E2E_BASE_URL=http://localhost:8000 npx playwright test perf
```

**Not measured yet:** 1,000 concurrent users (NFR-SCAL-02). Only 8 concurrent users were tested.

---

## Observability and operations

- **Health:**
  - `GET /api/healthz` checks liveness.
  - `GET /api/readyz` checks dependencies and returns 503 when degraded.
- **Metrics:** Prometheus `GET /metrics`, protected by `Authorization: Bearer $METRICS_TOKEN`. Series:
  - `aidash_http_request_seconds`
  - `aidash_query_seconds{kind,cached}`
  - `aidash_ingest_seconds`
  - `aidash_jobs_total{job,outcome}`
  - `aidash_notifications_total`
- **Tracing and errors:** optional OpenTelemetry (`OTEL_EXPORTER_OTLP_ENDPOINT`) and Sentry (`SENTRY_DSN`).
- **Logs:** structured JSON, with a request id on every line.
- **Background jobs:**
  - `beat` schedules alerts, digests, cloud and connector sync polling, and the reaper for orphaned jobs.
  - Failed jobs can be listed and re-queued from the CLI.
- **Container healthchecks:** `python -m app.cli healthcheck worker|beat`.

---

## Deployment (AWS reference path)

[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) describes the reference deployment:

- **Compute:** ECS Fargate, running three services from one image: api, worker and beat.
- **Data:** RDS PostgreSQL (Multi-AZ, PITR), ElastiCache Redis, and S3 with SSE-KMS and versioning.
- **Edge and secrets:** an ALB with TLS, and Secrets Manager.
- **Flow:**
  - `deploy/aws/deploy.sh` runs migrations as a one-off task, then rolls out the services. An ECS deployment circuit breaker provides automatic rollback.
  - `deploy/aws/rollback.sh` redeploys the previous task definition.
  - Migrations are expand-only, so a rollback never needs a schema downgrade.

The CI pipeline (`.github/workflows/ci.yml`) has these stages:

1. backend: ruff, mypy, pytest with the coverage gate, and `pip-audit`;
2. web: tsc, ESLint, Vitest, build and `npm audit`;
3. compose stack + the E2E journey;
4. image build and push;
5. deploy.

> The AWS scripts and the CI workflow have been validated locally (syntax and per-step commands). **They have not yet run on GitHub Actions or against AWS.**

---

## CLI reference

Run these inside `backend/` (`uv run …`) or in a container (`docker compose run --rm api …`).

| Command | Purpose |
|---|---|
| `python -m app.cli migrate` | apply database migrations (`alembic upgrade head`) |
| `python -m app.cli install-duckdb-extensions` | fetch DuckDB extensions; done at build time, since runtime install is disabled |
| `python -m app.cli seed [--email E --password P]` | create a demo user, organization and sample dataset |
| `python -m app.cli healthcheck worker\|beat` | container healthcheck: worker registration or beat heartbeat |
| `python -m app.cli dead-letters [queue]` | list failed jobs (default queue: `ingest`) |
| `python -m app.cli requeue-failed [queue]` | re-queue failed jobs |
| `python -m scripts.gen_api_routes` | regenerate the route table in `docs/API_SPECIFICATION.md` |

---

## API overview

- The REST API lives under `/api`. Org-scoped routes are under `/api/orgs/{org_id}/…`.
- Every route, with its required role, is listed in [`docs/API_SPECIFICATION.md`](docs/API_SPECIFICATION.md). That list is generated from the code.
- Interactive OpenAPI docs are served outside production at `/api/docs`, with the schema at `/api/openapi.json`.

| Area | Examples |
|---|---|
| Auth | `POST /api/auth/register`, `/login`, `/login/mfa`, `/mfa/setup`, `/mfa/enable`, `/logout`, `GET /api/auth/me` |
| Data | `POST …/uploads`, `POST …/uploads/{id}/ingest`, `GET …/datasets/{id}`, versions, cleaning recipe, calculated fields |
| Analytics | `POST …/datasets/{id}/query` (validated spec), dashboards CRUD, publish, shares, exports |
| Automation | alerts, schedules, `…/actions/*` |
| Intelligence | `GET …/intelligence/modules`, `GET|PUT …/datasets/{id}/semantic`, `GET …/datasets/{id}/intelligence/{sales,inventory,finance}`, `GET …/datasets/{id}/forecast`, `GET …/datasets/{id}/recommendations`, `POST …/datasets/{id}/analyst` |
| Integrations | cloud files: `…/integrations/*`; data connections: `…/connectors`, `…/connections/*` |

Errors are JSON `{"detail": …}`. Validation errors return 422 with the fields involved. Integrations that are not configured return a clear 409 or 404 rather than failing silently.

---

## What is verified and what is not

**Verified locally:**

- 200 backend tests pass.
- 91% coverage of engine, security and connector code.
- ruff, mypy, ESLint and tsc are clean; 25 Vitest tests pass.
- All Playwright specs pass against the dev stack, and the journey also passes against the production Docker image.
- `docker compose up --wait` brings every service up healthy.
- Email is delivered through Mailpit.
- A container log scan found no secrets.
- The performance targets above were met **on one machine**.

**Not verified, or still open** (details in the readiness report):

- The load test toward 1,000 concurrent users.
- The availability, RPO and RTO targets, and a restore drill.
- The first real CI run and the AWS deploy/rollback.
- Google and Microsoft cloud sync against real tenants.
- Connectors against real vendor APIs, and PostgreSQL over TLS.
- The AI analyst against the live model. It stays *Experimental* until an evaluation is run.
- A `DATA_ENCRYPTION_KEY` rotation job.
- SAML/SCIM.
- An external penetration test.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Blank page or E2E timeouts right after `npm run build` | Restart the API; it caches `index.html` at start-up. |
| API refuses to start with a settings error | With `ENV=production`, `SECRET_KEY` and `DATA_ENCRYPTION_KEY` must be real values (see `.env.example`). |
| Login works but you are signed out at once (plain HTTP) | Set `COOKIE_SECURE=false` for local HTTP setups. |
| Upload stuck in "processing" | Check that the worker is running (`python -m app.worker`) and that Redis is reachable. The beat reaper eventually marks orphaned jobs as failed. |
| "Not configured" on Google Drive / OneDrive / Slack / AI | Expected until the matching credentials are set. See [Configuration](#configuration). |
| Data connection fails with "private or internal address" | In production, private targets are blocked. Set `CONNECTOR_ALLOW_PRIVATE_NETWORKS=true` only if needed, and restrict egress at the network level. |
| Inventory shows no reorder suggestions | Link a sales dataset as the demand source on the Intelligence tab, and check the column roles. |
| Forecast says "Not enough history" | At least 8 complete periods are needed. Try a finer period (weekly or daily). |
| Tests wipe data | The suite truncates `TEST_DATABASE_URL` and flushes Redis DB 15. Always use a dedicated test database. |

---

## Further documentation

| Document | Contents |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | components, data flow, intelligence and connector layers, design decisions |
| [`docs/DATABASE_DESIGN.md`](docs/DATABASE_DESIGN.md) | tables, keys, tenancy, migrations 0001–0007 |
| [`docs/API_SPECIFICATION.md`](docs/API_SPECIFICATION.md) | conventions, payloads, generated route table with roles |
| [`docs/SECURITY.md`](docs/SECURITY.md) | threat model and controls, known gaps |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | compose, AWS reference deployment, rollback, backup and DR, operations |
| [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md) | requirement-by-requirement status with test references; product-expansion modules; remaining work |
| [`docs/PRODUCTION_READINESS_REPORT.md`](docs/PRODUCTION_READINESS_REPORT.md) | verified evidence, benchmarks, defects found and fixed, open items |
| [`functional_requirements_document.md`](functional_requirements_document.md) / [`non_functional_requirements_document.md`](non_functional_requirements_document.md) | the source requirements |
# AIDash
