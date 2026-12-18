# AEGIS M8 — Security Remediation Roadmap

**Audited Baseline:** `1cf800a342ba6d64d38903dd4adcf8897db8f91d` (`main`)

---

## Recommended Implementation Sequence

### M8.1 — High-Priority Rate Limiting, Audit Logging & Auth Surface Hardening
- **AEGIS-SEC-02 (High — Implemented in M8.1 `0013_api_rate_limits`):** PostgreSQL-backed per-organization and per-user atomic rate limiting (`api_rate_limits`) for `/api/v1/agents/runs`, `/api/v1/evaluations/runs`, `/api/v1/jobs`, and `/api/v1/auth/change-password` (`429` + dynamic `Retry-After`, fail-closed `503` on storage error).
- **AEGIS-SEC-08 (Medium — Implemented in M8.1):** `AegisApiError` and BFF (`login/route.ts`, `handleBffError`) dynamically forward backend `Retry-After` headers.
- **AEGIS-SEC-04 (Medium — Remaining M8.1b / M8.3):** Add `ALLOW_PUBLIC_REGISTRATION` setting (default `false` in `production`, `true` in `development`/`test`) enforced in `/api/v1/auth/register` and `/login` UI.
- **AEGIS-SEC-05 (Medium — Remaining M8.1b / M8.3):** Remove legacy `/api/v1/console-auth/*` router from `backend/app/main.py` after migrating remaining test coverage.

### M8.2A — Secure Worker Identity & Queue Authorization (Merged into `main` at `253a4d3572d08b39e3a9437f4098b8857c91a657`, PR #19 — `0015_worker_identity_leases`)
- **Worker Identity, Scopes & Lease Tokens:** Implemented `workers`, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`, `execution_jobs.lease_token_hash BYTEA`, `aegis_queue` / `aegis_reaper` role separation, hardened `SECURITY DEFINER` PostgreSQL queue/reaper functions (`SET search_path = pg_catalog, public`, `REVOKE ALL FROM PUBLIC`, `session_user` authentication, server-clock `clock_timestamp()` with no caller `p_now`, explicit parameter bounds), separate `DurableWorker` queue/exec engines (fail-closed in `staging`/`production`), and `python -m app.orchestration.provision` CLI with existing-role & object-ownership validation (`UnsafePostgresRoleError`, `UnsafeRoleOwnershipError`), non-reuse of revoked principals & explicit worker reactivation (`RevokedIdentityReuseError`), multi-stage revocation (Stage A Tx 1 ownership check + durable `ALTER ROLE ... NOLOGIN` + immediate membership/object/`pg_default_acl` `REVOKE` + effective `has_*_privilege`/`PUBLIC` verification `EffectivePrivilegeError` + app status/lease revocation -> Stage B `pg_terminate_backend` + `pg_stat_activity` zero-session verification -> Stage C Tx 2 post-termination verification sweep), and hardened `rotate_worker_principal` + `cleanup_revoked_pg_role` recovery (see `docs/security/m8-2a-worker-identity-design.md`). Revocation is intentionally multi-stage rather than a single transaction so `NOLOGIN` and `REVOKE` are durably effective before session termination; not yet deployed to production.

### M8.2B — Database-Level Tenant Isolation (Implemented on `feature/m8-2b-postgres-rls` — `0016_postgres_rls_and_queue`, pending PR #20 review & CI)
- **AEGIS-SEC-01 (Medium — Implemented in M8.2B `0016_postgres_rls_and_queue`):** Implemented transaction-local `SET LOCAL app.current_organization_id` by injecting `db: Annotated[Session, Depends(get_db)]` into `require_active_organization` (and setting `exec_db` context inside `_execute_claimed_job_inner`) with explicit `set_config` on any active transaction + `after_begin` hook on `Session.info["organization_id"]` and `finally:` cleanup in `get_db()`, paired with `FORCE ROW LEVEL SECURITY` (`USING` + `WITH CHECK` via `public._aegis_rls_org_allowed(uuid)` with fail-closed UUID regex guard and `worker_principals`/`tenant_db_principals` scope enforcement) on all **12** domain/audit tables (`9` top-level incl. `security_audit_logs` + `3` child), `REVOKE ALL` + `GRANT SELECT, INSERT` only on `security_audit_logs` for `aegis_app`, `REVOKE ALL ON ALL TABLES` for `aegis_queue`/`aegis_reaper`, and `SELECT`-only grants on `organizations`/`model_pricings` for execution worker roles (`provision.py`). Not yet deployed to production.

### M8.3 — Web Security Headers, Secret Rotation & Hygiene
- **AEGIS-SEC-06 (Medium):** Add `Content-Security-Policy`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, and `Permissions-Policy` in `frontend/next.config.ts` and `X-Content-Type-Options: nosniff` + `Cache-Control: no-store` on FastAPI `/api/v1/*`.
- **AEGIS-SEC-07 (Medium):** Support `API_KEY_PREVIOUS` in `require_api_key` for zero-downtime key rotation.
- **AEGIS-SEC-11 / SEC-12 (Low):** Remove `"aegis-fallback-salt"` in `frontend/src/lib/auth/session.ts:62-65` and add periodic cleanup of expired `console_sessions` and `login_rate_limits`.

### M8.1 (`AEGIS-SEC-03` — Implemented in M8.1 `0014_security_audit_logs`) — Persistent Security Audit Logging
- **AEGIS-SEC-03 (Medium — Implemented in M8.1):** Append-only `security_audit_logs` table (`0014_security_audit_logs`, `organization_id UUID NOT NULL`) + `GET /api/v1/organizations/current/audit-logs` (`org:admin`) + Organization Console audit panel recording tenant-scoped events (post-auth login, registration, org-switch, password change/logout when active org is set, membership, tool-policy, job-cancel, rate-limit exceedance) with `request_id` and allowlisted/scrubbed `safe_metadata`. Pre-authentication events (failed logins) remain in structured stdout logs (`app/core/logging.py`). Application-layer `before_flush` prevents `UPDATE`/`DELETE` on `SecurityAuditLog`; PostgreSQL `FORCE RLS` and `REVOKE UPDATE, DELETE` take effect in M8.2 `0016` (note: DB superusers/table owners remain outside audit immutability).
- **AEGIS-SEC-09 (Medium) / SEC-13 / SEC-14 (Low):** Add configurable secret/PII scrubbing for persisted `AgentRun.input`/`output`, retention TTL purge policy, and extra-dict redaction in `JsonLogFormatter`.

### M8.5 — CI/CD Supply Chain & Adversarial Verification
- **AEGIS-SEC-10 (Medium):** Add explicit minimal `permissions: { contents: read }` to GitHub Actions workflows and automated dependency/image vulnerability scanning (`pip-audit`, `npm audit --audit-level=high`, Trivy).
- Run full adversarial regression suite covering all M8.1–M8.4 controls on PostgreSQL 16 and Playwright.
