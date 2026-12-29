# AEGIS Milestone 9 — Final Production Readiness & Acceptance Audit

- **Audit Date:** 2026-12-29
- **Repository:** `Atharvsrivastav/aegis-ai-agent-platform`
- **Architecture:** Modular monolith (FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 + Alembic `0019_scheduler_rpcs` + PydanticAI + Next.js 16.5.3 + Vitest 5.1.2 + Zod 4.6.7 + Playwright)
- **Release-Readiness Verdict:** **`READY WITH RISKS`** (CI & PG16 verified; live production deployment not executed)

---

## 1. Verified Functionality (Code & GitHub Actions CI)

| Capability | Evidence | Status |
|---|---|---|
| M0–M8 Foundation, Runtime, Tracing, Guardrails, Evals, Multi-Tenancy, RLS, Hardening | Merged PRs `#1`–`#34`, `docs/development-roadmap.md` | **VERIFIED** |
| M9.1 Schema, Composite Tenant FKs, `FORCE RLS`, AES-256-GCM & Replay-Safe HMAC | PR `#35` (`a0ee427`), `0018_alerting_and_outbox`, `test_alerting_postgres_rls.py` | **VERIFIED** |
| M9.2 SSRF-Safe HTTPS/443 DNS-Pinned Dispatcher & Metric/Lifecycle Engine | PR `#36` (`d57384a`), `webhook_ssrf.py`, `alerting_service.py` | **VERIFIED** |
| M9.3 Alerting FastAPI Routes, RBAC (`alerts:read`/`alerts:write`), BFF & `/alerts` UI | PR `#37` (`58e7cf4`), PR `#38` (`cbdce8d`) | **VERIFIED** |
| M9.4 Durable Worker Handlers (`alert_evaluation`, `webhook_delivery`, `retention_cleanup`) | PR `#39` (`e2f9f2d`), `handlers.py`, `test_worker_alerting_handlers.py` | **VERIFIED** |
| M9.5 Idempotent `SKIP LOCKED` Enqueue Sweeps & Strict `JobType` Payload Schemas | PR `#40` (`af8a410`), `scheduler.py`, `schemas.py` | **VERIFIED** |
| M9.6 Control-Plane Periodic Scheduler Entrypoint (`python -m app.orchestration.scheduler_runner`) | PR `#41` (`72f9324`), `scheduler_runner.py`, `test_scheduler_runner.py` | **VERIFIED** |
| Supervised `scheduler` Service & `WEBHOOK_ENCRYPTION_KEY*` Env Wiring in `docker-compose.prod.yml` | Merged & validated by Docker Compose CI | **VERIFIED (CI; not deployed)** |
| Scheduler `SECURITY DEFINER` RPCs & RPC-Only Runtime Wiring | PR `#54` (`dd9a2e8`), PR `#55` (`04d8185`), `0019_scheduler_rpcs`, `scheduler.py`, `scheduler_runner.py` | **VERIFIED (PG16 CI)** |
| Legacy PR `#54` Scheduler Grant Reconciliation | PR `#56` (`ad4d862`), `provision.py`, `test_scheduler_postgres_privileges.py` | **VERIFIED (PG16 CI)** |
| Webhook End-to-End Runtime Acceptance & Non-Reclaimable Queue Lease | PR `#57` (`9746692`), `test_identity_permission_matrix_pg.py` | **VERIFIED (PG16 CI)** |
| Frontend npm Dependency Security | `zod@4.6.7`, `vitest@5.1.2`, `next@16.5.3`, `exceptions: []`, `check-npm-audit.mjs` passes | **VERIFIED** |

---

## 2. Unverified Production Behavior (`NOT VERIFIED`)

- Live cloud deployment, external TLS termination, production secret rotation drill, and sustained production load testing have **not** been executed.
- The `scheduler` service in `docker-compose.prod.yml` is configured and CI-validated, not deployed to a live host.

---

## 4. Effective PostgreSQL Identity Permission Matrix (`VERIFIED` in PG16 CI)

Verified by `backend/tests/test_identity_permission_matrix_pg.py` and `backend/tests/test_scheduler_postgres_privileges.py`:

| Identity | Attributes | Memberships | Allowed | Denied |
|---|---|---|---|---|
| `aegis_api` | `LOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE` | `aegis_app` only (not `aegis_queue`) | Tenant-scoped CRUD (`SELECT`/`INSERT` on `alert_rules` under `org_a`) | Cross-tenant `SELECT` (`0` rows) & `UPDATE` (`0` rows) on `org_b`; `DELETE` on `security_audit_logs` |
| `aegis_scheduler` | `LOGIN NOINHERIT NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE` | None | `USAGE` on `public`; `EXECUTE` only on `aegis_scheduler_enqueue_due_alert_evaluations`, `aegis_scheduler_enqueue_due_webhook_deliveries`, `aegis_scheduler_enqueue_retention_cleanup` (verified via `run_scheduler_cycle()` incl. webhook outbox & idempotency, plus legacy PR `#54` grant revocation) | Direct `SELECT` on `users`, `agent_runs`, `execution_traces`, `security_audit_logs`, `alert_rules`, `webhook_deliveries`, `execution_jobs`, `organizations`; `DELETE` on `alert_rules`; `EXECUTE` on `_aegis_rls_org_allowed(UUID)` |
| Worker Queue (`aegis_queue` member) | `LOGIN NOINHERIT NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE` | `aegis_queue` | Queue `SECURITY DEFINER` RPCs (`aegis_claim_next_jobs(1, 30, 30)` returns `job_id`, `organization_id`, `status='running'`, `lease_token`, `lease_expires_at`; second claim cannot re-claim same `job_id`) | Direct `SELECT` on `organizations`, `alert_rules`, `alert_events`, `users` |
| Worker Execution (`provision_worker_identity`) | `LOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE` | Registered in `worker_principals` | Tenant-scoped `org_a` reads on `agent_definitions`, `agent_runs`, `execution_traces` | Unscoped `org_b` returns `0` even with GUC set to `org_b`; direct `SELECT` on `alert_rules` denied |
| Reaper (`provision_reaper_identity`) | `LOGIN INHERIT NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION` | `aegis_reaper` only (recursive check) | `USAGE` on `public`; `EXECUTE` on `aegis_recover_expired_leases` (recovers expired `running` leases to `retrying`) | Direct `SELECT`/`INSERT`/`UPDATE`/`DELETE`/`TRUNCATE`/`REFERENCES`/`TRIGGER` on `public` relations (`r`/`p`/`v`/`m`/`f`), `public` sequence grants, `public` `aegis_*`/`_aegis_*` routine grants, direct/inherited grants on non-AEGIS non-extension `public` routines, schema/database `CREATE`, database/schema/routine/relation ownership |
| `PUBLIC` | Built-in | — | None on `_aegis_rls_org_allowed(UUID)` | `EXECUTE` on `_aegis_rls_org_allowed(UUID)` |

**Reaper routine-audit scope:** `provision_reaper_identity()` checks `EXECUTE` across all non-extension `public`-schema routines (`p.prokind IN ('f', 'p', 'a', 'w')` — functions, procedures, aggregates, and window functions). Any `EXECUTE` (direct, inherited, or `PUBLIC`) on `aegis_*`/`_aegis_*` routines other than `aegis_recover_expired_leases`, and any direct or inherited `EXECUTE` on non-AEGIS `public` routines, is rejected. Default PostgreSQL `PUBLIC` `EXECUTE` on non-AEGIS/non-extension `public` routines, extension-owned routines (`pg_depend.classid = 'pg_proc'::regclass AND deptype = 'e'`), and `PUBLIC` database `TEMP` are intentionally not revoked globally and remain outside exclusive-access claims.

**Password input & worker isolation:** All five provisioned DB identities use environment variables only (`AEGIS_API_DB_PASSWORD`, `AEGIS_SCHEDULER_DB_PASSWORD`, `AEGIS_WORKER_QUEUE_DB_PASSWORD`, `AEGIS_WORKER_EXEC_DB_PASSWORD`, `AEGIS_REAPER_DB_PASSWORD`); no plaintext CLI password flags exist. `docker-compose.prod.yml` requires `WORKER_QUEUE_DATABASE_URL`, `WORKER_EXEC_DATABASE_URL`, and `REAPER_DATABASE_URL` (`:?`) with no API DB credentials injected into `worker`.

**Security Verdict:** **`PASS (Verified on PostgreSQL 16 CI)`** — no production deployment or credential changes performed.
