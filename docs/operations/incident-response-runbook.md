# AEGIS Incident Response Runbook

## 1. Health & Readiness Semantics

| Endpoint | Dependency Checked | Expected Healthy | Outage Behavior |
| :--- | :--- | :--- | :--- |
| `GET /health` | Process liveness only (no DB/external calls) | `200 {"status": "ok"}` | Remains `200` during DB outage so orchestrators do not needlessly restart healthy API processes |
| `GET /ready` | PostgreSQL `SELECT 1` | `200 {"status": "ready"}` | Returns `503 {"status": "not_ready"}` during DB outage; reverse proxy/LB should stop routing traffic |
| `GET /health/orchestration` | PostgreSQL + `worker_heartbeats` (`<= 45s` stale threshold) | `200 {"status": "healthy"}` | Returns `503 {"status": "degraded"}` if no worker heartbeat is fresh, or `503 {"status": "unhealthy"}` if DB is down |

---

## 2. Common Incidents & Triage

### A. Database Unavailable (`/ready` -> `503`)
1. Check `postgres` container health and logs (`docker compose -f docker-compose.prod.yml logs --tail=100 postgres`).
2. Verify disk space on `aegis_postgres_data` volume.
3. Verify `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` against PostgreSQL `max_connections`.

### B. Worker Fleet Degraded (`/health/orchestration` -> `503`, `healthy_workers == 0`)
1. Inspect `worker` container status and JSON logs (`docker compose -f docker-compose.prod.yml logs --tail=100 worker`).
2. Restart worker (`docker compose -f docker-compose.prod.yml restart worker`); `DurableWorker` automatically runs `recover_expired_leases` on startup to recover interrupted jobs without duplicating `EvaluationResult`s.

### C. Suspected Secret Exposure or Brute-Force Spike
1. Rotate compromised `API_KEY` or `AEGIS_CONSOLE_ACCESS_SECRET` (rotating `AEGIS_CONSOLE_ACCESS_SECRET` invalidates all existing browser session cookies immediately).
2. Inspect `console_sessions` / `login_rate_limits` and `request_id` logs (secrets are automatically scrubbed by `app/core/logging.py`).
