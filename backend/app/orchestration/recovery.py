"""Expired lease detection and crash recovery for durable ExecutionJobs."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.orchestration.models import ExecutionJob
from app.orchestration.retry import RetryPolicy, compute_backoff_seconds
from app.orchestration.states import validate_job_transition


def recover_expired_leases(
    db: Session,
    *,
    retry_policy: RetryPolicy | None = None,
    now: datetime | None = None,
    limit: int = 50,
    use_db_principal: bool = False,
) -> list[ExecutionJob]:
    """Detect running jobs with expired leases and transition them safely.

    Uses an ownership-fenced conditional UPDATE so a concurrent renewal or
    completion by the owning worker cannot be clobbered.
    """
    policy = retry_policy or RetryPolicy()
    ref_now = now if now is not None else datetime.now(UTC)

    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        rows = db.execute(
            text(
                "SELECT job_id, resulting_status "
                "FROM public.aegis_recover_expired_leases(:limit, :base_delay, :max_delay, :now)"
            ),
            {
                "limit": limit,
                "base_delay": policy.base_delay_seconds,
                "max_delay": policy.max_delay_seconds,
                "now": ref_now,
            },
        ).all()
        db.commit()
        return [
            ExecutionJob(id=row.job_id, status=row.resulting_status)
            for row in rows
        ]

    expired_candidates = list(
        db.scalars(
            select(ExecutionJob)
            .where(
                ExecutionJob.status == "running",
                ExecutionJob.lease_expires_at.is_not(None),
                ExecutionJob.lease_expires_at < ref_now,
            )
            .order_by(ExecutionJob.lease_expires_at.asc())
            .limit(limit)
        ).all()
    )

    recovered: list[ExecutionJob] = []
    for job in expired_candidates:
        old_worker_id = job.worker_id
        if job.cancel_requested:
            target_status = "cancelled"
            scheduled_at = job.scheduled_at
            failed_at = None
            cancelled_at = job.cancelled_at or ref_now
            err_cat = job.last_error_category
            err_msg = job.last_error_message
        elif job.attempts < job.max_attempts:
            validate_job_transition(job.status, "retrying")
            target_status = "retrying"
            delay = compute_backoff_seconds(
                job.attempts,
                base_delay=policy.base_delay_seconds,
                max_delay=policy.max_delay_seconds,
                jitter_ratio=policy.jitter_ratio,
            )
            scheduled_at = ref_now + timedelta(seconds=delay)
            failed_at = None
            cancelled_at = None
            err_cat = "worker_interrupted"
            err_msg = "Worker lease expired before job completion; scheduled for retry."
        else:
            validate_job_transition(job.status, "dead_letter")
            target_status = "dead_letter"
            scheduled_at = job.scheduled_at
            failed_at = ref_now
            cancelled_at = None
            err_cat = "worker_interrupted"
            err_msg = "Worker lease expired and maximum retry attempts exhausted."

        res = db.execute(
            update(ExecutionJob)
            .where(
                ExecutionJob.id == job.id,
                ExecutionJob.status == "running",
                ExecutionJob.worker_id == old_worker_id,
                ExecutionJob.lease_expires_at.is_not(None),
                ExecutionJob.lease_expires_at < ref_now,
            )
            .values(
                status=target_status,
                scheduled_at=scheduled_at,
                failed_at=failed_at,
                cancelled_at=cancelled_at,
                worker_id=None,
                lease_token_hash=None,
                lease_expires_at=None,
                last_error_category=err_cat,
                last_error_message=err_msg,
                updated_at=ref_now,
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()
        if int(getattr(res, "rowcount", 0) or 0) == 1:
            db.refresh(job)
            recovered.append(job)

    return recovered
