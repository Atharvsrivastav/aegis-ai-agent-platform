"""PostgreSQL-backed atomic API rate limiting service (AEGIS-SEC-02)."""

import hashlib
import logging
import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.rate_limit import ApiRateLimit

logger = logging.getLogger(__name__)


class ApiRateLimitedError(Exception):
    """Raised when an API rate-limit bucket is exhausted."""

    def __init__(self, detail: str, *, retry_after_seconds: int) -> None:
        super().__init__(detail)
        self.retry_after_seconds = max(1, retry_after_seconds)


class RateLimitStorageError(Exception):
    """Raised when rate-limit persistence fails (fail-closed)."""


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _hash_bucket_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _increment_bucket_postgres(
    db: Session,
    *,
    bucket_key: str,
    endpoint_group: str,
    organization_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    now: datetime,
    new_expires_at: datetime,
) -> tuple[int, datetime]:
    """Atomically upsert and increment/reset a rate-limit bucket on PostgreSQL."""
    table = ApiRateLimit.__table__
    stmt = pg_insert(ApiRateLimit).values(
        bucket_key=bucket_key,
        endpoint_group=endpoint_group,
        organization_id=organization_id,
        user_id=user_id,
        attempt_count=1,
        window_started_at=now,
        window_expires_at=new_expires_at,
        updated_at=now,
    )
    expired = table.c.window_expires_at <= now
    upsert_stmt = stmt.on_conflict_do_update(
        index_elements=[table.c.bucket_key],
        set_={
            "attempt_count": case((expired, 1), else_=table.c.attempt_count + 1),
            "window_started_at": case((expired, now), else_=table.c.window_started_at),
            "window_expires_at": case((expired, new_expires_at), else_=table.c.window_expires_at),
            "updated_at": now,
        },
    ).returning(table.c.attempt_count, table.c.window_expires_at)
    row = db.execute(upsert_stmt).one()
    return int(row.attempt_count), _ensure_utc(row.window_expires_at)


def _increment_bucket_generic(
    db: Session,
    *,
    bucket_key: str,
    endpoint_group: str,
    organization_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    now: datetime,
    new_expires_at: datetime,
) -> tuple[int, datetime]:
    """Fallback bucket increment for SQLite unit tests."""
    record = db.scalar(select(ApiRateLimit).where(ApiRateLimit.bucket_key == bucket_key))
    if record is None:
        record = ApiRateLimit(
            bucket_key=bucket_key,
            endpoint_group=endpoint_group,
            organization_id=organization_id,
            user_id=user_id,
            attempt_count=1,
            window_started_at=now,
            window_expires_at=new_expires_at,
            updated_at=now,
        )
        db.add(record)
    elif _ensure_utc(record.window_expires_at) <= now:
        record.attempt_count = 1
        record.window_started_at = now
        record.window_expires_at = new_expires_at
        record.updated_at = now
    else:
        record.attempt_count += 1
        record.updated_at = now
    db.flush()
    return record.attempt_count, _ensure_utc(record.window_expires_at)


def _check_single_bucket(
    db: Session,
    *,
    raw_key: str,
    endpoint_group: str,
    organization_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    max_requests: int,
    window_seconds: int,
    now: datetime,
) -> int | None:
    """Increment bucket in the caller's isolated transaction; return retry_after if exceeded."""
    bucket_key = _hash_bucket_key(raw_key)
    new_expires_at = now + timedelta(seconds=window_seconds)
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        count, expires_at = _increment_bucket_postgres(
            db,
            bucket_key=bucket_key,
            endpoint_group=endpoint_group,
            organization_id=organization_id,
            user_id=user_id,
            now=now,
            new_expires_at=new_expires_at,
        )
    else:
        count, expires_at = _increment_bucket_generic(
            db,
            bucket_key=bucket_key,
            endpoint_group=endpoint_group,
            organization_id=organization_id,
            user_id=user_id,
            now=now,
            new_expires_at=new_expires_at,
        )

    if count > max_requests:
        remaining = math.ceil((expires_at - now).total_seconds())
        return max(1, remaining)
    return None


def _resolve_policy(settings: Settings, endpoint_group: str) -> tuple[int, int]:
    policies: dict[str, tuple[int, int]] = {
        "agent_runs": (
            settings.rate_limit_agent_runs_max,
            settings.rate_limit_agent_runs_window_seconds,
        ),
        "evaluation_runs": (
            settings.rate_limit_evaluation_runs_max,
            settings.rate_limit_evaluation_runs_window_seconds,
        ),
        "jobs": (
            settings.rate_limit_jobs_max,
            settings.rate_limit_jobs_window_seconds,
        ),
        "change_password": (
            settings.rate_limit_change_password_max,
            settings.rate_limit_change_password_window_seconds,
        ),
    }
    if endpoint_group not in policies:
        raise ValueError(f"Unsupported rate-limit endpoint group: {endpoint_group}")
    return policies[endpoint_group]


def enforce_api_rate_limit(
    db: Session,
    settings: Settings,
    *,
    endpoint_group: str,
    organization_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    now: datetime | None = None,
) -> None:
    """Enforce rate limits in an isolated transaction; fail closed on storage errors."""
    if user_id is None and organization_id is None:
        raise RateLimitStorageError("Authenticated identity is required for API rate limiting.")
    if endpoint_group != "change_password" and organization_id is None:
        raise RateLimitStorageError("Organization context is required for tenant rate limiting.")

    max_requests, window_seconds = _resolve_policy(settings, endpoint_group)
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)

    # Use an isolated Session bound to the same Engine so rate-limit commits never
    # prematurely commit unrelated pending changes on the caller's request Session.
    bind = db.get_bind()
    retry_afters: list[int] = []
    try:
        with Session(bind=bind, autoflush=False, autocommit=False, expire_on_commit=False) as rl_db:
            if organization_id is not None:
                org_retry = _check_single_bucket(
                    rl_db,
                    raw_key=f"org:{organization_id}:{endpoint_group}",
                    endpoint_group=endpoint_group,
                    organization_id=organization_id,
                    user_id=None,
                    max_requests=max_requests,
                    window_seconds=window_seconds,
                    now=ref_now,
                )
                if org_retry is not None:
                    retry_afters.append(org_retry)
            if user_id is not None:
                user_scope = (
                    f"org:{organization_id}:user:{user_id}:{endpoint_group}"
                    if organization_id is not None
                    else f"user:{user_id}:{endpoint_group}"
                )
                user_retry = _check_single_bucket(
                    rl_db,
                    raw_key=user_scope,
                    endpoint_group=endpoint_group,
                    organization_id=organization_id,
                    user_id=user_id,
                    max_requests=max_requests,
                    window_seconds=window_seconds,
                    now=ref_now,
                )
                if user_retry is not None:
                    retry_afters.append(user_retry)
            rl_db.commit()
    except Exception as exc:
        logger.warning(
            "rate_limit.storage_error endpoint_group=%s error=%s",
            endpoint_group,
            type(exc).__name__,
        )
        raise RateLimitStorageError("Rate limit enforcement unavailable.") from exc

    if retry_afters:
        raise ApiRateLimitedError(
            f"Rate limit exceeded for '{endpoint_group}'. Try again later.",
            retry_after_seconds=max(retry_afters),
        )
