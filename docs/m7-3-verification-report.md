# AEGIS M7.3 Verification Report — Worker-Level Tenant Isolation, Fair Scheduling & Runtime Security

**Date:** 2026-12-17  
**Branch:** `feature/m7-3-worker-tenant-isolation`  
**Base `main` SHA:** `84ebb1b268833fe6191abca2e8c39ca9d2b5045d`  
**Alembic Head:** `0012_tenant_resource_isolation`

---

## 1. Summary of Changes

1. **Worker Audit & Architecture Decision**
   - `docs/m7-3-worker-isolation-audit.md`: Audited `DurableWorker`, `claim_next_jobs`, `handlers.py`, `recovery.py`, `cancellation.py`, and PostgreSQL RLS trade-offs.
   - `docs/adr/0015-worker-tenant-isolation-and-fairness.md`: Documented worker preflight verification, fair scheduling guarantees/limitations, and RLS deferral rationale.

2. **Worker-Side Tenant & Resource Preflight Verification**
   - `backend/app/orchestration/handlers.py`:
     - Added `_verify_active_organization` failing closed (`permanent_failure`) on missing, suspended/inactive, or `is_legacy=True` organizations.
     - Verified `AgentDefinition`, `EvaluationDataset`, and resuming `EvaluationRun` (`result_reference["evaluation_run_id"]`) belong to `job.organization_id` (and match `dataset_id`/`agent_id`) before executing `execute_agent_run` or `run_evaluation_suite`.
     - Scoped post-run `ExecutionTrace` lookup by `ExecutionTrace.organization_id == job.organization_id`.

3. **Per-Organization Concurrency & Fair Scheduling**
   - `backend/app/core/config.py`: Added `worker_max_concurrent_jobs_per_org` (default `2`, range `1..64`).
   - `backend/app/orchestration/worker.py`: Added `max_concurrent_jobs_per_org` to `WorkerConfig` and wired it into `DurableWorker.run_once()` and `main()`.
   - `backend/app/orchestration/queue.py`: Updated `claim_next_jobs` to enforce `max_concurrent_jobs_per_org` against active `running` jobs per org and round-robin across organizations ordered by lowest active running count, preserving `FOR UPDATE SKIP LOCKED` on PostgreSQL.
   - `backend/app/orchestration/recovery.py`: Added `.execution_options(synchronize_session=False)` on the ownership-fenced `update(ExecutionJob)` statement to avoid SQLite naive/aware datetime evaluation errors when sessions share loaded ORM instances.

4. **Adversarial & PostgreSQL 16 Integration Tests**
   - `backend/tests/test_worker_tenant_isolation.py`: Added unit/integration coverage for forged `organization_id` in payloads, foreign `agent_id`/`dataset_id`/`evaluation_run_id`, suspended/legacy orgs, per-org concurrency caps, uneven-workload fairness, cross-tenant cancellation/retry rejection, lease expiration recovery, and stale worker fencing.
   - `backend/tests/test_postgres_integration.py`: Added `test_postgres_worker_tenant_isolation_fairness_and_fencing` verifying concurrent PostgreSQL 16 `SKIP LOCKED` fair claiming, per-org concurrency cap, stale worker fencing, and `DurableWorker` fail-closed isolation on foreign-agent jobs.

---

## 2. Verification Results

- **Backend Ruff (`uv run --no-sync ruff check app tests`)**: `All checks passed!`
- **Backend Mypy (`uv run --no-sync mypy app tests`)**: `Success: no issues found in 84 source files`
- **Backend Pytest (`uv run --no-sync pytest -q --tb=short`)**: `81 passed, 16 skipped` locally (live PostgreSQL 16 tests run unskipped in GitHub Actions `Backend CI`).
- **Frontend Regression (`typecheck`, `lint`, `test`, `build`) & Playwright E2E**: Executed and verified green.
- **GitHub Actions CI**: Verified on PR head commit (both `Backend Lint, Typecheck, Migrations & Tests` with PostgreSQL 16 and `Frontend Typecheck, Lint, Test, Build & Playwright E2E`).
