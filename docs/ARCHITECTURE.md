# Architecture

AIDash turns Excel/CSV files into interactive dashboards. It is a multi-tenant SaaS: one deployment serves many organizations, and their data is isolated in the database and at rest.

## 1. Runtime components

```
 Browser (React SPA)  ──HTTPS──►  API (FastAPI, uvicorn ×N)  ──►  Postgres 16  (metadata, RBAC, audit)
        ▲                               │      │                    Redis 7     (queues, result cache, rate limits)
        │ static assets + /embed CSP    │      └──enqueue──►  RQ workers (ingest / exports / notify / reports)
        └───────────────────────────────┘                          │
                                         Object storage (local disk or S3 + KMS): encrypted uploads + Parquet
                                         Analytics: embedded DuckDB reading per-tenant encrypted Parquet
                    beat (scheduler): alerts, scheduled reports, cloud sync polling, orphaned-job reaper
```

All three roles (`api`, `worker`, `beat`) ship as **one container image** and are selected by the command. The API also serves the built SPA (`WEB_DIST_DIR`). `/embed/<token>` responses get a per-share `frame-ancestors` CSP.

| Process | Entry point | Scales | State |
|---|---|---|---|
| API | `uvicorn app.main:app` | horizontally, stateless | none (sessions in Postgres) |
| Worker | `python -m app.worker` | horizontally, per queue | temp files only |
| Beat | `python -m app.beat` | exactly one | none (idempotent ticks) |

## 2. Backend layout (`backend/app`)

| Package | Responsibility |
|---|---|
| `api/` | HTTP routers: `auth`, `orgs`, `datasets`, `dashboards`, `automation`, `integrations`, `public` (shares/embeds) |
| `deps.py` | auth (session cookie + CSRF), org context, role guards `viewer`/`editor`/`admin` |
| `engine/ingest` | file safety (magic bytes, zip-bomb limits, macro stripping, password detection), sheet/header/table detection, type inference, profiling, cleaning recipes, geo detection |
| `engine/analytics` | query spec → parameterised DuckDB SQL; aggregates, KPIs with period comparison, records, field values/ranges |
| `engine/formula` | calculated-field language: tokenizer + parser + SQL compiler (no `eval`; whitelisted functions) |
| `engine/autodash` | domain detection, chart recommendation, layout generation, statistical insights |
| `engine/exports` | PDF (ReportLab), PPTX (python-pptx), PNG (matplotlib), CSV with formula-injection guard |
| `services/` | orchestration: ingestion/versioning, analytics cache, exports, alerts, reports, notifications, AI narrative, lifecycle (deletion), integrations |
| `security/` | Argon2id passwords, AES-256-GCM streaming encryption, HKDF per-tenant keys, signed tokens |
| `observability.py` | structured JSON logs with secret redaction, Prometheus metrics, OpenTelemetry tracing |

The **engines are pure** (files in, results out) and do not touch the database. This is why they have 89.8% test coverage.

## 3. Key flows

**Upload → dashboard**

1. Upload `POST /uploads`:
   - The file is streamed to a temp file.
   - It is hashed and its type checked by magic bytes, not extension.
   - It is sanitised (macros stripped, zip limits applied), optionally malware-scanned, then encrypted to storage.
2. Inspect (async): sheets, header row and table bounds are detected and a preview is stored.
3. Ingest `POST /uploads/{id}/ingest` creates a `dataset_version` (pending) and enqueues `ingest-{version}-{attempt}`. The worker then:
   - takes a per-dataset advisory lock;
   - extracts the data to staging Parquet;
   - infers types and profiles the data;
   - applies the dataset's cleaning recipe;
   - writes the **typed, encrypted Parquet** file;
   - checks the schema against the previous version;
   - activates the version, or returns `needs_mapping` if columns drifted;
   - generates the auto-dashboard on the first version.
4. Query:
   - The SPA sends `{type, spec}` per widget.
   - The API compiles the spec to SQL and runs it on DuckDB, which decrypts with the tenant key.
   - Results are cached in Redis, keyed by `(version, calc-fields hash, spec)`. A new version therefore invalidates the cache automatically.

**Versioning.** Data is never mutated in place. `new`, `replace`, `append`, `recipe` and `restore` all create a new immutable version, and the dataset points at `current_version_id`. Restore is just another version.

**Dashboards.**
- An editor's changes go to `draft_config`, autosaved with a `revision` (optimistic concurrency; a conflict returns 409).
- Publishing copies the draft to `published_config`, which is what Viewers and shares see.

**Automation.** Beat evaluates alerts when a new version activates and on a schedule. It also runs due report schedules (cron + timezone). Deliveries go through `notification_deliveries`, which has retries and a `skipped` status when the channel is not configured.

### Business intelligence layer

```
dataset schema + profile ──► semantic/roles.py (column → business role, confidence, user overrides in datasets.semantic)
                                   │
                                   ▼
intel/<module>.py  ──builds──► validated query specs ──► analytics/query.py (DuckDB over encrypted Parquet)
       │                                                       │
       └── findings (title, detail, tone, entity) ◄── evidence (spec + rows) ◄┘
```

- `app/engine/semantic/roles.py`: role catalogue and rule-based inference (column name patterns, semantic type, null ratio and cardinality checks) plus validation of user overrides.
- `app/engine/intel/common.py`: `Analysis` (runs specs and records evidence), period windows (latest *complete* period vs the previous one) and formatting.
- `app/engine/intel/sales.py`: Sales intelligence. `app/engine/intel/registry.py`: module catalogue with status implemented / experimental / planned.
- API: `app/api/intelligence.py`. Results go through the shared snapshot cache (`services/analytics.run_cached`).
- `intel/inventory.py` and `intel/finance.py`: module reports. Inventory can join a linked sales dataset for demand.
- `intel/recommend.py`: deterministic rules over the module reports. It produces 7-part recommendations: finding, evidence, impact, action, confidence, assumptions, and records.
- `intel/forecast.py`: five explainable methods chosen by rolling-origin backtest, with intervals from backtest errors and a reliability gate.
- `engine/analyst/`: the *experimental* AI analyst. It runs a tool loop over four sandboxed tools (validated query specs only, no SQL). Every number in an answer is checked against tool results; if one can't be traced, the answer is withheld.
- `intel/actions.py` + `api/actions.py`: an approval workflow over recommendation-based drafts, with a frozen source snapshot. Actions are records only; nothing is executed externally.
- All modules consume roles, produce evidence, and never bypass the query validator.

### Data connectors

```
connectors/<kind>.py (validate · test · streams · extract → CSV) ──► services/connections.py ──► ingestion.receive_file
        ▲ config + encrypted secrets (data_connections)                     │ (same inference, profiling, recipe, versions)
        └─────────────── beat → sync_poll_job → sync_dataset (interval, replace | append-by-cursor) ◄┘
```

- `connectors/base.py`: `Connector` interface, `ConfigField` (secret flags), SSRF host check, CSV sink (flattening, row cap).
- `connectors/rest.py`: REST/JSON connector (GET only, pagination, incremental parameter, host pinning).
- `connectors/postgres.py`: PostgreSQL connector (read-only session, catalog-chosen identifiers, server-side cursor).
- `connectors/__init__.py`: the catalog. Named vendors appear as `planned` and cannot be configured.

## 4. Frontend (`web/`)

- **Stack:** React 19, Vite, TypeScript, Tailwind v4, TanStack Query (server state), zustand (editor state with undo/redo), ECharts (lazy-loaded chunk), react-grid-layout.
- **Routing:** `createBrowserRouter` with lazy pages. `useBlocker` guards unsaved drafts.
- **Data:** every chart is backed by a real API query; there is no mock data. `dashboard/model.ts` maps filter controls, cross-filters and drill state to backend filters.
- **Public and embed views** use the same canvas through a `publicSource`. It sends the share token plus an `X-Share-Access` grant for password-protected shares.

## 5. Design decisions

| Decision | Why |
|---|---|
| DuckDB over Parquet instead of a warehouse | Sub-50 ms aggregates at 1M rows on one node (measured) and no extra service. Upgrade path: move hot tenants to a dedicated query service. |
| One image, three roles | One build, identical code in every role, simple rollback. |
| Postgres sessions (opaque token, hash stored) | Instant revocation and a "sign out other sessions" option, no JWT key rotation problem. |
| DB commit before response (`get_db` function scope) | Read-your-writes across API replicas (see the readiness report, defect 1). |
| Expand-only migrations | The previous image keeps working on the new schema, so rollback never needs a DB downgrade. |

## 6. Known architectural limits

- **Query capacity:** analytic queries run in the API process (DuckDB thread pool, `DUCKDB_THREADS`). Capacity scales with API replicas. Very large tenants would need a separate query tier.
- **Single beat:** beat must run as exactly one replica. Its ticks are idempotent, so a brief double-run is harmless, but two replicas are not supported.
- **Dataset size:** the row cap is `MAX_ROWS` (default 1M) per dataset version.
