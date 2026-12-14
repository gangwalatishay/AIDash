# Implementation Plan and Status

**Status legend:**
- **Done:** implemented and covered by automated tests (named where useful).
- **Partial:** works, with the stated gap.
- **Not done:** not implemented.

## Phases (as executed)

1. **Foundations:** auth (sessions, CSRF, verification, reset, OIDC), orgs, workspaces, RBAC, audit log, encryption, storage, observability.
2. **Ingestion engine:** file safety, sheet/header/table detection, inference, profiling, cleaning recipes, versioning, drift mapping, async workers.
3. **Analytics engine:** query spec → DuckDB, KPIs, records, caching; formula engine.
4. **Auto-dashboard:** domain detection, chart recommendation, layout, statistical insights, optional grounded AI narrative.
5. **Collaboration:** dashboards (draft/publish, revisions), shares/embeds, exports, alerts, schedules, notifications, integrations.
6. **Frontend:** 21 screens on real API data, the editor (grid, config panel, filters, undo/redo), and public/embed views.
7. **Verification:** unit, integration, E2E, security and benchmarks; Docker, CI/CD, docs.

Each phase ended with tests, type checks and lint passing.

## Functional requirements

| ID | Status | Notes / evidence |
|---|---|---|
| FR-ING-01 upload xlsx/xls/csv, drag & drop | Done | `test_upload_rejections`, E2E step 3 |
| FR-ING-02 multi-sheet, range, merged cells | Done | sheet selection, header-row/table-bounds controls, merged cells filled; `test_multi_sheet_separate_datasets` |
| FR-ING-03 cloud sync + email-to-ingest | Partial | Email-to-ingest done (`test_email_to_ingest`). Google Drive / OneDrive / SharePoint connectors exist but need OAuth credentials; they show "Not configured" until set and were **not tested against the real providers**. |
| FR-ING-04 schema inference | Done | date, currency, percentage, int/float, category, geo, identifier; `test_ingest_engine.py` |
| FR-ING-05 profiling & cleaning UI | Done | health summary + one-click fixes + recipe editor with live preview |
| FR-ING-06 schema drift mapping | Done | `test_versioning_append_replace_drift_restore`, mapping dialog |
| FR-GEN-01 one-click dashboard | Done | generated on first ingest; E2E step 6 |
| FR-GEN-02 chart recommendation | Done | line/area, bar/column/donut, scatter/combo, KPI with period delta, choropleth/bubble map |
| FR-GEN-03 insights (NLG) | Done | statistical insights always on; AI narrative opt-in with `ANTHROPIC_API_KEY` and number-grounding check |
| FR-GEN-04 domain detection | Done | sales, finance, inventory, marketing, HR …; `test_analytics_engine.py` |
| FR-CUST-01 drag & drop grid | Done | react-grid-layout |
| FR-CUST-02 live widget editor | Done | type switch, dimensions/breakdown, all listed aggregations, titles, axis labels, number format, palettes |
| FR-CUST-03 global & widget filters | Done | date range, multi-select, numeric range, search; per-widget scope |
| FR-CUST-04 cross-filter & drill-down | Done | year → quarter → month → day; `model.test.ts` |
| FR-CUST-05 calculated fields | Done | no-eval formula engine; `test_formula.py`, E2E step 9 |
| FR-CUST-06 undo/redo & draft | Done | `editorStore.test.ts`; draft/publish with revision conflict detection |
| FR-TRK-01 snapshots & comparison | Done | immutable versions, compare dialog, restore |
| FR-TRK-02 threshold alerts | Done | threshold and % change, email/Slack; `test_alerts_and_delivery`, `test_alert_fires_on_new_snapshot` |
| FR-TRK-03 target lines | Done | Static targets (value + label) and **data-driven targets** (a quota column aggregated per category/period, `spec.target`) on KPI cards and charts, in the app and in PDF/PPTX/PNG/CSV exports (`test_export_renders_editor_target_lines`, `test_data_driven_target_per_category_and_kpi`, `test_exports_with_data_driven_targets`). A target can't be combined with a breakdown (rejected with a clear message). |
| FR-COL-01 RBAC | Done | `test_viewer_permissions`, E2E step 14 |
| FR-COL-02 share/embed | Done | workspace links, password/expiring public links, iframe embeds with origin allow-list |
| FR-COL-03 exports | Done | PDF/PPTX dashboard (with live filters), PNG/CSV widgets; `test_exports_respect_filters` |
| FR-COL-04 scheduled digests | Done | cron + timezone, email/Slack; `test_scheduled_reports` |

## Edge cases (FRD §4)

| Case | Status |
|---|---|
| Corrupted / password-protected files | Done: detected early with an actionable message |
| Title banners, subtotal rows | Done: header-row detection plus a "remove subtotals" cleaning step |
| Pivoted crosstab layouts | Done: profiling flags ≥3 period-named numeric columns as a crosstab, and the `unpivot` cleaning step turns them into label/value rows; month labels such as "Jan 2024" become dates (`test_unpivot_crosstab`, `test_profile_flags_crosstab_and_unpivot_clears_it`) |

## Remaining work (prioritised)

1. **Verification:**
   - Load test toward 1,000 concurrent users (k6/Locust against an AWS staging environment).
   - Restore drill for RPO/RTO.
   - First real run of the CI and the AWS deploy and rollback.
2. **Connectors:**
   - End-to-end tests with real Google and Microsoft test tenants.
   - A PostgreSQL run over TLS (`verify-full`).
   - Named vendor connectors (Shopify, Square, QuickBooks, Xero, Salesforce, HubSpot, MySQL/SQL Server). These need vendor developer accounts.
3. **AI analyst:** a run against the live model with an evaluation set (grounding rate, refusals, latency, cost) before removing the *experimental* label.
4. **Account security:** SAML/SCIM for enterprise. (TOTP two-factor authentication is done; see below.)
5. **Key rotation:** a `DATA_ENCRYPTION_KEY` re-encryption job. It must also cover connection secrets and MFA secrets.
6. **Penetration test:** an external pentest before general availability. Give priority to the SSRF guard and the connector paths.

## Account security additions

| Item | Status | Evidence |
|---|---|---|
| TOTP two-factor authentication (password accounts) | Done | RFC 6238 (SHA-1, 6 digits, 30 s, ±1 step), secret encrypted at rest, codes single-use (replay rejected), 10 hashed single-use recovery codes, password + second factor to disable, per-account attempt limits, audit events. Login returns a 5-minute signed challenge instead of a session until the code is verified. `test_totp_rfc6238_vector_and_replay`, `test_mfa_enrolment_login_recovery_and_disable`, E2E `e2e/mfa.spec.ts`. Google/Microsoft sign-in relies on the provider's own MFA. |
| Failed sign-in audit survives the request rollback | Done | `audit(..., durable=True)`; `test_failed_sign_in_is_audited_despite_rollback` |

## Product expansion: business intelligence platform

The Excel/CSV-to-dashboard platform above stays the foundation. The expansion adds a business semantic layer and domain modules on top of the same validated query engine. Status uses three labels, shown identically in the UI (`GET /api/orgs/{org}/intelligence/modules`, `app/engine/intel/registry.py`):

- **Implemented:** built, tested, available.
- **Experimental:** available but labelled as such in the UI; results need review.
- **Planned:** not built; the UI never presents it as available.

Shared rules for every implemented module: comparisons use the latest *complete* period. A latest period counts as complete when the data reaches as far into it as it did into earlier periods, so monthly entries dated the 15th are complete but daily sales that stop on the 21st are not. Every figure comes from validated query specs returned as evidence. Results are cached per snapshot + role mapping + engine version (`ENGINE_VERSION`).

| Module (priority) | Status | Notes |
|---|---|---|
| Business semantic layer (column → business role) | Implemented | 32 roles across time, sales, entities, inventory and finance. Rule-based inference with a confidence score; users override per dataset (`PUT …/semantic`, editors only, audited). `test_role_inference_*`, `test_user_overrides_win_and_are_validated`. |
| 1. Sales intelligence | Implemented | Revenue, orders, AOV, units, gross profit and margin for the latest complete period vs the previous one (partial periods excluded and stated); trend; performance by product, category, customer, segment, salesperson, region and channel, with share and change; biggest risers and fallers; customer/product concentration (top 20%); target attainment. Every finding cites the executed query specs ("evidence"), shown in the UI under "How this was calculated". Numbers are checked against independently computed totals (`test_sales_analysis_numbers_match_independent_calculation`, API test, E2E `e2e/intelligence.spec.ts`). Sales forecasting is part of module 6. |
| 2. Inventory intelligence | Implemented | Needs product + stock on hand. Stock value (from unit cost or a value column), ageing buckets by last movement or sale, dead (>180 days idle) and slow-moving (91–180) stock, negative-stock warning. With a **linked sales dataset** (matched on trimmed, case-folded product code, same organization only): demand per day over the last 90 days, days of cover, stock-out risk (cover < lead time or at reorder point), overstock (>180 days cover), **reorder suggestions for review** (demand × (lead time + 30 days) − on hand, at least the reorder point; never ordered automatically), annualised turnover, ABC classes. `test_inventory_*` with hand-computed expectations; API test incl. cross-tenant link refusal; E2E `e2e/inventory.spec.ts`. Limits: no safety stock, open purchase orders or seasonality; per-location stock is summed per item. |
| 3. Financial intelligence | Implemented | Sections run when their roles exist: P&L (revenue, COGS, expenses → gross/net profit and margins; latest complete period vs previous; trend), expenses by category with risers, budget vs actual (overall and per line; overspend >10% flagged), receivables/payables ageing (open balance by due-date bucket via separate date-filtered queries; largest overdue balances; as-of = latest date in the data or `?as_of=`). Context rules map a bare "Amount" next to an expense category to *expense*, and "Actual" next to "Budget" to *expense*, at lowered confidence. Cash flow needs bank data: stated, not inferred. `test_finance_*`, API test, E2E `e2e/finance.spec.ts`. |
| 4. Conversational AI analyst | **Experimental** | Claude (manual tool-use loop, `app/services/analyst.py`) can call only four tools (`app/engine/analyst/tools.py`): `run_query` (a validated query spec; unknown keys stripped, ≤200 rows, ≤12 queries per question), `field_values`, `calculate` (percent change / difference / ratio / share / sum / average whose operands must be cells of earlier results) and `business_findings` (the sales/inventory/finance modules). No SQL and no access beyond the one dataset, in the caller's tenant. **Grounding** (`app/engine/analyst/grounding.py`): every number in the answer must round to a computed value at its displayed precision (or come from the question; years and counts ≤10 allowed). Otherwise the model gets one correction and then the answer is **withheld**; only the evidence is shown. Answers cite `[e1]`/`[c1]`, and the UI opens the query, filters and rows behind each citation. Opt-in per org (`ai_analyst`, admin only) and only with `ANTHROPIC_API_KEY`; audit `analyst.question` without the question text. Tests: grounding rules, tool sandbox, the loop with a scripted fake model (answer, correction, rejection, tool errors, step limit), API permissions and tenant isolation, and UI E2E (real disabled state; answer rendering with **mocked** API responses). **Not verified against the live model**: no API key was available in this environment, so answer quality is unmeasured. That is why it is labelled Experimental. |
| 5. Evidence-backed recommendations | Implemented | `app/engine/intel/recommend.py`: deterministic rules over the module reports (no AI). Each recommendation has finding, evidence (query ids plus the queries themselves), business impact (computed amount where possible: purchase value, capital tied up, excess stock, revenue change, overdue cash, overspend), recommended action, confidence (high/medium/low with reasons: history length, product-match rate, default lead times, single-period comparisons) and assumptions/limitations, plus the records concerned. Preconditions are enforced: no trend recommendations without two complete periods, no reorder without linked demand. People accept, dismiss, close or reopen (editor; stored in `recommendation_decisions`, audited); decided items sort last. Tests: `test_recommendations_*` with hand-computed impacts, API decision lifecycle and permissions, E2E accept flow in `inventory.spec.ts`. |
| 6. Forecasting | Implemented (statistical) | `app/engine/intel/forecast.py`, written in plain Python with no new dependency. It forecasts revenue, units, orders or expenses per day, week, month or quarter. Five explainable methods: naive, seasonal naive, moving average, Holt linear trend, and additive Holt-Winters (only with ≥2 seasons + 4 periods). The method is chosen by **rolling-origin backtest** (lowest MAE). The 80% band comes from backtest errors at each horizon. Reliability is *good*, *moderate* or *low*, from MAPE and from MASE against naive; a method that doesn't beat naive is always *low*. Forecasts are refused with <8 complete periods. Partial latest periods are excluded and gaps count as zero (both stated). Unusual periods are flagged with a robust z-score. Tests: seasonal recovery with interval coverage on held-out data, noise rated low, trend extrapolation, anomaly detection, dataset weekly totals vs independent sums, API validation; E2E in `intelligence.spec.ts`. **Not built:** churn prediction, cash forecasting (needs bank data), per-product demand forecasts, ML models (to evaluate only when enough history exists). |
| 7. Data connectors | Implemented: framework, REST/JSON, PostgreSQL. Planned: named vendors | `app/connectors/`: a reusable framework. A connector declares its settings (secret fields marked), tests a configuration, lists streams and extracts one stream to CSV. The CSV then goes through the **normal ingestion pipeline**: inference, profiling, cleaning recipe, versions.<br><br>**REST/JSON:** bearer or API-key auth, records path, page/offset/next-link pagination, incremental cursor parameter; one level of nesting is flattened.<br><br>**PostgreSQL:** lists readable tables and views, read-only session with a statement timeout, server-side cursor, identifier-quoted table names (no user SQL), incremental by cursor column.<br><br>**Connections:** stored in `data_connections`. Secrets are encrypted and never returned; admins manage connections, editors import. The test status is shown; nothing is shown as connected unless the last test passed.<br><br>**Scheduled refresh:** 15 min to 7 days, replace or append-new-rows. Append requires a cursor, and an empty incremental pull creates no version. Runs in the existing sync poll job.<br><br>**Safety:** SSRF guard refuses private, loopback, link-local and metadata addresses in production unless `CONNECTOR_ALLOW_PRIVATE_NETWORKS=true`. HTTPS and SSL are required in production; no redirects; host pinning on pagination; caps on page and row counts. Audited create, update, test, delete and import.<br><br>**UI:** Settings → Data connections (planned vendors labelled *Planned*, cannot be configured), and Upload → Import from a data connection.<br><br>**Tests:** `tests/test_connectors.py` covers a local mock API, the real Postgres read-only check, injection attempts, SSRF hosts, the secret lifecycle, incremental sync and tenant isolation; E2E `connections.spec.ts`.<br><br>**Planned:** Shopify, Square, QuickBooks, Xero, Salesforce, HubSpot, MySQL/SQL Server. These need vendor OAuth apps and sandbox accounts to build and verify. |
| 8. Approved business actions | Implemented (records and approval only; no external execution) | `app/engine/intel/actions.py`, `app/api/actions.py`, table `business_actions`.<br><br>**Kinds:** purchase request (lines: product, quantity, unit cost, totals, supplier), collection follow-up (accounts and amounts), and task (description, assignee, due date).<br><br>**Drafting:** from a recommendation (reorder → purchase request, overdue → follow-up, everything else → task) or by hand. A recommendation-based draft keeps a **frozen copy of the recommendation**: finding, impact, confidence, assumptions, evidence ids and dataset version. Clients cannot overwrite it.<br><br>**Lifecycle:** draft → pending → approved \| rejected → done, with cancel and revise. Only drafts are editable. Rejecting requires a reason.<br><br>**Approval:** admins only. The requester cannot approve their own request, unless they are the organization's only admin; then it is flagged *self-approved*.<br><br>**Record-keeping:** every step goes into the action's history and the audit log. Approved purchase requests and follow-ups export as CSV, with the approver stamped. Drafting from a recommendation marks it accepted, and duplicate open drafts are refused.<br><br>**Nothing is executed externally.** No orders, payments, emails to customers or writes to other systems; the UI and the API say so.<br><br>**UI:** Automation → Actions (tabs, detail dialog with line editor, history), and *Draft action* on recommendations.<br><br>**Tests:** `tests/test_actions.py` covers the state machine, validation (NaN, negative, oversized), the frozen source against forgery, segregation of duties, sole-admin self-approval, export gating, audit and tenant isolation; the cross-tenant sweep covers the new routes; E2E `actions.spec.ts`. |
