# Deployment

There is one image (`Dockerfile` at the repo root) with three roles:
- **api:** the default command.
- **worker:** `python -m app.worker`.
- **beat:** `python -m app.beat`, run as exactly one replica.

Configuration comes only from environment variables (`.env.example` documents every variable). In production, use AWS Secrets Manager or SSM.

## 1. Local / single host (docker compose) — verified

```bash
cp .env.example .env            # optional; without it compose runs with development defaults
docker compose up -d --build    # postgres, redis, migrate (one-shot), api, worker, beat, mailpit
open http://localhost:8000      # app;  http://localhost:8025 = Mailpit (captures all email)
docker compose run --rm api python -m app.cli seed --email you@example.com --password 'a-long-password'  # demo data (refused when ENV=production)
docker compose --profile scan up -d clamav   # optional malware scanning, then set CLAMAV_HOST=clamav
```

- `API_PORT=8100 docker compose up -d` changes the host port.
- This exact setup passed the full E2E journey (see PRODUCTION_READINESS_REPORT.md).

**Production on a single VM.** This works only with all of the following:
- `ENV=production`
- strong `SECRET_KEY` and `DATA_ENCRYPTION_KEY`
- `COOKIE_SECURE=true`
- a real SMTP provider
- TLS from a reverse proxy (Caddy/nginx) in front of `api:8000`
- backups of the `pgdata` and `appdata` volumes

The API refuses to start in production with insecure keys.

## 2. AWS reference deployment (scripts provided, **not yet exercised against AWS**)

| Concern | Service |
|---|---|
| Compute | ECS Fargate, three services: `aidash-api` (2+ tasks, 2 vCPU / 4 GB, behind an ALB), `aidash-worker` (2+ tasks, 2 vCPU / 4 GB), `aidash-beat` (exactly 1 task) |
| Database | RDS PostgreSQL 16, Multi-AZ, automated backups (PITR, 7–35 days), encrypted |
| Queue/cache | ElastiCache Redis 7 (cluster mode off), TLS, Multi-AZ replica |
| Storage | S3 bucket (`STORAGE_BACKEND=s3`), versioning on, SSE-KMS (`S3_KMS_KEY_ID`), Block Public Access, lifecycle for noncurrent versions |
| Analytics cache | task ephemeral storage (`ANALYTICS_CACHE_DIR`), 50–200 GB depending on data |
| Secrets | Secrets Manager entry `aidash/prod`: `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `DATA_ENCRYPTION_KEY`, `SMTP_PASSWORD`, optional OAuth and `ANTHROPIC_API_KEY`, `METRICS_TOKEN` |
| Edge | ALB with ACM TLS; AWS WAF (managed rules + rate rule) recommended. The ALB forwards everything to the API; `/metrics` needs `METRICS_TOKEN` and returns 404 in production without one. |
| Email | SES (SMTP interface) or another SMTP provider |
| Observability | CloudWatch Logs (JSON logs), Prometheus scrape of `/metrics` (AMP or self-hosted), OTLP traces (`OTEL_EXPORTER_OTLP_ENDPOINT`, e.g. ADOT collector → X-Ray), Sentry (`SENTRY_DSN`) |
| Images | ECR, pushed by CI with GitHub OIDC (no long-lived AWS keys) |

**IAM:**
- The task role can access only the data bucket prefix and the KMS key.
- The execution role can read only `aidash/prod`.

### One-time setup

1. Create the VPC, private subnets, RDS, ElastiCache, S3 + KMS, ECR and the ALB (Terraform/CDK of your choice).
2. Create the secret `aidash/prod`. Generate the keys with:
   ```bash
   python -c "import secrets;print(secrets.token_urlsafe(48))"                      # SECRET_KEY
   python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"   # DATA_ENCRYPTION_KEY
   ```
   **Back up `DATA_ENCRYPTION_KEY` separately.** Losing it makes all stored data unreadable by design.
3. Register three task definitions from `deploy/aws/taskdef.json`, changing `family`, the command and `portMappings`:
   - `aidash-api`
   - `aidash-worker`, with command `["python","-m","app.worker"]`
   - `aidash-beat`, with command `["python","-m","app.beat"]`
4. Create the ECS services. Enable the **deployment circuit breaker with rollback** and point the ALB health check at `/api/healthz`. Give the worker and beat task definitions container healthchecks `python -m app.cli healthcheck worker` / `healthcheck beat`, as `docker-compose.yml` does.
5. Configure GitHub:
   - `vars.AWS_REGION`, `vars.ECR_REPOSITORY`, and `secrets.AWS_DEPLOY_ROLE_ARN` (an OIDC-trusted role);
   - protect the `production` environment with required reviewers.

### Release pipeline (`.github/workflows/ci.yml`)

1. **backend:** ruff, mypy, pytest with an 80% coverage gate on the engines and security code, pip-audit.
2. **web:** tsc, ESLint, Vitest, build, npm audit.
3. **e2e:** builds the image, boots the compose stack and runs the 16-step Playwright journey.
4. **image** (main only): builds and pushes `ECR:<git sha>`.
5. **deploy** (needs approval): runs `deploy/aws/deploy.sh <image>`, which:
   - registers new task definitions;
   - runs `python -m app.cli migrate` as a one-off task, aborting if it fails;
   - updates the worker, beat and api services;
   - waits for them to stabilise.

## 3. Rollback

- **Automatic:** the ECS circuit breaker returns a service to the previous task definition when new tasks fail their health checks.
- **Manual:** `deploy/aws/rollback.sh` reverts to the previous revision; `deploy/aws/rollback.sh 41` reverts to a specific one.
- **Database:**
  - Migrations are **expand-only**: they add columns and tables and never drop or rename them in the same release. Destructive changes ship two releases later.
  - Rolling back code therefore never requires `alembic downgrade`.
  - If a migration itself is faulty, restore RDS to a point in time just before the deploy (see §4).
- **Compose / single host:** `docker compose up -d` with the previous image tag (`image: aidash:<tag>`).

## 4. Backup, restore and DR

| Target (NFR) | Mechanism |
|---|---|
| RPO ≤ 1 h | RDS PITR (≈5 min RPO) + S3 versioning (objects are immutable per version; new versions never overwrite) |
| RTO ≤ 4 h | restore RDS to a new instance at time T, point `DATABASE_URL` at it, redeploy; S3 objects referenced at T still exist thanks to versioning/no-delete-before-T lifecycle |
| Region loss | optional: RDS cross-region automated backups + S3 CRR to a standby region |

Data and metadata must be consistent: restore the database to time T. All Parquet and upload objects created before T still exist, because deletions of noncurrent versions are delayed (set the lifecycle to ≥ the PITR window).

**Not yet done:** a restore drill. Run one before claiming the RPO/RTO targets.

## 5. Operations

- **Health endpoints:**
  - `/api/healthz` is liveness.
  - `/api/readyz` checks the database, Redis, storage and analytics, and returns 503 when degraded.
- **Metrics:** `aidash_http_request_seconds`, `aidash_query_seconds{kind,cached}`, `aidash_ingest_seconds`, `aidash_jobs_total{job,outcome}`, `aidash_notifications_total`.
- **Suggested alerts:**
  - 5xx rate > 1%
  - p95 query > 300 ms
  - ingestion failures
  - RQ queue depth or age
  - `notification` failures
- **Failed jobs:** `python -m app.cli dead-letters <queue>` and `python -m app.cli requeue-failed <queue>`.
- **Orphaned jobs:** the beat reaper marks versions and exports whose job vanished (for example after a worker crash) as failed, so users can retry.
- **Data connectors:**
  - `CONNECTOR_ALLOW_PRIVATE_NETWORKS` defaults to off in production. Turn it on only if connectors must reach databases or APIs inside your VPC, and then restrict egress with security groups.
  - `CONNECTOR_MAX_ROWS` defaults to 1,000,000; `CONNECTOR_TIMEOUT_S` defaults to 60.
  - Scheduled refreshes run in the existing sync poll job, every `SYNC_POLL_INTERVAL_S` (300 s).
- **Key rotation:**
  - Rotating `SECRET_KEY` invalidates sessions and signed links: users must sign in again.
  - `DATA_ENCRYPTION_KEY` cannot be rotated in place yet. That needs a re-encryption job, which is not implemented.
- **Scaling:**
  - API tasks scale on CPU and p95 latency; queries run in-process, so more API tasks means more query capacity.
  - Workers scale on queue depth.
  - Raise `DUCKDB_MEMORY_LIMIT` / `DUCKDB_THREADS` together with task size.

## 6. Docs upkeep

Regenerate the route tables after API changes: `cd backend && .venv/bin/python -m scripts.gen_api_routes` prints the markdown tables to paste below "## Routes" in `API_SPECIFICATION.md`. Also re-run the benchmarks (`backend/scripts/benchmark.py`, `web/e2e/perf.spec.ts`) before updating the readiness report.
