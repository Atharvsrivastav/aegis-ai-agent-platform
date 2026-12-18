# AEGIS Known Issues & Non-Blocking Audit Observations

## M8.2A (`feature/m8-2a-worker-identity`)

1. **`OBS-M82A-01` (Resolved in M8.2A) — Password Literal Edge Cases in `_ensure_pg_role` (`backend/app/orchestration/provision.py`):**
   - Resolved by using `db.connection().exec_driver_sql(...)` (preventing SQLAlchemy `:word` bind parsing) and rejecting `'`, `\`, and `\x00`.

2. **`OBS-M82A-02` (Resolved in M8.2A) — Full Grant Checks in `_validate_existing_pg_role` (`backend/app/orchestration/provision.py`):**
   - Resolved by checking all 12 `_EXEC_DOMAIN_TABLES` + `execution_jobs`/identity/audit tables for existing `queue` roles, and checking `execution_jobs`/identity tables + all 8 `aegis_*` queue/reaper functions for existing `execution` roles.

3. **`OBS-M82A-03` (Resolved in M8.2A) — Composite Types & Database Ownership (`backend/app/orchestration/provision.py`):**
   - Resolved by including `pg_class.relkind = 'c'` and `pg_database.datdba` in `_find_pg_role_ownership()`.

4. **`OBS-M82A-04` (Documented Residual Behavior) — In-Flight SQL Statements & External HTTP/LLM Calls:**
   - PostgreSQL `ExecCheckPermissions()` checks ACLs at statement start; a single SQL statement already executing before Stage A commits may finish before Stage B (`pg_terminate_backend`) aborts the backend.
   - `pg_terminate_backend()` cannot abort external LLM/tool HTTP calls already in flight in an OS worker process.

## Deferred Security & Product Scope
- **M8.2B:** 12-table `FORCE ROW LEVEL SECURITY` (`0016`) and DB-level `REVOKE UPDATE, DELETE` on `security_audit_logs`.
- **M8.3:** Registration policy (`AEGIS-SEC-04`), legacy `console-auth` removal (`AEGIS-SEC-05`), security headers (`AEGIS-SEC-06`), API key rotation (`AEGIS-SEC-07`), output secret redaction (`AEGIS-SEC-09`), CI scanning (`AEGIS-SEC-10..14`).
