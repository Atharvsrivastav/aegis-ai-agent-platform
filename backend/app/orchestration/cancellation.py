"""Cooperative and immediate cancellation logic for durable jobs."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.orchestration.models import ExecutionJob
from app.orchestration.queue import JobConflictError, JobNotFoundError
from app.orchestration.states import validate_job_transition


def request_job_cancellation(
    db: Session,
    job_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
    now: datetime | None = None,
) -> ExecutionJob:
    """Cancel an org-owned queued/scheduled/retrying job or signal a running job."""
    ref_now = now if now is not None else datetime.now(UTC)
    stmt = select(ExecutionJob).where(
        ExecutionJob.id == job_id,
        ExecutionJob.organization_id == organization_id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    job = db.scalar(stmt)
    if job is None:
        raise JobNotFoundError(f"ExecutionJob '{job_id}' not found.")

    if job.status == "cancelled":
        return job

    if job.status in {"succeeded", "failed", "dead_letter"}:
        raise JobConflictError(
            f"Completed/terminal job '{job_id}' with status '{job.status}' "
            "cannot be cancelled."
        )

    if job.status in {"queued", "scheduled", "retrying"}:
        validate_job_transition(job.status, "cancelled")
        job.status = "cancelled"
        job.cancel_requested = True
        job.cancelled_at = ref_now
        job.worker_id = None
        job.lease_expires_at = None
        db.commit()
        db.refresh(job)
        return job

    # Running job: set cooperative cancellation request; worker finalizes to cancelled.
    job.cancel_requested = True
    if job.cancelled_at is None:
        job.cancelled_at = ref_now
    db.commit()
    db.refresh(job)
    return job


def finalize_cancelled_job(
    db: Session,
    *,
    job_id: uuid.UUID,
    worker_id: str,
    result_reference: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Transition a running job to cancelled iff worker_id still owns the lease."""
    ref_now = now if now is not None else datetime.now(UTC)
    res = db.execute(
        update(ExecutionJob)
        .where(
            ExecutionJob.id == job_id,
            ExecutionJob.worker_id == worker_id,
            ExecutionJob.status == "running",
        )
        .values(
            status="cancelled",
            cancel_requested=True,
            cancelled_at=ref_now,
            result_reference=result_reference,
            worker_id=None,
            lease_expires_at=None,
            updated_at=ref_now,
        )
    )
    db.commit()
    return int(getattr(res, "rowcount", 0) or 0) == 1
