# Non-Functional Requirements Document (NFRD)
**Project:** Automated Excel-to-Dashboard & Live Analytics Platform  
**Author:** Software Development Engineering (SDE) Team  
**Version:** 1.0  
**Status:** Draft for Architecture Review  

---

## 1. Purpose
This document specifies the quality attributes, architectural constraints, performance SLAs, security standards, and operational requirements necessary to ensure the Excel-to-Dashboard platform is fast, secure, resilient, and scalable in production.

---

## 2. Performance & Latency (`NFR-PERF`)
Live customization is the core differentiator of this platform; sluggish chart re-renders will directly hurt user adoption.

* **`NFR-PERF-01` Ingestion & Parsing Latency:**
  * Standard files ($\le 10\text{ MB}$ or $\le 50,000$ rows) must be parsed, profiled, and ready for dashboard generation in $\le 3\text{ seconds}$ (P95).
  * Large files (up to $100\text{ MB}$ or $1,000,000$ rows) must be processed asynchronously with real-time progress updates and complete in $\le 20\text{ seconds}$ (P95).
* **`NFR-PERF-02` Initial Dashboard Load Time:** Time to Interactive (TTI) for a dashboard with up to 12 widgets must be $\le 2\text{ seconds}$ (P95) on a standard broadband connection.
* **`NFR-PERF-03` Live Customization & Filtering Latency:**
  * Applying a filter, cross-filtering, or switching chart types must re-query and re-render affected widgets in $\le 300\text{ ms}$ (P95) for datasets up to $250,000$ rows.
  * UI interactions (dragging, resizing widgets) must maintain a smooth $60\text{ FPS}$ frame rate.
* **`NFR-PERF-04` Query Execution Engine:** Analytical queries must avoid scanning raw Excel files on every interaction. Ingested data should be converted into an optimized columnar format (e.g., Apache Parquet / DuckDB / ClickHouse) with aggressive caching for repeat filter states.

---

## 3. Scalability & Capacity (`NFR-SCAL`)
* **`NFR-SCAL-01` Horizontal Scalability:** The ingestion pipeline (file parsers, schema inference workers) and the analytical query layer must be stateless and horizontally scalable via container orchestration (e.g., Kubernetes / ECS) based on CPU, memory, and queue depth.
* **`NFR-SCAL-02` Concurrency:** The system must support at least $1,000$ concurrent active users performing live filtering and customization without degrading P95 latency beyond SLA thresholds.
* **`NFR-SCAL-03` Data Limits:**
  * Support single-file uploads up to $100\text{ MB}$ (with configurable tier limits).
  * Support up to $500$ columns and $1,000,000$ rows per dataset, using virtualized scrolling for raw data tables and server-side/WebAssembly aggregation for charts.
* **`NFR-SCAL-04` Multi-Tenancy Isolation:** Compute and storage must enforce strict tenant isolation to prevent "noisy neighbor" scenarios where one company's heavy file upload slows down another tenant's live dashboard.

---

## 4. Security & Compliance (`NFR-SEC`)
Business spreadsheets frequently contain highly sensitive financial, HR, and customer PII data.

* **`NFR-SEC-01` Encryption:**
  * **In Transit:** All API traffic, file uploads, and database connections must use TLS 1.3.
  * **At Rest:** All uploaded spreadsheets, converted columnar files, and database records must be encrypted using AES-256.
* **`NFR-SEC-02` Authentication & Authorization:**
  * Support OAuth 2.0 / OIDC and Enterprise SSO (SAML 2.0).
  * Enforce strict RBAC on every API endpoint. Prevent Insecure Direct Object Reference (IDOR) vulnerabilities on dataset and dashboard IDs.
* **`NFR-SEC-03` File Sanitization & Threat Prevention:**
  * All uploaded files must be scanned for malware/viruses in an isolated sandbox before parsing.
  * Strip executable macros (`.xlsm` scripts/VBA) immediately upon upload.
  * Neutralize **CSV/Formula Injection** (e.g., cells starting with `=`, `+`, `-`, `@`) when exporting data back to CSV/Excel.
  * Protect against XML External Entity (XXE) and Zip Bomb attacks inherent to `.xlsx` archives.
* **`NFR-SEC-04` Audit Logging:** Maintain immutable audit logs for all sensitive actions (file uploads, deletions, permission changes, public link creation, and data exports) retained for at least 1 year.
* **`NFR-SEC-05` Compliance Readiness:** Architecture must support GDPR (right to erasure / data residency options) and SOC 2 Type II controls.

---

## 5. Reliability, Availability & Fault Tolerance (`NFR-REL`)
* **`NFR-REL-01` Availability SLA:** The platform must achieve $\ge 99.9\%$ uptime (excluding planned maintenance windows).
* **`NFR-REL-02` Graceful Degradation:** If one widget on a dashboard fails to render due to a malformed custom formula or query timeout, the error must be isolated to that specific widget card without crashing the rest of the dashboard.
* **`NFR-REL-03` Idempotent Ingestion:** Retrying a failed background ingestion job must not create duplicate datasets or corrupt existing dashboard snapshots.
* **`NFR-REL-04` Backup & Disaster Recovery:**
  * Automated daily backups of metadata databases and object storage.
  * **RPO (Recovery Point Objective):** $\le 1\text{ hour}$.
  * **RTO (Recovery Time Objective):** $\le 4\text{ hours}$.

---

## 6. Usability, Accessibility & Compatibility (`NFR-UX`)
* **`NFR-UX-01` Accessibility:** The web application must conform to **WCAG 2.1 Level AA** standards, including keyboard navigation for filters/menus, screen-reader labels for KPIs, and colorblind-safe default chart palettes (e.g., Viridis/Okabe-Ito).
* **`NFR-UX-02` Browser & Device Support:**
  * Full creation and live customization support on the latest 2 major versions of Chrome, Edge, Safari, and Firefox (Desktop & Tablet).
  * Responsive read-only viewing and filtering on mobile devices (iOS/Android browsers).
* **`NFR-UX-03` Optimistic UI Updates:** Layout adjustments, widget renames, and filter toggles should reflect immediately in the UI while syncing state to the backend asynchronously.

---

## 7. Maintainability & Observability (`NFR-OPS`)
* **`NFR-OPS-01` Observability Stack:** Implement structured JSON logging, distributed tracing (OpenTelemetry) across upload $\rightarrow$ parse $\rightarrow$ query flows, and real-time metrics dashboards tracking error rates, ingestion queue lag, and P95 query latency.
* **`NFR-OPS-02` Automated Testing:** Maintain $\ge 80\%$ unit test coverage on the data parsing, formula evaluation, and chart recommendation engines, supplemented by automated E2E tests for core upload-to-customize flows.
* **`NFR-OPS-03` Zero-Downtime Deployments:** Support blue-green or canary deployments with automated rollback triggers if API 5xx error rates exceed $1\%$.