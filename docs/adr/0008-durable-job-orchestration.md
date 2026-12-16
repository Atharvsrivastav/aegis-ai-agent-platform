# ADR 0008: Durable Job Orchestration with PostgreSQL

- **Status:** Accepted
- **Date:** 2026-12-17
- **Milestone:** 5 — Durable Agent Orchestration & Background Execution

## Context

Through Milestone 4.1, AEGIS executed agent runs (`POST /api/v1/agents/runs`) and evaluation suites (`POST /api/v1/evaluations/runs`) synchronously inside HTTP request handlers. Synchronous execution introduces operational and reliability risks:

- Long-running LLM or evaluation workloads are vulnerable to HTTP timeouts and client disconnections.
- API server restarts or crashes terminate in-flight work with no durable retry or lease recovery.
- Concurrency against external LLM providers cannot be bounded across independent workers.
- Callers lack durable job lifecycle tracking, priority scheduling, delayed retries, dead-letter inspection, and cooperative cancellation.

We need a durable background job orchestration subsystem that preserves AEGIS's modular monolith architecture and existing security/observability guarantees.

## Decision

We adopt a **PostgreSQL-backed durable job queue and standalone worker runtime** (`app.orchestration`) using `execution_jobs` and PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` for transaction-safe job claiming.

### 1. Why PostgreSQL-Backed Queueing (No Redis / Celery / Kafka Yet)

- **Single source of truth:** Jobs, agent runs, evaluation runs, traces, and tool audit logs live in the same PostgreSQL database, enabling atomic state transitions and relational correlation without dual-write inconsistencies.
- **Zero new infrastructure:** Avoids operating Redis, RabbitMQ, Celery workers, or Kafka until throughput actually demands a dedicated broker.
- **Proven concurrency primitive:** PostgreSQL `FOR UPDATE SKIP LOCKED` allows multiple independent worker processes to claim distinct jobs concurrently without blocking each other.

### 2. Delivery Semantics & Idempotency

- **At-least-once job delivery:** If a worker crashes after calling an external LLM provider but before committing job completion, lease expiration will recover the job and schedule a retry. **External provider calls are not guaranteed to be exactly-once** and a crash-recovery retry may incur additional provider tokens/cost.
- **Exactly-once database effects (within transaction boundaries):**
  - Job submission supports `idempotency_key` backed by a unique database constraint (`uq_execution_jobs_idempotency_key`).
  - Evaluation case persistence is protected by `uq_eval_result_run_case` (`(evaluation_run_id, case_id)`).
  - Worker heartbeats, progress updates, and finalization use **fenced updates** (`WHERE id = :job_id AND worker_id = :worker_id AND status = 'running'`), preventing a stale worker whose lease expired from overwriting newer outcomes.

### 3. Worker Ownership, Leases, and Heartbeats

- Claiming a job atomically sets `status = 'running'`, `attempts = attempts + 1`, `worker_id`, `started_at` (if unset), `heartbeat_at`, and `lease_expires_at = now + lease_duration`.
- Active worker tasks periodically renew `heartbeat_at` and `lease_expires_at` via fenced updates. If renewal affects `0` rows (lease was lost or job was cancelled/recovered), the worker cancels its local task.
- **Clock-skew consideration:** Persisted `lease_expires_at` and `heartbeat_at` comparisons use UTC database timestamps (`datetime.now(UTC)` / PostgreSQL `NOW()`), while local worker polling and grace-period timers use `time.monotonic()` / `time.perf_counter()` so wall-clock adjustments do not corrupt local timeouts.

### 4. Retry Policy & Dead-Letter Handling

- Failures are classified into explicit categories:
  - **Retryable:** `transient_provider_error`, `provider_rate_limited`, `provider_timeout`, `worker_interrupted`, `database_transient_error`.
  - **Non-retryable:** `validation_error`, `tool_permission_denied`, `provider_auth_error`, `budget_exceeded`, `permanent_failure`.
- Retryable failures with `attempts < max_attempts` transition to `retrying` with `scheduled_at = now + delay`, where `delay = min(base_delay * 2 ** (attempt - 1), max_delay)` plus bounded random jitter.
- Non-retryable failures transition to `failed`; retryable failures that exhaust `max_attempts` transition to `dead_letter` (operators can inspect and manually re-enqueue via `POST /api/v1/jobs/{job_id}/retry`).

### 5. Cancellation Behavior

- `queued`, `scheduled`, and `retrying` jobs transition immediately and atomically to `cancelled`.
- `running` jobs receive `cancel_requested = True` and `cancelled_at = now`. Workers poll `cancel_requested` during heartbeats and cancel the underlying `asyncio.Task`, persisting any partial evaluation progress before transitioning the job to `cancelled`.
- Terminal jobs (`succeeded`, `failed`, `dead_letter`) cannot be retroactively cancelled (`409 Conflict`); repeated cancellation of an already `cancelled` job is idempotent.
- **Limitation:** Cooperative cancellation cancels the local `asyncio.Task` and stops further steps, but cannot guarantee that a remote LLM provider aborts an already-dispatched HTTP request.

### 6. Crash Recovery

- A periodic lease-recovery sweep identifies `running` jobs where `lease_expires_at < now`, atomically fences on `(id, status='running', worker_id, lease_expires_at < now)`, classifies the interruption as `worker_interrupted`, and either transitions to `retrying` (if `attempts < max_attempts`) or `dead_letter`.
- **Limitation:** Because `AgentExecutor` and `run_evaluation_suite` are not step-checkpointed inside an individual LLM call, a crashed agent run re-executes from the start on retry. For evaluation runs, completed cases already committed to `evaluation_results` are preserved on the `EvaluationRun`, while a retried `evaluation_execution` job creates a fresh `EvaluationRun` unless explicitly linked.

### 7. Security Boundaries

- Only statically registered handlers (`agent_execution`, `evaluation_execution`) may execute; dynamic imports and arbitrary code/shell execution are prohibited.
- Job payloads store only identifiers and minimal execution parameters—never API keys or provider credentials.
- Background workers invoke `execute_agent_run` and `run_evaluation_suite`, preserving `ToolGuard` default-deny policies, `max_allowed_total_tokens`, and zero-tool LLM-as-judge isolation.

## Consequences

### Positive

- Durable background execution survives API restarts.
- Safe horizontal scaling of worker processes via `FOR UPDATE SKIP LOCKED`.
- Bounded worker concurrency protects upstream LLM rate limits and DB pools.

### Negative / Migration Triggers

- Polling `execution_jobs` adds modest database read load compared to push-based pub/sub.
- **When to migrate to Redis / dedicated broker:** Sustained throughput exceeding ~500–1,000 jobs/sec, sub-50ms dispatch latency requirements, or cross-region worker fan-out.
