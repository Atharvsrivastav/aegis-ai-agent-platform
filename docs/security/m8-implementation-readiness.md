# AEGIS M8 — Implementation Readiness & Adversarial Review

- **Phase 0 Audited `main` Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`PR #17`, merged)
- **Active PR / Branch:** `PR #18` (`feature/m8-1-enterprise-security`, open / pending review)
- **Milestone Status:**
  - **M8.1 (Delivered in PR #18 — CI passing, NOT deployed to production):**
    - PostgreSQL-backed atomic API rate limiting (`AEGIS-SEC-02`, migration `0013_api_rate_limits`).
    - Tenant-scoped, append-only security audit logging (`AEGIS-SEC-03`, migration `0014_security_audit_logs`, `GET /api/v1/organizations/current/audit-logs`, `SecurityAuditPanel`).
    - Transaction-local tenant context propagation (`after_begin` listener in `backend/app/db/session.py` + isolated `audit_db` in `backend/app/api/rate_limit.py`) for isolated rate-limit audit writes.
    - Dynamic `Retry-After` propagation (`AEGIS-SEC-08`, `AegisApiError`, `handleBffError`, `POST /api/auth/login`).
  - **Deferred / Separately Scoped Security Findings (NOT delivered in PR #18):** `AEGIS-SEC-04` (Registration policy), `AEGIS-SEC-05` (Legacy `console-auth` cleanup), `AEGIS-SEC-06` (HTTP security headers), `AEGIS-SEC-07` (API key rotation), `AEGIS-SEC-09` (Output secret redaction), and `AEGIS-SEC-10`–`SEC-14` (CI scanning & low hygiene) remain scoped to follow-up milestones.
  - **M8.2A (Implemented on `feature/m8-2a-worker-identity` — `0015_worker_identity_leases`, pending PR #19 review, NOT deployed to production):** Canonical `workers` registry, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`, `execution_jobs.lease_token_hash`, `aegis_queue`/`aegis_reaper` `SECURITY DEFINER` queue/reaper functions (`session_user` authentication, server-clock `clock_timestamp()`, bounded parameters), `DurableWorker` multi-engine separation, and provisioning/rotation/revocation CLI with existing-role hardening and `pg_terminate_backend` session termination (see `docs/security/m8-2a-worker-identity-design.md`).
  - **M8.2B (Deferred / Not Yet Implemented):** Database-enforced PostgreSQL `FORCE ROW LEVEL SECURITY` policies (`0016`) across all 12 domain/audit tables, API `require_active_organization` global transaction context, and database-level `REVOKE UPDATE, DELETE` on `security_audit_logs`. Production deployment and database-enforced PostgreSQL RLS are **not** completed.

---

## 1. M8.1 — Security Controls Status & Readiness

PR #18 delivers `AEGIS-SEC-02`, `AEGIS-SEC-03`, and `AEGIS-SEC-08` (plus `after_begin` isolated audit context). All other M8.1b/M8.3/M8.4 items remain deferred or separately scoped.

| Workstream | Finding Ref | Status | Dependencies | Files Affected / Planned | Migration | Security Risks & Notes | Verification / Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **API Rate Limiting** | `AEGIS-SEC-02` (High) | **Implemented (PR #18)** | `api_rate_limits` atomic upsert (`rate_limit_service.py`) | `core/config.py`, `api/rate_limit.py`, `api/routes/{agents,evaluations,jobs,auth}.py`, `models/rate_limit.py`, `services/rate_limit_service.py` | `0013_api_rate_limits` (from `0012`) | Concurrent burst safety via `INSERT ... ON CONFLICT DO UPDATE`; fail-closed `503` on storage error | Burst tests on `/agents/runs`, `/evaluations/runs`, `/jobs`, `/auth/change-password` return `429` + `Retry-After` |
| **Security Audit Logging** | `AEGIS-SEC-03` (Med) | **Implemented (PR #18)** | `OrganizationContext`, `request_id` middleware, `after_begin` tenant context | `models/audit_log.py`, `services/{audit,auth,organization,tool}_service.py`, `api/routes/{organizations,tools,jobs}.py`, `db/session.py`, `frontend/.../security-audit-panel.tsx` | `0014_security_audit_logs` (`organization_id NOT NULL`; app-level filtering until M8.2 `0016` RLS) | Metadata allowlist/redaction; pre-auth failed logins stay in stdout logs; `after_begin` sets `set_config` for `audit_db` insert + post-commit `refresh` | `GET /api/v1/organizations/current/audit-logs` (`org:admin`) returns scoped events; PG16 `FORCE RLS` simulation test passes |
| **BFF `Retry-After` Propagation** | `AEGIS-SEC-08` (Med) | **Implemented (PR #18)** | None | `frontend/src/app/api/auth/login/route.ts`, `frontend/src/lib/api/client.ts`, `frontend/src/lib/auth/bff.ts` | None | Dropping `Retry-After` on 429 responses | Vitest (`login-retry-after.test.ts`) verifies dynamic `Retry-After` forwarding |
| **Registration Policy** | `AEGIS-SEC-04` (Med) | **Deferred / Separately Scoped** | None | `core/config.py`, `api/routes/auth.py`, `frontend/src/app/api/auth/register/route.ts`, `/login` UI | None | Accidental `true` default in production | Planned: `ALLOW_PUBLIC_REGISTRATION` defaults `false` in `production`/`staging` |
| **HTTP Security Headers** | `AEGIS-SEC-06` (Med) | **Deferred / Separately Scoped** | None | `frontend/next.config.ts`, `backend/app/main.py` | None | Overly permissive CSP (`unsafe-eval`) | Planned: `CSP`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy` |
| **Legacy Auth Cleanup** | `AEGIS-SEC-05` (Med) | **Deferred / Separately Scoped** | Migrate remaining tests | `backend/app/main.py`, `api/routes/console_auth.py` | None | Breaking legacy test helpers | Planned: `/api/v1/console-auth/*` removed |
| **API Key Rotation** | `AEGIS-SEC-07` (Med) | **Deferred / Separately Scoped** | None | `core/config.py`, `core/security.py` | None | Non-constant-time comparison | Planned: `API_KEY` + `API_KEY_PREVIOUS` via `secrets.compare_digest` |
| **Output Secret Redaction** | `AEGIS-SEC-09` (Med) | **Deferred / Separately Scoped** | None | `services/run_service.py` | None | Breaking structured JSON output | Planned: configurable redaction scrubs `sk-...` tokens in persisted outputs |
| **CI Scanning & Low Hygiene** | `SEC-10`–`SEC-14` | **Deferred / Separately Scoped** | None | `.github/workflows/{backend,frontend}-ci.yml`, `frontend/src/lib/auth/session.ts`, `core/logging.py` | None | False-positive CI noise | Planned: `pip-audit`, `npm audit`, Trivy; remove `"aegis-fallback-salt"`; purge expired rows |

---

## 2. M8.2 — Database Security & RLS Readiness

M8.2 **must not start** until the open operational decisions in Section 4 below are resolved.

| Workstream | Dependencies | Files Likely Affected | Migration Req. | Security Risks | Test Requirements | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Database Roles & Multi-Pool Config** | `ADR-M8-02`, `ADR-M8-09` | `core/config.py`, `db/session.py`, `worker.py` | Role bootstrap SQL / docs | Sharing one pool via `SET ROLE` | PG16 `session_user` & `InsufficientPrivilege` checks | Separate `Engine`/DSN for `aegis_app`, `aegis_worker_<id>`, `aegis_worker_exec_<id>`, `aegis_reaper`, `aegis_migrator` |
| **12-Table `FORCE RLS` Policies** | `ADR-M8-01`, non-owner roles | `alembic/versions/0016_postgres_rls_and_queue_functions.py` | `ENABLE` + `FORCE ROW LEVEL SECURITY` on 9 top-level (incl. `security_audit_logs`) + 3 child tables; `REVOKE UPDATE, DELETE` on `security_audit_logs` | Unset/malformed GUC crash or permissive fallback | PG16 unfiltered `SELECT`/`INSERT`/`UPDATE` across all 12 tables + `UPDATE`/`DELETE` denial on `security_audit_logs` | Unset/malformed GUC returns `0` rows / fails `WITH CHECK`; Org A isolated from Org B |
| **API Transaction Context** | `ADR-M8-03` | `auth/dependencies.py:48-69`, `db/session.py:50-60` | None | Missing first query in auth-started tx; `Session.info` leak on pool | PG16 tests 1–7 (`m8-architecture-decisions.md` §16) | `require_active_organization` injects `Depends(get_db)`, calls `set_config` if `in_transaction()`, `after_begin` handles post-commit/rollback, `get_db` clears `info` |
| **Canonical `workers` Registry & Scopes** | `ADR-M8-04`, `ADR-M8-05` | New `orchestration/worker_registry.py`, `models` | `0015_worker_identity_and_lease_tokens`: `workers`, `worker_principals`, `worker_organization_scopes` (`ON DELETE RESTRICT`) | Principal drift or orphaned scopes | FK constraint, inactive worker, and cross-scope denial tests | `workers.status != 'active'` fails both `'queue'` and `'execution'` identities |
| **Queue / Reaper Separation & `SECURITY DEFINER`** | `ADR-M8-06` | `orchestration/{queue,recovery,handlers,worker}.py` | `0016`: `SECURITY DEFINER` SQL functions + `REVOKE` table grants | SQL bug in `SECURITY DEFINER`; `exec_db` calling `update_job_result_reference` | Verify `aegis_worker_<id>` cannot `SELECT execution_jobs` or call `aegis_recover_expired_leases` | Only `aegis_reaper` executes `aegis_recover_expired_leases` (`FOR UPDATE SKIP LOCKED`) |
| **Opaque Lease Tokens** | `ADR-M8-07` | `orchestration/{models,queue,worker}.py` | `0015`: `execution_jobs.lease_token_hash BYTEA` + `pgcrypto` | Token leaked in logs or `GET /jobs` | Replay/wrong-token/post-recovery rejection tests | 256-bit token generated in DB, SHA-256 stored, verified on all lease mutations, cleared on exit |
| **Worker Revocation** | `ADR-M8-08` | `orchestration/{worker_registry,queue}.py` | None | Stale `exec_db` tx commit race | Concurrent deactivation vs claim/renewal/completion/reaper tests | Synchronous `lease_token_hash = NULL`, `lease_expires_at = now()`, lock order `workers` -> `execution_jobs` |

---

## 3. Phase 5 — Adversarial Review Matrix

| Scenario | Attack Preconditions | Expected Protection (Proposed M8.2) | Residual Risk | Required Test |
| :--- | :--- | :--- | :--- | :--- |
| **1. Compromised API process** | RCE / SQLi in FastAPI holding `aegis_app` DSN | `FORCE RLS` blocks queries if `app.current_organization_id` is unset; **does NOT** stop attacker calling `set_config` | **High residual risk:** attacker with `aegis_app` SQL execution can switch `app.current_organization_id` to any UUID | Documented boundary; per-tenant API creds out of M8.2 scope |
| **2. Compromised worker process** | Malicious LLM/tool RCE inside `DurableWorker` | **Model 2:** `aegis_worker_exec_<id>` RLS bound to `worker_organization_scopes`; **Model 3:** `aegis_tenant_exec_<org>` | **Model 1:** full cross-tenant read via `set_config`; **Model 2:** access within worker's allowlisted orgs | PG16 `set_config` to ungranted org UUID under `aegis_worker_exec_<id>` returns `0` rows |
| **3. Forged organization UUID** | Attacker passes foreign `org_id` in API body, header, or `set_config` | API ignores client org headers; Model 2/3 `exec_db` RLS rejects ungranted org UUIDs via `session_user` | API `aegis_app` still relies on `require_active_organization` | PG16 test calling `set_config` with Org B UUID under Org A-only worker |
| **4. Forged `worker_id`** | Compromised worker passes `p_worker_id = 'worker-victim'` | `SECURITY DEFINER` functions ignore `p_worker_id` and derive `v_worker_id` from `session_user` | None in Model 2/3 (shared `aegis_queue` in Model 1 cannot distinguish workers) | PG16 test passing victim `p_worker_id` under attacker's `session_user` |
| **5. Replayed lease token** | Attacker replays old `lease_token` after recovery/reassignment | `lease_token_hash` was cleared/rotated; `renew_lease`/`complete_job` matches 0 rows | None once `lease_token_hash` is cleared on deactivation/recovery | PG16 test replaying pre-recovery `lease_token` after job reassignment |
| **6. Stale DB connection** | Pooled connection reused from Org A -> Org B or after worker deactivation | `set_config(..., true)` clears on `COMMIT`/`ROLLBACK`; `get_db` clears `Session.info`; RLS checks `w.status` | Already-written uncommitted `exec_db` tx may still `COMMIT` unless Option C enabled | PG16 `pool_size=1` Org A -> Org B -> unauthenticated test |
| **7. Cross-tenant queue enumeration** | Compromised worker loops `aegis_claim_next_jobs` | **Model 2:** restricted to `worker_organization_scopes`; **Model 3:** single tenant; zero direct `SELECT execution_jobs` | **Model 1:** shared `aegis_queue` can sequentially claim all orgs | PG16 test asserting `InsufficientPrivilege` on `SELECT execution_jobs` and scoped claim only |
| **8. Unauthorized `SECURITY DEFINER` exec** | Worker calls `aegis_recover_expired_leases` or abuses `search_path` | `REVOKE ALL FROM PUBLIC`; `aegis_recover_expired_leases` granted to `aegis_reaper` only; `SET search_path = pg_catalog, public` | SQL bugs inside `SECURITY DEFINER` body | PG16 test invoking `aegis_recover_expired_leases` as `aegis_worker_<id>` -> `InsufficientPrivilege` |
| **9. Concurrent worker deactivation** | Admin deactivates worker while worker calls `claim` or `renew` | `workers` (`FOR UPDATE` vs `FOR SHARE`) -> `execution_jobs` (`FOR UPDATE`) lock order serializes cleanly | In-flight external LLM HTTP call continues until worker process/provider cancels | PG16 two-session concurrency test: deactivation vs `claim` and `renew` |
| **10. Concurrent lease recovery** | `aegis_reaper` runs while deactivation or completion holds row lock | `aegis_reaper` locks `execution_jobs` only with `FOR UPDATE SKIP LOCKED`; skips locked rows without deadlock | Relation-level DDL locks still block if DDL runs concurrently | PG16 concurrency test: `aegis_recover_expired_leases` alongside deactivation & completion |
| **11. Connection pool identity leakage** | Worker checks out connection expecting `aegis_worker_exec_<id>` | Separate `Engine` & `sessionmaker` per DB login (`ADR-M8-09`); never `SET ROLE` on shared pool | Misconfigured DSN env vars at deploy time | Startup/integration test asserting `session_user` per engine |
| **12. RLS bypass via privileged DB role** | App/worker connects as table owner, superuser, or `BYPASSRLS` | Separate `aegis_migrator` (owner) from runtime `aegis_app` / `aegis_worker_exec_<id>` (`NO BYPASSRLS`) | Malicious DB superuser always bypasses RLS | PG16 test asserting runtime roles have `rolbypassrls = false` and are not table owners |
| **13. Transaction context leakage** | `db.commit()` / `db.rollback()` / `SAVEPOINT` drops or leaks GUC | `after_begin` re-applies `set_config(..., true)` on new outer `BEGIN`; `SAVEPOINT` preserves outer GUC | Unhandled exception if `get_db` `finally:` didn't clear `Session.info` | PG16 multi-commit, rollback, and `SAVEPOINT` rollback tests |
| **14. External operation after revocation** | Worker deactivated while OpenAI/Anthropic HTTP call is in flight | DB lease revoked synchronously; `_heartbeat_loop` cancels cooperatively on next poll | **External HTTP call continues & incurs API cost** unless OS worker/container is killed | Documented limitation (cooperative heartbeat is not a security boundary) |

---

## 4. Open Decisions Required Before M8.2 Implementation

1. **Default M8.2 Worker Model (Model 2 vs Model 3 vs Model 1):** Confirm whether M8.2 ships **Model 2** (`aegis_worker_<id>` + `aegis_worker_exec_<id>`) as the required default and **Model 3** for high-isolation tenants.
2. **Option C Backend Termination (`pg_terminate_backend`):** Decide whether worker deactivation and/or `worker_organization_scopes` removal must also issue `ALTER ROLE ... NOLOGIN` + `pg_terminate_backend()`.
3. **`update_job_result_reference` Session Placement:** Decide whether `handlers.py` continues updating `execution_jobs.result_reference` via `exec_db` (requiring `UPDATE` on `execution_jobs` for `aegis_worker_exec_<id>`) or delegates it to the queue session / a `SECURITY DEFINER` function.
4. **`pgcrypto` Extension vs. PG 16 Built-ins:** Confirm `pgcrypto` availability in all target PostgreSQL 16 environments (or standardize on dual `gen_random_uuid()` + `pg_catalog.sha256()`).
5. **Migration `0016` Revision Alignment:** Confirm M8.1's `0013_api_rate_limits` and `0014_security_audit_logs` are merged cleanly so M8.2 can chain `0015_worker_identity_and_lease_tokens` and `0016_postgres_rls_and_queue_functions` (including `security_audit_logs` in the 12-table RLS inventory).

---

## 5. M8.1 Operational Reference (Rate Limits, Audit Taxonomy & Migrations)

- **Rate-Limit Defaults (`backend/app/core/config.py`):**
  - `RATE_LIMIT_AGENT_RUNS_MAX=30`, `RATE_LIMIT_AGENT_RUNS_WINDOW_SECONDS=60`
  - `RATE_LIMIT_EVALUATION_RUNS_MAX=10`, `RATE_LIMIT_EVALUATION_RUNS_WINDOW_SECONDS=60`
  - `RATE_LIMIT_JOBS_MAX=60`, `RATE_LIMIT_JOBS_WINDOW_SECONDS=60`
  - `RATE_LIMIT_CHANGE_PASSWORD_MAX=5`, `RATE_LIMIT_CHANGE_PASSWORD_WINDOW_SECONDS=300`
  - Operators adjust limits via environment variables; storage failures fail closed (`503 Service Unavailable`).
- **Audit Event Taxonomy (`security_audit_logs`):** `auth.register.succeeded`, `auth.login.succeeded`, `auth.organization.switched`, `auth.password.changed`, `auth.logout.revoked`, `organization.updated`, `membership.added`, `membership.updated`, `membership.removed`, `tool_policy.upserted`, `tool_policy.deleted`, `job.cancelled`, `security.rate_limit_exceeded`. Pre-authentication failed logins remain in structured UTC JSON stdout logs only.
- **Retention & Immutability Boundary:** `security_audit_logs` is append-only in application `Session` code (`before_flush` blocks ORM instance mutations/deletes, and `do_orm_execute` blocks bulk `Session.execute(update(...))` / `delete(...)`). Database-level `REVOKE UPDATE, DELETE` is deferred to M8.2 (`0016`), and DB superusers/table owners are never blocked by application-level guards or RLS.
- **Isolated Rate-Limit Audit Session (`api/rate_limit.py` & `db/session.py`):** When `ApiRateLimitedError` (`429`) triggers `security.rate_limit_exceeded`, the isolated `audit_db` session sets `audit_db.info["organization_id"]` from the server-verified `organization_id` (clearing `audit_db.info` in `finally:`). A `Session` `after_begin` listener in `backend/app/db/session.py` reads `session.info.get("organization_id")` on PostgreSQL and executes transaction-local `SELECT set_config('app.current_organization_id', :org_id, true)` at the start of every transaction—covering both the `INSERT`+`COMMIT` transaction and the post-commit `db.refresh(entry)` transaction—so `record_security_audit_event(..., commit=True)` succeeds under M8.2 `FORCE RLS` without leaking context on pooled connection reuse. If writing that audit record fails after the rate-limit counter has already committed, the error is logged (`rate_limit.audit_write_failed`) and the endpoint still fails closed with HTTP `429` + `Retry-After` (never allowing the protected request to execute).
- **Migrations & Rollback:** `alembic upgrade head` applies `0012 -> 0013_api_rate_limits -> 0014_security_audit_logs` without touching existing customer data. Downgrading `0014` or `0013` drops `security_audit_logs` or `api_rate_limits` and destroys their stored rows.
