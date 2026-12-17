# AEGIS Production Deployment Runbook

## 1. Architecture Overview

AEGIS deploys as a modular monolith with four containerized components on an internal network (`docker-compose.prod.yml`):
- **`postgres`**: PostgreSQL 16 (`postgres:16-alpine`) with persistent volume `aegis_postgres_data` and **no** publicly exposed port.
- **`api`**: FastAPI (`backend/Dockerfile`, non-root user `aegis`, port `8000`).
- **`worker`**: `DurableWorker` (`python -m app.orchestration.worker`, non-root user `aegis`).
- **`frontend`**: Next.js standalone server (`frontend/Dockerfile`, non-root user `nextjs`, port `3000`, bound to `127.0.0.1:3000` for reverse-proxy/TLS termination).

A reverse proxy (Nginx, Caddy, Envoy, or cloud ALB) **must** terminate TLS in front of `frontend` (`:3000`) and pass `X-Forwarded-Proto: https` and `Host` headers when `AEGIS_TRUSTED_PROXY=true` and `AEGIS_COOKIE_SECURE=true`.

---

## 2. Required Environment Variables

Never bake secrets into images or commit `.env`. Supply via secret manager or `.env` with `0600` permissions:
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`
- `API_KEY` (shared BFF-to-backend secret; rotate via dual-window or coordinated restart)
- `AEGIS_CONSOLE_ACCESS_SECRET` (HMAC-SHA256 cookie signing key, 32+ random bytes)
- `AEGIS_APP_ORIGIN` (e.g., `https://console.example.com`)
- `AEGIS_ALLOWED_HOSTS` (e.g., `console.example.com`)
- `AEGIS_TRUSTED_PROXY=true`, `AEGIS_COOKIE_SECURE=true`
- Optional provider keys: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`

---

## 3. Controlled Deployment Sequence

1. **Validate Compose & Environment:**
   ```bash
   docker compose -f docker-compose.prod.yml config
   ```
2. **Build Images:**
   ```bash
   docker compose -f docker-compose.prod.yml build
   ```
3. **Start PostgreSQL & Wait for Healthy:**
   ```bash
   docker compose -f docker-compose.prod.yml up -d postgres
   ```
4. **Run Controlled One-Shot Migrations** (never run migrations concurrently from multiple API/worker replicas):
   ```bash
   docker compose -f docker-compose.prod.yml --profile migrate run --rm migrate
   ```
5. **Bootstrap Initial Owner** (first-time setup only):
   ```bash
   docker compose -f docker-compose.prod.yml run --rm api python -m app.cli.bootstrap \
     --org-name "Acme AI" --org-slug "acme-ai" \
     --email "owner@acme.example" --full-name "Initial Owner"
   ```
6. **Start API, Worker, and Frontend:**
   ```bash
   docker compose -f docker-compose.prod.yml up -d api worker frontend
   ```
7. **Verify Health Probes:**
   - Liveness: `GET /health` -> `200 {"status": "ok"}`
   - DB Readiness: `GET /ready` -> `200 {"status": "ready"}`
   - Fleet Readiness: `GET /health/orchestration` -> `200 {"status": "healthy", "healthy_workers": >= 1}`
   - Frontend: `GET http://127.0.0.1:3000/login` -> `200`

---

## 4. Log Collection

In `ENVIRONMENT=production` (or `staging`), `api` and `worker` emit single-line UTC JSON logs to `stdout`/`stderr` (`app/core/logging.py`) with `request_id`, `worker_id`, `job_id`, `organization_id`, `method`, `route`, `status_code`, `duration_ms`, and automatic secret/credential redaction. Collect via Docker `json-file` driver, Fluent Bit, Vector, or CloudWatch/Datadog agents.
