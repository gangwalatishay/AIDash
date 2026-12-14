# Database Design

**Where the data lives:**
- Postgres 16 holds metadata and control-plane data. Migrations: `backend/alembic/versions` (`0001_initial_schema`, `0002_audit_append_only`).
- Tabular data is **not** stored in Postgres. It lives in encrypted Parquet files in object storage, referenced by `dataset_versions.parquet_key`.

**Conventions:**
- UUID primary keys.
- `created_at timestamptz`.
- JSONB for flexible configuration.
- Every tenant-owned table carries `org_id` (indexed). **Every query filters by `org_id` from the authenticated context.** IDOR tests enforce this.

## Entity overview

```
organizations ─┬─ memberships ── users ─┬─ user_sessions
               │                        ├─ user_tokens (verify / reset)
               │                        └─ oauth_accounts
               ├─ invitations
               ├─ workspaces ─ datasets ─┬─ dataset_versions (immutable snapshots) ── uploads
               │                         ├─ calculated_fields
               │                         ├─ dashboards ─┬─ shares ── share_access_logs
               │                         │              ├─ exports
               │                         │              └─ report_schedules ── report_runs
               │                         └─ alerts ── alert_events
               ├─ integrations (encrypted OAuth tokens)
               ├─ notification_deliveries
               └─ audit_logs (append-only)
```

## Tables

| Table | Purpose | Notable columns / constraints |
|---|---|---|
| `users` | accounts | `email` (indexed, case-normalised), `password_hash` (Argon2id, null for SSO-only), `email_verified_at`, `preferences` |
| `user_sessions` | login sessions | `token_hash` (SHA-256 of an opaque cookie token; the raw token is never stored), `expires_at`, `revoked_at`, `ip`, `user_agent` |
| `user_tokens` | email verification / password reset | `purpose`, `token_hash`, `expires_at`, `used_at` (single use) |
| `oauth_accounts` | Google/Microsoft sign-in | unique `(provider, subject)` |
| `organizations` | tenants | unique `slug`; `settings` (currency, timezone, default invite role, sharing/AI toggles) |
| `memberships` | RBAC | unique `(org_id, user_id)`; `role` ∈ admin, editor, viewer |
| `invitations` | pending invites | unique `token_hash`; `expires_at`, `accepted_at`, `revoked_at`; the accepting email must match |
| `workspaces` | grouping inside an org | |
| `uploads` | received files | `sha256`, `storage_key` (encrypted object), `status` (inspecting → awaiting_selection → ingesting → completed / needs_mapping / failed), `scan_status`, `sanitization`, `inspection` (detected sheets/headers), `target_dataset_id`, `target_mode` |
| `datasets` | logical dataset | `current_version_id`, `recipe` (cleaning steps), `source_selection`, `sync` (cloud source), `inbound_token_hash` (email-to-ingest) |
| `dataset_versions` | immutable snapshots | unique `(dataset_id, version_number)`; `mode` (initial/replace/append/recipe/restore), `status` (pending/processing/ready/needs_mapping/failed), `staging_key`, `parquet_key`, `schema`, `base_schema`, `profile`, `drift`, `column_mapping`, `timings`, `attempts` |
| `calculated_fields` | formulas | unique `(dataset_id, name)`; `expression`, `kind` (row/aggregate), `result_type`, `auto_generated` |
| `dashboards` | dashboards | `draft_config`, `published_config`, `revision` (optimistic concurrency), `has_unpublished_changes`, `domain` |
| `shares` | public links / embeds | `token_hash` (lookup), `token_encrypted` (so admins can re-copy the link), `password_hash`, `expires_at`, `revoked_at`, `allowed_origins`, `allow_export`, `allow_underlying_data`, `access_count` |
| `share_access_logs` | access audit for shares | `ip_hash` (hashed, not raw IP), `user_agent`, `outcome` |
| `exports` | async export jobs | `format`, `params` (filters), `status` (queued/running/ready/failed), `storage_key` |
| `alerts` / `alert_events` | threshold/change alerts | `metric`, `condition` (JSONB), `channels`, `state`, `last_value`; events record each evaluation that changes state |
| `report_schedules` / `report_runs` | scheduled digests | `cron`, `timezone`, `format` (pdf/pptx), `next_run_at` (index `ix_report_schedules_due`), run `status` (queued/running/success/failed) |
| `notification_deliveries` | outbound email/Slack | `status` (pending/sent/failed/skipped), `payload_encrypted`, `attempts` |
| `integrations` | cloud-drive connections | `tokens_encrypted` (AES-GCM, tenant key) |
| `audit_logs` | security audit trail | **append-only**: a trigger raises on UPDATE/DELETE (migration 0002); `actor_email` kept so records survive user deletion |

## Concurrency and integrity

- **Version numbers:** allocated under `SELECT … FOR UPDATE` on the dataset row, and protected by a unique constraint.
- **Ingestion:** processing of one dataset is serialised with `pg_advisory_lock(dataset_id)`, so an append always builds on the latest snapshot.
- **Dashboard saves:** they compare `revision`. A stale writer gets 409 instead of a silent overwrite.
- **Job idempotency:**
  - An ingest job on a `ready` version is a no-op.
  - Job IDs include the attempt number.
  - The reaper fails versions and exports whose job no longer exists.

## Data lifecycle

- **Deleting a dataset** removes its versions, its Parquet/staging/upload objects and its dashboards.
- **Deleting an organization** erases every tenant row and object. Audit rows remain, with their content removed.
- **Encryption at rest:**
  - Uploads, Parquet files and cached exports are encrypted with a key derived (HKDF) from `DATA_ENCRYPTION_KEY` and the tenant id.
  - Crypto-shredding: destroying the master key renders every object unreadable.
- **Backups:** use RDS automated backups with PITR, plus S3 versioning on the data bucket (see DEPLOYMENT.md). Both stores must be restored to the same point in time.


## Additions for the intelligence layer (migrations 0003–0007)

| Change | Purpose |
|---|---|
| `users.mfa_secret_encrypted`, `mfa_enabled_at`, `mfa_recovery_hashes` (JSONB, SHA-256 hashes), `mfa_last_step` | TOTP two-factor authentication; the secret is encrypted with the app key, and the last step prevents code replay |
| `datasets.semantic` (JSONB) | user overrides of column → business role (`roles`) and links such as `links.demand_dataset_id` |
| `recommendation_decisions` (org_id, dataset_id, key, status, note, decided_by, decided_at; unique `(dataset_id, key)`) | people's decisions on recommendations; cascades with the dataset and the organization |

| `data_connections` (org_id, connector, name, config JSONB, secrets_encrypted, status, last_error, last_tested_at, created_by) — migration 0006 | configured REST/database connectors; datasets that refresh from one keep `sync.connection_id`, `stream`, `mode`, `interval_minutes`, `cursor`, `cursor_column` |

| `business_actions` (org_id, dataset_id, recommendation_key, kind, title, status, payload JSONB, history JSONB, assignee_id, due_date, created_by, decided_by, decided_at, self_approved) — migration 0007 | proposed purchase requests, follow-ups and tasks with an approval workflow; `payload.source` is the frozen recommendation |

All of these migrations are expand-only. `test_migrations_match_models` checks that the migrated schema has no table or column drift from the models.
