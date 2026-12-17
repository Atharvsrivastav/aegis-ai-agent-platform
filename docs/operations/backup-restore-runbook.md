# AEGIS PostgreSQL Backup & Restore Runbook

## 1. Recovery Objectives & Policy Assumptions

- **RPO Assumption:** Depends on scheduled `pg_dump` frequency (recommended: hourly or daily automated snapshots + WAL archiving if <1h RPO is required).
- **RTO Assumption:** ~10–20 minutes for `pg_restore` + Alembic verification + container restart for small-to-medium databases.
- **Retention Recommendation:** 7 daily, 4 weekly, 3 monthly encrypted backups.
- **Encryption & Off-Site Storage:** `pg_dump` produces unencrypted custom-format archives unless encrypted at rest (e.g., `age`, `gpg`, or KMS-encrypted S3/GCS bucket). **Automatic off-site backup shipping is not built into AEGIS** and must be configured by the operator.

---

## 2. Creating & Verifying a Backup

Set credentials via `.pgpass` or `PGPASSWORD` (never pass passwords on the CLI command line):

```bash
TIMESTAMP=$(date -u +%Y%m%dT%H%M%SZ)
BACKUP_FILE="aegis_${TIMESTAMP}.dump"

# 1. Create custom-format backup
docker compose -f docker-compose.prod.yml exec -T postgres \
  pg_dump -U "${POSTGRES_USER:-aegis}" -d "${POSTGRES_DB:-aegis}" -Fc > "${BACKUP_FILE}"

# 2. Verify archive integrity & list contents
pg_restore --list "${BACKUP_FILE}" > /dev/null
```

---

## 3. Restore Into a Separate Recovery Database (Drill)

Always test restores against a **separate** temporary database before touching production:

```bash
# 1. Create temporary recovery database
docker compose -f docker-compose.prod.yml exec -T postgres \
  createdb -U "${POSTGRES_USER:-aegis}" aegis_restore_drill

# 2. Restore backup into temporary database
docker compose -f docker-compose.prod.yml exec -T postgres \
  pg_restore -U "${POSTGRES_USER:-aegis}" -d aegis_restore_drill --no-owner --no-privileges < "${BACKUP_FILE}"

# 3. Verify Alembic revision & critical table counts
docker compose -f docker-compose.prod.yml exec -T postgres \
  psql -U "${POSTGRES_USER:-aegis}" -d aegis_restore_drill \
  -c "SELECT version_num FROM alembic_version;" \
  -c "SELECT COUNT(*) AS orgs FROM organizations;" \
  -c "SELECT COUNT(*) AS jobs FROM execution_jobs;"

# 4. Drop temporary database after drill
docker compose -f docker-compose.prod.yml exec -T postgres \
  dropdb -U "${POSTGRES_USER:-aegis}" aegis_restore_drill
```

---

## 4. Production Restore & Traffic Return

1. Stop `api` and `worker` containers (`docker compose -f docker-compose.prod.yml stop api worker`) to prevent writes during restore.
2. Restore into a clean target database (`createdb` + `pg_restore --clean --if-exists` or fresh DB swap).
3. Run `alembic upgrade head` and `alembic check` via the one-shot `migrate` service if restoring an older revision.
4. Start `api`, `worker`, and `frontend`.
5. Verify `/health`, `/ready`, and `/health/orchestration` return `200` before returning reverse-proxy traffic.
