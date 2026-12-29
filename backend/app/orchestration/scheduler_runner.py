"""Control-plane periodic scheduler entrypoint for AEGIS maintenance & alerting sweeps.

Runs as an independent process (``python -m app.orchestration.scheduler_runner``) using an
explicitly configured control-plane database session so restricted ``aegis_queue`` workers
never require elevated cross-tenant privileges.
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
from datetime import UTC, datetime

from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import create_db_engine, create_session_factory
from app.models.identity import Organization
from app.orchestration.scheduler import (
    enqueue_due_alert_evaluations,
    enqueue_due_retention_cleanup,
    enqueue_due_webhook_deliveries,
)

logger = logging.getLogger("aegis.scheduler")


def verify_scheduler_db_role_least_privilege(engine: Engine, settings: Settings) -> None:
    """Fail closed in staging/production if the scheduler DB role has elevated privileges."""
    if engine.dialect.name != "postgresql":
        return
    if settings.environment not in {"staging", "production"}:
        return
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                "FROM pg_roles WHERE rolname = current_user"
            )
        ).one_or_none()
    if row is None:
        raise RuntimeError("Unable to verify scheduler PostgreSQL role attributes.")
    rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb = row
    forbidden: list[str] = []
    if rolsuper:
        forbidden.append("SUPERUSER")
    if rolbypassrls:
        forbidden.append("BYPASSRLS")
    if rolcreaterole:
        forbidden.append("CREATEROLE")
    if rolcreatedb:
        forbidden.append("CREATEDB")
    if forbidden:
        raise RuntimeError(
            f"Scheduler DB role {rolname!r} has forbidden privilege(s): {', '.join(forbidden)}. "
            "Configure a dedicated least-privilege SCHEDULER_DATABASE_URL."
        )


def run_scheduler_cycle(
    session_factory: sessionmaker[Session],
    *,
    now: datetime | None = None,
    limit: int = 50,
    rate_limit_retention_hours: int = 24,
) -> dict[str, int]:
    """Execute one idempotent control-plane sweep across due rules, deliveries, and orgs."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    counts = {
        "alert_evaluations_enqueued": 0,
        "webhook_deliveries_enqueued": 0,
        "retention_cleanups_enqueued": 0,
    }
    with session_factory() as db:
        counts["alert_evaluations_enqueued"] = enqueue_due_alert_evaluations(
            db, now=current, limit=limit
        )
        counts["webhook_deliveries_enqueued"] = enqueue_due_webhook_deliveries(
            db, now=current, limit=limit
        )
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            counts["retention_cleanups_enqueued"] = int(
                db.execute(
                    text(
                        "SELECT public.aegis_scheduler_enqueue_retention_cleanup(:now, :hours)"
                    ),
                    {"now": current, "hours": rate_limit_retention_hours},
                ).scalar_one()
            )
            db.commit()
        else:
            active_org_ids = (
                db.execute(
                    select(Organization.id).where(
                        Organization.status == "active",
                        Organization.is_legacy.is_(False),
                    )
                )
                .scalars()
                .all()
            )
            for org_id in active_org_ids:
                if enqueue_due_retention_cleanup(
                    db,
                    organization_id=org_id,
                    now=current,
                    rate_limit_retention_hours=rate_limit_retention_hours,
                ):
                    counts["retention_cleanups_enqueued"] += 1
    return counts


class ControlPlaneScheduler:
    """Periodic loop runner with graceful shutdown and isolated per-cycle error handling."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        interval_seconds: float = 30.0,
        limit: int = 50,
        rate_limit_retention_hours: int = 24,
    ) -> None:
        if interval_seconds < 1.0:
            raise ValueError("interval_seconds must be >= 1.0.")
        self._session_factory = session_factory
        self._interval_seconds = interval_seconds
        self._limit = limit
        self._rate_limit_retention_hours = rate_limit_retention_hours
        self._stop_event = threading.Event()

    def request_shutdown(self) -> None:
        """Signal the scheduler loop to exit cleanly after the current cycle."""
        self._stop_event.set()

    def run_forever(self) -> None:
        """Run periodic sweeps until shutdown is requested."""
        logger.info("scheduler.started interval_seconds=%s", self._interval_seconds)
        while not self._stop_event.is_set():
            try:
                counts = run_scheduler_cycle(
                    self._session_factory,
                    limit=self._limit,
                    rate_limit_retention_hours=self._rate_limit_retention_hours,
                )
                logger.info("scheduler.cycle_completed counts=%s", counts)
            except Exception:
                logger.exception("scheduler.cycle_failed")
            self._stop_event.wait(timeout=self._interval_seconds)
        logger.info("scheduler.stopped")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AEGIS control-plane periodic scheduler")
    parser.add_argument("--once", action="store_true", help="Run a single sweep cycle and exit")
    parser.add_argument("--interval", type=float, default=30.0, help="Sweep interval in seconds")
    parser.add_argument("--limit", type=int, default=50, help="Max items enqueued per sweep")
    parser.add_argument(
        "--retention-hours", type=int, default=24, help="Rate-limit retention window in hours"
    )
    args = parser.parse_args(argv)

    settings: Settings = get_settings()
    configure_logging(settings)
    engine = create_db_engine(settings)
    try:
        verify_scheduler_db_role_least_privilege(engine, settings)
    except Exception:
        engine.dispose()
        raise
    session_factory = create_session_factory(engine)
    try:
        if args.once:
            counts = run_scheduler_cycle(
                session_factory,
                limit=args.limit,
                rate_limit_retention_hours=args.retention_hours,
            )
            logger.info("scheduler.once_completed counts=%s", counts)
            return 0

        runner = ControlPlaneScheduler(
            session_factory,
            interval_seconds=args.interval,
            limit=args.limit,
            rate_limit_retention_hours=args.retention_hours,
        )

        def _handle_signal(_signum: int, _frame: object) -> None:
            runner.request_shutdown()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        runner.run_forever()
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
