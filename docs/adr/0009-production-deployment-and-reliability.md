# ADR 0009: Production Deployment, Worker Liveness, and Resumable Execution

- **Status:** Accepted
- **Date:** 2026-12-17
- **Milestone:** 5.1 — Production Readiness & Reliability Hardening

## Context

The M5.1 production-readiness audit (`docs/audits/m5.1-production-readiness-audit.md`) identified three key gaps between a working durable queue prototype and a deployment-ready platform:

1. Retried `evaluation_execution` and `agent_execution` jobs could discard progress or duplicate `AgentRun` / `EvaluationRun` records.
2. API `/ready` only checked PostgreSQL, providing no visibility into whether any `DurableWorker` process was alive when the queue was idle.
3. No reproducible container/process deployment configuration separated the API, migration step, and worker fleet.

## Decisions

### 1. Resumable Evaluation & Agent Execution Linked to `ExecutionJob`

- **Early `result_reference` persistence:** As soon as `handle_agent_execution` or `handle_evaluation_execution` creates an `AgentRun` or `EvaluationRun`, it persists `agent_run_id` / `evaluation_run_id` into `ExecutionJob.result_reference` via a fenced update (`WHERE id = :id AND worker_id = :worker_id AND status = 'running'`).
- **Evaluation resumption (`resume_or_run_evaluation_suite`):** When an `evaluation_execution` job is retried with an existing `evaluation_run_id` in `result_reference`:
  - The `EvaluationRun` row is locked (`with_for_update()`).
  - Existing executed `EvaluationResult` rows (`agent_run_id IS NOT NULL` or `details["executed"] is True`) are preserved and skipped.
  - Unexecuted placeholder rows (`executed: False`) are cleared so remaining cases can run without violating `uq_eval_result_run_case`.
  - Remaining `suite_token_budget` is computed from `eval_run.total_tokens`, and a fresh monotonic deadline is bounded by the configured `suite_deadline_seconds`.
- **Agent idempotent completion check:** When an `agent_execution` job is retried and its linked `AgentRun` already has `status == 'completed'`, the handler returns `succeeded=True` without re-calling the LLM provider.
- **External provider semantics:** Resumption prevents duplicate database records and skips already-completed evaluation cases, but an in-flight LLM call interrupted by a worker crash is still re-executed on retry (at-least-once external provider semantics).

### 2. Worker Fleet Liveness (`worker_heartbeats`)

- Added `worker_heartbeats` table (migration `0008_worker_heartbeats`) keyed by `worker_id` (`last_heartbeat_at`, `status`, `active_jobs`, `max_concurrent_jobs`, `started_at`, `updated_at`).
- `DurableWorker` registers on startup, updates `last_heartbeat_at` and `active_jobs` on every poll cycle, and marks `status = 'stopped'` on graceful shutdown.
- **Clear separation of health signals:**
  - `GET /health`: API process liveness (no DB/worker dependency).
  - `GET /ready`: API readiness (PostgreSQL connectivity).
  - `GET /api/v1/jobs/workers` & `GET /api/v1/jobs/metrics`: Worker fleet liveness (`healthy` if `status == 'running'` and `now - last_heartbeat_at <= stale_after_seconds`) and orchestration queue health.

### 3. Reproducible Single-Concern Container Deployment

- Multi-stage non-root `backend/Dockerfile` built deterministically from `backend/uv.lock`.
- Separate processes in `docker-compose.yml`:
  - `postgres` (`postgres:16-alpine` with healthcheck)
  - `api` (`uvicorn app.main:app --host 0.0.0.0 --port 8000`)
  - `worker` (`python -m app.orchestration.worker`)
- Database migrations (`alembic upgrade head`) are documented and executed as an explicit pre-start step rather than hidden inside API/worker startup.

## Consequences

- Evaluation retries preserve completed case results and avoid redundant LLM calls for completed cases.
- Operators can detect an offline or stalled worker fleet even when `queue_depth == 0`.
- API and worker processes can be scaled and restarted independently.
