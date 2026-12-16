# AEGIS Deployment Guide

## Architecture Overview

AEGIS runs as separate single-concern processes sharing PostgreSQL 16:

1. **PostgreSQL 16**: Durable system of record (`agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `evaluation_*`, `execution_jobs`, `worker_heartbeats`).
2. **Migrations (One-Shot Pre-Deploy Step)**: `alembic upgrade head`.
3. **API Server**: `uvicorn app.main:app --host 0.0.0.0 --port 8000` (multi-stage non-root `backend/Dockerfile`).
4. **Durable Worker Fleet**: `python -m app.orchestration.worker` (independent container/process).

> **Verification Scope:** Dockerfiles and `docker-compose.yml` are provided and reviewed, while live execution verification was performed via GitHub Actions PostgreSQL 16 CI rather than a live cloud cluster.

## Environment Variables

Copy `.env.example` to `.env` and configure all required values:

- `ENVIRONMENT=production` (or `staging`)
- `DATABASE_URL` — Must NOT use the default local dev URL in staging/production.
- `API_KEY` — Required and non-empty in staging/production. Rotate by updating the secret manager and rolling API pods; terminate TLS at ingress.
- `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` — Optional provider keys (never stored in DB).
- `WORKER_LEASE_DURATION_SECONDS` (default `60`) and `WORKER_HEARTBEAT_INTERVAL_SECONDS` (default `15.0`, must be `<` lease duration).
- `WORKER_MAX_CONCURRENT_JOBS` (default `4`), `WORKER_SHUTDOWN_GRACE_SECONDS` (default `30.0`).

## Step 1: Run Database Migrations

Always run migrations before rolling API or worker replicas:

```bash
cd backend
uv run --no-sync alembic upgrade head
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
