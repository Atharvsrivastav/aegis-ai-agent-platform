# AEGIS M7.3 Audit — Worker-Level Tenant Isolation, Fair Scheduling & Runtime Security

**Date:** 2026-12-17  
**Branch:** `feature/m7-3-worker-tenant-isolation`  
**Base `main` SHA:** `84ebb1b268833fe6191abca2e8c39ca9d2b5045d`  
**Alembic Head:** `0012_tenant_resource_isolation`

---

## 1. Audited Components

- `backend/app/orchestration/worker.py` (`DurableWorker`, `WorkerConfig`)
- `backend/app/orchestration/queue.py` (`enqueue_job`, `claim_next_jobs`, `renew_lease`, `complete_job`, `fail_or_retry_job`, `retry_dead_letter_job`, `update_job_result_reference`)
- `backend/app/orchestration/handlers.py` (`handle_agent_execution`, `handle_evaluation_execution`)
- `backend/app/orchestration/recovery.py` (`recover_expired_leases`)
- `backend/app/orchestration/cancellation.py` (`request_job_cancellation`, `finalize_cancelled_job`)
- `backend/app/orchestration/schemas.py` (`AgentExecutionJobPayload`, `EvaluationExecutionJobPayload`, `JobSubmitRequest`)
- `backend/app/orchestration/models.py` (`ExecutionJob`, `WorkerHeartbeat`)

---

## 2. Trust Boundaries & Findings

### Finding 1 (High): Handlers do not verify active non-legacy Organization status before execution
- **Location:** `backend/app/orchestration/handlers.py` (`handle_agent_execution`, `handle_evaluation_execution`)
- **Current Behavior:** Handlers pass `job.organization_id` directly to `execute_agent_run` / `run_evaluation_suite` without checking whether the `Organization` is still `active` and `is_legacy is False`.
- **Risk:** If an organization is suspended after jobs are queued or scheduled for retry, the worker will still execute those jobs. Similarly, any legacy-default job would not be blocked at the worker boundary.
- **Remediation:** Add an explicit preflight verifier in `handlers.py` that loads `Organization` by `job.organization_id` and fails closed (`permanent_failure`) if missing, `status != "active"`, or `is_legacy is True`.

### Finding 2 (High): Missing independent resource & resumption ownership preflight in handlers
- **Location:** `backend/app/orchestration/handlers.py` (`handle_agent_execution` lines 92–125, `handle_evaluation_execution` lines 154–198)
- **Current Behavior:**
  1. `handle_agent_execution` queries `ExecutionTrace` at line 123 without `ExecutionTrace.organization_id == job.organization_id`.
  2. `handle_evaluation_execution` extracts `existing_eval_run_id` from `job.result_reference` without verifying upfront that the `EvaluationRun` belongs to `job.organization_id` and matches `parsed.dataset_id` and `parsed.agent_id`.
  3. Neither handler explicitly rejects foreign/missing `AgentDefinition` or `EvaluationDataset` before calling downstream services.
- **Risk:** While `run_service` and `evaluation_service` filter by `organization_id` (M7.2), the worker boundary itself lacks defense-in-depth verification, and a mismatched `result_reference` could confuse recovery semantics.
- **Remediation:** Verify `AgentDefinition`, `EvaluationDataset`, and any existing `EvaluationRun` (checking `organization_id`, `dataset_id`, `agent_id`) inside `handlers.py` before execution; scope the post-run `ExecutionTrace` query by `job.organization_id`. Keep `extra="forbid"` on payload schemas so forged `organization_id` fields in `job.payload` are rejected as `validation_error`.

### Finding 3 (High): No per-organization concurrency cap or fair scheduling across organizations
- **Location:** `backend/app/orchestration/queue.py` (`claim_next_jobs`), `backend/app/orchestration/worker.py` (`WorkerConfig`, `DurableWorker`)
- **Current Behavior:** `claim_next_jobs` orders strictly by `(priority DESC, scheduled_at ASC, created_at ASC)` and claims up to `limit` jobs globally without per-organization limits or tenant interleaving.
- **Risk:** A single organization submitting a burst of jobs (especially high-priority jobs) can occupy 100% of worker slots across all `DurableWorker` instances, starving other organizations.
- **Remediation:**
  1. Add `max_concurrent_jobs_per_org` to `WorkerConfig` and `Settings`.
  2. Enforce `max_concurrent_jobs_per_org` in `claim_next_jobs` against currently `running` jobs in `execution_jobs` (so multi-worker fleets enforce the cap globally via PostgreSQL).
  3. Interleave claimable jobs fairly across organizations (round-robin / least-active-org-first) while respecting `FOR UPDATE SKIP LOCKED` on PostgreSQL and preserving lease ownership & fencing.

### Finding 4 (Low / Verified Sound): Cancellation, Retry, Recovery & Lease Fencing
- **Location:** `cancellation.py`, `queue.py`, `recovery.py`
- **Verification:**
  - `request_job_cancellation` and `retry_dead_letter_job` already require `organization_id` and filter by `ExecutionJob.organization_id == organization_id`.
  - `complete_job`, `fail_or_retry_job`, `renew_lease`, `update_job_result_reference`, and `finalize_cancelled_job` all fence on `(ExecutionJob.id == job_id, ExecutionJob.worker_id == worker_id, ExecutionJob.status == "running")`.
  - `recover_expired_leases` fences on `(ExecutionJob.id == job.id, ExecutionJob.status == "running", ExecutionJob.worker_id == old_worker_id, ExecutionJob.lease_expires_at < ref_now)`.
  - None of these operations mutate `organization_id`.

---

## 3. PostgreSQL RLS Evaluation Summary

Enabling PostgreSQL Row-Level Security (RLS) on `execution_jobs` or domain tables is **deferred** for M7.3:
- `DurableWorker` must claim jobs across all organizations from a shared queue using `SELECT ... FOR UPDATE SKIP LOCKED` and run `recover_expired_leases` across all tenants.
- Enabling RLS would require either granting `BYPASSRLS` to the worker DB role (providing zero DB-level isolation at the worker boundary) or per-claim session variable switching incompatible with cross-tenant `SKIP LOCKED` batch claiming and SQLite unit-test parity.
- Application-level `organization_id` filtering + worker-side independent preflight verification + `extra="forbid"` payload validation provide strong, testable isolation without breaking `SKIP LOCKED` or connection pooling.
