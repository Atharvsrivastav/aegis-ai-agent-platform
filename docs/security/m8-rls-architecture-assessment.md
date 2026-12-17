# AEGIS M8 — PostgreSQL Row-Level Security (RLS) Architecture Assessment

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)

---

## 1. Current State & Problem Statement

AEGIS currently enforces tenant isolation at the application layer (`OrganizationContext` + mandatory `organization_id` filters in every service). If a future code change omits `.where(Model.organization_id == org_id)`, PostgreSQL will return rows across tenants because the application connects as the table-owning role without RLS policies.

---

## 2. Why `BYPASSRLS` on `DurableWorker` Is Rejected

Granting `BYPASSRLS` to the entire `DurableWorker` process is **unsafe under a worker-compromise threat model**:
- `DurableWorker` executes untrusted agent inputs, LLM responses, and evaluation payloads.
- If a vulnerability in the worker process (or a transitive dependency) grants an attacker access to the worker's database connection, a role with `BYPASSRLS` would allow unrestricted `SELECT`, `UPDATE`, and `DELETE` across **every tenant's domain tables** (`agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `evaluation_datasets`, `evaluation_results`, etc.).
- Therefore, **no** execution path inside `DurableWorker` may hold `BYPASSRLS` over tenant domain tables.

---

## 3. Evaluation of Worker Isolation Models (Proposed M8.2 Architecture)

> **Status Note:** All models below are **proposed M8.2 architecture** and are not implemented or tested in M7.5 (`1cf800a`).

### 3.1 Four Distinct Security Properties
To avoid conflating SQL table protection with worker-compromise containment, the architecture separates four independent properties:
1. **Preventing direct SQL access to queue tables:** Achieved by revoking all direct `SELECT`/`INSERT`/`UPDATE`/`DELETE` grants on `execution_jobs`, `organizations`, and domain tables from queue roles, routing all queue operations through hardened `SECURITY DEFINER` functions (`SET search_path = pg_catalog, public`, `REVOKE ALL FROM PUBLIC`).
2. **Restricting which jobs a worker can claim:** **Not** achieved by `SECURITY DEFINER` alone if every worker shares an unrestricted `aegis_queue` role; requires per-worker DB credentials (`session_user`) mapped to an explicit organization allowlist (`worker_organization_scopes`).
3. **Restricting cumulative cross-tenant payload access:** `worker_max_concurrent_jobs_per_org` bounds simultaneous slots, **not** sequential claiming over time. Preventing cumulative cross-tenant payload access requires restricting the worker's authorized organization scope (single-tenant or dedicated pool).
4. **Restricting actions against another worker's lease:** Requires DB-verified worker identity (`session_user`, ignoring caller-supplied `p_worker_id`) **and** server-generated opaque `lease_token` verification on every lease renewal, completion, failure, or cancellation call.

### 3.2 Comparison of Worker Architecture Alternatives

| Criterion | Model 1: Shared `aegis_queue` + `SECURITY DEFINER` (No Per-Worker Identity/Tokens) | Model 2: Per-Worker DB Credentials (`session_user`) + `worker_organization_scopes` + Lease Tokens | Model 3: Dedicated Per-Tenant Worker Pools (1 Org per Worker Credential) |
| :--- | :--- | :--- | :--- |
| **Direct Table Access (`execution_jobs` / Domain)** | Blocked (`aegis_queue` has zero direct table grants; `exec_db` uses `aegis_app` + `FORCE RLS`) | Blocked (same) | Blocked (same) |
| **Worker Identity & Lease Fencing** | **Weak:** shared DB login cannot distinguish workers; `p_worker_id` can be spoofed | **Strong:** `session_user` verified in DB + opaque `lease_token_hash` required | **Strong:** `session_user` + `lease_token_hash` |
| **Cumulative Cross-Tenant Payload Access** | **Unbounded across all orgs** (worker can loop `claim -> read -> fail/complete`) | **Bounded to worker's allowlisted orgs** (cannot claim ungranted orgs) | **Eliminated across tenants** (worker can only ever claim its single tenant) |
| **Operational Trade-offs** | Simplest ops (single `aegis_queue` credential, shared pool) | Moderate ops (per-worker DB logins + scope table management) | **Highest ops cost:** per-tenant worker processes, DB roles, idle overhead, connection scaling |

### 3.3 Recommended Design Path & Honest Threat-Boundary Limits (Proposed M8.2)
- **What Custom-GUC RLS (`aegis_app` + `set_config`) Protects Against vs. What It Does NOT:**

| Threat Scenario | Protected by Shared `aegis_app` + `set_config` RLS? | Why |
| :--- | :--- | :--- |
| **Accidental application query-filter omission** (bug omitting `.where(organization_id == ...)`) | **Yes** | `FORCE ROW LEVEL SECURITY` filters rows by the currently bound `app.current_organization_id`. |
| **Compromised API process holding `aegis_app` credentials** | **No** | Any session connected as `aegis_app` can execute `SELECT set_config('app.current_organization_id', '<any_org_uuid>', true)` and access any tenant's 12 RLS tables. |
| **Compromised worker process (`exec_db` using shared `aegis_app`)** | **No** | Even if `claim_db` is restricted by Model 2 or Model 3, if `exec_db` connects as shared `aegis_app`, a compromised worker can bypass `claim_db` and call `set_config` on `exec_db` for **any** organization. |
| **Malicious DB operator (`superuser` / table owner / `BYPASSRLS`)** | **No** | Superusers and `BYPASSRLS` roles bypass `FORCE ROW LEVEL SECURITY`. |

- **Consequence for Model 2 & Model 3:** Model 2 and Model 3 **do not** genuinely contain a compromised worker if `exec_db` still connects as the shared `aegis_app` role. True worker-compromise containment requires **`exec_db` to also use per-worker or per-tenant DB credentials** whose RLS policy validates `session_user` against DB-controlled scope tables (Section 7.4).
- **Strongest Isolation:** **Model 3 with per-tenant queue and execution roles** (`aegis_tenant_worker_<org>` + `aegis_tenant_exec_<org>`) eliminates cross-tenant data access on both `claim_db` and `exec_db` even under full worker compromise, at the cost of per-tenant worker processes, DB roles, and connection pools.
- **Pragmatic Default Baseline:** M8.2 starts with `aegis_app` (`FORCE RLS`) for accidental-omission defense-in-depth on API/`exec_db` and `aegis_queue` (`SECURITY DEFINER`, zero direct table grants) for queue maintenance, while explicitly documenting that shared-credential compromise containment requires per-worker/per-tenant `exec_db` credentials (Section 7.4).
- **Worker Session Split:** Inside `_execute_claimed_job_inner` (`worker.py:214`), `exec_db` uses the execution role (`aegis_app` in baseline, or per-worker/per-tenant execution role) initialized before `asyncio.create_task(handler(exec_db, ...))`, while `hb_db`, `claim_db`, `err_db`, `cancel_db`, and `finish_db` use the queue role (`aegis_queue`), and `rec_db` (lease recovery) is separated into a privileged **`aegis_reaper`** role.

---

## 4. Transaction-Local `SET LOCAL` Lifecycle Design (Proposed M8.2 Architecture)

Inspected `backend/app/db/session.py:50-60`, `backend/app/api/routes/auth.py:67-78`, `backend/app/auth/dependencies.py:36-69`, `backend/app/services/auth_service.py:379-412`, `backend/app/services/run_service.py:54,59,95,186`, `backend/app/services/evaluation_service.py:486,510,519,580,739,746,754,771`, and `backend/app/orchestration/worker.py`:
- **Why setting `SET LOCAL` once per HTTP request or once per job FAILS:**
  - `run_service.py` commits **4 times** per run (`54, 59, 95, 186`) and rolls back on errors (`87, 98`).
  - `evaluation_service.py` commits **per case** (`486..771`).
  - In PostgreSQL, `SET LOCAL` is scoped to the **current transaction only** and is cleared immediately upon `COMMIT` or `ROLLBACK`.
- **Verified Current M7.5 `require_active_organization` Signature (`dependencies.py:48-50`):**
  ```python
  def require_active_organization(
      ctx: Annotated[VerifiedSessionContext, Depends(require_authenticated_user)],
  ) -> OrganizationContext:
  ```
  In M7.5, `require_active_organization` does **not** receive a SQLAlchemy `Session` (`db`). Meanwhile, `require_verified_user_session` (`auth.py:67-78`) injects `db: Annotated[Session, Depends(get_db)]` and runs `verify_user_session(db, ...)` (`auth_service.py:382,388,392`), which begins the SQLAlchemy transaction (`BEGIN`) **before** `require_active_organization` runs.
- **Proposed M8.2 Implementable Dependency Flow:**
  1. **Inject `db` into `require_active_organization`:**
     ```python
     def require_active_organization(
         ctx: Annotated[VerifiedSessionContext, Depends(require_authenticated_user)],
         db: Annotated[Session, Depends(get_db)],
     ) -> OrganizationContext:
     ```
     Because FastAPI caches `Depends(get_db)` per request (`use_cache=True` default), `require_verified_user_session`, `require_active_organization`, and the route handler all receive the **exact same `Session` instance**.
  2. **Initialize the active auth transaction before any domain query:** Immediately after verifying `ctx.active_organization` and `ctx.active_membership` (before returning `OrganizationContext`), set `db.info["organization_id"] = str(ctx.active_organization.id)`. If `db.in_transaction()` is `True` and the bind dialect is `postgresql`, immediately execute:
     ```sql
     SELECT set_config('app.current_organization_id', :org_id, true);
     ```
     If `set_config` fails or `organization_id` is invalid, fail closed (raise `HTTPException(403)` / clear `db.info.pop("organization_id", None)`).
  3. **Re-establish after commits & rollbacks (`after_begin`):** Register `@event.listens_for(Session, "after_begin")` to execute `SELECT set_config('app.current_organization_id', :org_id, true)` whenever a new outer transaction starts after `db.commit()` or `db.rollback()`.
  4. **Nested transactions & savepoints (`begin_nested()` / `SAVEPOINT`):** In PostgreSQL, `set_config(..., true)` applies to the enclosing top-level transaction. Because `require_active_organization` (and `after_begin` on outer `BEGIN`) sets `app.current_organization_id` in the outer transaction *before* any endpoint `SAVEPOINT` begins, `ROLLBACK TO SAVEPOINT` rolls back only changes inside the savepoint and **preserves** `app.current_organization_id` for the remainder of the outer transaction. (Conversely, if `set_config` were ever called *inside* a savepoint that rolled back, it would be reverted; keeping initialization in `require_active_organization` / outer `after_begin` prevents this.)
  5. **Pool cleanup:** `get_db()` (`session.py:50-60`) clears `session.info.pop("organization_id", None)` in `finally:` before `session.close()`.

### Concrete Transaction Lifecycle Example (`evaluation_service.py`)
1. `require_verified_user_session` runs `verify_user_session(db)` -> `BEGIN` starts on `db` (`app.current_organization_id` unset; identity tables are RLS-exempt).
2. `require_active_organization` (sharing `db` via `Depends(get_db)`) resolves `org_a`, sets `db.info["organization_id"] = org_a`, sees `db.in_transaction() == True`, and immediately executes `SELECT set_config('app.current_organization_id', org_a, true)` on the open transaction.
3. `db.scalar(select(EvaluationDataset)...)` executes inside that same initial transaction with `app.current_organization_id = org_a` -> RLS allows Org A dataset.
4. Case 1 result committed (`db.commit()` at line `580`) -> PostgreSQL clears `app.current_organization_id`.
5. Case 2 starts (`db.scalar(select(AgentDefinition)...)`) -> triggers new `BEGIN` -> `after_begin` automatically re-establishes `set_config(..., org_a, true)`.
6. Request ends -> `get_db` clears `db.info` and closes session; connection returns to `QueuePool` with zero residual tenant context.

---

## 5. Table Classification (Consistent Across All Audit Docs)

- **Top-level tenant-owned tables (`9`):** `agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `tool_audit_logs`, `evaluation_datasets`, `evaluation_runs`, `execution_jobs`, **`security_audit_logs`** (added in M8.1 `0014`, append-only: `SELECT`/`INSERT` only for `aegis_app`).
- **Child tables with inherited ownership (`3`):** `execution_spans` (via `execution_traces`), `evaluation_cases` (via `evaluation_datasets`), `evaluation_results` (via `evaluation_runs`).
- **Total domain/audit tables requiring RLS policies (`12`):** All `9` top-level + `3` child tables under `aegis_app` (`ENABLE` + `FORCE ROW LEVEL SECURITY`).
- **Exempt tables (`13` total: `8` M7.5 + `1` M8.1 + `4` M8.2):** `organizations`, `users`, `organization_memberships`, `console_sessions`, `login_rate_limits` (pre-auth / identity resolution), `model_pricings`, `worker_heartbeats`, `alembic_version` (global catalog/infra), `api_rate_limits` (M8.1 `0013`), and `workers`, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals` (M8.2 `0015`).

---

## 6. Migration, Rollback & Required PostgreSQL 16 Tests

- **Migration (`0016_postgres_rls_and_queue_functions`, after M8.1 `0013`–`0014` and M8.2 `0015`):** Guarded with `if bind.dialect.name == "postgresql":`; creates fail-closed policies using the regex-guarded `CASE WHEN current_setting('app.current_organization_id', true) ~ '^[0-9a-fA-F]{8}-...$' THEN ...::uuid ELSE NULL END` expression (no unsafe direct cast) and enables `ENABLE` + `FORCE ROW LEVEL SECURITY` on the **12** tables (`REVOKE UPDATE, DELETE` on `security_audit_logs` from `aegis_app`). Note: between `0014` (M8.1) and `0016` (M8.2), `security_audit_logs` relies on application-level tenant filtering (`WHERE organization_id = org_ctx.organization_id`); PostgreSQL RLS is not active until `0016`. `downgrade()` drops policies/functions and disables RLS cleanly.
- **Required PostgreSQL 16 Tests:**
  1. Unfiltered `SELECT * FROM agent_definitions` as `aegis_app` returns `0` rows when `app.current_organization_id` is unset, and only Org A rows when set.
  2. Multi-commit `run_service` / `evaluation_service` execution succeeds across `db.commit()` and `db.rollback()` boundaries.
  3. Pooled connection reuse (`pool_size=1, max_overflow=0`) switching from Org A request to Org B request (and to unauthenticated request) never leaks Org A rows.
  4. `aegis_queue` role cannot `SELECT` from `agent_runs`, `evaluation_datasets`, or directly `SELECT * FROM execution_jobs` (`InsufficientPrivilege`).
  5. **First-query protection test:** In a single-request flow where `require_verified_user_session` runs first on `get_db` and the endpoint executes a single `SELECT` (no intermediate `commit()`), verify `current_setting('app.current_organization_id', true)` equals Org A's UUID on that very first query and Org B rows are hidden even without an application `.where()` filter.
  6. **Savepoint rollback test:** Execute `db.begin_nested()` + `rollback()` mid-request and verify `app.current_organization_id` remains active in the outer transaction.

---

## 7. Final Independent Review — Transaction Initialization and Queue Privileges

> **Status Note:** All RLS policies, `aegis_app`/`aegis_queue` roles, `require_active_organization` `db` injection, and `SECURITY DEFINER` queue functions described in this section are **proposed M8.2 architecture**. None of them are implemented or tested in the M7.5 baseline (`1cf800a`).

### 7.1 SQLAlchemy `after_begin` Lifecycle Proof & Approach Comparison
Tracing the exact FastAPI dependency chain on `1cf800a`:
1. `get_db` (`backend/app/db/session.py:50-60`) creates one `Session` per request (`autoflush=False`, `autocommit=False`, `expire_on_commit=False`).
2. `require_active_organization` (`backend/app/auth/dependencies.py:48-69`) -> `require_authenticated_user` (`dependencies.py:36-45`) -> `require_verified_user_session` (`backend/app/api/routes/auth.py:67-78`), which injects `db: Annotated[Session, Depends(get_db)]` (FastAPI caches `Depends(get_db)` per request, so it is the **same `Session`** used by domain endpoints).
3. `verify_user_session` (`backend/app/services/auth_service.py:379-412`) executes `db.get(ConsoleSession, ...)`, `db.get(User, ...)`, and `_load_active_memberships(db, ...)`. Those `SELECT`s start the SQLAlchemy transaction (`BEGIN`) **before** `require_active_organization` runs.
4. In M7.5, `require_active_organization` does not receive `db`; in M8.2, it must inject `db: Annotated[Session, Depends(get_db)]`, set `db.info["organization_id"]`, and immediately call `set_config` on the already-open transaction.

| Approach | First Query Safety | Multi-Commit / Rollback / Savepoint | Pooling | Worker Compatibility | Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Pure `after_begin` only** | **Unsafe (unset on 1st tx)** | Re-applies after outer commit | Safe if `info` cleared | Safe only if `info` set pre-`BEGIN` | **Rejected** |
| **`Depends(get_db)` + explicit `set_config` in `require_active_organization` (when `in_transaction()`) + `after_begin`** | **Safe** | Preserved across `SAVEPOINT` rollback & re-applied on new `BEGIN` | Safe (`get_db` clears `info`) | Safe (see Section 7.2) | **Recommended (Primary)** |
| **Close auth tx (`db.rollback()`) before setting `info` + `after_begin`** | **Safe** (forces fresh `BEGIN`) | Re-applies on new `BEGIN` | Safe (`get_db` clears `info`) | Safe | **Recommended (Alternative)** |
| **Separate `get_auth_db` session + tenant `get_db`** | **Safe** (domain session starts post-auth) | Re-applies on new `BEGIN` | Slightly higher pool usage | Separate factories already needed | **Viable (Higher Pool Cost)** |

### 7.2 Worker Execution-Session Lifecycle & Role Mapping (`worker.py`)
Inspected `backend/app/orchestration/worker.py`:
- `_execute_claimed_job(job)` (`worker.py:186-196`) only sets logging `contextvars` (`worker_id_var`, `job_id_var`, `organization_id_var`) and awaits `_execute_claimed_job_inner(job)`. It does **not** create `exec_db`.
- `_execute_claimed_job_inner(job)` (`worker.py:198-315`) creates `exec_db` (`worker.py:214`) and passes it to `handler(exec_db, self._settings, job)`.
- **Exact M8.2 Worker Role & Session Split:**

| Session | Location in `worker.py` | Purpose | Required DB Role (Proposed M8.2) | Tenant Context (`set_config` / `session_user`) |
| :--- | :--- | :--- | :--- | :--- |
| **`rec_db`** | `run_once` (`103-112`) | `recover_expired_leases` | **`aegis_reaper`** (separate control-plane recovery identity; **never** granted to ordinary workers) | None (returns job IDs/counts only; never reads `payload`) |
| `hb_db` | `run_once` (`117-124`), `shutdown` (`364-365`), `_heartbeat_loop` (`161-167`) | Worker heartbeats & `renew_lease` | `aegis_queue` (Model 1) / `aegis_worker_<id>` (Model 2) / `aegis_tenant_worker_<org>` (Model 3) | Verified via `session_user` + `lease_token_hash` in Model 2/3 |
| `claim_db` | `run_once` (`130-137`) | `claim_next_jobs` | `aegis_queue` (Model 1) / `aegis_worker_<id>` (Model 2) / `aegis_tenant_worker_<org>` (Model 3) | Scoped via `worker_organization_scopes` in Model 2/3 |
| `err_db` | `_execute_claimed_job_inner` (`202-210`, `246-256`) | `fail_or_retry_job` | `aegis_queue` (Model 1) / `aegis_worker_<id>` (Model 2) / `aegis_tenant_worker_<org>` (Model 3) | Verified via `session_user` + `lease_token_hash` in Model 2/3 |
| `cancel_db` | `_execute_claimed_job_inner` (`224-243`) | `finalize_cancelled_job` / `fail_or_retry_job` | `aegis_queue` (Model 1) / `aegis_worker_<id>` (Model 2) / `aegis_tenant_worker_<org>` (Model 3) | Verified via `session_user` + `lease_token_hash` in Model 2/3 |
| `finish_db` | `_execute_claimed_job_inner` (`266-315`) | `complete_job` / `fail_or_retry_job` / `finalize_cancelled_job` | `aegis_queue` (Model 1) / `aegis_worker_<id>` (Model 2) / `aegis_tenant_worker_<org>` (Model 3) | Verified via `session_user` + `lease_token_hash` in Model 2/3 |
| **`exec_db`** | `_execute_claimed_job_inner` (`214-222`) | `handler(exec_db, self._settings, job)` (agent/eval execution + `update_job_result_reference`) | **`aegis_app`** (Model 1 baseline only — accidental omission defense) / **`aegis_worker_exec_<id>`** (Model 2) / **`aegis_tenant_exec_<org>`** (Model 3) | **Set `exec_db.info["organization_id"] = str(job.organization_id)` (and `set_config` if `in_transaction()`) immediately inside `with` before `asyncio.create_task(handler(...))`; Model 2/3 RLS also binds `session_user` so GUC changes cannot escape scope; clear on exit** |

### 7.3 `aegis_queue` Privilege Review & Reassessment of `SECURITY DEFINER` Claims
`ExecutionJob.payload` (`backend/app/orchestration/models.py:82-86`, JSONB) stores customer prompts, `context`, `agent_id`, `dataset_id`, and `evaluator_config`. Removing direct `execution_jobs` table grants from `aegis_queue` in favor of `SECURITY DEFINER` functions (`SET search_path = pg_catalog, public`, `REVOKE ALL FROM PUBLIC`) prevents direct `SELECT * FROM execution_jobs`, **but does NOT by itself prevent a compromised worker from enumerating payloads across organizations**:
- `worker_max_concurrent_jobs_per_org` limits **simultaneous** running jobs per organization, **not cumulative claims over time**.

| Attack Scenario | Possible Under Proposed `SECURITY DEFINER` + Shared `aegis_queue`? | Enabling / Preventing Mechanism | Additional Control Required | Residual Risk |
| :--- | :--- | :--- | :--- | :--- |
| **A. Repeatedly claim & process jobs across every org** | **Yes** | Shared `aegis_queue` role can loop calling `aegis_claim_next_jobs` across all orgs over time | Per-tenant/per-tier worker pools (separate DB roles) or push-broker isolation | Shared multi-tenant pull workers can always read payloads of jobs they claim |
| **B. Fabricate `p_worker_id` in `aegis_claim_next_jobs`** | **Yes** | `p_worker_id` is a caller-supplied `text` parameter; DB cannot tell two processes sharing `aegis_queue` apart | Per-worker DB credentials (`session_user` bound to worker identity inside function) | Advisory `p_worker_id` under shared role |
| **C. Call `renew_lease` / `complete` / `fail` / `recover` with another worker's IDs** | **Yes** (if `job_id` UUID is known/observed; `recover` takes no `worker_id`) | Shared `aegis_queue` role + plain `p_worker_id` argument | Server-generated opaque **lease token** stored on `execution_jobs` + `session_user` binding | Cooperative fencing only without lease tokens |
| **D. Claim repeatedly while respecting `max_concurrent_jobs_per_org`** | **Yes** | Concurrency cap only bounds simultaneous slots, not sequential claim-and-complete loops | Per-tenant worker isolation & claim-rate anomaly detection | Inherent to shared pull-queue workers |
| **E. Exploit `SECURITY DEFINER` args/grants to read unclaimed jobs** | **Prevented if hardened** | `REVOKE` table grants from `aegis_queue`, fixed `search_path`, no dynamic SQL, `RETURNING` only claimed rows | Strict SQL review & PG16 privilege tests | Any SQL bug in `SECURITY DEFINER` body |

### 7.4 Proposed Worker Identity, `exec_db` Scoping, Reaper Separation & Lease Tokens
To address both queue-side spoofing and `exec_db` `set_config` bypass under a compromised worker:
1. **Database-Verifiable Worker Identity (`session_user`):** Each worker instance (or dedicated tenant pool) uses **separate, non-interchangeable** PostgreSQL login roles for queue operations (`aegis_worker_<id>`) versus domain execution (`aegis_worker_exec_<id>`). A shared database login **cannot** distinguish individual worker processes.
2. **Canonical Worker Registry, Principals & Scope Tables (Proposed M8.2 Schema — Non-Writable by Workers):**
   `worker_principals` is **not** the canonical worker registry because each worker has up to two principal rows (`queue` and `execution`). Instead, a canonical `workers` table owns worker identity and lifecycle:
   ```sql
   workers (
       worker_id TEXT PRIMARY KEY,
       status TEXT NOT NULL,
       created_at TIMESTAMPTZ NOT NULL,
       updated_at TIMESTAMPTZ NOT NULL
   )

   worker_principals (
       db_role TEXT PRIMARY KEY,
       worker_id TEXT NOT NULL REFERENCES workers(worker_id) ON DELETE RESTRICT,
       role_kind TEXT NOT NULL
           CHECK (role_kind IN ('queue', 'execution')),
       status TEXT NOT NULL,
       UNIQUE (worker_id, role_kind)
   )

   worker_organization_scopes (
       worker_id TEXT NOT NULL REFERENCES workers(worker_id) ON DELETE RESTRICT,
       organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
       PRIMARY KEY (worker_id, organization_id)
   )
   ```
   - For Model 3 (dedicated per-tenant execution): `tenant_db_principals(db_role TEXT PRIMARY KEY, organization_id UUID UNIQUE NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT)`.
   - **Lifecycle & Referential-Integrity Rules:**
     - **Canonical creation order:** Every worker must exist in `workers` before its `'queue'` or `'execution'` principal or `worker_organization_scopes` rows can be inserted (`FOREIGN KEY` enforcement).
     - **At most one principal per kind:** `UNIQUE (worker_id, role_kind)` ensures each canonical worker has at most one `'queue'` (`aegis_worker_<id>`) and one `'execution'` (`aegis_worker_exec_<id>`) principal, both referencing the same `workers.worker_id`.
     - **Canonical scope ownership:** Organization scopes belong to `workers.worker_id`, not individual `worker_principals` rows; a worker cannot access organizations absent from `worker_organization_scopes`.
     - **Fail-closed inactive worker check:** Both queue functions and `exec_db` RLS check `w.status = 'active' AND p.status = 'active'`. An inactive `workers` row fails authorization for **both** `'queue'` and `'execution'` identities even if `worker_principals.status` remains `'active'`.
     - **Deactivation & synchronous lease revocation:** Deactivating a worker (`workers.status != 'active'`) runs in a single transaction that locks `workers` (`FOR UPDATE`) and then locks that worker's `running` `execution_jobs` (`ORDER BY id FOR UPDATE`), **synchronously clearing `lease_token_hash = NULL` and setting `lease_expires_at = now()`**. Once committed, this prevents new claims (`aegis_claim_next_jobs`), blocks lease renewal/completion, makes those jobs immediately recoverable by `aegis_reaper`, and causes *new* `exec_db` `READ COMMITTED` statements to fail RLS (`NULL` -> `0` rows). It **does not** retroactively terminate an already-running SQL statement or an already-open `exec_db` transaction's `COMMIT` (unless PostgreSQL backend termination, Option C, is also configured), and it **never** terminates an in-progress external LLM/tool call or OS worker process (see item 7).
     - **Safe deletion (`ON DELETE RESTRICT` & soft deactivation preferred):** Foreign keys use `ON DELETE RESTRICT` so removing a worker cannot leave orphaned `worker_principals` or `worker_organization_scopes` rows. **Soft deactivation** (`workers.status = 'disabled'` / `'decommissioned'`) is preferred over `DELETE FROM workers` to preserve `execution_jobs.worker_id` audit history.
   - **Non-interchangeability:** `aegis_worker_<id>` (`role_kind = 'queue'`) has `EXECUTE` on worker queue functions only and **zero** grants on domain tables; `aegis_worker_exec_<id>` (`role_kind = 'execution'`) has domain-table grants under `FORCE RLS` and **zero `EXECUTE` grants** on queue claim/lease functions.
3. **Stronger `exec_db` Tenant Validation (Cannot Be Bypassed by Changing a Custom GUC):**
   - **Option 4A (Per-worker `exec_db` role + DB-scoped RLS — Model 2):** `exec_db` connects as **`aegis_worker_exec_<id>`** (never `aegis_worker_<id>` and never shared `aegis_app`). The RLS policy evaluates `app.current_organization_id` **only if** `EXISTS (SELECT 1 FROM workers w JOIN worker_principals p ON p.worker_id = w.worker_id JOIN worker_organization_scopes s ON s.worker_id = w.worker_id WHERE p.db_role = session_user AND p.role_kind = 'execution' AND w.status = 'active' AND p.status = 'active' AND s.organization_id = <guc_uuid>)`. Calling `set_config` with an ungranted org UUID returns `NULL` -> `0` rows. (Queue functions independently verify `w.status = 'active' AND p.db_role = session_user AND p.role_kind = 'queue' AND p.status = 'active'` for `aegis_worker_<id>`.)
   - **Option 4B (Per-tenant `exec_db` role — Model 3, Strongest):** `exec_db` connects as **`aegis_tenant_exec_<org>`**, and the RLS policy binds directly to `SELECT organization_id FROM tenant_db_principals WHERE db_role = session_user` with **no reliance on a mutable custom GUC**. Changing `app.current_organization_id` has zero effect.
4. **Privileged Recovery Separation (`aegis_reaper` vs Ordinary Workers):**
   - Ordinary worker roles (`aegis_queue` / `aegis_worker_*`) may **only** execute claim, heartbeat, result-ref, complete, fail/retry, and cancel functions; they must have **zero `EXECUTE` privilege** on `aegis_recover_expired_leases`.
   - Only a separate **`aegis_reaper`** role (used by a minimal control-plane recovery loop that never runs untrusted LLM/agent payloads) is granted `EXECUTE` on `aegis_recover_expired_leases` (`REVOKE ALL FROM PUBLIC`, `SET search_path = pg_catalog, public`, clears `lease_token_hash`, returns only job IDs/counts — never `payload`).
5. **Exact PostgreSQL 16 & `pgcrypto` Lease-Token Generation / Hashing:**
   - **With `pgcrypto` (`CREATE EXTENSION IF NOT EXISTS pgcrypto;`):** Generate a 256-bit opaque token via `encode(gen_random_bytes(32), 'hex')` inside `aegis_claim_next_jobs`, and store its SHA-256 digest via PostgreSQL 16 built-in `pg_catalog.sha256(convert_to(v_lease_token, 'UTF8'))` (or `pgcrypto` `digest(convert_to(v_token, 'UTF8'), 'sha256')`) in `execution_jobs.lease_token_hash BYTEA`.
   - **Without `pgcrypto` (PG 16 built-ins only):** Concatenate `replace(gen_random_uuid()::text, '-', '') || replace(gen_random_uuid()::text, '-', '')` (244 bits of CSPRNG entropy) and hash with built-in `pg_catalog.sha256(...)`.
   - Every lease mutation (`renew_lease`, `complete_job`, `fail_or_retry_job`, `finalize_cancelled_job`, `update_job_result_ref`) derives `v_worker_id` from `session_user` and verifies `id = p_job_id AND worker_id = v_worker_id AND status = 'running' AND lease_token_hash = pg_catalog.sha256(convert_to(p_lease_token, 'UTF8'))`.
6. **Model 3 End-to-End Specification (Dedicated Per-Tenant Worker Pools — Proposed High-Isolation Option):**
   - **Tenant-specific queue claim authorization:** Each tenant worker pool connects with a dedicated queue login (`aegis_tenant_worker_<org>`), mapped in `worker_principals` and `worker_organization_scopes` to **exactly one** `organization_id`. `aegis_claim_next_jobs` derives the worker identity from `session_user` and claims only jobs for that single `organization_id`.
   - **Tenant-specific execution DB identity:** `exec_db` connects with a dedicated execution login (`aegis_tenant_exec_<org>`), mapped in `tenant_db_principals` to that single `organization_id`.
   - **No cross-tenant payload retrieval through queue functions:** Because `aegis_tenant_worker_<org>` has zero direct table grants and `aegis_claim_next_jobs` filters by `worker_organization_scopes` via `session_user`, even a fully compromised worker cannot retrieve `ExecutionJob.payload` for any other tenant.
   - **No cross-tenant domain access through execution sessions:** Because `exec_db` RLS binds directly to `tenant_db_principals` via `session_user` (Option 4B), changing `app.current_organization_id` via `set_config` grants zero access to any other tenant's domain tables.
   - **Isolated control-plane recovery:** `aegis_recover_expired_leases` (`rec_db`) is never granted to `aegis_tenant_worker_<org>` or `aegis_tenant_exec_<org>`; it runs exclusively under the separate **`aegis_reaper`** control-plane identity.
7. **In-Flight Execution Guarantees, Strict Fencing Options & Reaper Concurrency:**
   - **What Deactivation Does vs. Does Not Immediately Stop (PostgreSQL MVCC & Runtime Reality):**
     - **Lease revocation:** Synchronous at deactivation `COMMIT` (`lease_token_hash = NULL`, `lease_expires_at = now()`).
     - **Authorization of new SQL statements (`READ COMMITTED`):** New statements started *after* deactivation commits see `w.status != 'active'` and fail RLS (`NULL` -> `0` rows / `WITH CHECK` error). (Under `REPEATABLE READ`, an already-open transaction keeps its pre-deactivation snapshot.)
     - **Already-running SQL statements:** Changing `workers.status` **does not** retroactively cancel or terminate an SQL statement already executing on a PostgreSQL backend.
     - **Already-open `exec_db` transactions & `COMMIT`:** If an `exec_db` transaction already executed its writes before deactivation committed, its `COMMIT` will still succeed.
     - **PostgreSQL backend termination (`pg_terminate_backend` — Option C):** Terminates the PostgreSQL server backend process, aborts its active SQL statement, and rolls back its uncommitted transaction. It does **not** terminate the worker OS process/container or external calls.
     - **Worker-process termination:** Requires killing or isolating the OS worker process/container; `pg_terminate_backend()` does not achieve this.
     - **External LLM/tool calls already in progress:** May continue after database backend termination (and may still incur external API costs); stopping them requires worker-process termination, provider-supported cancellation, or cooperative cancellation.
     - **Heartbeat-based cancellation (`_heartbeat_loop`):** Cooperative only (polled at `heartbeat_interval_seconds`); it must **not** be represented as a hard security boundary against a compromised worker.
   - **Evaluation of Strict Execution Fencing (Options A–D):**

| Option | Security Guarantee | Tx & Lock Behavior | Operational Cost | Deadlock Risk | Failure Modes | Prevents Stale `COMMIT`? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **A. Check `w.status` + `p.status` on every RLS statement** | Blocks *new* `READ COMMITTED` statements post-deactivation | Zero extra row locks; per-statement snapshot | Minimal (indexed lookup) | None | `REPEATABLE READ` or already-written tx can still commit | **No** |
| **B. Hold `workers FOR SHARE` for entire `exec_db` tx** | Serializes deactivation behind open `exec_db` tx | `exec_db` holds `FOR SHARE` from `BEGIN` to `COMMIT` | High contention; long `exec_db` tx starves admin deactivation | Moderate if `exec_db` locks `execution_jobs` after `workers` | Admin deactivation hangs until slow worker tx ends | **Only** by delaying deactivation until `exec_db` commits |
| **C. `ALTER ROLE ... NOLOGIN` + `pg_terminate_backend()` on deactivation** | Aborts active SQL & rolls back uncommitted `exec_db` DB tx only (does **not** stop worker OS process or external LLM/tool calls) | Sends `SIGTERM` to matching `pg_stat_activity` DB PIDs | Requires `pg_signal_backend`; severs pooled worker DB connections | None | Cannot undo already-committed DB tx, stop worker OS process, or cancel external LLM API calls/costs | **Yes** (for uncommitted DB tx active at signal time) |
| **D. Bounded completion of open tx + block new statements & lease mutations** | Caps blast radius: open tx finishes/fails, lease cannot be renewed/completed | Combines Option A + synchronous lease revocation | Low | None | One already-open `exec_db` tx may commit before lease-fail | **No** (for that single open tx) |

   - **Selected Policy (Proposed M8.2 Baseline):** **Option A + Option D** (check `w.status = 'active' AND p.status = 'active'` on every RLS statement + synchronous lease revocation on deactivation), avoiding Option B's deactivation starvation. **Unresolved decision:** whether high-isolation deployments should also enable **Option C** (`ALTER ROLE ... NOLOGIN` + `pg_terminate_backend()`) to abort uncommitted `exec_db` DB transactions and sever stale pooled DB connections immediately (and whether `worker_organization_scopes` removal should trigger Option C), recognizing that stopping external LLM/tool calls or a compromised worker requires OS/container process termination rather than DB backend termination.
   - **Reaper Concurrency & Exact Lock Acquisition Order:**
     - `Admin Deactivation`: `workers` (`FOR UPDATE`) -> `execution_jobs` (`WHERE worker_id = :w AND status = 'running' ORDER BY id FOR UPDATE`) -> updates `workers.status`, `lease_token_hash = NULL`, `lease_expires_at = now()`.
     - `aegis_claim_next_jobs`: `workers` (`FOR SHARE`) -> `organizations` (`FOR UPDATE`) -> `execution_jobs` (`FOR UPDATE SKIP LOCKED`).
     - `Lease Renewal / Completion / Fail / Cancel`: `workers` (`FOR SHARE`) -> `execution_jobs` (`WHERE id = p_job_id FOR UPDATE`).
     - `aegis_recover_expired_leases` (`aegis_reaper`): **`execution_jobs` only** (`WHERE status = 'running' AND lease_expires_at <= now() ORDER BY id FOR UPDATE SKIP LOCKED`) — does **not** lock `workers`.
     - **Qualified row-lock safety & assumptions:** `FOR UPDATE SKIP LOCKED` avoids waiting on conflicting **row locks** for selected `execution_jobs` rows; it does **not** eliminate all PostgreSQL lock waits (such as relation-level locks from DDL/maintenance or index/constraint locks). The documented worker-first operations (`workers` -> `execution_jobs`) and reaper job-only operation (`execution_jobs` only) do not form a **row-lock cycle**, **provided** `aegis_recover_expired_leases` never subsequently acquires a `workers` lock and no triggers, foreign-key checks, or secondary updates inside the recovery function acquire conflicting row locks in an inverse order. If deactivation holds `execution_jobs`, `aegis_reaper` skips the row until deactivation commits (`lease_expires_at = now()`, `lease_token_hash = NULL`) and recovers it on the next pass. Once recovered/reassigned, `execution_jobs` has `worker_id = NULL` (or a new worker) and `lease_token_hash = NULL` (or a new token hash), so the old worker's `renew_lease`/`complete_job`/`fail_or_retry_job` fails on `w.status = 'active'`, `j.worker_id = v_worker_id`, `j.status = 'running'`, and `j.lease_token_hash`.
   - **Queue vs. execution principal status drift:** Checking `w.status = 'active' AND p.status = 'active'` in both queue functions and `exec_db` RLS ensures neither stale `'active'` principal row can bypass canonical worker deactivation, and disabling a single principal fails closed for that role kind.

### 7.5 12-Table RLS Policy Verification (`USING` + `WITH CHECK`)
- **Context Expression (Fail-Closed):**
  ```sql
  CASE
    WHEN current_setting('app.current_organization_id', true)
      ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    THEN current_setting('app.current_organization_id', true)::uuid
    ELSE NULL
  END
  ```
  - **Unset / `''` / Malformed:** Evaluates to `NULL` -> `organization_id = NULL` is `UNKNOWN` (returns `0` rows on `SELECT`, fails `WITH CHECK` on `INSERT`/`UPDATE`, no type-cast crash).
  - **Wrong Org UUID:** Evaluates to Org B -> `0` rows / `WITH CHECK` violation for Org A rows.
- **9 Top-Level Tables (`agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `tool_audit_logs`, `evaluation_datasets`, `evaluation_runs`, `execution_jobs`, `security_audit_logs`):** Both `USING (organization_id = <ctx>)` and `WITH CHECK (organization_id = <ctx>)` (plus `REVOKE UPDATE, DELETE` on `security_audit_logs` for `aegis_app`).
- **3 Child Tables (Inherited Ownership, Both `USING` and `WITH CHECK`):**
  - `execution_spans`: `EXISTS (SELECT 1 FROM execution_traces t WHERE t.id = execution_spans.trace_id AND t.organization_id = <ctx>)`
  - `evaluation_cases`: `EXISTS (SELECT 1 FROM evaluation_datasets d WHERE d.id = evaluation_cases.dataset_id AND d.organization_id = <ctx>)`
  - `evaluation_results`: `EXISTS (SELECT 1 FROM evaluation_runs r WHERE r.id = evaluation_results.evaluation_run_id AND r.organization_id = <ctx>)`
  - Because all 3 parent tables also enforce `FORCE ROW LEVEL SECURITY`, child queries and writes cannot bypass tenant isolation through parent lookups.
