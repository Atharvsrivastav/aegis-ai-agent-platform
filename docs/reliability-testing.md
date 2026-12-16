# AEGIS Reliability & Failure-Injection Testing

## Test Suites

1. **Unit & Worker Runtime Tests** (`backend/tests/`):
   - `test_orchestration.py`: Job submission, `idempotency_key` deduplication, payload validation, state transitions, exponential backoff + jitter, retry classification, lease fencing, expired-lease recovery, cooperative cancellation, dead-letter queue, `DurableWorker` end-to-end execution, evaluation resumption, and `AgentRun` idempotent short-circuit.
   - `test_health.py`: `Settings` lease/heartbeat and retry delay bounds validation, `/health`, `/ready`, `/health/orchestration` (API vs. worker liveness separation), and Alembic upgrade/downgrade/check.
2. **PostgreSQL 16 Integration & Concurrency Tests** (`backend/tests/test_postgres_integration.py`):
   - `test_postgres_skip_locked_concurrent_claiming_and_fencing`: 4 concurrent worker threads claiming via `FOR UPDATE SKIP LOCKED` with zero duplicate claims, duplicate `idempotency_key` prevention, lease recovery, and stale-worker fencing.
   - `test_postgres_independent_api_and_worker_processes`: Spawns separate `uvicorn` API and `python -m app.orchestration.worker` OS processes against PostgreSQL 16, verifies `/health/orchestration`, runs both `agent_execution` and `evaluation_execution` jobs end-to-end, and verifies graceful `SIGTERM` worker shutdown marks `worker_heartbeats.status = 'stopped'`.
   - `test_postgres_concurrent_evaluation_recovery_and_budget_integrity`: Runs 4 concurrent recovery threads against a stale `EvaluationRun` on PostgreSQL 16, verifying `uq_eval_result_run_case` prevents duplicate results and `deadline_at` is never extended.
   - `test_evaluations.py` (M5.2): Deterministic-clock tests verifying `60s -> 40s elapsed -> 20s remaining` across resume, expired-deadline non-retryable classification, and judge token-budget exhaustion halting.
   - Executed in GitHub Actions against `postgres:16-alpine` with `AEGIS_REQUIRE_POSTGRES_TESTS=1` (never skipped).

## Synthetic Load Test

```bash
cd backend
uv run --no-sync python scripts/load_test_orchestration.py --jobs 100 --workers 4
```

- **Local SQLite synthetic run (`jobs=100, workers=4`)**: `enqueue: 156.8 jobs/sec (0.638s)`, `claim+complete: 124.6 jobs/sec (1.003s)` (note: SQLite lacks `FOR UPDATE SKIP LOCKED`, whereas PostgreSQL 16 enforces row-level skip-locked claiming).
- Synthetic benchmarks measure DB queue overhead only and do not represent production LLM provider throughput.
