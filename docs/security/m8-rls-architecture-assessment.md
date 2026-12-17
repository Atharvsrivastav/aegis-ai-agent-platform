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

## 3. Evaluation of Worker RLS Alternatives

| Criterion | Alt A: `SECURITY DEFINER` Queue Functions | Alt B: Split Roles (`aegis_queue` + `aegis_app`) | Alt C: Separate Claim & Execution Sessions w/ `SET LOCAL` |
| :--- | :--- | :--- | :--- |
| **`SKIP LOCKED` & `Organization` Lock** | Preserved inside `SECURITY DEFINER` function | Preserved on `execution_jobs` & `organizations(id)` | Preserved on claim session; execution session scoped by `SET LOCAL` |
| **Lease Recovery / Retry / Cancel** | Narrowly scoped `SECURITY DEFINER` functions for `recover_expired_leases` & `renew_lease` | `aegis_queue` has privileges **only** on `execution_jobs`, `organizations(id)`, `worker_heartbeats` | Execution handlers run in separate session with `SET LOCAL` |
| **Worker Compromise Blast Radius** | **Smallest:** worker cannot query arbitrary `execution_jobs` or any domain table directly | **Small:** `aegis_queue` has zero grants on domain tables; `aegis_app` is bound by `FORCE RLS` | **Medium if claimer has `BYPASSRLS`; Small if combined with A or B** |
| **Pool Reuse Safety** | `SET LOCAL` resets at `COMMIT`/`ROLLBACK` | Separate pools/engines for `aegis_queue` vs `aegis_app` | Separate claim vs execution sessions; `SET LOCAL` per transaction |

### Recommended Least-Privilege Design (Options A + B + C)
1. **API Service (`aegis_app` role):** Non-superuser, non-owner role with `ENABLE` + `FORCE ROW LEVEL SECURITY` on all 11 domain tables (`NO BYPASSRLS`). Every transaction sets `set_config('app.current_organization_id', '<org_uuid>', true)`.
2. **Worker Execution Sessions (`exec_db`, `err_db`, `finish_db`):** Connect as **`aegis_app`** (subject to `FORCE ROW LEVEL SECURITY`, **no `BYPASSRLS`**). Before running `handle_agent_execution` or `handle_evaluation_execution`, bind `job.organization_id` to `exec_db.info["organization_id"]` and initialize `set_config` on any already-open transaction.
3. **Worker Queue-Claiming & Recovery Sessions (`claim_db`, `rec_db`, `hb_db`):** Connect as **`aegis_queue`**, which has **zero direct table grants** on `execution_jobs` or domain tables and instead invokes narrowly scoped **`SECURITY DEFINER` PostgreSQL functions** (see Section 7).

---

## 4. Transaction-Local `SET LOCAL` Lifecycle Design

Inspected `backend/app/db/session.py:50-60`, `backend/app/api/routes/auth.py:67-78`, `backend/app/auth/dependencies.py:36-69`, `backend/app/services/auth_service.py:379-412`, `backend/app/services/run_service.py:54,59,95,186`, `backend/app/services/evaluation_service.py:486,510,519,580,739,746,754,771`, and `backend/app/orchestration/worker.py`:
- **Why setting `SET LOCAL` once per HTTP request or once per job FAILS:**
  - `run_service.py` commits **4 times** per run (`54, 59, 95, 186`) and rolls back on errors (`87, 98`).
  - `evaluation_service.py` commits **per case** (`486..771`).
  - In PostgreSQL, `SET LOCAL` is scoped to the **current transaction only** and is cleared immediately upon `COMMIT` or `ROLLBACK`.
- **Why a pure `after_begin` hook alone ALSO FAILS on the first domain query:**
  - FastAPI's `get_db` (`session.py:50-60`) yields **one shared `Session`** per request.
  - `require_active_organization` (`dependencies.py:48-69`) depends on `require_authenticated_user` -> `require_verified_user_session` (`auth.py:67-78`), which injects that same `get_db` `Session` and executes `SELECT` queries (`verify_user_session` at `auth_service.py:382,388,392`).
  - Those `SELECT`s start the SQLAlchemy transaction (`BEGIN`) **before** `require_active_organization` resolves `active_organization.id`. Setting `db.info["organization_id"]` afterward does **not** fire `after_begin` for that already-open transaction.
- **Required Fail-Closed Mechanism (Explicit Active-Transaction Initialization + `after_begin`):**
  1. In `require_active_organization` (API) and `_execute_claimed_job` (worker), store `db.info["organization_id"] = str(org_id)` **and**, if `db.in_transaction()` is already `True`, immediately execute `SELECT set_config('app.current_organization_id', :org_id, true)` on the active transaction.
  2. Register `@event.listens_for(Session, "after_begin")`: whenever SQLAlchemy begins a subsequent transaction (`BEGIN`) — after `db.commit()`, `db.rollback()`, or `begin_nested()` — if `session.info.get("organization_id")` is set and `connection.dialect.name == "postgresql"`, execute `SELECT set_config('app.current_organization_id', :org_id, true)`.
  3. In `get_db()` (`finally: session.close()`), clear `session.info.pop("organization_id", None)` so pooled connections never carry tenant state to a subsequent request.

### Concrete Transaction Lifecycle Example (`evaluation_service.py`)
1. `require_verified_user_session` runs `verify_user_session(db)` -> `BEGIN` starts on `db` (`app.current_organization_id` unset; identity tables are RLS-exempt).
2. `require_active_organization` resolves `org_a`, sets `db.info["organization_id"] = org_a`, sees `db.in_transaction() == True`, and immediately executes `SELECT set_config('app.current_organization_id', org_a, true)` on the open transaction.
3. `db.scalar(select(EvaluationDataset)...)` executes inside that transaction with `app.current_organization_id = org_a` -> RLS allows Org A dataset.
4. Case 1 result committed (`db.commit()` at line `580`) -> PostgreSQL clears `app.current_organization_id`.
5. Case 2 starts (`db.scalar(select(AgentDefinition)...)`) -> triggers new `BEGIN` -> `after_begin` automatically re-establishes `set_config(..., org_a, true)`.
6. Request ends -> `get_db` clears `db.info` and closes session; connection returns to `QueuePool` with zero residual tenant context.

---

## 5. Table Classification (Consistent Across All Audit Docs)

- **Top-level tenant-owned tables (`8`):** `agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `tool_audit_logs`, `evaluation_datasets`, `evaluation_runs`, `execution_jobs`.
- **Child tables with inherited ownership (`3`):** `execution_spans` (via `execution_traces`), `evaluation_cases` (via `evaluation_datasets`), `evaluation_results` (via `evaluation_runs`).
- **Total domain tables requiring RLS policies (`11`):** All `8` top-level + `3` child tables under `aegis_app` (`ENABLE` + `FORCE ROW LEVEL SECURITY`).
- **Exempt tables (`8`):** `organizations`, `users`, `organization_memberships`, `console_sessions`, `login_rate_limits` (pre-auth / identity resolution), `model_pricings`, `worker_heartbeats`, `alembic_version` (global catalog/infra).

---

## 6. Migration, Rollback & Required PostgreSQL 16 Tests

- **Migration (`0013`):** Guarded with `if bind.dialect.name == "postgresql":`; creates fail-closed policies using `NULLIF(current_setting('app.current_organization_id', true), '')::uuid` and enables `ENABLE` + `FORCE ROW LEVEL SECURITY` on the 11 domain tables. `downgrade()` drops policies and disables RLS cleanly.
- **Required PostgreSQL 16 Tests:**
  1. Unfiltered `SELECT * FROM agent_definitions` as `aegis_app` returns `0` rows when `app.current_organization_id` is unset, and only Org A rows when set.
  2. Multi-commit `run_service` / `evaluation_service` execution succeeds across `db.commit()` and `db.rollback()` boundaries.
  3. Pooled connection reuse (`pool_size=1, max_overflow=0`) switching from Org A request to Org B request (and to unauthenticated request) never leaks Org A rows.
  4. `aegis_queue` role cannot `SELECT` from `agent_runs`, `evaluation_datasets`, or directly `SELECT * FROM execution_jobs` (`InsufficientPrivilege`).

---

## 7. Final Independent Review — Transaction Initialization and Queue Privileges

### 7.1 SQLAlchemy `after_begin` Lifecycle Proof & Approach Comparison
Tracing the exact FastAPI dependency chain on `1cf800a`:
1. `get_db` (`backend/app/db/session.py:50-60`) creates one `Session` per request (`autoflush=False`, `autocommit=False`, `expire_on_commit=False`).
2. `require_active_organization` (`backend/app/auth/dependencies.py:48-69`) -> `require_authenticated_user` (`dependencies.py:36-45`) -> `require_verified_user_session` (`backend/app/api/routes/auth.py:67-78`), which injects `db: Annotated[Session, Depends(get_db)]` (FastAPI caches `Depends(get_db)` per request, so it is the **same `Session`** used by domain endpoints).
3. `verify_user_session` (`backend/app/services/auth_service.py:379-412`) executes `db.get(ConsoleSession, ...)`, `db.get(User, ...)`, and `_load_active_memberships(db, ...)`. Those `SELECT`s start the SQLAlchemy transaction (`BEGIN`) **before** `require_active_organization` resolves `active_organization.id`.
4. Setting `db.info["organization_id"]` afterward does **not** trigger another `after_begin` event during that already-open transaction. Without explicit initialization, the first domain query would run with `app.current_organization_id` unset.

| Approach | First Query Safety | Multi-Commit / Rollback | Pooling & Nested Tx | Worker Compatibility | Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Pure `after_begin` only** | **Unsafe (unset on 1st tx)** | Re-applies after commit | Safe if `info` cleared | Safe only if `info` set pre-`BEGIN` | **Rejected** |
| **Explicit `set_config` in `require_active_organization` (when `in_transaction()`) + `after_begin`** | **Safe** | Re-applies on every new `BEGIN` | Safe (`get_db` clears `info`) | Safe (`_execute_claimed_job` sets `info` + `set_config`) | **Recommended (Primary)** |
| **Close auth tx (`db.rollback()`) before setting `info` + `after_begin`** | **Safe** (forces fresh `BEGIN`) | Re-applies on every new `BEGIN` | Safe (`get_db` clears `info`) | Safe | **Recommended (Alternative)** |
| **Separate `get_auth_db` session + tenant `get_db`** | **Safe** (domain session starts post-auth) | Re-applies on every new `BEGIN` | Slightly higher pool usage during auth | Separate sessions already used in worker | **Viable (Higher Pool Cost)** |

### 7.2 `aegis_queue` Privilege Review (`ExecutionJob.payload` Exposure)
`ExecutionJob.payload` (`backend/app/orchestration/models.py:82-86`, JSONB) stores customer prompts (`AgentExecutionJobPayload.prompt`), `context` (up to 16 KiB), `agent_id`, `dataset_id`, and `evaluator_config`.
- **Risk of Direct Table Grants:** If `aegis_queue` has direct `SELECT`/`UPDATE` on `execution_jobs`, a compromised worker can read **every** organization's queued prompts/context, forge `payload`, or mutate `organization_id` and lease fields.
- **Least-Privilege `SECURITY DEFINER` Design:** Revoke all direct table grants on `execution_jobs` and `organizations` from `aegis_queue`. Grant `EXECUTE` **only** (with `REVOKE ALL FROM PUBLIC` and `SET search_path = pg_catalog, public`) on:
  - `aegis_claim_next_jobs(p_worker_id, p_limit, p_lease_seconds, p_max_per_org)`: performs `FOR UPDATE SKIP LOCKED` + `organizations(id)` `FOR UPDATE`, sets `status = 'running'`, `worker_id = p_worker_id`, and returns **only** the claimed jobs.
  - `aegis_renew_lease(p_job_id, p_worker_id, p_lease_seconds)`: enforces `WHERE id = p_job_id AND worker_id = p_worker_id AND status = 'running'`.
  - `aegis_update_job_result_ref(...)`, `aegis_complete_job(...)`, `aegis_fail_or_retry_job(...)`, `aegis_finalize_cancelled_job(...)`: enforce `worker_id` + `status = 'running'` fencing internally and **never** accept or modify `organization_id` or `payload`.
  - `aegis_recover_expired_leases(p_now)`: transitions expired leases without returning or modifying `payload`.
- **Residual Compromised-Worker Risk:** An attacker controlling the worker OS process can still read payloads of jobs that specific worker legitimately claims and call `aegis_claim_next_jobs` as `worker_id` (bounded by `worker_max_concurrent_jobs_per_org`), but cannot dump all tenants' queued `execution_jobs.payload` or alter `organization_id`.

### 7.3 11-Table RLS Policy Verification (`USING` + `WITH CHECK`)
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
- **8 Top-Level Tables (`agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `tool_audit_logs`, `evaluation_datasets`, `evaluation_runs`, `execution_jobs`):** Both `USING (organization_id = <ctx>)` and `WITH CHECK (organization_id = <ctx>)`.
- **3 Child Tables (Inherited Ownership, Both `USING` and `WITH CHECK`):**
  - `execution_spans`: `EXISTS (SELECT 1 FROM execution_traces t WHERE t.id = execution_spans.trace_id AND t.organization_id = <ctx>)`
  - `evaluation_cases`: `EXISTS (SELECT 1 FROM evaluation_datasets d WHERE d.id = evaluation_cases.dataset_id AND d.organization_id = <ctx>)`
  - `evaluation_results`: `EXISTS (SELECT 1 FROM evaluation_runs r WHERE r.id = evaluation_results.evaluation_run_id AND r.organization_id = <ctx>)`
  - Because all 3 parent tables also enforce `FORCE ROW LEVEL SECURITY`, child queries and writes cannot bypass tenant isolation through parent lookups.
