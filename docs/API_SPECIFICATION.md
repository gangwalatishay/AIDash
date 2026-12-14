# API Specification

Base path `/api`. JSON in and out. The machine-readable OpenAPI 3 schema is served by the running API at `/openapi.json` (interactive docs at `/docs`). The route tables below were generated from that schema and list all 111 operations; regenerate after API changes (see DEPLOYMENT.md, "Docs upkeep").

## Conventions

| Topic | Rule |
|---|---|
| Auth | Session cookie `aidash_session` (HttpOnly). Obtain via `POST /api/auth/register`, `/login` or OIDC. |
| Two-factor | If the account has 2FA on, `/login` returns `{"mfa_required": true, "mfa_token"}` and sets no cookie; complete with `POST /api/auth/login/mfa {"mfa_token", "code"}` or `{"mfa_token", "recovery_code"}`. |
| Intelligence | `GET …/datasets/{id}/intelligence/{sales|inventory|finance}` (finance accepts `?as_of=YYYY-MM-DD` for ageing). Sales returns `{status, period, kpis[], trend, breakdowns[], concentration[], targets, findings[], evidence[], assumptions[], limitations[], roles_used}`. Every finding lists evidence ids; each evidence item is a replayable query spec with its rows. `GET/PUT …/datasets/{id}/semantic` reads/overrides column roles (`{"roles": {"revenue": "Net Sales", "region": null}, "reset": ["customer"], "demand_dataset_id": "<uuid>"}`; `demand_dataset_id` links a sales dataset as inventory demand, same organization only). |
| AI analyst (experimental) | `POST …/datasets/{id}/analyst {"question", "history": [{"role": "user"|"assistant", "text"}]}` → `{status: answered|unverified|incomplete|declined, answer, followups[], evidence[], calculations[], unverified?[], model}`. `409 {"detail": {"reason": "not_configured"|"disabled"}}` when no API key or the org setting `ai_analyst` is off; `503` when the model provider is unavailable. Viewer role or higher; 30 questions per user per hour. |
| Recommendations | `GET …/datasets/{id}/recommendations` → `{recommendations: [{key, module, title, status, finding, evidence[], evidence_items[], impact{summary, amount, kind}, action, confidence{level, reasons[]}, assumptions[], records{title, columns, rows}, decision?}], method: "rules"}`. `PUT …/recommendations/decision {"key", "status": "open|accepted|dismissed|done", "note"}` (editor; audited as `recommendation.<status>`). |
| Forecast | `GET …/datasets/{id}/forecast?metric=revenue|quantity|orders|expense&horizon=1-30&granularity=day|week|month|quarter` → `{status, method, method_description, reliability, reliability_reason, accuracy{mape, mae, mase, backtest_predictions, origins}, compared[], history[], points[{period, label, value, low, high}], anomalies[], evidence[], assumptions[]}`. |
| Data connections | `GET …/connectors` → catalog (`status: implemented|experimental|planned`, `fields[]` with `secret` flags). `GET|POST …/connections`, `PATCH|DELETE …/connections/{id}` (admin; `settings` values are split into config and encrypted secrets; responses carry `secrets_set`, never values; blank secrets on PATCH keep the stored one). `POST …/connections/{id}/test` → `{ok, message, streams, connection}`. `GET …/connections/{id}/streams`. `POST …/connections/{id}/import {stream, workspace_id, sync, interval_minutes 15–10080, mode replace|append, cursor_column?, target_dataset_id?}` → `{upload, rows, columns}`; then the normal `…/uploads/{id}/ingest`. Connector failures → 502 with a safe message. |
| Business actions | `GET …/actions?status=&dataset_id=` → `{actions[], counts{status: n}, note}`. `GET …/actions/{id}`. `POST …/actions {kind: purchase_request|collection_followup|task, title, payload, dataset_id?, assignee_id?, due_date?}` (editor). `POST …/datasets/{id}/recommendations/action {key}` → draft from a recommendation (409 `{message, action_id}` if one is open). `PATCH …/actions/{id}` (drafts only; `payload.source` is ignored). `POST …/actions/{id}/{submit|approve|reject|revise|complete|cancel} {note}`: approve/reject are admin-only, reject needs a note, illegal transitions → 409, requester self-approval → 403 unless sole admin. `GET …/actions/{id}/export.csv` (approved/done only). |
| CSRF | Every non-GET request needs header `X-CSRF-Token` = value of cookie `aidash_csrf`. |
| Tenancy | Tenant routes are under `/api/orgs/{org_id}/…`; membership and role are checked on every call. Resources from another org return **404**. |
| Roles | `viewer` (read, query, filter, export) < `editor` (upload, edit datasets/dashboards, alerts, schedules) < `admin` (members, sharing, integrations, settings, deletion). |
| Errors | `{"detail": string}`; validation errors 422 (`detail` may be `{message, position}` for formulas); 401 unauthenticated, 403 role, 404 not found / other tenant, 409 conflict (stale dashboard `revision`, dataset still processing), 410 expired share, 413 file too large, 429 rate limited (with `Retry-After`), 504 query timeout. |
| Async jobs | Ingestion, exports and reports return immediately; poll the resource (`version.status`: pending → processing → ready / needs_mapping / failed; `export.status`: queued → running → ready / failed). |
| Public shares | `/api/public/shares/{token}/…` — no session; password-protected shares need header `X-Share-Access` from `POST …/unlock`. |
| Rate limits | `RATE_LIMIT_API_PER_MIN` per user, `RATE_LIMIT_AUTH_PER_MIN` per IP on auth routes. |

### Core request bodies

* **Widget query** `POST /api/orgs/{org}/datasets/{id}/query` — `{"type": "line|bar|kpi|…", "spec": {"dimensions": [{"field", "granularity?"}], "breakdown?": {"field"}, "measures": [{"field"|"calc", "agg"}], "filters": [Filter], "sort?", "limit?"}, "version_id?"}`
* **Filter** — `{"field", "op": "in|not_in|eq|neq|gt|gte|lt|lte|between|contains|not_contains|starts_with|is_null|not_null|date_range|period|relative", "values?"|"value?"}`
* **Ingest** `POST /uploads/{id}/ingest` — `{"sheets": [name], "combine": bool, "selection": {header_row, …}, "mode": "new|replace|append", "target_dataset_id?", "dataset_name?"}`
* **Drift mapping** `POST /datasets/{id}/versions/{vid}/mapping` — `{"mapping": {"new column": "old column"}, "ignore_missing": bool}`
* **Alert condition** — `{"type": "threshold", "op": "lt|lte|gt|gte", "threshold": n}` or `{"type": "change", "direction": "drop|rise", "pct": n}` (metric needs `time_field` + `period`)
* **Schedule** — `{"cron", "timezone", "format": "pdf|pptx", "channels": {"emails": [...], "slack_webhook?"}}`; dashboard must be published.

## Routes


### auth

| Method | Path | Summary |
|---|---|---|
| POST | `/api/auth/register` | Register |
| POST | `/api/auth/login` | Login |
| POST | `/api/auth/login/mfa` | Login Mfa |
| POST | `/api/auth/mfa/setup` | Mfa Setup |
| POST | `/api/auth/mfa/enable` | Mfa Enable |
| POST | `/api/auth/mfa/recovery-codes` | Mfa Recovery Codes |
| POST | `/api/auth/mfa/disable` | Mfa Disable |
| POST | `/api/auth/logout` | Logout |
| GET | `/api/auth/me` | Me |
| DELETE | `/api/auth/me` | Delete Account |
| PATCH | `/api/auth/me` | Update Me |
| POST | `/api/auth/change-password` | Change Password |
| POST | `/api/auth/verify-email` | Verify Email |
| POST | `/api/auth/resend-verification` | Resend Verification |
| POST | `/api/auth/forgot-password` | Forgot Password |
| POST | `/api/auth/reset-password` | Reset Password |
| GET | `/api/auth/sessions` | List Sessions |
| DELETE | `/api/auth/sessions/{session_id}` | Revoke Session |
| GET | `/api/auth/providers` | Providers |
| GET | `/api/auth/oidc/{provider}/start` | Oidc Start |
| GET | `/api/auth/oidc/{provider}/callback` | Oidc Callback |

### exports

| Method | Path | Summary |
|---|---|---|
| GET | `/api/exports/download` | Download |

### inbound

| Method | Path | Summary |
|---|---|---|
| POST | `/api/inbound/email` | Inbound Email |

### integrations

| Method | Path | Summary |
|---|---|---|
| GET | `/api/integrations/callback/{provider}` | Oauth Callback |

### invitations

| Method | Path | Summary |
|---|---|---|
| GET | `/api/invitations/{token}` | Preview Invite |
| POST | `/api/invitations/{token}/accept` | Accept Invite |

### orgs

| Method | Path | Summary |
|---|---|---|
| POST | `/api/orgs` | Create Org |
| GET | `/api/orgs/{org_id}` | Get Org |
| PATCH | `/api/orgs/{org_id}` | Update Org |
| DELETE | `/api/orgs/{org_id}` | Delete Org |

### orgs/actions

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/actions` | List Actions |
| POST | `/api/orgs/{org_id}/actions` | Create Action |
| GET | `/api/orgs/{org_id}/actions/{action_id}` | Get Action |
| PATCH | `/api/orgs/{org_id}/actions/{action_id}` | Update Action |
| POST | `/api/orgs/{org_id}/actions/{action_id}/{event}` | Transition |
| GET | `/api/orgs/{org_id}/actions/{action_id}/export.csv` | Export Action |

### orgs/alerts

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/alerts` | List Alerts |
| POST | `/api/orgs/{org_id}/alerts` | Create Alert |
| PATCH | `/api/orgs/{org_id}/alerts/{alert_id}` | Update Alert |
| DELETE | `/api/orgs/{org_id}/alerts/{alert_id}` | Delete Alert |
| POST | `/api/orgs/{org_id}/alerts/{alert_id}/test` | Test Alert |
| GET | `/api/orgs/{org_id}/alerts/{alert_id}/events` | Alert Events |

### orgs/audit-logs

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/audit-logs` | Audit Logs |

### orgs/connections

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/connections` | List Connections |
| POST | `/api/orgs/{org_id}/connections` | Create Connection |
| PATCH | `/api/orgs/{org_id}/connections/{connection_id}` | Update Connection |
| DELETE | `/api/orgs/{org_id}/connections/{connection_id}` | Delete Connection |
| POST | `/api/orgs/{org_id}/connections/{connection_id}/test` | Test Connection |
| GET | `/api/orgs/{org_id}/connections/{connection_id}/streams` | List Streams |
| POST | `/api/orgs/{org_id}/connections/{connection_id}/import` | Import Stream |

### orgs/connectors

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/connectors` | List Connectors |

### orgs/dashboards

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/dashboards` | List Dashboards |
| POST | `/api/orgs/{org_id}/dashboards` | Create Dashboard |
| GET | `/api/orgs/{org_id}/dashboards/{dashboard_id}` | Get Dashboard |
| PATCH | `/api/orgs/{org_id}/dashboards/{dashboard_id}` | Update Dashboard |
| DELETE | `/api/orgs/{org_id}/dashboards/{dashboard_id}` | Delete Dashboard |
| PUT | `/api/orgs/{org_id}/dashboards/{dashboard_id}/draft` | Save Draft |
| POST | `/api/orgs/{org_id}/dashboards/{dashboard_id}/publish` | Publish |
| POST | `/api/orgs/{org_id}/dashboards/{dashboard_id}/discard-draft` | Discard Draft |
| POST | `/api/orgs/{org_id}/dashboards/{dashboard_id}/duplicate` | Duplicate |
| GET | `/api/orgs/{org_id}/dashboards/{dashboard_id}/shares` | List Shares |
| POST | `/api/orgs/{org_id}/dashboards/{dashboard_id}/shares` | Create Share |
| DELETE | `/api/orgs/{org_id}/dashboards/{dashboard_id}/shares/{share_id}` | Revoke Share |
| GET | `/api/orgs/{org_id}/dashboards/{dashboard_id}/shares/{share_id}/access` | Share Access |

### orgs/datasets

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/datasets` | List Datasets |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}` | Get Dataset |
| PATCH | `/api/orgs/{org_id}/datasets/{dataset_id}` | Update Dataset |
| DELETE | `/api/orgs/{org_id}/datasets/{dataset_id}` | Remove Dataset |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/versions` | List Versions |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/versions/{version_id}` | Get Version |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/versions/{version_id}/mapping` | Resolve Mapping |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/versions/{version_id}/restore` | Restore Version |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/versions/{version_id}/retry` | Retry Version |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/compare` | Compare Versions |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/raw-preview` | Raw Preview |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/recipe/preview` | Preview Recipe |
| PUT | `/api/orgs/{org_id}/datasets/{dataset_id}/recipe` | Save Recipe |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/query` | Query Dataset |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/records` | Dataset Records |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/fields/{field}/values` | Field Values |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/fields/{field}/range` | Field Range |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/insights` | Dataset Insights |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/calculated-fields/validate` | Validate Calc |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/calculated-fields` | Create Calc |
| PATCH | `/api/orgs/{org_id}/datasets/{dataset_id}/calculated-fields/{calc_id}` | Update Calc |
| DELETE | `/api/orgs/{org_id}/datasets/{dataset_id}/calculated-fields/{calc_id}` | Delete Calc |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/generate-dashboard` | Generate Dashboard |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/inbound-email` | Enable Inbound |
| DELETE | `/api/orgs/{org_id}/datasets/{dataset_id}/inbound-email` | Disable Inbound |
| PUT | `/api/orgs/{org_id}/datasets/{dataset_id}/sync` | Configure Sync |
| DELETE | `/api/orgs/{org_id}/datasets/{dataset_id}/sync` | Disable Sync |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/semantic` | Get Semantic |
| PUT | `/api/orgs/{org_id}/datasets/{dataset_id}/semantic` | Put Semantic |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/intelligence/sales` | Sales Intelligence |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/intelligence/inventory` | Inventory Intelligence |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/intelligence/finance` | Finance Intelligence |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/analyst` | Ask Analyst |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/recommendations` | Recommendations |
| PUT | `/api/orgs/{org_id}/datasets/{dataset_id}/recommendations/decision` | Decide |
| GET | `/api/orgs/{org_id}/datasets/{dataset_id}/forecast` | Forecast |
| POST | `/api/orgs/{org_id}/datasets/{dataset_id}/recommendations/action` | Draft From Rec |

### orgs/exports

| Method | Path | Summary |
|---|---|---|
| POST | `/api/orgs/{org_id}/exports` | Create Export |
| GET | `/api/orgs/{org_id}/exports/{export_id}` | Get Export |

### orgs/integrations

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/integrations` | List Integrations |
| GET | `/api/orgs/{org_id}/integrations/{provider}/connect` | Connect |
| DELETE | `/api/orgs/{org_id}/integrations/{integration_id}` | Disconnect |
| GET | `/api/orgs/{org_id}/integrations/{integration_id}/files` | List Files |
| POST | `/api/orgs/{org_id}/integrations/{integration_id}/import` | Import File |

### orgs/intelligence

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/intelligence/modules` | List Modules |

### orgs/invitations

| Method | Path | Summary |
|---|---|---|
| POST | `/api/orgs/{org_id}/invitations` | Invite |
| DELETE | `/api/orgs/{org_id}/invitations/{invitation_id}` | Revoke Invite |

### orgs/members

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/members` | List Members |
| PATCH | `/api/orgs/{org_id}/members/{member_id}` | Change Role |
| DELETE | `/api/orgs/{org_id}/members/{member_id}` | Remove Member |

### orgs/notifications

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/notifications` | Notifications |

### orgs/schedules

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/schedules` | List Schedules |
| POST | `/api/orgs/{org_id}/schedules` | Create Schedule |
| PATCH | `/api/orgs/{org_id}/schedules/{schedule_id}` | Update Schedule |
| DELETE | `/api/orgs/{org_id}/schedules/{schedule_id}` | Delete Schedule |
| POST | `/api/orgs/{org_id}/schedules/{schedule_id}/run` | Run Schedule Now |
| GET | `/api/orgs/{org_id}/schedules/{schedule_id}/runs` | Schedule Runs |

### orgs/uploads

| Method | Path | Summary |
|---|---|---|
| POST | `/api/orgs/{org_id}/uploads` | Upload Files |
| GET | `/api/orgs/{org_id}/uploads` | List Uploads |
| GET | `/api/orgs/{org_id}/uploads/{upload_id}` | Get Upload |
| DELETE | `/api/orgs/{org_id}/uploads/{upload_id}` | Delete Upload |
| GET | `/api/orgs/{org_id}/uploads/{upload_id}/preview` | Preview Upload |
| POST | `/api/orgs/{org_id}/uploads/{upload_id}/ingest` | Ingest Upload |
| POST | `/api/orgs/{org_id}/uploads/{upload_id}/retry` | Retry Upload |

### orgs/workspaces

| Method | Path | Summary |
|---|---|---|
| GET | `/api/orgs/{org_id}/workspaces` | List Workspaces |
| POST | `/api/orgs/{org_id}/workspaces` | Create Workspace |
| PATCH | `/api/orgs/{org_id}/workspaces/{workspace_id}` | Update Workspace |
| DELETE | `/api/orgs/{org_id}/workspaces/{workspace_id}` | Delete Workspace |

### public

| Method | Path | Summary |
|---|---|---|
| GET | `/api/public/shares/{token}` | Open Share |
| POST | `/api/public/shares/{token}/unlock` | Unlock |
| POST | `/api/public/shares/{token}/widgets/{widget_id}/query` | Widget Query |
| POST | `/api/public/shares/{token}/insights` | Insights |
| GET | `/api/public/shares/{token}/fields/{field}/values` | Values |
| GET | `/api/public/shares/{token}/fields/{field}/range` | Frange |
| POST | `/api/public/shares/{token}/records` | Records |
| POST | `/api/public/shares/{token}/exports` | Create Export |
| GET | `/api/public/shares/{token}/exports/{export_id}` | Get Export |
