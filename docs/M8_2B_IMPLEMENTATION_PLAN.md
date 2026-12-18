# M8.2B Implementation Plan — PostgreSQL `FORCE RLS` & Database-Level Tenant Isolation

**Precondition:** Execute **only after PR #19 (`M8.2A`) is merged into `main`**.

## 1. Exact Table Classification (25 Tables)
- **12 RLS-Protected Tables (`ENABLE` + `FORCE ROW LEVEL SECURITY`):**
  - **9 Top-Level Tenant-Owned Tables** (`organization_id UUID NOT NULL`): `agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `tool_audit_logs`, `evaluation_datasets`, `evaluation_runs`, `execution_jobs`, `security_audit_logs` (append-only: `SELECT` + `INSERT` only for `aegis_app`; `REVOKE UPDATE, DELETE`).
  - **3 Child Tables (Inherited Ownership via `EXISTS`):** `execution_spans` (`execution_traces`), `evaluation_cases` (`evaluation_datasets`), `evaluation_results` (`evaluation_runs`).
- **13 Exempt Tables:**
  - Pre-auth/identity (5): `organizations`, `users`, `organization_memberships`, `console_sessions`, `login_rate_limits`.
  - Global catalog/infra (3): `model_pricings`, `worker_heartbeats`, `alembic_version`.
  - Cross-route rate limit (1): `api_rate_limits`.
  - M8.2A worker control plane (4): `workers`, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`.

## 2. Migration `0016_postgres_rls_and_queue_functions`
- Chain `down_revision = "0015_worker_identity_leases"`, guarded with `if op.get_bind().dialect.name == "postgresql":`.
- Create `aegis_app` (`NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`) if absent; grant `SELECT, INSERT, UPDATE, DELETE` on operational tables and `SELECT, INSERT` only on `security_audit_logs` (`REVOKE UPDATE, DELETE` from `aegis_app, PUBLIC`).
- Lock down `aegis_queue` and `aegis_reaper` (`REVOKE ALL ON ALL TABLES IN SCHEMA public`).
- Enable + Force RLS on all 12 tables with regex-guarded `app.current_organization_id::uuid` policies (`USING` + `WITH CHECK`), plus `session_user` binding (`worker_principals` / `tenant_db_principals` + `worker_organization_scopes`) for worker execution roles.
- Implement `downgrade()` reverting policies, RLS flags, and `0016` grants.

## 3. API & Worker Context Wiring
- **`backend/app/db/session.py` (`get_db`):** Clear `session.info.pop("organization_id", None)` in `finally:` before `session.close()`.
- **`backend/app/auth/dependencies.py` (`require_active_organization`):** Inject `db: Annotated[Session, Depends(get_db)]`, set `db.info["organization_id"] = str(ctx.active_organization.id)`, and immediately call `SELECT set_config('app.current_organization_id', :org_id, true)` when `db.in_transaction()` on PostgreSQL (fail closed with `403` on error).
- **`backend/app/orchestration/worker.py` (`_execute_claimed_job_inner`):** Set `exec_db.info["organization_id"] = str(job.organization_id)` and apply `set_config(..., true)` before handler dispatch; clear `exec_db.info.pop("organization_id", None)` in `finally:`.

## 4. Verification Gates
1. 12-table `FORCE RLS` matrix (unset, `''`, malformed UUID, Org A, Org B) as non-owner `aegis_app`.
2. `UPDATE`/`DELETE` rejection on `security_audit_logs`.
3. First-query protection in single-request API flow (`require_verified_user_session` -> `require_active_organization` -> query).
4. `pool_size=1, max_overflow=0` pool reuse (Org A -> Org B -> unauthenticated).
5. Multi-commit, rollback, and `SAVEPOINT` preservation.
6. Worker `exec_db` scope isolation and `aegis_queue`/`aegis_reaper` separation.
7. `alembic upgrade head` / `downgrade -1` round-trip on PostgreSQL 16 + full CI.
