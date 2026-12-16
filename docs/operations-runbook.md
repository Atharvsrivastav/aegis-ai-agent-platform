# AEGIS Operations Runbook

## 1. Checking System Health

| Signal | Endpoint | Meaning |
| --- | --- | --- |
| API Liveness | `GET /health` | API process is alive (does not check DB or workers). |
| API Readiness | `GET /ready` | PostgreSQL `SELECT 1` succeeds. |
| Orchestration Health | `GET /health/orchestration` | PostgreSQL is up AND `>= 1` worker heartbeat is fresh (`stale_after_seconds=45`). |
| Worker Fleet | `GET /api/v1/jobs/workers` | Lists all `worker_heartbeats` rows and `healthy_workers`. |
| Queue Metrics | `GET /api/v1/jobs/metrics` | Queue depth, retries, expired leases, avg queue wait & execution duration. |

## 2. Diagnosing Stuck Jobs or Offline Workers

1. Call `GET /api/v1/jobs/workers?stale_after_seconds=45`. If `healthy_workers == 0`, check worker container logs (`aegis-worker`) and restart the worker service.
2. Call `GET /api/v1/jobs/metrics`. If `expired_leases > 0`, active workers will sweep and recover expired leases on their next recovery interval (`30s` default).
3. If an `EvaluationRun` was started synchronously (`POST /api/v1/evaluations/runs`) and left in `running` after an API crash, finalize it idempotently:
   `POST /api/v1/evaluations/runs/{run_id}/recover?stale_after_seconds=300`

## 3. Handling Dead-Letter Jobs

1. List dead-lettered jobs: `GET /api/v1/jobs/dead-letter`
2. Inspect `last_error_category` and `last_error_message` on `GET /api/v1/jobs/dead-letter/{job_id}`.
3. After resolving the upstream cause (e.g. provider outage), re-enqueue manually:
   `POST /api/v1/jobs/{job_id}/retry`

## 4. Cancelling Running or Queued Jobs

- `POST /api/v1/jobs/{job_id}/cancel`
  - `queued` / `scheduled` / `retrying` jobs transition immediately to `cancelled`.
  - `running` jobs set `cancel_requested=true`; the owning worker cancels the local `asyncio.Task` on its next heartbeat and persists `cancelled` (preserving partial evaluation results).
  - Note: Local cancellation cannot guarantee that a remote LLM provider aborts an already-dispatched HTTP request.

## 5. Graceful Worker Shutdown

Send `SIGTERM` or `SIGINT` to the worker process:
1. Worker stops claiming new jobs.
2. Drains in-flight tasks up to `WORKER_SHUTDOWN_GRACE_SECONDS` (`30s` default).
3. Cancels remaining tasks, transitions interrupted jobs to `retrying` (`worker_interrupted`), marks `worker_heartbeats.status = 'stopped'`, and disposes the SQLAlchemy engine.
