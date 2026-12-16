# ADR-0015: Worker-Level Tenant Isolation, Fair Scheduling & Runtime Security (M7.3)

- **Status:** Accepted
- **Date:** 2026-12-17
- **Deciders:** AEGIS Architecture & Reliability Engineering

## Context

Milestone 7.2 introduced `organization_id` ownership across all domain tables, service-level tenant filtering, and RBAC permission checks on API routes. However, `DurableWorker` processes jobs asynchronously from a shared `execution_jobs` queue across all organizations:
1. Job handlers relied on downstream services without independently verifying active non-legacy `Organization` status or cross-checking `result_reference["evaluation_run_id"]` and target resource ownership at the worker boundary.
2. `claim_next_jobs` claimed strictly by `(priority DESC, scheduled_at ASC, created_at ASC)` with no per-organization concurrency cap and no fair tenant interleaving, allowing a single noisy organization to saturate all worker slots and starve other organizations.
3. PostgreSQL Row-Level Security (RLS) needed formal evaluation against `SKIP LOCKED` claiming, worker sessions, and SQLAlchemy connection pooling.

## Decisions

### 1. Independent Worker-Side Tenant & Resource Verification

- Added `_verify_active_organization(db, job.organization_id)` in `backend/app/orchestration/handlers.py`: both `handle_agent_execution` and `handle_evaluation_execution` fail closed (`permanent_failure`) if the job's `Organization` is missing, `status != "active"`, or `is_legacy is True`.
- `job.organization_id` from the persisted `ExecutionJob` row is the sole source of organization truth; `AgentExecutionJobPayload` and `EvaluationExecutionJobPayload` enforce `extra="forbid"` so any forged `organization_id` in `job.payload` fails validation as `validation_error`.
- Handlers independently verify upfront that target `AgentDefinition`, `EvaluationDataset`, and any resuming `EvaluationRun` (via `result_reference["evaluation_run_id"]`) exist and match `job.organization_id` (and `dataset_id`/`agent_id` for evaluations). Post-run `ExecutionTrace` lookup is also scoped by `ExecutionTrace.organization_id == job.organization_id`.

### 2. Per-Organization Concurrency & Fair Scheduling

- Added `worker_max_concurrent_jobs_per_org` (default `2`, configurable `1..64`) to `Settings` (`backend/app/core/config.py`) and `max_concurrent_jobs_per_org` to `WorkerConfig` (`backend/app/orchestration/worker.py`) and `claim_next_jobs` (`backend/app/orchestration/queue.py`).
- `claim_next_jobs` counts currently `running` jobs per `organization_id` in `execution_jobs`, excludes saturated organizations (`running >= max_concurrent_jobs_per_org`), fetches a bounded candidate window (`min(max(limit * 8, 32), 200)`) with `FOR UPDATE SKIP LOCKED` on PostgreSQL, orders organizations by lowest active running count first, and round-robins across organizations up to `limit`.
- **Guarantees & Limitations:**
  - Prevents single-tenant starvation under bursty or high-priority workloads, and preserves `SKIP LOCKED` non-blocking semantics and lease fencing.
  - *Note (Superseded by ADR-0016 / M7.3.1):* In M7.3, `running_counts` was read without `Organization`-row locking, leaving a `READ COMMITTED` race across concurrent workers. M7.3.1 ([ADR-0016](0016-atomic-tenant-concurrency-control.md)) added deterministic `Organization.id ASC FOR UPDATE` locking to guarantee `running_jobs <= max_concurrent_jobs_per_org` atomically.

### 3. PostgreSQL Row-Level Security (RLS) Evaluation

- **Decision:** Defer PostgreSQL RLS to M7.5 (or dedicated DB-role isolation).
- **Rationale:**
  1. `DurableWorker` must claim jobs across all organizations on `execution_jobs` via `FOR UPDATE SKIP LOCKED` and run `recover_expired_leases` across all tenants.
  2. Enabling RLS on shared tables would force the worker DB role to use `BYPASSRLS` (providing no DB-level enforcement at the worker boundary) or require per-row session-variable switching incompatible with multi-org `SKIP LOCKED` batch claiming.
  3. SQLite unit tests do not support PostgreSQL RLS, which would create test-engine divergence.
  4. Application-level `organization_id` filtering, `OrganizationContext` session verification, `extra="forbid"` schemas, and worker-side preflight checks enforce isolation consistently across both PostgreSQL 16 and SQLite.

## Consequences

- **Positive:** Workers fail closed on suspended/legacy orgs, forged payloads, and foreign/mismatched resources; noisy tenants cannot starve other organizations; lease fencing and resumable evaluation guarantees remain intact.
- **Deferred:** PostgreSQL RLS with dedicated API vs. worker database roles (evaluated in M7.5); organization member-management UI (M7.4).
