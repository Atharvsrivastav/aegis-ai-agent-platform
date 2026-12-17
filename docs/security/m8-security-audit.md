# AEGIS M8 — Enterprise Security Audit (Phase 0)

- **Audited Repository:** `Atharvsrivastav/aegis-ai-agent-platform`
- **Audited `main` SHA:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d`
- **Alembic Head:** `0012_tenant_resource_isolation`
- **Audit Branch:** `feature/m8-security-audit`
- **Audit Date:** 2026-12-17
- **Scope:** Read-only security audit across backend (FastAPI, SQLAlchemy, PydanticAI, `DurableWorker`), frontend (Next.js App Router, BFF routes, `ConsoleShell`), PostgreSQL 16 schema, Docker/Compose, and GitHub Actions CI/CD.

---

## 1. Executive Summary

AEGIS has established a strong foundational security posture across Milestones M0–M7.5:
- **Multi-tenant application-level isolation (M7.2)** scopes all 8 top-level domain tables by `organization_id`, enforces cross-entity ownership consistency, returns `404` identically for foreign and nonexistent IDs, and blocks `legacy-default` from customer sessions.
- **Worker-level isolation & atomic concurrency (M7.3 / M7.3.1)** independently verifies active non-legacy organization status and target resource ownership inside job handlers, rejects forged `organization_id` fields in payloads via `extra="forbid"`, and serializes per-org concurrency via `Organization` `FOR UPDATE` + `SKIP LOCKED`.
- **Identity, RBAC & concurrency hardening (M7.1 / M7.4 / M7.5)** uses Argon2id, server-side `ConsoleSession` revocation, `HttpOnly`/`SameSite=Lax` HMAC-signed cookies, `Origin`/`Host` CSRF validation, PostgreSQL-backed login rate limiting, centralized `Permission`/`ROLE_PERMISSIONS`, and `Organization`-locked last-Owner protection.
- **AI Runtime & Tool Security (M1 / M3 / M4)** restricts tools to 4 non-shell, non-network, non-filesystem built-ins under default-deny `ToolGuard` and runs LLM-as-judge with `tools=[]`.

However, **no system is ready for enterprise multi-tenant production** until key defense-in-depth, auditability, rate-limiting, and hardening gaps are addressed. This audit identifies **0 Critical**, **4 High**, **6 Medium**, **4 Low**, and **2 Informational** findings.

---

## 2. Prioritized Findings Table

| ID | Severity | Title | Area | Primary Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **AEGIS-SEC-01** | **High** | Absence of PostgreSQL Row-Level Security (RLS) defense-in-depth on tenant-owned tables | Database / Isolation | `backend/app/models/*.py`, `docs/adr/0015-worker-tenant-isolation-and-fairness.md` |
| **AEGIS-SEC-02** | **High** | No rate limiting on expensive AI execution, evaluation, job submission, or password-change endpoints | API / DoS & Cost Abuse | `backend/app/api/routes/agents.py`, `evaluations.py`, `jobs.py`, `auth.py:210` |
| **AEGIS-SEC-03** | **High** | No persistent, queryable `SecurityAuditLog` for auth, membership, RBAC, and policy mutations | Audit & Forensics | `backend/app/services/auth_service.py`, `organization_service.py`, `tool_service.py` |
| **AEGIS-SEC-04** | **High** | Public self-registration enabled unconditionally without toggle or email verification | Auth / Tenant Abuse | `backend/app/api/routes/auth.py:81`, `frontend/src/app/api/auth/register/route.ts` |
| **AEGIS-SEC-05** | **Medium** | Legacy M6.1 `console_auth` router still mounted and capable of creating userless `ConsoleSession` rows | Auth / Dead Surface | `backend/app/main.py:56`, `backend/app/api/routes/console_auth.py:150` |
| **AEGIS-SEC-06** | **Medium** | Missing HTTP security headers (CSP, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`) | Web / BFF | `frontend/next.config.ts`, `backend/app/main.py` |
| **AEGIS-SEC-07** | **Medium** | Single static `API_KEY` without zero-downtime key rotation (`API_KEY_PREVIOUS`) or org-scoped API keys | Auth / Secrets | `backend/app/core/security.py:14-31`, `backend/app/core/config.py` |
| **AEGIS-SEC-08** | **Medium** | BFF login `429` handler hardcodes `Retry-After: 60` instead of propagating backend `Retry-After` | Auth / BFF | `frontend/src/app/api/auth/login/route.ts:96-100` |
| **AEGIS-SEC-09** | **Medium** | No PII/secret scrubbing before persisting `AgentRun.input`/`output` or `EvaluationResult` | AI Runtime / Data Protection | `backend/app/services/run_service.py`, `backend/app/models/agent.py` |
| **AEGIS-SEC-10** | **Medium** | GitHub Actions workflows lack explicit minimal `permissions` and automated vulnerability scanning (`pip-audit`/`npm audit`/Trivy) | CI/CD & Supply Chain | `.github/workflows/backend-ci.yml`, `.github/workflows/frontend-ci.yml` |
| **AEGIS-SEC-11** | **Low** | `hashClientIp` falls back to static `"aegis-fallback-salt"` if secret helper returns `None` | Auth / Crypto Hygiene | `frontend/src/lib/auth/session.ts:62-65` |
| **AEGIS-SEC-12** | **Low** | `console_sessions` and `login_rate_limits` lack periodic expired-row cleanup | Operations / DB Hygiene | `backend/app/models/console_auth.py` |
| **AEGIS-SEC-13** | **Low** | No automated retention/purge policy for `AgentRun` prompts/outputs and `ExecutionTrace` metadata | Data Protection | `backend/app/models/agent.py`, `observability.py` |
| **AEGIS-SEC-14** | **Low** | `backend/app/core/logging.py` redacts common patterns but relies on regexes; structured dict extras should also be scrubbed if added | Logging | `backend/app/core/logging.py:49-83` |
| **AEGIS-SEC-15** | **Info** | Email-based tokenized invitations are deferred; members must be pre-registered | Organization UX | `backend/app/services/organization_service.py:92` |
| **AEGIS-SEC-16** | **Info** | `test` provider is correctly blocked in `staging`/`production` via config/runtime checks | AI Runtime | `backend/app/runtime/providers.py` |

---

## 3. Detailed Findings

### AEGIS-SEC-01 (High): Absence of PostgreSQL Row-Level Security (RLS)
- **Affected Files:** `backend/app/models/{agent,observability,tool,evaluation}.py`, `backend/app/orchestration/models.py`, `docs/adr/0015-worker-tenant-isolation-and-fairness.md`
- **Attack Scenario:** A future code change introduces a query in a service or route that omits `.where(Model.organization_id == org_ctx.organization_id)`. Because the database role owns the tables and has no RLS policy, PostgreSQL returns rows from all organizations.
- **Actual Impact:** Cross-tenant data exposure if an application-layer filter is ever missed.
- **Existing Mitigation:** Mandatory `organization_id` parameter on all services and `OrganizationContext` on all domain routes; two-org isolation tests.
- **Recommended Remediation:** Implement scoped PostgreSQL RLS (`SET LOCAL app.current_organization_id`) with `FORCE ROW LEVEL SECURITY` on domain tables for the API transaction path, paired with a dedicated non-owner `aegis_app` role and a documented worker strategy (see `docs/security/m8-rls-architecture-assessment.md`).
- **Regression Test Required:** PostgreSQL 16 test executing an unfiltered `SELECT * FROM agent_definitions` under `aegis_app` role with `SET LOCAL app.current_organization_id` and verifying only Org A rows return (and `0` rows when unset).

### AEGIS-SEC-02 (High): Missing Rate Limiting on AI Execution, Evaluations, Jobs & Password Change
- **Affected Files:** `backend/app/api/routes/agents.py`, `evaluations.py`, `jobs.py`, `auth.py:210`
- **Attack Scenario:** An authenticated `developer`/`owner` (or attacker with a stolen session) sends rapid concurrent `POST /api/v1/agents/runs` or `POST /api/v1/jobs` requests, exhausting external LLM API credits or PostgreSQL connection pools.
- **Actual Impact:** Financial cost abuse (LLM billing), worker queue saturation, and service degradation.
- **Existing Mitigation:** `LoginRateLimit` protects `/login` and `/register`; `max_concurrent_jobs_per_org` limits concurrent worker execution; `max_total_tokens` caps per-run tokens.
- **Recommended Remediation:** Add PostgreSQL-backed (or Redis-optional) sliding-window rate limits per `(organization_id, endpoint_group)` for agent execution, evaluation runs, job submissions, and `change-password`.
- **Regression Test Required:** Concurrent burst test on `/api/v1/agents/runs` and `/api/v1/jobs` verifying `429` + `Retry-After` once per-org quota is exceeded.

### AEGIS-SEC-03 (High): No Persistent `SecurityAuditLog` Table
- **Affected Files:** `backend/app/services/auth_service.py`, `organization_service.py`, `tool_service.py`, `api/routes/jobs.py`
- **Attack Scenario:** During an enterprise security incident (e.g., unauthorized role escalation, suspicious login, or tool-policy tampering), investigators query the database for who changed what and when. Currently, these events only exist in ephemeral stdout logs.
- **Actual Impact:** Insufficient forensic trail for enterprise compliance and incident investigation.
- **Existing Mitigation:** Structured JSON logs (`app/core/logging.py`) and `ToolAuditLog` for runtime tool calls.
- **Recommended Remediation:** Add an append-only `security_audit_logs` table (`id`, `organization_id`, `actor_user_id`, `action`, `target_type`, `target_id`, `outcome`, `request_id`, `metadata`, `created_at`) and an authenticated read-only `GET /api/v1/organizations/current/audit-logs` endpoint (`ORG_ADMIN` / `OWNER`).
- **Regression Test Required:** Verify login, failed login, org switch, member add/role-change/remove, tool policy change, and job cancel emit tenant-scoped `SecurityAuditLog` rows.

### AEGIS-SEC-04 (High): Unconditional Public Self-Registration
- **Affected Files:** `backend/app/api/routes/auth.py:81-115`, `frontend/src/app/api/auth/register/route.ts`
- **Attack Scenario:** In a private enterprise deployment, any external user reaching `/login` can click "Create Account" and provision new `Organization` and `User` rows in PostgreSQL.
- **Actual Impact:** Unauthorized tenant creation and database bloat.
- **Existing Mitigation:** Registration rate limiting via `client_hash`.
- **Recommended Remediation:** Add `ALLOW_PUBLIC_REGISTRATION` (default `false` in `production`, `true` in `development`/`test` for E2E/local onboarding) checked in both backend `/api/v1/auth/register` and frontend UI.
- **Regression Test Required:** Test `ENVIRONMENT=production` with `ALLOW_PUBLIC_REGISTRATION=false` returns `403` on `/api/v1/auth/register`.

### AEGIS-SEC-05 (Medium): Legacy `console_auth` Router Still Mounted
- **Affected Files:** `backend/app/main.py:56`, `backend/app/api/routes/console_auth.py:150`
- **Attack Scenario:** Caller holding `API_KEY` invokes `POST /api/v1/console-auth/sessions`, creating a `ConsoleSession` with `user_id=NULL` and `active_organization_id=NULL`.
- **Actual Impact:** Unnecessary legacy surface; `require_active_organization` blocks userless sessions (`403`), but the dead endpoints should be removed or disabled.
- **Recommended Remediation:** Remove `console_auth_router` once confirmed no tests or callers depend on it (or migrate remaining `test_console_auth.py` assertions to `/api/v1/auth/*`).

### AEGIS-SEC-06 (Medium): Missing HTTP Security Headers (CSP, Frame, Nosniff)
- **Affected Files:** `frontend/next.config.ts`, `frontend/src/middleware.ts` (absent), `backend/app/main.py`
- **Attack Scenario:** Absence of `Content-Security-Policy` and `X-Frame-Options: DENY` increases clickjacking and XSS blast radius if a future UI regression renders unsanitized content.
- **Recommended Remediation:** Add `headers()` in `frontend/next.config.ts` (`X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, and strict `Content-Security-Policy`) and `X-Content-Type-Options: nosniff` + `Cache-Control: no-store` on FastAPI `/api/v1/*`.

### AEGIS-SEC-07 (Medium): Single Static `API_KEY` Without Rotation Window
- **Affected Files:** `backend/app/core/security.py:14-31`, `backend/app/core/config.py`
- **Attack Scenario:** Rotating `API_KEY` between `frontend` and `api` causes transient `401` errors during rolling deployments unless a previous-key grace window is supported.
- **Recommended Remediation:** Support `API_KEY_PREVIOUS` in `require_api_key` using constant-time comparison against both `api_key` and `api_key_previous`.

### AEGIS-SEC-08 (Medium): BFF Login Hardcodes `Retry-After: 60`
- **Affected Files:** `frontend/src/app/api/auth/login/route.ts:96-100`
- **Attack Scenario:** Backend returns `429` with dynamic `Retry-After` (e.g., `17`), but BFF discards it and always emits `Retry-After: 60`.
- **Recommended Remediation:** Preserve the backend's `Retry-After` header in `AegisApiError` and forward it from `/api/auth/login`.

### AEGIS-SEC-09 (Medium): Unredacted Prompts/Outputs in `AgentRun` & `EvaluationResult`
- **Affected Files:** `backend/app/services/run_service.py`, `backend/app/models/agent.py`
- **Actual Impact:** Secrets or PII pasted into agent prompts are persisted verbatim in PostgreSQL JSONB.
- **Recommended Remediation:** Provide opt-in or default-safe secret redaction (`redact_sensitive_text`) or configurable payload-retention policy for persisted `AgentRun` / `EvaluationResult` records.

### AEGIS-SEC-10 (Medium): CI Workflow Permissions & Vulnerability Scanning
- **Affected Files:** `.github/workflows/backend-ci.yml`, `.github/workflows/frontend-ci.yml`
- **Recommended Remediation:** Add explicit `permissions: { contents: read }` to workflows and add `pip-audit` / `npm audit --audit-level=high` (or Trivy) checks.

### AEGIS-SEC-11..14 (Low) & AEGIS-SEC-15..16 (Info)
- **SEC-11:** Remove `"aegis-fallback-salt"` in `frontend/src/lib/auth/session.ts:63` (fail closed if secret missing).
- **SEC-12:** Add scheduled/opportunistic cleanup of expired `console_sessions` and `login_rate_limits`.
- **SEC-13:** Add configurable retention TTL for `AgentRun` / `ExecutionTrace` records.
- **SEC-14:** Extend `JsonLogFormatter` to redact any string values inside extra dict fields.
- **SEC-15/16:** Informational notes on deferred tokenized invitations and verified `test` provider restriction.

---

## 4. Existing Security Controls That Passed Inspection

1. **API Key Fail-Closed Constant-Time Check (`backend/app/core/security.py`):** Returns `503` if unconfigured and uses `secrets.compare_digest`.
2. **Argon2id Password Hashing (`backend/app/auth/passwords.py`):** Uses `argon2-cffi` with automatic rehash check; `password_hash` is never serialized in `UserProfileResponse` or `OrganizationMemberResponse`.
3. **Server-Side Session Revocation (`backend/app/services/auth_service.py`):** Stores SHA-256 hash of `jti`, verifies expiry + revocation + active user + active non-legacy org + active membership on every request.
4. **BFF Cookie & CSRF Protection (`frontend/src/lib/auth/csrf.ts`, `bff.ts`, `client.ts`):** `HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS/trusted proxy, `Origin`/`Host` validation, bounded JSON parsing (`parseBoundedJson`), and server-derived `X-Session-Hash`.
5. **ToolGuard & Judge Isolation (`backend/app/tools/registry.py`, `guard.py`, `evaluations/judge.py`):** Default-deny tool execution, only 4 safe AST/text/echo/time tools, `tools=[]` on LLM judge, and `<untrusted_agent_output>` framing.
6. **Concurrent Concurrency & Last-Owner Locking (`queue.py`, `auth_service.py`):** `Organization` `FOR UPDATE` serialization verified on PostgreSQL 16.
