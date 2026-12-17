# AEGIS M8 — Enterprise Security Audit (Phase 0)

- **Audited Repository:** `Atharvsrivastav/aegis-ai-agent-platform`
- **Audited `main` SHA:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d`
- **Alembic Head:** `0012_tenant_resource_isolation`
- **Audit Branch:** `feature/m8-security-audit`
- **Audit Date:** 2026-12-17
- **Scope:** Read-only security audit across backend (FastAPI, SQLAlchemy, PydanticAI, `DurableWorker`), frontend (Next.js App Router, BFF routes, `ConsoleShell`), PostgreSQL 16 schema, Docker/Compose, and GitHub Actions CI/CD.

---

## Independent Review Corrections

Following independent review of the initial Phase 0 draft, the following corrections were applied:
1. **Severity Reassessment:**
   - `AEGIS-SEC-01` (Missing PostgreSQL RLS) downgraded from **High** to **Medium (Architectural Risk / Defense-in-Depth Gap)** because mandatory application-level `organization_id` filtering is enforced across all services/routes and verified by two-organization tests; no exploitable cross-tenant vulnerability was observed on `1cf800a`.
   - `AEGIS-SEC-03` (Missing persistent `SecurityAuditLog` table) downgraded from **High** to **Medium (Operational & Compliance Gap)** because structured UTC JSON stdout logs (`app/core/logging.py`) and runtime `ToolAuditLog` already exist; what is missing is a queryable, tenant-scoped security audit table.
   - `AEGIS-SEC-04` (Unconditional public self-registration) downgraded from **High** to **Medium (Confirmed Security-Control Gap / Deployment Risk)** because `LoginRateLimit` already throttles registration by `client_hash` and new registrants receive only an isolated personal organization (no cross-tenant data access), making the risk primarily unauthorized tenant/account creation in private enterprise deployments.
2. **RLS Worker Architecture Corrected (`m8-rls-architecture-assessment.md`):** Replaced the initial `BYPASSRLS` worker recommendation with a least-privilege split-role + transaction-local `SET LOCAL` design, explicitly rejecting `BYPASSRLS` for the full `DurableWorker` execution path.
3. **Final Independent Review — Transaction Initialization and Queue Privileges (Proposed M8.2 Architecture, Not Yet Implemented):**
   - Verified on `1cf800a` that `require_active_organization` (`dependencies.py:48-69`) does not currently receive a `Session`, while `require_verified_user_session` (`auth.py:67-78`) shares `get_db`'s `Session` and starts `BEGIN` during `verify_user_session` (`auth_service.py:379-412`). In M8.2, `require_active_organization` must inject `db: Annotated[Session, Depends(get_db)]`, set `db.info["organization_id"]`, and immediately execute `set_config` when `db.in_transaction()` is `True` (plus `after_begin` for subsequent commits/rollbacks; `SAVEPOINT` rollbacks preserve outer `set_config`).
   - Verified in `worker.py` that `_execute_claimed_job` (`186-196`) only sets logging `contextvars`, whereas `_execute_claimed_job_inner` (`198-315`) opens `exec_db` (`aegis_app`) and passes it to `handler(exec_db, ...)` while `rec_db`, `hb_db`, `claim_db`, `err_db`, `cancel_db`, and `finish_db` operate on queue state (`aegis_queue`).
   - Reassessed `SECURITY DEFINER` queue functions and `aegis_app` GUC RLS: shared `aegis_app` + `set_config` RLS protects against **accidental application query-filter omissions**, **not** against a compromised API or worker process holding `aegis_app` credentials (which can call `set_config` for any UUID). True worker-compromise containment requires per-worker/per-tenant DB credentials on **both** queue sessions and `exec_db` (`session_user`-bound RLS anchored to a canonical `workers` registry -> `worker_principals` + `worker_organization_scopes`), opaque `lease_token_hash` (`pgcrypto` `gen_random_bytes(32)` + PG 16 `sha256`), and separating `aegis_recover_expired_leases` into a privileged `aegis_reaper` role.
   - Verified `USING` + `WITH CHECK` policies across all **12** domain/audit tables (`9` top-level incl. M8.1 `security_audit_logs` + `3` child), including fail-closed regex/NULL handling for unset or malformed `app.current_organization_id` and `REVOKE UPDATE, DELETE` on `security_audit_logs`.
4. **Evidence & Consistency:** Added exact line ranges from `1cf800a`, attacker prerequisites, realistic impact, and synchronized counts/matrices across all six `docs/security/` deliverables.

---

## 1. Executive Summary

AEGIS has a strong foundational security posture across Milestones M0–M7.5:
- **Multi-tenant application-level isolation (M7.2)** scopes all 8 top-level domain tables by `organization_id`, enforces cross-entity ownership consistency, returns `404` identically for foreign and nonexistent IDs, and blocks `legacy-default` from customer sessions.
- **Worker-level isolation & atomic concurrency (M7.3 / M7.3.1)** independently verifies active non-legacy organization status and target resource ownership inside job handlers, rejects forged `organization_id` fields in payloads via `extra="forbid"`, and serializes per-org concurrency via `Organization` `FOR UPDATE` + `SKIP LOCKED`.
- **Identity, RBAC & concurrency hardening (M7.1 / M7.4 / M7.5)** uses Argon2id, server-side `ConsoleSession` revocation, `HttpOnly`/`SameSite=Lax` HMAC-signed cookies, `Origin`/`Host` CSRF validation, PostgreSQL-backed login rate limiting, centralized `Permission`/`ROLE_PERMISSIONS`, and `Organization`-locked last-Owner protection.
- **AI Runtime & Tool Security (M1 / M3 / M4)** restricts tools to 4 non-shell, non-network, non-filesystem built-ins under default-deny `ToolGuard` and runs LLM-as-judge with `tools=[]`.

This audit identifies **0 Critical**, **1 High**, **9 Medium**, **4 Low**, and **2 Informational** findings (16 total).

---

## 2. Prioritized Findings Table

| ID | Severity | Classification | Title | Primary Evidence (`1cf800a`) |
| :--- | :--- | :--- | :--- | :--- |
| **AEGIS-SEC-02** | **High** | Confirmed security-control gap | No rate limiting on AI execution, evaluations, job submission, or password change | `backend/app/api/routes/agents.py:103-133`, `evaluations.py:298-327`, `jobs.py:43-71`, `auth.py:210-233` |
| **AEGIS-SEC-01** | **Medium** | Architectural risk | Absence of PostgreSQL Row-Level Security (RLS) defense-in-depth on 12 tenant-owned tables (8 M7.5 top-level + 1 M8.1 `security_audit_logs` + 3 child) | `backend/app/models/{agent,observability,tool,evaluation}.py`, `orchestration/models.py` |
| **AEGIS-SEC-03** | **Medium** | Operational weakness | No persistent, queryable `SecurityAuditLog` table for auth/membership/policy events | `backend/app/services/auth_service.py`, `organization_service.py`, `tool_service.py` |
| **AEGIS-SEC-04** | **Medium** | Confirmed security-control gap | Public self-registration enabled unconditionally without production toggle | `backend/app/api/routes/auth.py:81-115`, `frontend/src/app/api/auth/register/route.ts:17-64` |
| **AEGIS-SEC-05** | **Medium** | Confirmed security-control gap | Legacy M6.1 `console_auth` router still mounted and creates userless `ConsoleSession` rows | `backend/app/main.py:56`, `backend/app/api/routes/console_auth.py:150-197` |
| **AEGIS-SEC-06** | **Medium** | Confirmed security-control gap | Missing HTTP security headers (`Content-Security-Policy`, `X-Frame-Options`, `nosniff`, `Referrer-Policy`) | `frontend/next.config.ts:1-8`, `backend/app/main.py:44-99` |
| **AEGIS-SEC-07** | **Medium** | Architectural risk | Single static `API_KEY` without zero-downtime key rotation (`API_KEY_PREVIOUS`) | `backend/app/core/security.py:14-31`, `backend/app/core/config.py:42` |
| **AEGIS-SEC-08** | **Medium** | Confirmed vulnerability | BFF login `429` handler hardcodes `Retry-After: 60` instead of forwarding backend header | `frontend/src/app/api/auth/login/route.ts:96-100` |
| **AEGIS-SEC-09** | **Medium** | Architectural risk | Unredacted `AgentRun.input`/`output` and `EvaluationResult` payloads persisted in JSONB | `backend/app/services/run_service.py:46-188` |
| **AEGIS-SEC-10** | **Medium** | Operational weakness | CI workflows lack explicit minimal `permissions` and vulnerability scanning (`pip-audit`/`npm audit`) | `.github/workflows/backend-ci.yml:1-16`, `frontend-ci.yml:1-20` |
| **AEGIS-SEC-11** | **Low** | Operational weakness | `hashClientIp` falls back to static `"aegis-fallback-salt"` when secret helper returns `None` | `frontend/src/lib/auth/session.ts:62-65` |
| **AEGIS-SEC-12** | **Low** | Operational weakness | Expired `console_sessions` and `login_rate_limits` rows lack periodic cleanup | `backend/app/models/console_auth.py:16-73` |
| **AEGIS-SEC-13** | **Low** | Architectural risk | No automated retention/purge TTL for `AgentRun` / `ExecutionTrace` records | `backend/app/models/agent.py`, `observability.py` |
| **AEGIS-SEC-14** | **Low** | Operational weakness | `JsonLogFormatter` scrubs message/exception strings, not arbitrary string values in extra dicts | `backend/app/core/logging.py:49-85` |
| **AEGIS-SEC-15** | **Info** | Informational observation | Tokenized email invitations deferred; members must be pre-registered | `backend/app/services/organization_service.py:92-145` |
| **AEGIS-SEC-16** | **Info** | Informational observation | `test` model provider blocked in `staging` and `production` at route and runtime | `backend/app/api/routes/agents.py:59-64`, `app/runtime/providers.py:140-145` |

---

## 3. Detailed Findings

### AEGIS-SEC-02 (High — Confirmed Security-Control Gap): Missing Rate Limiting on Expensive Endpoints
- **Affected Files & Lines:** `backend/app/api/routes/agents.py:103-133` (`create_agent_run`), `backend/app/api/routes/evaluations.py:298-327` (`create_evaluation_run`), `backend/app/api/routes/jobs.py:43-71` (`submit_job`), `backend/app/api/routes/auth.py:210-233` (`change_password`).
- **Observed Behavior:** Only `/api/v1/auth/login` and `/api/v1/auth/register` invoke `LoginRateLimit`. Execution, evaluation, job submission, and password-change endpoints perform no per-user or per-organization rate limiting.
- **Attacker Prerequisites:** Valid authenticated session with `agents:execute`, `evaluations:write`, `jobs:manage`, or any active user for `change-password`.
- **Realistic Impact:** Rapid burst requests can exhaust external LLM API budgets (`OPENAI_API_KEY`/`ANTHROPIC_API_KEY`), saturate DB pools, or flood `execution_jobs`.
- **Existing Mitigations:** `worker_max_concurrent_jobs_per_org` caps concurrent worker slots; `max_total_tokens` and `suite_token_budget` cap per-run tokens.
- **Recommended Remediation:** Add PostgreSQL-backed (or Redis-optional) sliding-window rate limits per `(organization_id, endpoint_group)` returning `429` + `Retry-After`.
- **Regression Test Required:** Burst test on `POST /api/v1/agents/runs` and `POST /api/v1/jobs` asserting `429` + `Retry-After` once per-org quota is exceeded.

### AEGIS-SEC-01 (Medium — Architectural Risk): Absence of PostgreSQL Row-Level Security (RLS)
- **Affected Files & Lines:** `backend/app/models/{agent,observability,tool,evaluation}.py`, `backend/app/orchestration/models.py`, `docs/adr/0015-worker-tenant-isolation-and-fairness.md:36-47`.
- **Observed Behavior:** All tenant isolation is enforced in Python via `OrganizationContext` and `WHERE organization_id = :org_id` filters; PostgreSQL has no RLS policies and the app connects as table owner.
- **Attacker Prerequisites:** Requires a future code regression omitting `organization_id` in a query, combined with an authenticated user calling that endpoint.
- **Realistic Impact:** Potential cross-tenant read/write if a future regression bypasses application filtering.
- **Existing Mitigations:** Mandatory `organization_id` parameter across all services, `OrganizationContext` on all domain routes, `extra="forbid"` on job payloads, and two-org integration tests.
- **Recommended Remediation:** Implement transaction-local `SET LOCAL app.current_organization_id` (explicit `set_config` on the active auth-started transaction + `after_begin` hook for subsequent commits) + `FORCE ROW LEVEL SECURITY` on all **12** domain/audit tables (`9` top-level incl. `security_audit_logs` + `3` child) using a non-owner `aegis_app` role and `SECURITY DEFINER` queue functions for `aegis_queue` (see `m8-rls-architecture-assessment.md` Section 7).
- **Regression Test Required:** PostgreSQL 16 test running unfiltered `SELECT` under `aegis_app` with `SET LOCAL` and confirming zero rows when unset and strict single-org rows when set.

### AEGIS-SEC-03 (Medium — Operational Weakness): No Persistent `SecurityAuditLog` Table
- **Affected Files & Lines:** `backend/app/services/auth_service.py:249-534`, `backend/app/services/organization_service.py:92-219`, `backend/app/services/tool_service.py`.
- **Observed Behavior:** Auth, org-switch, and worker events are logged to stdout (`logger.info(...)`), and tool invocations are persisted in `ToolAuditLog`, but no DB table records authentication or membership/RBAC mutations.
- **Attacker Prerequisites:** N/A (forensic/compliance gap during incident response).
- **Realistic Impact:** Ephemeral container logs may rotate or lack tenant-queryable history during enterprise incident investigations.
- **Existing Mitigations:** Structured UTC JSON stdout logging (`app/core/logging.py`) with `request_id` and `ToolAuditLog`.
- **Recommended Remediation:** Add append-only `security_audit_logs` table (`0014_security_audit_logs`, `organization_id NOT NULL`) + `GET /api/v1/organizations/current/audit-logs` (`org:admin`) for tenant-scoped events; keep pre-authentication failed logins in structured stdout logs (`app/core/logging.py`).
- **Regression Test Required:** Verify registration, post-auth login, org switch, password change, logout, member add/role-change/remove, tool policy updates, and job cancellation write tenant-scoped `SecurityAuditLog` rows, while failed logins stay out of tenant APIs.

### AEGIS-SEC-04 (Medium — Confirmed Security-Control Gap): Unconditional Public Self-Registration
- **Affected Files & Lines:** `backend/app/api/routes/auth.py:81-115`, `frontend/src/app/api/auth/register/route.ts:17-64`.
- **Observed Behavior:** Any caller reaching `/login` can create a new `User` and `Organization` via `Create Account`.
- **Attacker Prerequisites:** Network access to `/login` (or `API_KEY` for direct backend).
- **Realistic Impact:** Unauthorized tenant creation and database bloat in private enterprise deployments (no cross-tenant data exposure, as new users only access their newly created org).
- **Existing Mitigations:** `LoginRateLimit` throttles registration by `client_hash` (`auth_service.py:263`).
- **Recommended Remediation:** Add `ALLOW_PUBLIC_REGISTRATION` config flag (default `false` in `production`, `true` in `development`/`test`).
- **Regression Test Required:** Assert `POST /api/v1/auth/register` returns `403` when `ALLOW_PUBLIC_REGISTRATION=false`.

### AEGIS-SEC-05 (Medium — Confirmed Security-Control Gap): Legacy `console_auth` Router Mounted
- **Affected Files & Lines:** `backend/app/main.py:56`, `backend/app/api/routes/console_auth.py:150-197`.
- **Observed Behavior:** `POST /api/v1/console-auth/sessions` creates `ConsoleSession` rows with `user_id=None`, `active_organization_id=None`.
- **Attacker Prerequisites:** Possession of `API_KEY`.
- **Realistic Impact:** Dead attack surface; `require_active_organization` rejects userless sessions (`403`), but legacy endpoints should be removed.
- **Recommended Remediation:** Remove `console_auth_router` from `main.py` and migrate remaining tests to `/api/v1/auth/*`.
- **Regression Test Required:** Verify `/api/v1/console-auth/*` returns `404`.

### AEGIS-SEC-06 (Medium — Confirmed Security-Control Gap): Missing HTTP Security Headers
- **Affected Files & Lines:** `frontend/next.config.ts:1-8`, `backend/app/main.py:44-99`.
- **Observed Behavior:** Next.js sets `poweredByHeader: false` only; neither Next.js nor FastAPI sets `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, or `Permissions-Policy`.
- **Attacker Prerequisites:** Separate XSS or framing vector.
- **Realistic Impact:** Increased clickjacking and XSS impact if a future UI regression occurs.
- **Recommended Remediation:** Configure security headers in `frontend/next.config.ts` and `X-Content-Type-Options: nosniff` + `Cache-Control: no-store` on FastAPI `/api/v1/*`.
- **Regression Test Required:** Assert security headers on `/login` and `/api/v1/auth/me` responses.

### AEGIS-SEC-07 (Medium — Architectural Risk): Single Static `API_KEY` Without Rotation Window
- **Affected Files & Lines:** `backend/app/core/security.py:14-31`, `backend/app/core/config.py:42`.
- **Observed Behavior:** `require_api_key` compares against a single `settings.api_key`.
- **Realistic Impact:** Rotating `API_KEY` in production causes `401` downtime between `frontend` and `api` restarts.
- **Recommended Remediation:** Support optional `API_KEY_PREVIOUS` during rotation windows using `secrets.compare_digest`.
- **Regression Test Required:** Verify both `API_KEY` and `API_KEY_PREVIOUS` authenticate while invalid keys return `401`.

### AEGIS-SEC-08 (Medium — Confirmed Vulnerability): BFF Login Hardcodes `Retry-After: 60`
- **Affected Files & Lines:** `frontend/src/app/api/auth/login/route.ts:96-100`.
- **Observed Behavior:** When FastAPI returns `429` with dynamic `Retry-After`, BFF catches `AegisApiError` and returns hardcoded `"Retry-After": "60"`.
- **Realistic Impact:** Inaccurate client backoff timing during rate-limit windows.
- **Recommended Remediation:** Capture `Retry-After` from backend `429` responses in `AegisApiError` and forward it in `login/route.ts`.
- **Regression Test Required:** Vitest test verifying dynamic `Retry-After` propagation.

### AEGIS-SEC-09 (Medium — Architectural Risk): Unredacted Prompts/Outputs in Database
- **Affected Files & Lines:** `backend/app/services/run_service.py:46-188`.
- **Observed Behavior:** `AgentRun.input` and `AgentRun.output` are persisted verbatim in PostgreSQL JSONB.
- **Realistic Impact:** Sensitive credentials or PII submitted in prompts remain readable in DB records and UI execution views.
- **Recommended Remediation:** Add configurable secret/PII redaction (`redact_sensitive_text`) before persisting `AgentRun` / `EvaluationResult` payloads.
- **Regression Test Required:** Verify `sk-...` / `password=...` in prompt/output are scrubbed when redaction is enabled.

### AEGIS-SEC-10 (Medium — Operational Weakness): Missing CI Workflow Permissions & Vulnerability Scanning
- **Affected Files & Lines:** `.github/workflows/backend-ci.yml:1-16`, `.github/workflows/frontend-ci.yml:1-20`.
- **Observed Behavior:** Workflows omit explicit `permissions: { contents: read }` and do not run `pip-audit`, `npm audit`, or Trivy.
- **Recommended Remediation:** Restrict workflow `GITHUB_TOKEN` permissions to `contents: read` and add dependency/image vulnerability checks.
- **Regression Test Required:** CI workflow execution check.

### AEGIS-SEC-11..14 (Low) & AEGIS-SEC-15..16 (Informational)
- **AEGIS-SEC-11 (Low — Operational Weakness):** `frontend/src/lib/auth/session.ts:62-65` falls back to `"aegis-fallback-salt"` if `getAccessSecret()` is null. Remove fallback and fail closed.
- **AEGIS-SEC-12 (Low — Operational Weakness):** `backend/app/models/console_auth.py:16-73` (`console_sessions`, `login_rate_limits`) accumulate expired rows without periodic purge.
- **AEGIS-SEC-13 (Low — Architectural Risk):** `backend/app/models/agent.py`, `observability.py` have no automated retention TTL purge.
- **AEGIS-SEC-14 (Low — Operational Weakness):** `backend/app/core/logging.py:49-85` scrubs `message`/`exception` strings; extend scrubbing to string values inside `extra` dicts if added.
- **AEGIS-SEC-15 (Info):** `backend/app/services/organization_service.py:92-145` requires pre-registered users; tokenized email invitations are deferred.
- **AEGIS-SEC-16 (Info):** `backend/app/api/routes/agents.py:59-64` and `backend/app/runtime/providers.py:140-145` block the `test` provider in `staging`/`production`.

---

## 4. Existing Security Controls That Passed Inspection

1. **API Key Fail-Closed Constant-Time Check (`backend/app/core/security.py:14-31`):** Returns `503` if unconfigured and uses `secrets.compare_digest`.
2. **Argon2id Password Hashing (`backend/app/auth/passwords.py`):** Automatic rehash check; `password_hash` is never serialized in API responses.
3. **Server-Side Session Revocation (`backend/app/services/auth_service.py:379-413`):** Stores SHA-256 hash of `jti`, verifies expiry, revocation, active user, active non-legacy org, and active membership on every request.
4. **BFF Cookie & CSRF Protection (`frontend/src/lib/auth/csrf.ts:30-82`, `bff.ts:10-61`, `client.ts:51-71`):** `HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS/trusted proxy, `Origin`/`Host` validation, bounded JSON parsing, and server-derived `X-Session-Hash`.
5. **ToolGuard & Judge Isolation (`backend/app/tools/registry.py:50-77`, `guard.py`, `evaluations/judge.py:20-25`):** Default-deny tool execution, 4 non-shell/non-network built-ins, `tools=[]` on LLM judge, and `<untrusted_agent_output>` framing.
6. **Concurrent Concurrency & Last-Owner Locking (`queue.py:134-265`, `auth_service.py:486-533`):** `Organization` `FOR UPDATE` serialization verified on PostgreSQL 16.
