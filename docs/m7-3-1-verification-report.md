# AEGIS M7.3.1 Verification Report — Atomic Tenant Concurrency Enforcement

**Date:** 2026-12-17  
**Branch:** `feature/m7-3-1-atomic-tenant-concurrency`  
**Base `main` SHA:** `f8d1f18922dc20b06718bb5a1b94c497f1d65326`  
**Alembic Head:** `0012_tenant_resource_isolation`

---

## 1. Root Cause & Fix Summary

- **Race Identified:** M7.3's `claim_next_jobs` queried `running_counts` without locking the `Organization` row, allowing concurrent `READ COMMITTED` transactions with `FOR UPDATE SKIP LOCKED` on disjoint `execution_jobs` rows to exceed `max_concurrent_jobs_per_org`.
- **Atomic Fix (`backend/app/orchestration/queue.py`):**
  - When `max_concurrent_jobs_per_org` is set, `claim_next_jobs` locks candidate `Organization` rows in deterministic `Organization.id ASC` order (`FOR UPDATE` on PostgreSQL) before reading exact `running` counts and round-robin claiming per-org slots (`FOR UPDATE SKIP LOCKED`).
  - No separate reservation counter is maintained, eliminating slot leaks on crashes, lease expirations, cancellations, completions, failures, or retries.

---

## 2. Adversarial PostgreSQL 16 & Local Verification

- **`test_postgres_atomic_tenant_concurrency_and_release`** (`backend/tests/test_postgres_integration.py`):
  - `Barrier(4)` concurrent race with `max_concurrent_jobs_per_org=1` across 4 simultaneous workers: strictly `1` running job per org.
  - `Barrier(4)` concurrent race with `max_concurrent_jobs_per_org=2` across 4 simultaneous workers: strictly `2` running jobs per org.
  - Slot release verified for `complete_job`, `request_job_cancellation` + `finalize_cancelled_job`, `fail_or_retry_job`, and `recover_expired_leases`.
  - Sustained 3-worker concurrent loop verifying `running_count <= 2` invariant at every step.
- **Backend Ruff / Mypy / Pytest**: Verified green (`84` files, `0` lint/type issues; full unit + PostgreSQL 16 integration suite green in CI without skips).
- **Frontend & Playwright E2E**: Verified green.
