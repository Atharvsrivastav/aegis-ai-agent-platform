# AEGIS Deployment Guide

## Architecture Overview

AEGIS runs as separate single-concern processes sharing PostgreSQL 16:

1. **PostgreSQL 16**: Durable system of record (`agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `evaluation_*`, `execution_jobs`, `worker_heartbeats`).
2. **Migrations (One-Shot Pre-Deploy Step)**: `alembic upgrade head`.
3. **API Server**: `uvicorn app.main:app --host 0.0.0.0 --port 8000` (multi-stage non-root `backend/Dockerfile`, least-privilege `aegis_api` role).
4. **Durable Worker Fleet**: `python -m app.orchestration.worker` (uses dedicated `WORKER_QUEUE_DATABASE_URL`, `WORKER_EXEC_DATABASE_URL`, and `REAPER_DATABASE_URL`; **no** API DB credentials).
5. **Control-Plane Scheduler**: `python -m app.orchestration.scheduler_runner --interval 30` (uses RPC-only `SCHEDULER_DATABASE_URL`).
6. **Frontend Console**: Next.js 16 BFF (`frontend/Dockerfile`, `127.0.0.1:3000` behind TLS reverse proxy).

> **Verification Scope:** `docker-compose.prod.yml`, identity provisioning, container health checks, and `pg_dump`/`pg_restore` drills are verified in GitHub Actions PostgreSQL 16 CI rather than a live cloud cluster.

## Environment Variables

Copy `.env.example` to `.env` and configure all required values:

- `ENVIRONMENT=production` (or `staging`)
- `DATABASE_URL` — API runtime DB URL (`aegis_api`); must NOT use the default local dev URL in staging/production unless running worker-only mode with all three worker DB URLs set.
- `MIGRATION_DATABASE_URL` — Privileged migration/admin DB URL used only by the one-shot `migrate` step.
- `WORKER_QUEUE_DATABASE_URL`, `WORKER_EXEC_DATABASE_URL`, `REAPER_DATABASE_URL` — **Mandatory** distinct DB URLs for `worker` in `docker-compose.prod.yml` (`${VAR:?}`).
- `SCHEDULER_DATABASE_URL` — **Mandatory** RPC-only DB URL for `scheduler` in `docker-compose.prod.yml`.
- `API_KEY` — Required and non-empty in staging/production. Rotate by updating the secret manager and rolling API pods; terminate TLS at ingress.
- `AEGIS_CONSOLE_ACCESS_SECRET` — Required for Next.js BFF `HttpOnly` operator sessions.
- `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `WEBHOOK_ENCRYPTION_KEY` — Provider & AES-256-GCM webhook secret encryption keys.
- `WORKER_LEASE_DURATION_SECONDS` (default `60`) and `WORKER_HEARTBEAT_INTERVAL_SECONDS` (default `15.0`, must be `<` lease duration).
- `WORKER_MAX_CONCURRENT_JOBS` (default `4`), `WORKER_SHUTDOWN_GRACE_SECONDS` (default `30.0`).

## Step 1: Run Migrations & Provision Least-Privilege Identities

Run migrations with `MIGRATION_DATABASE_URL` and provision all five least-privilege DB identities (`aegis_api`, `aegis_scheduler`, `aegis_reaper_svc`, worker queue, and tenant-scoped worker execution) via the one-shot `migrate` profile (or `python -m app.orchestration.provision`) using env-var passwords (`AEGIS_API_DB_PASSWORD`, `AEGIS_SCHEDULER_DB_PASSWORD`, `AEGIS_REAPER_DB_PASSWORD`, `AEGIS_WORKER_QUEUE_DB_PASSWORD`, `AEGIS_WORKER_EXEC_DB_PASSWORD`). Specify explicit worker organization scopes via `AEGIS_WORKER_ORG_IDS` (comma-separated UUIDs) or `--org-id`; workers are never granted access to all tenants by default.

```bash
docker compose -f docker-compose.prod.yml --profile migrate run --rm migrate
```

## Step 2: Start PostgreSQL, API, and Worker via Docker Compose

```bash
docker compose --profile full up -d --build
```

Or run locally against PostgreSQL:

```bash
# Terminal 1 (API)
cd backend
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000

# Terminal 2 (Worker)
cd backend
uv run python -m app.orchestration.worker
```

## Health & Readiness Probes

- **API Liveness (`GET /health`)**: Returns `200 OK` if the FastAPI process is up.
- **API Readiness (`GET /ready`)**: Returns `200 OK` when PostgreSQL responds to `SELECT 1`, else `503`.
- **Orchestration Health (`GET /health/orchestration`)**: Returns `200 OK` only when PostgreSQL is reachable **and** at least one `DurableWorker` has a fresh heartbeat in `worker_heartbeats`; otherwise returns `503`.
- **Worker Container Healthcheck (`docker-compose.prod.yml`)**: Validates connectivity for all three worker DB URLs (`WORKER_QUEUE_DATABASE_URL`, `WORKER_EXEC_DATABASE_URL`, and `REAPER_DATABASE_URL`).
- **Lease Recovery**: Expired worker leases are recovered via `REAPER_DATABASE_URL` (`aegis_reaper` membership) invoking `public.aegis_recover_expired_leases(...)`.
