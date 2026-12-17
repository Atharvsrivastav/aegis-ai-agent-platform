# AEGIS M8 — STRIDE Threat Model

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)

---

## 1. Assets & Trust Boundaries

### Critical Assets
1. **Tenant Domain Data:** `AgentDefinition`, `AgentRun` (prompts/outputs), `ExecutionTrace`, `ToolPolicy`, `ToolAuditLog`, `EvaluationDataset`, `EvaluationCase`, `EvaluationRun`, `EvaluationResult`, `ExecutionJob`.
2. **Identity & Access Credentials:** `User.password_hash` (Argon2id), `ConsoleSession.session_id_hash`, `API_KEY`, `AEGIS_CONSOLE_ACCESS_SECRET`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`.
3. **Organization Integrity:** `OrganizationMembership` roles (`owner`, `admin`, `developer`, `viewer`) and the last-active-Owner invariant.
4. **Compute & Billing Budgets:** LLM API credits, `DurableWorker` concurrency slots, token budgets.

### Trust Boundaries
- **TB1 (Browser -> Next.js BFF):** Untrusted internet/browser client; protected by `HttpOnly` HMAC-signed cookie, `Origin`/`Host` CSRF, `zod` validation, and bounded JSON bodies.
- **TB2 (Next.js BFF -> FastAPI Backend):** Server-to-server boundary; protected by `X-API-Key` and server-derived `X-Session-Hash`.
- **TB3 (FastAPI Route -> Service -> PostgreSQL):** Tenant boundary; protected by `OrganizationContext`, `require_permission`, and `WHERE organization_id = :org_id`.
- **TB4 (`DurableWorker` -> Job Handler -> LLM / ToolGuard):** Async execution boundary; protected by `job.organization_id`, `_verify_active_organization`, `extra="forbid"` payloads, `ToolGuard` default-deny, and `tools=[]` on judge.

---

## 2. Threat Actors

1. **Anonymous External Attacker** (unauthenticated internet/network access)
2. **Authenticated Malicious Customer** (valid user in Org B targeting Org A)
3. **Malicious Organization Member** (`viewer` or `developer` attempting vertical escalation)
4. **Compromised User Session** (stolen cookie or replay attempt)
5. **Malicious / Compromised AI Agent Input** (prompt injection via user prompt or dataset case)
6. **Compromised Worker** (stale lease, crashed worker, or tampered payload)
7. **Malicious Insider / Operator** (log access, DB access)
8. **Compromised Third-Party LLM Provider** (malicious tool calls or malformed JSON)

---

## 3. STRIDE Analysis

| Category | Threat Scenario | Actor | Existing Mitigation | Gap / Residual Risk | Finding Ref |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Spoofing** | Replay revoked session cookie | Compromised Session | Server-side `ConsoleSession.revoked_at` & `expires_at` check on `/api/v1/auth/me` and every request | Legacy `/api/v1/console-auth/sessions` creates userless sessions | AEGIS-SEC-05 |
| **Spoofing** | Brute-force login / registration spam | Anonymous Attacker | PostgreSQL `LoginRateLimit` by `client_hash` | Public registration enabled unconditionally | AEGIS-SEC-04 |
| **Tampering** | Forged `organization_id` in job payload or BFF header | Malicious Customer / Worker | `extra="forbid"` on job payloads; BFF strips/derives `X-Session-Hash` from cookie | None in current code; RLS absent as DB backstop | AEGIS-SEC-01 |
| **Tampering** | Concurrent demotion of last two Owners | Malicious Owner / Race | `Organization` `FOR UPDATE` -> `OrganizationMembership` `FOR UPDATE` | Verified safe on PG 16 | — |
| **Repudiation** | Deny performing role change, tool policy edit, or login | Malicious Member / Insider | Stdout JSON logs (`request_id`) | No persistent queryable `SecurityAuditLog` table | AEGIS-SEC-03 |
| **Info Disclosure** | Cross-tenant IDOR on agents, runs, traces, jobs, members | Malicious Customer | All queries filter by `organization_id` and return `404` | No PostgreSQL RLS defense-in-depth | AEGIS-SEC-01 |
| **Info Disclosure** | Secrets leaked in logs or `AgentRun` DB rows | Insider / Operator | `app/core/logging.py` redacts headers/keys/passwords | `AgentRun.input`/`output` stored unredacted | AEGIS-SEC-09, SEC-14 |
| **Denial of Service** | Flood `/api/v1/agents/runs` or `/jobs` to drain LLM budget / DB pool | Malicious Customer | `max_concurrent_jobs_per_org` + token budgets | No HTTP API rate limiting on execution/job endpoints | AEGIS-SEC-02 |
| **Elevation of Privilege** | `admin` promotes self to `owner`; `viewer` calls `POST /agents` | Malicious Member | `require_permission` + `ORG_ADMIN` check in `organization_service` | Frontend RBAC is UX-only (correctly backed by FastAPI) | — |
| **Elevation of Privilege** | Prompt injection triggers unauthorized tool or judge tool call | Malicious Agent Input / Compromised LLM | `ToolGuard` default-deny, 4 safe tools, judge `tools=[]` | Theoretical prompt-exfiltration if sensitive data is placed in context | — |
