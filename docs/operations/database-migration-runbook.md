# AEGIS Database Migration & Release Runbook

## 1. Safety Principles

- **Single-Runner Migrations:** Application (`api`) and `worker` containers **never** auto-run `alembic upgrade head` at startup. Migrations are executed once per release via the dedicated `migrate` profile.
- **Lock Risks:** Adding `NOT NULL` columns, foreign keys, or unique indexes (`CREATE UNIQUE INDEX`) on large tables acquires `ACCESS EXCLUSIVE` or `SHARE` locks. Schedule high-traffic schema changes during low-traffic windows.
- **Downgrade Caution:** Data-backfill migrations (such as `0012_tenant_resource_isolation`) may not be safely reversible once new multi-tenant rows exist. Prefer restoring from the pre-migration `pg_dump` backup over running `alembic downgrade` in production.

---

## 2. Release & Migration Checklist

1. **Pre-Deployment Checks:**
   - Verify CI (`Backend CI` + `Frontend CI`) passed on the exact release SHA.
   - Confirm `.env` / secrets are present without `NEXT_PUBLIC_` secret exposure.
2. **Pre-Migration Backup:**
   - Take a `pg_dump -Fc` backup and verify `pg_restore --list` succeeds.
3. **Inspect Current & Target Revisions:**
   ```bash
   docker compose -f docker-compose.prod.yml --profile migrate run --rm migrate alembic current
   docker compose -f docker-compose.prod.yml --profile migrate run --rm migrate alembic heads
   ```
4. **Execute Migration:**
   ```bash
   docker compose -f docker-compose.prod.yml --profile migrate run --rm migrate alembic upgrade head
   ```
5. **Verify Schema Consistency:**
   ```bash
   docker compose -f docker-compose.prod.yml --profile migrate run --rm migrate alembic check
   ```
6. **Deploy Updated Services:**
   ```bash
   docker compose -f docker-compose.prod.yml up -d api worker frontend
   ```
7. **Post-Deployment Health & Log Verification:**
   - Confirm `GET /health` (`200`), `GET /ready` (`200`), `GET /health/orchestration` (`200`), and `GET /login` (`200`).
   - Tail JSON logs for `ERROR` or unexpected `5xx` spikes:
     ```bash
     docker compose -f docker-compose.prod.yml logs --tail=100 api worker
     ```

---

## 3. Rollback Decision Process

- **Application-only regression (backward-compatible schema):** Roll back `api`/`worker`/`frontend` images to the previous release tag.
- **Schema/data regression:** Stop `api` and `worker`, restore the pre-migration `pg_dump` backup into a clean DB, redeploy the previous release images, and verify `/ready` and `/health/orchestration`.
