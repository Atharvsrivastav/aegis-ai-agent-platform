"""Cooperative and immediate cancellation logic for durable jobs."""

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text, update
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
        job.lease_token_hash = None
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
    lease_token: str | None = None,
    use_db_principal: bool = False,
    result_reference: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Transition a running job to cancelled iff worker_id and lease token still own it."""
    ref_now = now if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        if not lease_token:
            return False
        saved = bool(
            db.execute(
                text(
                    "SELECT public.aegis_finalize_cancelled_job("
                    ":job_id, :lease_token, CAST(:result_reference AS jsonb), :now)"
                ),
                {
                    "job_id": job_id,
                    "lease_token": lease_token,
                    "result_reference": json.dumps(result_reference)
                    if result_reference is not None
                    else None,
                    "now": ref_now,
                },
            ).scalar_one()
        )
        db.commit()
        return saved

    job = db.get(ExecutionJob, job_id)
    if job is None or job.status != "running" or job.worker_id != worker_id:
        return False
    if job.lease_token_hash is not None:
        if not lease_token:
            return False
        expected_hash = hashlib.sha256(lease_token.encode("utf-8")).digest()
        if not hmac.compare_digest(job.lease_token_hash, expected_hash):
            return False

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
            lease_token_hash=None,
            lease_expires_at=None,
            updated_at=ref_now,
        )
    )
    db.commit()
    return int(getattr(res, "rowcount", 0) or 0) == 1
