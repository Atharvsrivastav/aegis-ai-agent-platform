# AEGIS M8.2A — Secure Worker Identity & Queue Authorization Design

- **Baseline `main` SHA:** `b8006b0cbe5d3a257dfa7097da4d1c2e60c60cea` (M8.1 merged, Alembic `0014_security_audit_logs`)
- **Branch:** `feature/m8-2a-worker-identity`
- **Status:** M8.2A Implementation Design (`0015_worker_identity_and_lease_tokens`)

---

## 1. Scope & Boundary (M8.2A vs. M8.2B)

**M8.2A delivers:**
- Canonical worker identity registry (`workers`), non-interchangeable database principal mapping (`worker_principals`), explicit tenant authorization (`worker_organization_scopes`), and tenant DB principal registry (`tenant_db_principals`).
- Cryptographically random 256-bit opaque lease tokens (`execution_jobs.lease_token_hash BYTEA`, SHA-256) bound to database-verified worker identity, active organization scope, and lease state/expiration.
- PostgreSQL `SECURITY DEFINER` queue and recovery functions (`SET search_path = pg_catalog, public`, `REVOKE ALL FROM PUBLIC`) separating ordinary worker queue operations (`aegis_queue` / `aegis_worker_<id>`) from privileged lease recovery (`aegis_reaper`).
- `DurableWorker` multi-engine separation (`queue_engine` vs. `exec_engine`), strict fail-closed staging/production credential checks, and an idempotent worker provisioning/rotation CLI (`python -m app.orchestration.provision`).

**Explicitly deferred to M8.2B:**
- 12-table `FORCE ROW LEVEL SECURITY` policies (`0016_postgres_rls_and_queue_functions`) on customer domain tables and `security_audit_logs`.
- API `require_active_organization` transaction-context initialization across all domain routes.
- Database-level `REVOKE UPDATE, DELETE` on `security_audit_logs`.

---

## 2. Worker Identity Lifecycle & Database Verification

1. **Provisioning & Role Hardening:** An administrator/operator runs `python -m app.orchestration.provision` (using migration/admin DB credentials) to create:
   - A `workers` row (`id UUID PK`, `name TEXT UNIQUE`, `status IN ('active','revoked')`).
   - Two non-interchangeable PostgreSQL `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS` roles mapped in `worker_principals`:
     - `role_kind = 'queue'`: granted membership in `aegis_queue` (or direct `EXECUTE` on worker queue functions only; **zero** direct table grants on `execution_jobs`, `organizations`, or customer domain tables).
     - `role_kind = 'execution'`: granted domain table privileges for running handlers, **zero** `EXECUTE` grants on queue claim/lease/recovery functions or `execution_jobs`.
   - If a target PostgreSQL role already exists, `_validate_existing_pg_role()` inspects `pg_roles` (`rolsuper`, `rolcreaterole`, `rolcreatedb`, `rolreplication`, `rolbypassrls`, `rolcanlogin = true`), recursive `pg_auth_members` memberships, `_assert_no_pg_ownership()` (direct and inherited ownership of non-system `pg_namespace`, `pg_class`, `pg_proc`, and `pg_type` objects, raising `UnsafeRoleOwnershipError`), schema `CREATE` privileges, and `has_table_privilege` / `has_function_privilege`, rejecting unsafe or `NOLOGIN` roles (`UnsafePostgresRoleError`) without silently downgrading unrelated privileged accounts.
   - **Reactivation & Principal Non-Reuse Policy:** `provision_worker_identity()` refuses silent reactivation of a `'revoked'` worker (`RevokedIdentityReuseError` unless explicit `allow_reactivate_worker=True`), refuses reusing any previously `'revoked'` `WorkerPrincipal` row (in both provisioning and rotation), and refuses replacing an active principal without `rotate_worker_principal()`.
   - Explicit `worker_organization_scopes` rows (`(worker_id, organization_id)` with `status = 'active'`). No worker has implicit global organization access.
2. **Database-Verifiable Authentication (`session_user`):**
   - Every queue `SECURITY DEFINER` function calls `public._aegis_resolve_active_worker('queue')`, which inspects PostgreSQL `session_user`, looks up `public.worker_principals` joined with `public.workers`, and requires `w.status = 'active' AND p.status = 'active' AND p.role_kind = 'queue'`.
   - Caller-supplied `worker_id` strings are **never** accepted by PostgreSQL queue functions; `execution_jobs.worker_id` is populated exclusively from the resolved `workers.name`.
3. **Staged, Fail-Closed Revocation Lifecycle (Multi-Stage, Database-Enforced at Stage A):**
   - Because PostgreSQL `ALTER ROLE ... NOLOGIN` only blocks *new* logins and is invisible to concurrent connections until `COMMIT`, and because execution principals hold direct `SELECT, INSERT, UPDATE` grants on `_EXEC_DOMAIN_TABLES`, deferring `REVOKE` until Stage C would allow an already-authenticated execution session to continue querying or mutating domain tables between Stage A commit and Stage B termination. `revoke_worker_identity()` therefore enforces revocation at the database layer in Stage A across three explicit stages:
     - **Stage A — Durable Login Block, Immediate Privilege Revocation & Application Revocation (Transaction 1, atomic):** Validates `_assert_no_pg_ownership(..., for_revocation=True)` (failing closed without dropping objects if a worker role owns or inherits ownership of non-system objects/schemas), locks running `execution_jobs` (`ORDER BY id FOR UPDATE`) then `workers` (`FOR UPDATE`) to match `aegis_renew_lease()`'s lock order, executes `ALTER ROLE <role> NOLOGIN` (`_block_pg_role_login`) **and** `_revoke_pg_role_privileges()` (revoking all `pg_auth_members` memberships, all non-system schema `ALL TABLES`/`ALL SEQUENCES`/`ALL ROUTINES`/`ON SCHEMA` grants, `ON DATABASE` grants, and `pg_default_acl` default privileges without touching `PUBLIC` or unrelated roles, then verifying `0` memberships, `0` default-ACL grantee entries, and `0` effective privileges via `has_schema_privilege(..., 'CREATE')`, `has_table_privilege`, `has_sequence_privilege`, and `has_function_privilege`, raising `EffectivePrivilegeError` if `PUBLIC` or nested grants remain) for every principal (`queue` and `execution`), marks `workers.status = 'revoked'` and all active `worker_principals.status = 'revoked'`, clears active `lease_token_hash = NULL` / `lease_expires_at = now`, and **commits**. If Stage A fails, Tx 1 rolls back cleanly and `workers.status` remains `'active'`. Once Stage A commits:
       - New PostgreSQL authentication is durably blocked (`rolcanlogin = false`).
       - Already-authenticated queue sessions are blocked by `_aegis_resolve_active_worker('queue')` and `REVOKE aegis_queue`.
       - Already-authenticated execution sessions (including subsequent statements inside an already-open transaction) immediately fail with `InsufficientPrivilege` (`permission denied`) on any `SELECT`/`INSERT`/`UPDATE` against domain tables, even before Stage B terminates the connection.
       - *In-flight SQL statement boundary:* PostgreSQL checks ACLs at statement start (`ExecCheckPermissions`); a single SQL statement already executing before Stage A commits may finish, whereas any subsequent statement fails immediately.
     - **Stage B — Session Termination & Verification (Non-transactional signal + poll):** Verifies `rolcanlogin = false` in `pg_roles` (`_verify_pg_role_login_blocked`), executes `pg_terminate_backend(pid)` on `pg_stat_activity` (`usename = :rname AND pid <> pg_backend_pid()`), clears the per-transaction stats cache (`pg_stat_clear_snapshot()`), and polls `pg_stat_activity` up to a bounded deadline until `0` active sessions remain (`_terminate_pg_role_sessions`).
     - **Stage C — Post-Termination Privilege Verification Sweep (Transaction 2, atomic):** Runs `_finalize_pg_role_cleanup()` (`_revoke_pg_role_privileges`) idempotently after all sessions are terminated and **commits**.
   - **Partial-Failure & Retry:** If Stage B or Stage C fails (`RoleRevocationError`), Tx 2 rolls back, while Stage A (`NOLOGIN`, revoked privileges/memberships, `status = 'revoked'`, `lease_token_hash = NULL`) and any already-sent `pg_terminate_backend` signals remain durably effective. Operators safely recover by retrying `revoke_worker_identity(db, worker_name=...)` or `cleanup_revoked_pg_role(db, db_role=...)`.
   - **M8.2B Compatibility:** Stage A `REVOKE` requires no `BYPASSRLS`, no superuser execution identities, no table ownership bypass, and no unrestricted `SECURITY DEFINER` functions; it is orthogonal to and reinforced by M8.2B's 12-table `FORCE ROW LEVEL SECURITY` policies.
   - **Remaining Limitations (`PUBLIC` & In-Flight Operations):**
     - PostgreSQL defaults grant `USAGE` on `public` schema and `CONNECT` on databases to `PUBLIC` for unrelated application roles; AEGIS intentionally does not strip global `PUBLIC` `USAGE`/`CONNECT` (which would break unrelated DB users) and instead blocks login (`NOLOGIN`) while failing closed (`EffectivePrivilegeError`) if any protected schema `CREATE`, table, sequence, or function is reachable via `PUBLIC`.
     - `pg_terminate_backend()` aborts active PostgreSQL backends and rolls back uncommitted SQL transactions, but does not terminate external HTTP/LLM calls already in flight inside an OS worker process (which require OS/container termination or cooperative cancellation).
   - Revoking a `worker_organization_scopes` row (`status = 'revoked'`) immediately blocks claiming, renewing, or completing jobs for that organization.

---

## 3. Lease Token Generation & Verification

1. **Generation:** On claim, `aegis_claim_next_jobs` generates a 256-bit CSPRNG hex token (`replace(gen_random_uuid()::text, '-', '') || replace(gen_random_uuid()::text, '-', '')`, 64 hex chars, zero extension dependency) in PostgreSQL (and `secrets.token_hex(32)` in Python fallback for SQLite unit tests).
2. **Storage & Exposure:** Only `pg_catalog.sha256(pg_catalog.convert_to(v_token, 'UTF8'))` (`32`-byte `BYTEA`) is persisted in `execution_jobs.lease_token_hash`. The plaintext token is returned **once** to the claiming worker and held only in memory for the active task—never logged and never exposed by API responses.
3. **Verification & Server-Clock Enforcement:** Every lease-sensitive operation (`renew_lease`, `complete_job`, `fail_or_retry_job`, `finalize_cancelled_job`, `update_job_result_reference`) uses PostgreSQL's server clock (`pg_catalog.clock_timestamp()`, with no caller-controlled `p_now` parameter) and enforces explicit parameter bounds (`p_limit` `1..100`, `p_lease_duration_seconds` `5..3600`, `p_max_concurrent_jobs_per_org` `1..64`, `p_retry_delay_seconds` `0..3600`, recovery `p_limit` `1..500`). Each operation verifies:
   - `session_user` resolves to an active `'queue'` principal and active `workers` record.
   - `execution_jobs.worker_id = v_worker_name` and `execution_jobs.status = 'running'`.
   - `execution_jobs.lease_token_hash = sha256(p_lease_token)` (using `hmac.compare_digest` in Python fallback).
   - `execution_jobs.lease_expires_at >= v_now` (expired leases cannot be renewed or completed).
   - `worker_organization_scopes` remains `active` for `execution_jobs.organization_id`.
4. **Invalidation:** `lease_token_hash` is set to `NULL` on completion, failure, retry, cancellation, and expired-lease recovery, ensuring stale or replayed tokens from previous owners never authorize new owners.

---

## 4. Queue Role & Recovery Separation

- **`aegis_queue` (role group / worker queue principals):** `EXECUTE` only on `aegis_claim_next_jobs`, `aegis_renew_lease`, `aegis_complete_job`, `aegis_fail_or_retry_job`, `aegis_finalize_cancelled_job`, `aegis_update_job_result_reference`, and `aegis_upsert_worker_heartbeat`. Zero direct `SELECT/INSERT/UPDATE/DELETE` on `execution_jobs`, `organizations`, or domain tables.
- **`aegis_reaper` (separate control-plane role):** `EXECUTE` only on `aegis_recover_expired_leases`, using `FOR UPDATE SKIP LOCKED` on `execution_jobs` only. Workers cannot invoke global lease recovery.
- **Hardening:** All `SECURITY DEFINER` functions use `SET search_path = pg_catalog, public`, schema-qualified object names, static SQL (no `EXECUTE` dynamic SQL), and `REVOKE ALL FROM PUBLIC`.

---

## 5. Credential Provisioning, Rotation & Runtime Modes

- **Rotation Lifecycle & Recovery:** `worker_principals` enforces global uniqueness on `db_role` and a partial unique index `uq_worker_principals_active_worker_kind` on `(worker_id, role_kind) WHERE status = 'active'`. `rotate_worker_principal()` executes a two-commit lifecycle:
  - **Stage A (Tx 1, atomic):** Provisions/validates the replacement PG role (`_ensure_pg_role`), runs `ALTER ROLE <old_role> NOLOGIN` **and** `_revoke_pg_role_privileges()` on `<old_role>`, marks the old principal `'revoked'`, activates the new principal (`status = 'active'`), and commits. Any failure during provisioning, `NOLOGIN`, privilege revocation, or activation rolls back Tx 1 cleanly (leaving the old principal active and no replacement role/principal). Because `<old_role>` grants are revoked in Tx 1, stale old execution sessions cannot `SELECT`/`INSERT`/`UPDATE` domain tables and stale old queue sessions cannot execute queue functions even before Stage B terminates them.
  - **Stages B & C (Post-commit):** Verifies `rolcanlogin = false` on `<old_role>`, terminates active `<old_role>` sessions (`_terminate_pg_role_sessions`), and runs post-termination cleanup verification (`_finalize_pg_role_cleanup`) in Tx 2. Operators recover from Stage B/C failures by calling `cleanup_revoked_pg_role(db, db_role=<old_role>)`.
- **Staging & Production (`Settings`):** `WORKER_QUEUE_DATABASE_URL` and `WORKER_EXEC_DATABASE_URL` must be explicitly configured and distinct (never falling back to the shared API/admin `DATABASE_URL` or caller-supplied `WORKER_ID` without DB-verified principal credentials).
- **Local Development & CI:**
  - Local dev/SQLite unit tests use Python fallback functions in `queue.py` / `recovery.py` with `secrets.token_hex(32)` + `hmac.compare_digest` (no PostgreSQL `SECURITY DEFINER` functions in SQLite).
  - PostgreSQL 16 integration tests provision real `NOSUPERUSER NOBYPASSRLS` roles, `aegis_queue`, and `aegis_reaper` and test over separate `Engine` connections.

---

## 6. Migration & Rollback (`0015_worker_identity_and_lease_tokens`)

- **Upgrade (`0014 -> 0015`):** Adds `workers`, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`, `execution_jobs.lease_token_hash BYTEA`, and (on PostgreSQL) `aegis_queue` / `aegis_reaper` roles + `SECURITY DEFINER` functions. Preserves all existing `execution_jobs` rows (`lease_token_hash` starts `NULL` for historical rows).
- **Downgrade (`0015 -> 0014`):** Drops the PostgreSQL functions (preserving roles if still referenced or dropping if unused), drops `execution_jobs.lease_token_hash`, and drops the four identity tables.
