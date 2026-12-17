# AEGIS M8 — Multi-Tenant Resource Isolation Matrix

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)

---

## 1. Domain & Identity Resource Isolation Matrix

AEGIS separates **9 top-level tenant-owned tables** (8 M7.5 + M8.1 `security_audit_logs`), **3 child tables** (inherited ownership via parent FK), and **13 exempt identity/catalog/infrastructure/registry tables** (`8` M7.5 + `1` M8.1 `api_rate_limits` + `4` M8.2 worker/tenant registry tables). All **12** top-level and child domain/audit tables require RLS policies in M8.2 (`0016_postgres_rls_and_queue_functions`). Note: pre-authentication events (e.g., failed logins) are logged to structured stdout JSON logs (`app/core/logging.py`), never to `security_audit_logs`.

| Resource / Table | Ownership Type | Unique Constraints | Service / Query Scoping | Worker Verification | RLS in M8.2 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `agent_definitions` | Direct (`organization_id`) | `(organization_id, name)` | `WHERE id = :id AND organization_id = :org_id` | Verified in `handle_agent_execution` & `handle_evaluation_execution` | Yes (`aegis_app`) |
| `agent_runs` | Direct (`organization_id`) | PK `id` | Scoped by `organization_id`; agent org verified | Created with `job.organization_id` | Yes (`aegis_app`) |
| `execution_traces` | Direct (`organization_id`) | `trace_id`, `run_id` | Scoped by `organization_id` in `observability_service.py` | Scoped in `handle_agent_execution` | Yes (`aegis_app`) |
| `execution_spans` | **Inherited** (`trace_id` -> `execution_traces`) | PK `id` | Loaded via scoped `ExecutionTrace` | Written via scoped `ExecutionTracer` | Yes (`EXISTS` join) |
| `tool_policies` | Direct (`organization_id`) | `(agent_id, tool_name)` | Scoped by `organization_id` + agent org verified | Enforced by `ToolGuard` with `organization_id` | Yes (`aegis_app`) |
| `tool_audit_logs` | Direct (`organization_id`) | PK `id` | Scoped by `organization_id` in `tool_service.py` | Written with `organization_id` | Yes (`aegis_app`) |
| `evaluation_datasets` | Direct (`organization_id`) | `(organization_id, name, version)` | Scoped by `organization_id` in `evaluation_service.py` | Verified in `handle_evaluation_execution` | Yes (`aegis_app`) |
| `evaluation_cases` | **Inherited** (`dataset_id` -> `evaluation_datasets`) | `(dataset_id, case_key)` | Parent dataset ownership checked before case read/mutate | Loaded from verified dataset | Yes (`EXISTS` join) |
| `evaluation_runs` | Direct (`organization_id`) | PK `id` | Scoped by `organization_id`; dataset + agent org verified | Verified on resumption in `handle_evaluation_execution` | Yes (`aegis_app`) |
| `evaluation_results` | **Inherited** (`evaluation_run_id` -> `evaluation_runs`) | `(evaluation_run_id, case_id)` | Loaded via scoped `EvaluationRun` | Persisted under verified `EvaluationRun` | Yes (`EXISTS` join) |
| `execution_jobs` | Direct (`organization_id`) | `(organization_id, idempotency_key)` | Scoped by `organization_id` in `queue.py` & `cancellation.py` | Claimed via `aegis_queue` `SECURITY DEFINER` functions (`Organization` `FOR UPDATE`); `job.organization_id` authoritative | Yes (`aegis_app` `USING` + `WITH CHECK`) |
| `security_audit_logs` *(M8.1 `0014`)* | Direct (`organization_id`, immutable) | PK `id` | Scoped by `org_ctx.organization_id`; append-only (`SELECT`/`INSERT` only) | N/A (API/service-written) | Yes (`aegis_app` `USING` + `WITH CHECK`; `REVOKE UPDATE, DELETE`) |
| `organizations` | Root tenant (`is_legacy`) | `slug` | `require_active_organization` rejects `is_legacy=True` & `status != 'active'` | `_verify_active_organization` fails closed | Exempt (identity) |
| `organization_memberships` | Tenant-scoped (`organization_id`) | `(organization_id, user_id)` | Scoped by `org_ctx.organization_id` in `organization_service.py` | N/A | Exempt (identity) |
| `users` | Global identity | `email` | Authenticated via `ConsoleSession`; no arbitrary user search | N/A | Exempt (identity) |
| `console_sessions` | `user_id` + `active_organization_id` | PK `session_id_hash` | Resolved exclusively from cookie/token hash | N/A | Exempt (pre-auth) |
| `login_rate_limits` | Pre-auth (`client_hash`) | PK `client_hash` | Checked during login/register | N/A | Exempt (pre-auth) |
| `model_pricings` | Global catalog | `(provider, model, pricing_version)` | Read-only pricing lookup | Read-only | Exempt (catalog) |
| `worker_heartbeats` | Global infra | PK `worker_id` | Read-only fleet liveness | Upserted by `aegis_queue` | Exempt (infra) |
| `alembic_version` | Schema metadata | PK `version_num` | Alembic only | N/A | Exempt (infra) |

---

## 2. Frontend & Session Isolation Guarantees

- **No Client-Supplied Organization Context:** `aegisFetch` (`frontend/src/lib/api/client.ts:58-70`) derives `X-Session-Hash` exclusively from the `HttpOnly` signed cookie.
- **Stale-Free Organization Switching:** `ConsoleShell.handleOrganizationChange` (`frontend/src/components/layout/console-shell.tsx:96-119`) awaits `POST /api/auth/switch-organization` and executes `window.location.assign(pathname)` with `<main key={session.active_organization_id}>`.

---

## 3. Final Independent Review — Transaction Initialization and Queue Privileges (Proposed M8.2)

- **API & Worker RLS Context (`aegis_app`):** In M7.5, `require_active_organization` (`dependencies.py:48-69`) does not receive `db`; in M8.2, it must inject `db: Annotated[Session, Depends(get_db)]` and explicitly call `set_config('app.current_organization_id', :org_id, true)` on the already-open auth transaction (in addition to `after_begin` for subsequent commits). In `DurableWorker`, `_execute_claimed_job_inner` (`worker.py:214`) must initialize `exec_db` before invoking `handler(exec_db, ...)`, while `hb_db`, `claim_db`, `err_db`, `cancel_db`, and `finish_db` use `aegis_queue`, and `rec_db` uses privileged `aegis_reaper`. Shared `aegis_app` + `set_config` RLS protects against accidental query-filter omissions, **not** compromised processes holding `aegis_app` credentials. All 3 child tables (`execution_spans`, `evaluation_cases`, `evaluation_results`) must enforce both `USING` and `WITH CHECK` `EXISTS` policies against their RLS-protected parent tables.
- **Queue `ExecutionJob.payload` & Worker-Compromise Containment (`aegis_queue` / `exec_db`):** `aegis_queue` has zero direct table grants on `execution_jobs` and accesses queue state exclusively through `SECURITY DEFINER` functions, preventing direct table dumps. However, under shared `aegis_queue`/`aegis_app` credentials, a compromised worker can still call `set_config` on `exec_db` for any org, claim jobs sequentially, spoof `p_worker_id`, or target leases. Eliminating those requires per-worker or per-tenant DB credentials on **both** `exec_db` and queue sessions (`session_user`-bound RLS anchored to the canonical `workers` registry -> `worker_principals` + `worker_organization_scopes` with `ON DELETE RESTRICT`, `tenant_db_principals` for Model 3, and `pgcrypto`/PG16 `sha256` `lease_token_hash`; see `m8-rls-architecture-assessment.md` Sections 3.3 and 7.3–7.4).
