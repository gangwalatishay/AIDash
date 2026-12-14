# Security

## Authentication and sessions

- **Passwords:** Argon2id (time 3, memory 64 MiB, parallelism 2) with a minimum length. Login rate limit: `RATE_LIMIT_AUTH_PER_MIN`. Login errors are generic, so they don't reveal which accounts exist.
- **Sessions:**
  - The session token is a random opaque value in the `aidash_session` cookie: HttpOnly, SameSite=Lax, `Secure` in production.
  - Only its SHA-256 is stored.
  - Users can list and revoke sessions.
  - A password change revokes all other sessions.
- **CSRF:** a double-submit token (`aidash_csrf` cookie + `X-CSRF-Token` header) is required on every state-changing request.
- **Email tokens:** verification and reset tokens are single-use, expire, and are stored hashed.
- **SSO (Google / Microsoft OIDC):**
  - The flow uses PKCE, nonce, and a signed state cookie scoped to `/api/auth/oidc`.
  - `next` must be a same-site relative path; `//`, backslashes and control characters are rejected (test: `test_oidc_next_cannot_open_redirect`).
  - Sign-in buttons appear only when OIDC credentials are configured.

### Two-factor authentication (TOTP)

- Password accounts can turn on RFC 6238 TOTP in Settings → Your account (QR code rendered in the browser; the secret never goes to a third party).
- The secret is stored encrypted (`encrypt_secret`). Each code is accepted once: the last used time step is stored, and replays are rejected.
- With 2FA on, `POST /api/auth/login` returns `{mfa_required, mfa_token}` (signed, 5-minute expiry) and **no session**. `POST /api/auth/login/mfa` with a code or a recovery code creates the session.
- 10 single-use recovery codes are stored hashed and shown once. Regenerating them needs a current code. Disabling 2FA needs the password and a second factor.
- Attempts are rate-limited per IP and per account. `user.mfa_enabled`, `user.mfa_disabled`, `user.mfa_failed` and `user.mfa_recovery_regenerated` are audited. Failed sign-ins are written in their own transaction so the request rollback cannot erase them.

## Authorization and tenant isolation

- **Roles:** Admin > Editor > Viewer, enforced by the route dependencies `viewer`, `editor` and `admin`.
  - Viewers can read and filter only.
  - Editors upload and customise.
  - Admins also manage members, sharing, integrations and deletion.
- **Tenant scoping:** every tenant query is scoped by `org_id` from the membership, never from the request body. Cross-tenant IDs return 404, not 403, so the response doesn't confirm the resource exists.
  - Tests: `test_security.py` (tenant isolation / IDOR across every resource type) and `test_viewer_permissions`. The E2E journey also checks a Viewer write → 403.
- **Invitations:** bound to the invited email address.
- **Public shares:**
  - Tokens are random (stored hashed); passwords use Argon2.
  - Shares support expiry and revocation, and every access is logged (with a hashed IP).
  - The org setting `allow_public_sharing` can disable them.
  - Export and underlying-data access are separate opt-ins.
- **Embeds:** the server sets `frame-ancestors` per share. Every other page sends `X-Frame-Options: DENY`.

## Data protection

- **At rest:**
  - AES-256-GCM in streamed 1 MiB chunks for uploads, Parquet (DuckDB modular encryption), exports and integration tokens.
  - Keys are derived per tenant and purpose with HKDF from `DATA_ENCRYPTION_KEY`.
  - On S3, SSE-KMS (`S3_KMS_KEY_ID`) is added on top.
- **In transit:** TLS at the load balancer; HSTS when `COOKIE_SECURE=true`.
- **Secrets:**
  - Only environment variables or Secrets Manager (ECS task `secrets`); nothing is committed. `.env*` is git- and docker-ignored except `.env.example`.
  - In production the API **refuses to start** with a weak `SECRET_KEY`, the dev `DATA_ENCRYPTION_KEY`, or insecure cookies.
- **Logs:**
  - structlog redacts any key matching password/secret/token/authorization/cookie/api_key/session/signature/webhook.
  - Request logs record route templates, not raw URLs with tokens.
  - A scan of container logs after the full E2E journey found no secrets (readiness report §1).

## Upload safety

- **File type:** decided by magic bytes; the extension and MIME type are not trusted. Executables and unknown types are rejected and audit-logged.
- **Size limits:** `MAX_UPLOAD_MB` (HTTP 413), `MAX_ROWS` and `MAX_COLUMNS`.
- **Zip-bomb defence:** limits on uncompressed size, compression ratio and entry count.
- **Macros:** `vbaProject.bin` and other active content are stripped from OOXML; what was removed is reported to the user.
- **Spreadsheet parsing:** defusedxml for XML parts.
- **Password-protected or encrypted workbooks:** detected, with a clear error message.
- **Malware scanning:** optional ClamAV (`CLAMAV_HOST`). With `MALWARE_SCAN_REQUIRED=true`, uploads are refused while the scanner is unavailable.
- **CSV exports:** cells starting with `= + - @` are neutralised (formula injection).

## Code execution

- **No `eval`/`exec`:**
  - Calculated fields use a dedicated tokenizer, parser and compiler (`engine/formula`) with a function whitelist.
  - Identifiers are quoted and literals parameterised, which leaves no SQL-injection surface.
  - Errors report positions.
- **Analytics queries:** compiled from a validated JSON spec. Field names must exist in the dataset schema; values are bound parameters. Each query is limited by `QUERY_TIMEOUT_S` and `DUCKDB_MEMORY_LIMIT`.
- **DuckDB hardening:** extension auto-install and auto-load are disabled; `httpfs` is installed at image build time.

## Web hardening

- **Headers:** a strict CSP (`script-src 'self'`, `object-src 'none'`), `Referrer-Policy`, `Permissions-Policy` and `nosniff`.
- **Caching:** `Cache-Control: no-store` on the API.
- **CORS:** restricted to `CORS_ORIGINS`.
- **Rate limiting:** Redis-backed, per user for the API and per IP for auth.

## Audit

`audit_logs` records auth events, membership and role changes, uploads (including rejections), shares, exports and deletions. It is **append-only**: a Postgres trigger blocks UPDATE and DELETE.

## Business intelligence modules

- Intelligence modules (Sales today) never run hand-written or model-written SQL. They build query specs that go through the same validator, identifier quoting and parameter binding as dashboard widgets. Every executed spec is returned as evidence.
- Column-role overrides are editor-only, validated against the column's type, and audited (`dataset.semantic_updated`). Results are cached per snapshot plus role mapping.

## AI analyst (experimental)

- Off by default. It needs `ANTHROPIC_API_KEY` and an admin to turn on `ai_analyst`.
- The model never sees or writes SQL. Its tools build query specs that go through the same validator as widgets, inside the requesting user's org and dataset. Unknown spec keys are dropped, and row and query counts are capped.
- Data sent to Anthropic: column names and types, business roles, aggregated query results (≤60 rows per query), distinct values looked up by the model, and module findings. Whole files and raw row dumps are not sent.
- Prompt-injection resistance: the model has no write or network tools. The worst a malicious cell value can do is mislead the text, and every figure is then still checked against computed results.
- Rate limited to 30 questions per user per hour. The audit log records `analyst.question` with status and query count, but not the question text.

## AI narrative

- **Opt-in:** it needs an org setting and `ANTHROPIC_API_KEY`.
- **What is sent:** only aggregated query results (the numbers a chart already shows), never raw rows.
- **Grounding check:** every number in the generated text must match a computed value; otherwise the statistical summary is shown instead.

## Data connectors

- **Read-only.** The REST connector only sends GET requests. The PostgreSQL connector opens sessions with `default_transaction_read_only=on` and a `statement_timeout`; a test asserts that writes fail.
- **No user-written SQL.** Table and column names are chosen from the catalog and quoted with `psycopg.sql.Identifier`. System schemas are refused, and injection-shaped stream names fail as "not found" (tested).
- **SSRF.** Every target host is resolved and refused if it is private, loopback, link-local (including the cloud metadata address), reserved, multicast or unspecified. This applies in production unless `CONNECTOR_ALLOW_PRIVATE_NETWORKS=true`; development and test allow private networks. In production, plain HTTP and `sslmode=disable` are refused. Redirects are not followed, and pagination links may not leave the configured host.
- **Limits.** 50 MB per response page, 1,000 pages, `CONNECTOR_MAX_ROWS` (default 1,000,000), `CONNECTOR_TIMEOUT_S`, and rate limits on test, stream listing and import.
- **Secrets.** Secrets are AES-GCM encrypted in `data_connections.secrets_encrypted` and never returned: the API returns only `secrets_set` names, and a blank field on edit keeps the stored value. Connector errors are mapped to fixed messages, so driver errors (which can contain DSNs) are not echoed.
- **Roles.** Admins create, edit and delete connections; editors test them and import. Create, update, test, delete and import are audited, without secret values. Connections are org-scoped, and cross-org access returns 404 (tested).

## Business actions

- **Records only.** Actions are records with an approval workflow. The platform never places orders, moves money, emails customers or writes to other systems on approval.
- **Approval.** Admins only. The requester cannot approve their own request unless they are the only admin, and then `self_approved` is set and shown. A rejection needs a reason.
- **Integrity.**
  - Recommendation-based drafts carry a server-built `source` snapshot that clients cannot set or change (tested with forged payloads).
  - Payload values are validated: finite, in range, length-limited, at most 500 lines.
  - Only approved or done actions export.
- **Audit and isolation.** Every create and transition is audited (`action.<event>`) and kept in the action's history. All routes are org-scoped and included in the automatic cross-tenant sweep.

## Reporting vulnerabilities

Report suspected vulnerabilities privately to the maintainers; do not open public issues. Rotating keys is covered in DEPLOYMENT.md.

## Known gaps

- No SAML/SCIM yet; Google/Microsoft sign-in relies on the provider's MFA.
- No SAML or SCIM.
- No WAF or bot protection beyond rate limits. Recommended: AWS WAF on the ALB.
- No external penetration test has been performed.
