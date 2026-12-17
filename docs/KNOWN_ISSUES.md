# AEGIS Known Issues & Non-Blocking Audit Observations

## M8.2A (`feature/m8-2a-worker-identity`, HEAD `78c1ed6143a01886966f92847de7c98dac7caff2`)

1. **`OBS-M82A-01` — Password Literal Edge Cases in `_ensure_pg_role` (`backend/app/orchestration/provision.py:290-308`):**
   - `_ensure_pg_role` rejects `'` and `\x00` in passwords, which is safe under PostgreSQL's default `standard_conforming_strings = on`.
   - However, a password containing `:word` is parsed by SQLAlchemy `text()` as a bind parameter (`InvalidRequestError`), and `\` could escape quotes if `standard_conforming_strings = off` were ever enabled.
   - *Planned fix:* Use `psycopg` literal escaping (`sql.Literal`) or reject `:` and `\` in `_ensure_pg_role` validation.

2. **`OBS-M82A-02` — Partial Pre-Existing Grant Checks in `_validate_existing_pg_role` (`backend/app/orchestration/provision.py:217-278`):**
   - For existing `queue` roles, direct table privileges are checked on 3 tables (`execution_jobs`, `organizations`, `agent_definitions`) rather than all 12 `_EXEC_DOMAIN_TABLES` + identity/audit tables.
   - For existing `execution` roles, `has_function_privilege` checks 2 of the 8 queue/reaper functions.
   - *Mitigation:* Membership checks block `aegis_queue`/`aegis_reaper` on unexpected roles and `0015` revokes `PUBLIC` on all 9 functions; expanding the check list is a low-risk follow-up.

3. **`OBS-M82A-03` — Standalone Composite Types & Database Ownership (`backend/app/orchestration/provision.py:85-110`):**
   - `_find_pg_role_ownership` checks `pg_namespace`, `pg_class` (`r, p, v, m, S, f`), `pg_proc`, and `pg_type` (`e, d, r, m`), omitting standalone `pg_type.typtype = 'c'` / `pg_class.relkind = 'c'` and `pg_database.datdba`.
   - *Mitigation:* Provisioned roles are `NOCREATEDB` with zero schema `CREATE` privilege.

4. **`OBS-M82A-04` — In-Flight SQL Statements & External HTTP/LLM Calls:**
   - PostgreSQL `ExecCheckPermissions()` checks ACLs at statement start; a single SQL statement already executing before Stage A commits may finish before Stage B (`pg_terminate_backend`) aborts the backend.
   - `pg_terminate_backend()` cannot abort external LLM/tool HTTP calls already in flight in an OS worker process.

## Deferred Security & Product Scope
- **M8.2B:** 12-table `FORCE ROW LEVEL SECURITY` (`0016`) and DB-level `REVOKE UPDATE, DELETE` on `security_audit_logs`.
- **M8.3:** Registration policy (`AEGIS-SEC-04`), legacy `console-auth` removal (`AEGIS-SEC-05`), security headers (`AEGIS-SEC-06`), API key rotation (`AEGIS-SEC-07`), output secret redaction (`AEGIS-SEC-09`), CI scanning (`AEGIS-SEC-10..14`).
