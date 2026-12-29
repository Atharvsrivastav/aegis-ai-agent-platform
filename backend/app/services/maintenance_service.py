"""Retention and hygiene helpers for expired auth and rate-limit records (AEGIS-SEC-12).

Note: ``purge_expired_auth_and_rate_limit_records`` is exposed as a callable maintenance
function (not yet automatically scheduled in the worker loop) so operators can invoke it
from a controlled job or cron with an explicit database session.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, text
from sqlalchemy.orm import Session

from app.models.console_auth import ConsoleSession, LoginRateLimit
from app.models.rate_limit import ApiRateLimit

logger = logging.getLogger(__name__)


def purge_expired_auth_and_rate_limit_records(
    db: Session,
    *,
    now: datetime | None = None,
    rate_limit_retention_hours: int = 24,
    commit: bool = True,
) -> dict[str, int]:
    """Delete expired console sessions and stale rate-limit windows; never touches audit logs."""
    if rate_limit_retention_hours < 1 or rate_limit_retention_hours > 8760:
        raise ValueError("rate_limit_retention_hours must be between 1 and 8760.")

    current = now or datetime.now(UTC)
    cutoff = current - timedelta(hours=rate_limit_retention_hours)

    try:
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            row = db.execute(
                text(
                    "SELECT console_sessions_deleted, login_rate_limits_deleted, "
                    "api_rate_limits_deleted "
                    "FROM public.aegis_purge_expired_auth_and_rate_limit_records(:now, :hours)"
                ),
                {"now": current, "hours": rate_limit_retention_hours},
            ).one()
            counts = {
                "console_sessions_deleted": int(row[0] or 0),
                "login_rate_limits_deleted": int(row[1] or 0),
                "api_rate_limits_deleted": int(row[2] or 0),
            }
        else:
            sessions_res = cast(
                CursorResult[Any],
                db.execute(delete(ConsoleSession).where(ConsoleSession.expires_at < current)),
            )
            login_res = cast(
                CursorResult[Any],
                db.execute(
                    delete(LoginRateLimit).where(LoginRateLimit.window_started_at < cutoff)
                ),
            )
            api_res = cast(
                CursorResult[Any],
                db.execute(delete(ApiRateLimit).where(ApiRateLimit.window_expires_at < current)),
            )
            counts = {
                "console_sessions_deleted": int(sessions_res.rowcount or 0),
                "login_rate_limits_deleted": int(login_res.rowcount or 0),
                "api_rate_limits_deleted": int(api_res.rowcount or 0),
            }
        if commit:
            db.commit()
    except Exception:
        if commit:
            db.rollback()
        raise

    logger.info("maintenance.purge_completed counts=%s", counts)
    return counts
