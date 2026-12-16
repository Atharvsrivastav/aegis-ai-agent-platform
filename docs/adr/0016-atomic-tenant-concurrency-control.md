# ADR-0016: Atomic Tenant Concurrency Enforcement (M7.3.1)

- **Status:** Accepted (supersedes concurrency-cap locking in ADR-0015)
- **Date:** 2026-12-17
- **Deciders:** AEGIS Architecture & Reliability Engineering

## Context

In M7.3 (`claim_next_jobs` in `backend/app/orchestration/queue.py`), per-organization concurrency was checked by querying `COUNT(id) WHERE status = 'running'` *without* a cross-worker synchronization lock before running `SELECT ... FOR UPDATE SKIP LOCKED` on `execution_jobs`. Under PostgreSQL `READ COMMITTED`, two independent workers claiming concurrently could both observe `running_count = 0`, lock disjoint queued rows via `SKIP LOCKED`, and both commit, exceeding `max_concurrent_jobs_per_org`.

## Decision: Deterministic Organization-Row Locking + Per-Org `SKIP LOCKED`

We evaluated three designs:
1. **Organization-row locking (`SELECT id FROM organizations WHERE id IN (...) ORDER BY id ASC FOR UPDATE`)** *(chosen)*
2. Atomic per-organization reservation counter column on `organizations`
3. Dedicated concurrency reservation table

**Chosen Design (`claim_next_jobs`):**
1. **Discover candidate organizations (unblocked):** Query up to `100` distinct `organization_id`s with currently claimable jobs (`status IN ('queued','retrying','scheduled')`, `scheduled_at <= ref_now`, `cancel_requested IS FALSE`).
2. **Lock `Organization` rows in deterministic UUID order (`ORDER BY Organization.id ASC FOR UPDATE` on PostgreSQL):** Serializes concurrent capacity checks per organization across all worker processes and application instances, while remaining deadlock-free (strict total lock order) and allowing disjoint organizations to claim without cross-org interference once committed.
3. **Re-read exact committed `running` counts under the lock:** Query `COUNT(id)` where `status = 'running'` for the locked organizations.
4. **Fair round-robin selection + per-org `SKIP LOCKED`:** Order eligible organizations by `(running_count ASC, max_priority DESC)`, then round-robin picking `1` job per org per round with `FOR UPDATE SKIP LOCKED`, locking only the exact rows claimed.

## Why Organization-Row Locking Over Reservation Counters

- **Zero reservation leaks:** Because `COUNT(*) WHERE status = 'running'` remains the single source of truth, worker crashes, lease expirations (`recover_expired_leases`), cooperative cancellations (`finalize_cancelled_job`), completions (`complete_job`), failures, and retries (`fail_or_retry_job`) automatically release capacity the moment `status` leaves `'running'`.
- **No schema migration required:** Reuses the existing `organizations` primary key.

## Fairness Guarantees & Limitations

- **Guaranteed:** When candidate organizations are within the bounded discovery window (`100` distinct orgs), organizations with fewer currently `running` jobs are prioritized ahead of organizations with more `running` jobs, and round-robin prevents a high-priority burst from one tenant from monopolizing worker slots.
- **Limitations:**
  - Discovery is bounded to `100` distinct organizations per claim cycle; if >100 organizations simultaneously have claimable jobs, ordering beyond 100 depends on PostgreSQL's `DISTINCT` scan until the next claim cycle.
  - Under sustained multi-worker load, a worker holding locks on `[Org A, Org B]` briefly serializes another worker claiming `[Org A]` for the duration of the short DB-only claim transaction (microseconds/milliseconds, zero LLM or network I/O).

## Consequences

- `running_jobs <= max_concurrent_jobs_per_org` holds atomically across concurrent `DurableWorker` processes and database sessions on PostgreSQL 16.
- Existing `SKIP LOCKED` semantics, lease fencing, heartbeats, retries, dead-letter handling, and cooperative cancellation remain intact.
