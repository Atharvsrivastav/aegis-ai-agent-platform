# AEGIS M8 — PostgreSQL Row-Level Security (RLS) Architecture Assessment

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)

---

## 1. Current State & Problem Statement

AEGIS currently enforces tenant isolation at the application layer (`OrganizationContext` + mandatory `organization_id` filters in every service). If a future code change omits `.where(Model.organization_id == org_id)`, PostgreSQL will return rows across tenants because the application connects as the table-owning PostgreSQL role without RLS policies.

---

## 2. Technical Constraints Evaluated

1. **SQLAlchemy Connection Pooling (`QueuePool`):**
   - Connections are reused across requests from different organizations.
   - **Rule:** Never use session-level `SET app.current_organization_id = ...` (which leaks across pooled connections if a request fails before reset). Must use transaction-local `SET LOCAL app.current_organization_id = '<uuid>'` inside an explicit transaction, cleared automatically on `COMMIT`/`ROLLBACK`.
2. **Table Ownership & `FORCE ROW LEVEL SECURITY`:**
   - In PostgreSQL, table owners bypass RLS by default unless `FORCE ROW LEVEL SECURITY` is enabled, AND `POSTGRES_USER` (`aegis`) is typically a superuser/owner in local Compose.
   - **Rule:** Introduce a dedicated non-superuser, non-owner `aegis_app` role for the FastAPI API service, and keep migrations running as the table owner (`aegis`).
3. **`DurableWorker` & `FOR UPDATE SKIP LOCKED`:**
   - `DurableWorker` must discover claimable jobs across **all** organizations (`ExecutionJob`), lock `Organization` rows, and run `recover_expired_leases` globally.
   - Enabling `FORCE ROW LEVEL SECURITY` on `execution_jobs` for the worker without `BYPASSRLS` would break cross-tenant `SKIP LOCKED` claiming.
   - **Rule:** Either use a dedicated `aegis_worker` role with `BYPASSRLS` (or exempt `execution_jobs` from API-only RLS / scope worker execution transactions with `SET LOCAL` after claiming).
4. **SQLite Unit Tests:**
   - SQLite does not support `SET LOCAL` or PostgreSQL RLS policies. RLS verification **must** run against PostgreSQL 16 in `tests/test_postgres_integration.py` (with `if db.bind.dialect.name == "postgresql":` guard on `SET LOCAL`).

---

## 3. Table Classification

### Apply RLS (API Role `aegis_app`, `ENABLE` + `FORCE ROW LEVEL SECURITY`)
- `agent_definitions`, `agent_runs`
- `execution_traces`, `execution_spans` (via `EXISTS` join on `execution_traces.organization_id`)
- `tool_policies`, `tool_audit_logs`
- `evaluation_datasets`, `evaluation_cases` (via `EXISTS` join on `evaluation_datasets.organization_id`)
- `evaluation_runs`, `evaluation_results` (via `EXISTS` join on `evaluation_runs.organization_id`)
- `execution_jobs` (for `aegis_app` API reads/writes; `aegis_worker` uses `BYPASSRLS` for queue claiming/recovery)

### Exempt from Tenant RLS
- `organizations`, `users`, `organization_memberships`, `console_sessions`, `login_rate_limits` (queried during pre-auth login, registration, and session resolution before an active organization is selected).
- `model_pricings`, `worker_heartbeats`, `alembic_version` (global catalog/infrastructure tables).

---

## 4. Migration & Rollback Strategy (for M8.2)

1. **Migration (`0013_postgresql_rls_policies`):**
   - Guard with `if bind.dialect.name == "postgresql":` so SQLite tests remain unaffected.
   - Create RLS policies using `NULLIF(current_setting('app.current_organization_id', true), '')::uuid` (fail-closed: returns `NULL` -> zero rows if unset!).
   - Enable `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` on the 11 domain tables.
2. **Rollback (`downgrade()`):**
   - `DROP POLICY` and `ALTER TABLE ... DISABLE ROW LEVEL SECURITY` cleanly restores M7.5 behavior without data loss.

**Recommendation:** Proceed with this scoped RLS design in **M8.2** after M8.1 critical fixes; do not enable global un-scoped RLS without separate `aegis_app` / `aegis_worker` DB roles.
