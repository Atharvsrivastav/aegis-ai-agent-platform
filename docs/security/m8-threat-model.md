# AEGIS M8 — STRIDE Threat Model

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)

---

## 1. Assets & Trust Boundaries

### Critical Assets
1. **Tenant Domain Data:** `AgentDefinition`, `AgentRun` (prompts/outputs), `ExecutionTrace`, `ExecutionSpan`, `ToolPolicy`, `ToolAuditLog`, `EvaluationDataset`, `EvaluationCase`, `EvaluationRun`, `EvaluationResult`, `ExecutionJob`.
2. **Identity & Access Credentials:** `User.password_hash` (Argon2id), `ConsoleSession.session_id_hash`, `API_KEY`, `AEGIS_CONSOLE_ACCESS_SECRET`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`.
3. **Organization Integrity:** `OrganizationMembership` roles (`owner`, `admin`, `developer`, `viewer`) and the last-active-Owner invariant.
4. **Compute & Billing Budgets:** LLM API credits, `DurableWorker` concurrency slots, token budgets.

### Trust Boundaries
- **TB1 (Browser -> Next.js BFF):** Untrusted client; protected by `HttpOnly` HMAC-signed cookie, `Origin`/`Host` CSRF, `zod` validation, and bounded JSON bodies.
- **TB2 (Next.js BFF -> FastAPI Backend):** Server-to-server boundary; protected by `X-API-Key` and server-derived `X-Session-Hash`.
- **TB3 (FastAPI Route -> Service -> PostgreSQL):** Tenant boundary; protected by `OrganizationContext`, `require_permission`, and `WHERE organization_id = :org_id`.
- **TB4 (`DurableWorker` -> Job Handler -> LLM / ToolGuard):** Async execution boundary; protected by `job.organization_id`, `_verify_active_organization`, `extra="forbid"` payloads, `ToolGuard` default-deny, and `tools=[]` on judge.

---

## 2. Threat Actors

1. **Anonymous External Attacker**
2. **Authenticated Malicious Customer** (valid user in Org B targeting Org A)
3. **Malicious Organization Member** (`viewer` or `developer` attempting vertical escalation)
4. **Compromised User Session** (stolen cookie or replay attempt)
5. **Malicious / Compromised AI Agent Input**
6. **Compromised Worker**
7. **Malicious Insider / Operator**
8. **Compromised Third-Party LLM Provider**

---

## 3. STRIDE Analysis

| Category | Threat Scenario | Actor | Existing Mitigation | Gap / Residual Risk | Finding Ref |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Spoofing** | Replay revoked session cookie | Compromised Session | Server-side `ConsoleSession` check on every request | Legacy `/api/v1/console-auth/sessions` creates userless sessions | AEGIS-SEC-05 (Medium) |
| **Spoofing** | Brute-force login / registration spam | Anonymous Attacker | PostgreSQL `LoginRateLimit` by `client_hash` | Public registration enabled unconditionally; hardcoded `Retry-After: 60` on BFF 429 | AEGIS-SEC-04 (Medium), SEC-08 (Medium) |
| **Tampering** | Forged `organization_id` in job payload or BFF header | Malicious Customer / Compromised Worker | `extra="forbid"` on job payloads; BFF derives `X-Session-Hash` from cookie | No PostgreSQL RLS backstop; worker DB role isolation needed in M8.2 | AEGIS-SEC-01 (Medium) |
| **Tampering** | Concurrent demotion of last two Owners | Malicious Owner / Race | `Organization` `FOR UPDATE` -> `OrganizationMembership` `FOR UPDATE` | Verified safe on PG 16 | — |
| **Repudiation** | Deny performing role change, tool policy edit, or login | Malicious Member / Insider | Stdout JSON logs (`request_id`) + `ToolAuditLog` | No persistent queryable `SecurityAuditLog` table | AEGIS-SEC-03 (Medium) |
| **Info Disclosure** | Cross-tenant IDOR on domain resources | Malicious Customer | All queries filter by `organization_id` and return `404` | No PostgreSQL RLS defense-in-depth | AEGIS-SEC-01 (Medium) |
| **Info Disclosure** | Secrets leaked in logs or `AgentRun` DB rows | Insider / Operator | `app/core/logging.py` redacts headers/keys/passwords | `AgentRun.input`/`output` stored unredacted | AEGIS-SEC-09 (Medium), SEC-14 (Low) |
| **Denial of Service** | Flood `/api/v1/agents/runs` or `/jobs` to drain LLM budget / DB pool | Malicious Customer | `max_concurrent_jobs_per_org` + token budgets | No HTTP rate limiting on execution/evaluation/job endpoints | AEGIS-SEC-02 (High) |
| **Elevation of Privilege** | `admin` promotes self to `owner`; `viewer` calls `POST /agents` | Malicious Member | `require_permission` + `ORG_ADMIN` check in `organization_service` | Missing CSP/security headers on frontend | AEGIS-SEC-06 (Medium) |
| **Elevation of Privilege** | Prompt injection triggers unauthorized tool or judge tool call | Malicious Agent Input / Compromised LLM | `ToolGuard` default-deny, 4 safe tools, judge `tools=[]` | No critical code path found; theoretical prompt-exfiltration if secrets placed in context | — |

---

## 4. Final Independent Review — Transaction Initialization and Queue Privileges

- **First-Transaction RLS Initialization & GUC Scope (`TB3`, Proposed M8.2):** In M7.5, `require_active_organization` (`dependencies.py:48-69`) does not receive `db`, while `require_verified_user_session` shares `get_db`'s `Session` and begins a transaction during `verify_user_session`. M8.2 must inject `db: Annotated[Session, Depends(get_db)]` into `require_active_organization` and explicitly execute `set_config('app.current_organization_id', :org_id, true)` when `db.in_transaction()` is `True` (plus `after_begin` for subsequent commits/rollbacks). Shared `aegis_app` + `set_config` RLS protects against **accidental query-filter omissions**, **not** a compromised process holding `aegis_app` credentials (which can change `app.current_organization_id`) or malicious DB superusers/`BYPASSRLS`.
- **Queue `ExecutionJob.payload` & Worker-Compromise Residual Risk (`TB4`, Proposed M8.2):** `aegis_queue` (`hb_db`, `claim_db`, `err_db`, `cancel_db`, `finish_db`) has zero direct table grants on `execution_jobs` or domain tables, and `aegis_recover_expired_leases` (`rec_db`) is restricted to a separate privileged `aegis_reaper` control-plane identity. However, if `exec_db` inside `_execute_claimed_job_inner` uses shared `aegis_app` (or if workers share `aegis_queue`), a compromised worker can still change `app.current_organization_id` on `exec_db`, claim across orgs, or spoof `p_worker_id`. True worker-compromise containment requires per-worker (`aegis_worker_<id>` / `aegis_worker_exec_<id>` mapped to the canonical `workers` registry via `worker_principals` + `worker_organization_scopes` + `lease_token_hash`) or dedicated per-tenant (`aegis_tenant_worker_<org>` / `aegis_tenant_exec_<org>` via `workers` + `tenant_db_principals`) credentials (see `m8-rls-architecture-assessment.md` Sections 3.3, 7.2, and 7.4).
