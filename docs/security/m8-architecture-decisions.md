# AEGIS M8 — Security Architecture Decisions

- **Audited Repository:** `Atharvsrivastav/aegis-ai-agent-platform`
- **Audited `main` Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d`
- **PR / Branch:** `#17` (`feature/m8-security-audit`)
- **Status Legend:** `DECIDED` (architecture settled for M8 implementation), `PROPOSED` (recommended design pending M8.2 implementation/PG16 verification), `DEFERRED` (optional/future hardening), `BLOCKED` (waiting on prerequisite).
- **Important:** None of the M8.1 or M8.2 controls below are implemented in `1cf800a`.

---

## 1. Executive Summary

AEGIS M7.5 enforces multi-tenant isolation at the application layer (`OrganizationContext` + `WHERE organization_id = :org_id` filters), using a single `DATABASE_URL` (`config.py:30-33`, `session.py:17-31`) connected as the PostgreSQL table owner without Row-Level Security (RLS). M8 establishes a two-stage hardening plan:
1. **M8.1 (Application & Operational Hardening):** Rate limiting (`AEGIS-SEC-02`), registration toggle (`SEC-04`), persistent `SecurityAuditLog` (`SEC-03`), HTTP security headers (`SEC-06`), legacy `console_auth` removal (`SEC-05`), `API_KEY_PREVIOUS` rotation (`SEC-07`), `Retry-After` forwarding (`SEC-08`), payload redaction (`SEC-09`), and CI scanning (`SEC-10`).
2. **M8.2 (Database-Level Isolation & Worker Identity):** Non-owner DB roles with `FORCE ROW LEVEL SECURITY` on 12 domain/audit tables, fail-closed API/worker transaction context initialization, canonical `workers` registry with non-interchangeable `aegis_worker_<id>` / `aegis_worker_exec_<id>` identities, `aegis_reaper` recovery separation, opaque lease tokens, and isolated connection pools.

---

## 2. Threat Assumptions

1. **Developer query-filter omission:** A future service/route change omits `.where(Model.organization_id == org_id)`.
2. **Compromised API process:** An attacker achieves SQL injection or RCE in FastAPI and holds the API's PostgreSQL credentials.
3. **Compromised worker process:** Untrusted LLM output, prompt injection, or a dependency vulnerability compromises `DurableWorker` (`exec_db` / `claim_db`).
4. **Compromised external LLM provider / long-running external call:** Provider API calls continue after DB lease revocation unless the worker OS process or provider request is terminated.
5. **Malicious DB superuser / table owner:** Out of scope for PostgreSQL RLS (`BYPASSRLS` / superuser always bypasses RLS).

---

## 3. Security Boundaries

- **B1 (Browser -> Next.js BFF):** Untrusted; `HttpOnly` HMAC cookie, `Origin`/`Host` CSRF, `zod` validation.
- **B2 (BFF -> FastAPI):** `X-API-Key` + server-derived `X-Session-Hash`.
- **B3 (FastAPI -> PostgreSQL):** `OrganizationContext` + `aegis_app` (`FORCE RLS` for accidental-omission defense).
- **B4 (`DurableWorker` Queue -> PostgreSQL):** `aegis_worker_<id>` (`role_kind = 'queue'`) via hardened `SECURITY DEFINER` functions + `lease_token_hash` (Model 2), or `aegis_tenant_worker_<org>` (Model 3).
- **B5 (`DurableWorker` Execution -> PostgreSQL):** `aegis_worker_exec_<id>` (`role_kind = 'execution'`, `exec_db` RLS bound to `session_user` + `worker_organization_scopes`) in Model 2, or `aegis_tenant_exec_<org>` (`tenant_db_principals`) in Model 3.
- **B6 (Control-Plane Reaper -> PostgreSQL):** `aegis_reaper` (`aegis_recover_expired_leases` only, never runs LLM payloads).

---

## 4. RLS Architecture

### ADR-M8-01 — 12-Table `FORCE ROW LEVEL SECURITY` with Fail-Closed Context
- **Decision ID:** `ADR-M8-01` | **Status:** `PROPOSED`
- **Decision:** Enable `ENABLE` + `FORCE ROW LEVEL SECURITY` on **9** top-level tables (`agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `tool_audit_logs`, `evaluation_datasets`, `evaluation_runs`, `execution_jobs`, and M8.1's `security_audit_logs`) and **3** child tables (`execution_spans`, `evaluation_cases`, `evaluation_results`) — **12** RLS-protected tables total — using both `USING` and `WITH CHECK` policies with the standardized regex-guarded UUID expression (`CASE WHEN current_setting('app.current_organization_id', true) ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' THEN current_setting('app.current_organization_id', true)::uuid ELSE NULL END`) so unset, empty, or malformed values return `NULL` (`0` rows on `SELECT`, `42501` `WITH CHECK` failure on `INSERT`/`UPDATE`, no cast exceptions). On `security_audit_logs`, runtime `aegis_app` receives `SELECT` and `INSERT` only (`REVOKE UPDATE, DELETE` for append-only integrity). Exempt **13** tables (`8` M7.5: `organizations`, `users`, `organization_memberships`, `console_sessions`, `login_rate_limits`, `model_pricings`, `worker_heartbeats`, `alembic_version`; `1` M8.1: `api_rate_limits`; `4` M8.2: `workers`, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`).
- **Pre-Authentication vs. Tenant-Scoped `SecurityAuditLog` Boundary (`0014`):** `security_audit_logs` stores **only** tenant-owned events (`organization_id UUID NOT NULL`). Pre-authentication events (failed logins, unknown emails, unauthenticated rate-limit triggers) are **not** written to `security_audit_logs` and are instead emitted to structured UTC JSON stdout logs (`app/core/logging.py`, `client_hash` + `request_id`, no raw secrets) — never assigned an organization from untrusted headers/payloads and never queryable via tenant APIs. (Alternatives rejected: nullable `organization_id` in `security_audit_logs` risks `NULL`-row leakage under RLS; pre-auth email-to-org lookup leaks tenant existence.)
  - *Tenant-scoped events (`security_audit_logs`):* successful login (post-auth when `active_organization_id` is resolved), registration (under newly created `Organization.id`), organization switch (verified target org), password change & session revocation (when `active_organization_id` is present; otherwise stdout), membership changes, tool-policy changes, and job cancellation.
  - *Interval between `0014` (M8.1) and `0016` (M8.2):* Between `0014` and `0016`, `security_audit_logs` is protected **only** by application-level tenant filtering (`WHERE organization_id = org_ctx.organization_id`); PostgreSQL `FORCE RLS` and `REVOKE UPDATE, DELETE` take effect only when `0016` is applied.
- **Alternatives Considered:** Application-only filtering (status quo); RLS on top-level tables only (leaves child tables unprotected); excluding `security_audit_logs` from RLS (rejected: creates an unprotected tenant-owned audit table).
- **Reason for Selection:** Prevents cross-tenant reads/writes from accidental query-filter omissions across all domain tables, inherited-ownership children, and tenant-scoped security audit logs.
- **Security Implications:** Fails closed (`0` rows / `42501` `WITH CHECK` error) when context is missing/malformed. Does **not** protect against superusers, table owners, `BYPASSRLS`, or a compromised process holding shared `aegis_app` credentials.
- **Operational Implications:** Requires migration `0016_postgres_rls_and_queue_functions` (after M8.1's `0013`–`0014` and M8.2's `0015`) and non-owner runtime roles.
- **Verification Method:** PostgreSQL 16 integration tests querying all 12 tables with unset, malformed, Org A, and Org B contexts, plus `UPDATE`/`DELETE` denial on `security_audit_logs`.
- **Remaining Limitations:** SQLite unit tests do not enforce RLS; PG16 CI is mandatory.

---

## 5. Database Role Architecture

### ADR-M8-02 — Least-Privilege Role Separation (API, Execution, Queue, Reaper, Migrator)
- **Decision ID:** `ADR-M8-02` | **Status:** `PROPOSED`
- **Decision:** Replace the single M7.5 table-owner `database_url` with five distinct role classes:
  1. **Migration Owner (`aegis_migrator`):** Owns tables, runs Alembic migrations (`0013+`), never used by runtime API or workers.
  2. **Application API (`aegis_app`):** Non-superuser, non-owner, `NO BYPASSRLS`. `SELECT`/`INSERT`/`UPDATE`/`DELETE` on domain/identity tables subject to `FORCE RLS`.
  3. **Worker Execution (`aegis_worker_exec_<id>` in Model 2 / `aegis_tenant_exec_<org>` in Model 3 / `aegis_app` in Model 1 baseline):** Domain table access under `FORCE RLS`; zero `EXECUTE` grants on queue claim/lease functions.
  4. **Worker Queue (`aegis_worker_<id>` in Model 2 / `aegis_tenant_worker_<org>` in Model 3 / `aegis_queue` in Model 1):** Zero direct table grants on `execution_jobs`, `organizations`, or domain tables; `EXECUTE` only on hardened worker queue `SECURITY DEFINER` functions.
  5. **Control-Plane Reaper (`aegis_reaper`):** `EXECUTE` only on `aegis_recover_expired_leases`; never runs LLM/agent handlers.
- **Alternatives Considered:** Single role for API + worker; `BYPASSRLS` on `DurableWorker` (rejected: full worker compromise exposes all tenants).
- **Reason for Selection:** Enforces least privilege across API, queue, execution, and recovery boundaries.
- **Security Implications:** Eliminates direct `SELECT * FROM execution_jobs` dumps by workers and prevents workers from invoking global lease recovery.
- **Operational Implications:** Requires separate SQLAlchemy `Engine`/credential configuration per role class (see `ADR-M8-09`).
- **Verification Method:** PG16 privilege-denial tests (`InsufficientPrivilege` on direct table access and cross-role function calls).
- **Remaining Limitations:** Shared `aegis_app` on API/Model 1 `exec_db` still allows `set_config` switching if the process is compromised.

---

## 6. API Transaction Lifecycle

### ADR-M8-03 — `Depends(get_db)` Injection + Active-Transaction `set_config` + `after_begin`
- **Decision ID:** `ADR-M8-03` | **Status:** `PROPOSED`
- **Decision:** Inject `db: Annotated[Session, Depends(get_db)]` into `require_active_organization` (`backend/app/auth/dependencies.py:48-50`). Because FastAPI caches `Depends(get_db)` per request and `require_verified_user_session` (`auth.py:67-78`) already starts `BEGIN` during `verify_user_session` (`auth_service.py:379-412`), `require_active_organization` sets `db.info["organization_id"] = str(org_id)` AND immediately executes `SELECT set_config('app.current_organization_id', :org_id, true)` when `db.in_transaction()` is `True`. Register `@event.listens_for(Session, "after_begin")` to re-apply `set_config(..., true)` on subsequent outer `BEGIN`s after `commit()`/`rollback()`. Clear `session.info.pop("organization_id", None)` in `get_db()` `finally:`.
- **Alternatives Considered:** Pure `after_begin` only (rejected: misses the first domain query inside the auth-started transaction); separate `get_auth_db` session (viable, higher pool pressure).
- **Reason for Selection:** Protects the very first domain query without doubling DB connections per request, and preserves `app.current_organization_id` across `SAVEPOINT` (`begin_nested()`) rollbacks because it is set in the outer transaction.
- **Security Implications:** Fails closed if `set_config` fails or `organization_id` is unset.
- **Operational Implications:** Minimal (one `set_config` call per outer transaction).
- **Verification Method:** PG16 tests 1–7 in Section 16 (first query, Org A -> Org B pool reuse, unauthenticated after authenticated, commit, rollback, `SAVEPOINT` rollback, missing/malformed context).
- **Remaining Limitations:** Must be paired with `get_db()` `finally:` cleanup to prevent `Session.info` leakage.

---

## 7. Worker Identity Architecture

### ADR-M8-04 — Canonical `workers` Registry with Non-Interchangeable Principals
- **Decision ID:** `ADR-M8-04` | **Status:** `PROPOSED`
- **Decision:** Introduce canonical `workers(worker_id PK, status, created_at, updated_at)`, `worker_principals(db_role PK, worker_id FK -> workers ON DELETE RESTRICT, role_kind IN ('queue','execution'), status, UNIQUE(worker_id, role_kind))`, and `worker_organization_scopes(worker_id FK -> workers ON DELETE RESTRICT, organization_id FK -> organizations ON DELETE RESTRICT, PK(worker_id, organization_id))`. Queue functions and `exec_db` RLS derive identity from `session_user` (ignoring caller-supplied `p_worker_id`) and require `w.status = 'active' AND p.status = 'active'`.
- **Alternatives Considered:** Using `worker_principals` as the canonical registry (rejected: `worker_id` is not unique across `'queue'` and `'execution'` rows); trusting `p_worker_id` string arguments (rejected: trivially spoofed under shared DB login).
- **Reason for Selection:** Enforces referential integrity, non-interchangeability between queue and execution logins, and unified deactivation across both principals.
- **Security Implications:** Eliminates `p_worker_id` spoofing and prevents inactive workers from claiming or executing.
- **Operational Implications:** Soft deactivation (`workers.status = 'disabled'`) preferred over `DELETE` to preserve `execution_jobs.worker_id` audit history.
- **Verification Method:** PG16 tests for foreign-key constraints, principal non-interchangeability, and inactive-worker denial.
- **Remaining Limitations:** Requires DB role provisioning per worker in Model 2/3.

---

## 8. Tenant Isolation Model

### ADR-M8-05 — Model 2 (Per-Worker Scoped Identities) Recommended Default; Model 3 for High-Isolation Tenants
- **Decision ID:** `ADR-M8-05` | **Status:** `PROPOSED`
- **Decision:**
  - **Model 1** (Shared `aegis_app` + `aegis_queue`): Protects **only** against accidental query-filter omissions; does **not** contain a compromised worker (worker can call `set_config` on `exec_db` or loop-claim across all orgs).
  - **Model 2** (`aegis_worker_<id>` + `aegis_worker_exec_<id>` mapped to `workers` + `worker_organization_scopes`): Recommended default for multi-tenant deployments requiring worker-compromise containment within assigned organization scopes (and `exec_db` RLS bound to `session_user` + `worker_organization_scopes` so GUC tampering cannot escape scope). Note: if a Model 2 worker is scoped to *all* organizations, it does **not** provide cross-tenant isolation upon compromise.
  - **Model 3** (`aegis_tenant_worker_<org>` + `aegis_tenant_exec_<org>` via `tenant_db_principals` + `aegis_reaper`): Strongest isolation; dedicated per-tenant queue and execution identities eliminate cross-tenant payload and domain access even on full worker compromise.
- **Alternatives Considered:** Model 1 alone (insufficient under worker compromise); Model 3 everywhere (high operational/connection overhead for small tenants).
- **Reason for Selection:** Balances strong DB-enforced worker containment (Model 2) with an upgrade path to strict single-tenant pools (Model 3).
- **Security Implications:** Model 2 isolates ungranted orgs; Model 3 isolates every org.
- **Operational Implications:** Model 3 requires per-tenant worker processes, DB logins, and connection pools.
- **Verification Method:** Adversarial PG16 tests attempting cross-scope claim and `set_config` GUC escape on `exec_db`.
- **Remaining Limitations:** Model 2 workers scoped to multiple orgs still share blast radius across their own allowlisted orgs.

---

## 9. Queue and Reaper Privilege Architecture

### ADR-M8-06 — Hardened `SECURITY DEFINER` Queue Functions & Separate `aegis_reaper` Role
- **Decision ID:** `ADR-M8-06` | **Status:** `PROPOSED`
- **Decision:** Revoke all direct table grants on `execution_jobs` from worker roles. Expose `aegis_claim_next_jobs`, `aegis_renew_lease`, `aegis_complete_job`, `aegis_fail_or_retry_job`, `aegis_finalize_cancelled_job`, and `aegis_update_job_result_ref` as `SECURITY DEFINER` functions (`SET search_path = pg_catalog, public`, `REVOKE ALL FROM PUBLIC`). Grant `aegis_recover_expired_leases` **exclusively** to `aegis_reaper` (zero `EXECUTE` for workers), using `FOR UPDATE SKIP LOCKED` on `execution_jobs` only.
- **Baseline Mismatch Identified:** In M7.5, `recover_expired_leases` (`recovery.py:28-39`) uses a plain `SELECT` without `SKIP LOCKED` and runs inside `DurableWorker.run_once` (`worker.py:103-112`); also `update_job_result_reference` (`handlers.py:18`, `queue.py:380-403`) runs on `exec_db`. In M8.2, `recover_expired_leases` moves to `aegis_reaper`, and `update_job_result_reference` should run via `finish_db`/`queue` session (or a `SECURITY DEFINER` call) so `exec_db` needs no `UPDATE` on `execution_jobs`.
- **Alternatives Considered:** Letting workers run `recover_expired_leases` (rejected: allows compromised worker to manipulate global recovery).
- **Reason for Selection:** Prevents direct `execution_jobs` table dumps and isolates global recovery from untrusted LLM workers.
- **Security Implications:** `FOR UPDATE SKIP LOCKED` avoids row-lock deadlocks provided `aegis_recover_expired_leases` never locks `workers` and triggers/FKs do not introduce inverse lock orders; relation-level DDL locks are still possible.
- **Operational Implications:** Requires running a lightweight `aegis_reaper` loop/cron separately from LLM workers.
- **Verification Method:** PG16 tests verifying workers get `InsufficientPrivilege` on `execution_jobs` and `aegis_recover_expired_leases`.
- **Remaining Limitations:** Any SQL bug in a `SECURITY DEFINER` body compromises its boundary; requires strict SQL review.

---

## 10. Lease-Token Design

### ADR-M8-07 — Server-Generated Opaque Lease Tokens (`pgcrypto` / PG16 `sha256`)
- **Decision ID:** `ADR-M8-07` | **Status:** `PROPOSED`
- **Decision:** On claim, `aegis_claim_next_jobs` generates a 256-bit opaque token via `encode(gen_random_bytes(32), 'hex')` (`pgcrypto`; or dual `gen_random_uuid()` without `pgcrypto`), stores `pg_catalog.sha256(convert_to(v_lease_token, 'UTF8'))` in `execution_jobs.lease_token_hash BYTEA`, and returns the raw token once to the claiming worker. Every lease mutation (`renew_lease`, `complete_job`, `fail_or_retry_job`, `finalize_cancelled_job`, `update_job_result_ref`) requires `lease_token_hash = pg_catalog.sha256(convert_to(p_lease_token, 'UTF8'))` alongside `session_user`-derived `worker_id` and `status = 'running'`. Tokens are cleared (`NULL`) on completion, failure, cancellation, or recovery, and never logged or returned by `GET /api/v1/jobs`.
- **Alternatives Considered:** `worker_id` fencing alone (insufficient if `job_id` is observed or `p_worker_id` is spoofed).
- **Reason for Selection:** Provides cryptographic proof of claim ownership per execution attempt.
- **Security Implications:** Prevents replay of old lease tokens after recovery or reassignment.
- **Operational Implications:** Worker holds raw `lease_token` in memory only for the active task.
- **Verification Method:** PG16 tests for wrong token, replayed token after recovery, and `GET /jobs` non-exposure.
- **Remaining Limitations:** Does not protect against a compromised worker that legitimately claimed the job and still holds its active token.

---

## 11. Worker Revocation Strategy

### ADR-M8-08 — Synchronous Lease Revocation + Option A/D Bounded Execution (Option C Optional)
- **Decision ID:** `ADR-M8-08` | **Status:** `PROPOSED` (Option C: `DEFERRED` / Optional)
- **Decision:** Admin deactivation locks `workers` (`FOR UPDATE`), sets `workers.status = 'disabled'`, and locks that worker's `running` `execution_jobs` (`ORDER BY id FOR UPDATE`), synchronously setting `lease_token_hash = NULL` and `lease_expires_at = now()`. Adopt **Option A + D** (check `w.status = 'active' AND p.status = 'active'` on every RLS statement + block lease mutations, allowing bounded completion of any already-open `exec_db` statement/transaction). **Option C** (`ALTER ROLE ... NOLOGIN` + `pg_terminate_backend()`) is an optional high-containment add-on.
- **Alternatives Considered:** Holding `workers FOR SHARE` for entire `exec_db` transactions (Option B — rejected: starves admin deactivation).
- **Reason for Selection:** Avoids deactivation deadlocks/starvation while immediately revoking leases and blocking new `READ COMMITTED` statements.
- **Security Implications:** Explicitly acknowledges that DB deactivation **does not** retroactively cancel already-running SQL, already-written `COMMIT`, OS worker processes, or in-progress external LLM/tool HTTP calls (and `_heartbeat_loop` is cooperative only).
- **Operational Implications:** Option C, if enabled, severs pooled DB connections and requires `pg_signal_backend`.
- **Verification Method:** PG16 concurrent deactivation + claim/renewal/completion/reaper tests.
- **Remaining Limitations:** Stopping external LLM API costs mid-request requires OS worker/container termination or provider-side cancellation.

---

## 12. Connection Pooling Design

### ADR-M8-09 — Separate Engines & Pools per Database Identity (Never `SET ROLE` on Shared Pool)
- **Decision ID:** `ADR-M8-09` | **Status:** `PROPOSED`
- **Decision:** Maintain separate SQLAlchemy `Engine` and `sessionmaker` instances per database identity/credential (`api_engine` as `aegis_app`; `worker_queue_engine` as `aegis_worker_<id>`; `worker_exec_engine` as `aegis_worker_exec_<id>`; `reaper_engine` as `aegis_reaper`). Never share a single `QueuePool` across different `session_user` roles or rely on `SET ROLE` on a privileged pool. Retain `pool_pre_ping=True`, clear `session.info.pop("organization_id", None)` on checkin/close, and rely on `set_config(..., true)` transaction-local reset on `COMMIT`/`ROLLBACK`.
- **Baseline Mismatch Identified:** M7.5 `Settings.database_url` (`config.py:30-33`) and `create_db_engine` (`session.py:17-31`) support only one engine/credential.
- **Alternatives Considered:** Single privileged pool with `SET ROLE` (rejected: `RESET ROLE` failure or SQL injection allows `RESET ROLE` back to privileged role).
- **Reason for Selection:** Guarantees physical credential and pool isolation per identity.
- **Security Implications:** A worker can never check out a connection authenticated as another worker or as `aegis_reaper`.
- **Operational Implications:** Increases total DB connection count (`db_pool_size` + `db_max_overflow` per engine; Model 3 scales linearly with tenant pools and may require PgBouncer in transaction mode if tenant count grows).
- **Verification Method:** PG16 `pool_size=1, max_overflow=0` tests verifying `session_user` and `current_setting('app.current_organization_id', true)` across Org A -> Org B -> unauthenticated reuse.
- **Remaining Limitations:** Transaction-mode external poolers (e.g., PgBouncer) are compatible with `set_config(..., true)` only within a single transaction, matching our `after_begin` + `require_active_organization` design.

---

## 13. Rejected Alternatives

1. **`BYPASSRLS` on `DurableWorker`:** Rejected (worker compromise exposes all tenants' domain tables).
2. **Pure `after_begin` hook without active-transaction `set_config`:** Rejected (misses the first domain query in the auth-started transaction).
3. **`worker_principals` as canonical worker registry:** Rejected (`worker_id` is not unique across `'queue'` and `'execution'` rows).
4. **Trusting caller-supplied `p_worker_id`:** Rejected (trivially spoofed under shared DB login).
5. **Holding `workers FOR SHARE` across entire `exec_db` transactions (Option B):** Rejected (starves admin deactivation during slow transactions).
6. **`SET ROLE` on a single shared privileged pool:** Rejected (SQL injection can `RESET ROLE`).

---

## 14. Residual Risks & API Compromise Boundary

1. **Compromised API process (`aegis_app`):** Under the shared `aegis_app` role with a mutable `app.current_organization_id` GUC, RLS protects against accidental query-filter omissions, **not** a compromised API process (RCE/SQLi), which can call `set_config` for any org UUID. Stronger API isolation models:
   - *Per-tenant API DB identities:* Eliminates cross-tenant SQL access on compromise, but breaks shared API pooling (1 pool per tenant).
   - *Trusted DB-side session-to-org mapping (`SECURITY DEFINER`):* Resolves `active_organization_id` inside PostgreSQL from `console_sessions`, preventing arbitrary UUID switching without an active session row, though still vulnerable if the compromised API process can read/forge session hashes.
   - *Dedicated single-tenant API credentials/deployments:* Strongest isolation for enterprise/dedicated deployments at dedicated-infra cost.
2. **Multi-org Model 2 worker compromise:** Can still access payloads/data for organizations in its own `worker_organization_scopes` allowlist.
3. **In-flight external LLM/tool calls on deactivation:** Continue until OS process termination, provider cancellation, or timeout; external API costs may still accrue.
4. **Already-written `exec_db` transaction `COMMIT`:** Succeeds unless Option C (`pg_terminate_backend`) is enabled.
5. **Malicious DB superuser / table owner:** Always bypasses PostgreSQL RLS.

---

## 15. Implementation Dependencies

- **M8.1** depends only on M7.5 (`1cf800a`, Alembic head `0012_tenant_resource_isolation`) and can proceed independently of M8.2, creating `0013_api_rate_limits` and `0014_security_audit_logs` (`organization_id NOT NULL`).
- **M8.2** depends on M8.1's `0014` (or reconciling linear revision IDs `0015`–`0016`), resolving the open operational decisions (Model 2 vs Model 3 default, Option C backend termination toggle, `pgcrypto` availability, and `update_job_result_reference` session placement) and updating `Settings` / `create_db_engine` for multi-role DSNs.

---

## 16. PostgreSQL Integration Test Requirements (M8.2)

1. **First tenant query after authentication:** Single request without prior `commit()` sees `app.current_organization_id = Org A`.
2. **Org A followed by Org B on reused connection (`pool_size=1, max_overflow=0`):** Zero Org A rows visible to Org B.
3. **Unauthenticated request after authenticated request:** `app.current_organization_id` is unset; unfiltered `SELECT` returns `0` rows.
4. **Commit and subsequent transaction:** `after_begin` re-establishes `set_config` after `db.commit()`.
5. **Rollback and subsequent transaction:** `after_begin` re-establishes `set_config` after `db.rollback()`.
6. **Nested `SAVEPOINT` rollback:** `begin_nested()` + `rollback()` preserves outer `app.current_organization_id`.
7. **Missing or malformed organization context:** Unset, `''`, or non-UUID context evaluates to `NULL` -> `0` rows / `WITH CHECK` failure.
8. **Worker identity & lease-token tests:** `p_worker_id` spoofing ignored; `aegis_worker_exec_<id>` denied queue functions; `aegis_worker_<id>` denied domain tables and `aegis_recover_expired_leases`; replayed `lease_token` rejected; deactivated worker synchronously loses leases and fails new claims/statements.

---

## 17. Deployment and Migration Implications

- **Linear Alembic Migration Sequence (from M7.5 Head `0012_tenant_resource_isolation`):**
  1. `0013_api_rate_limits` (M8.1): Creates `api_rate_limits` for `AEGIS-SEC-02`.
  2. `0014_security_audit_logs` (M8.1): Creates append-only `security_audit_logs` (`organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT`).
  3. `0015_worker_identity_and_lease_tokens` (M8.2): Creates `workers`, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`, and `execution_jobs.lease_token_hash BYTEA`.
  4. `0016_postgres_rls_and_queue_functions` (M8.2): PostgreSQL-only (`bind.dialect.name == "postgresql"`): provisions `SECURITY DEFINER` queue/reaper functions, `REVOKE UPDATE, DELETE ON security_audit_logs FROM aegis_app`, and enables `FORCE ROW LEVEL SECURITY` on all **12** tables (`9` top-level + `3` child).
  - *Upgrade / Downgrade:* Clean and existing M7.5 deployments upgrade `0012 -> 0016` without data loss. Downgrading `0016` removes RLS/functions without data loss; downgrading `0015`–`0013` drops the newly introduced tables/columns and their rows.
- **Database Roles & `pgcrypto`:** Production/CI PostgreSQL 16 bootstrap must provision `aegis_migrator`, `aegis_app`, `aegis_reaper`, and per-worker/per-tenant roles, plus `CREATE EXTENSION IF NOT EXISTS pgcrypto;` (or use PG 16 built-in `gen_random_uuid()`).
- **Environment Configuration:** `Settings` will require separate connection strings (e.g., `DATABASE_URL` for `aegis_app`, `MIGRATION_DATABASE_URL` for Alembic, `WORKER_QUEUE_DATABASE_URL`, `WORKER_EXEC_DATABASE_URL`, `REAPER_DATABASE_URL`).
- **Process Topology:** `aegis_reaper` should run as a lightweight dedicated control-plane loop/service separate from LLM-executing `DurableWorker` processes.
