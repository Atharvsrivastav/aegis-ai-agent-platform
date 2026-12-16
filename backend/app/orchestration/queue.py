"""PostgreSQL-backed durable job queue operations with SKIP LOCKED claiming."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.orchestration.models import ExecutionJob, WorkerHeartbeat
from app.orchestration.retry import RetryPolicy, compute_backoff_seconds, is_retryable_category
from app.orchestration.schemas import JobMetricsResponse, JobSubmitRequest
from app.orchestration.states import CLAIMABLE_JOB_STATUSES, validate_job_transition


class JobNotFoundError(Exception):
    """Raised when an ExecutionJob cannot be found."""


class JobConflictError(Exception):
    """Raised when an ExecutionJob state transition is invalid."""


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def enqueue_job(
    db: Session,
    payload: JobSubmitRequest,
    *,
    organization_id: uuid.UUID,
    validate_resources: bool = True,
    now: datetime | None = None,
) -> tuple[ExecutionJob, bool]:
    """Enqueue a new durable ExecutionJob, scoped and deduplicated per organization."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)

    if validate_resources:
        from app.models.agent import AgentDefinition
        from app.models.evaluation import EvaluationDataset
        from app.orchestration.schemas import (
            AgentExecutionJobPayload,
            EvaluationExecutionJobPayload,
        )

        if payload.job_type == "agent_execution":
            parsed_agent = AgentExecutionJobPayload.model_validate(payload.payload)
            if (
                db.scalar(
                    select(AgentDefinition.id).where(
                        AgentDefinition.id == parsed_agent.agent_id,
                        AgentDefinition.organization_id == organization_id,
                    )
                )
                is None
            ):
                raise JobNotFoundError(f"Agent '{parsed_agent.agent_id}' not found.")
        elif payload.job_type == "evaluation_execution":
            parsed_eval = EvaluationExecutionJobPayload.model_validate(payload.payload)
            if (
                db.scalar(
                    select(AgentDefinition.id).where(
                        AgentDefinition.id == parsed_eval.agent_id,
                        AgentDefinition.organization_id == organization_id,
                    )
                )
                is None
            ):
                raise JobNotFoundError(f"Agent '{parsed_eval.agent_id}' not found.")
            if (
                db.scalar(
                    select(EvaluationDataset.id).where(
                        EvaluationDataset.id == parsed_eval.dataset_id,
                        EvaluationDataset.organization_id == organization_id,
                    )
                )
                is None
            ):
                raise JobNotFoundError(
                    f"EvaluationDataset '{parsed_eval.dataset_id}' not found."
                )

    if payload.idempotency_key is not None:
        existing = db.scalar(
            select(ExecutionJob).where(
                ExecutionJob.organization_id == organization_id,
                ExecutionJob.idempotency_key == payload.idempotency_key,
            )
        )
        if existing is not None:
            return existing, False

    if payload.scheduled_at is not None:
        scheduled_at = _ensure_utc(payload.scheduled_at)
        initial_status = "scheduled" if scheduled_at > ref_now else "queued"
    else:
        scheduled_at = ref_now
        initial_status = "queued"

    job = ExecutionJob(
        organization_id=organization_id,
        job_type=payload.job_type,
        status=initial_status,
        priority=payload.priority,
        payload=dict(payload.payload),
        attempts=0,
        max_attempts=payload.max_attempts,
        scheduled_at=scheduled_at,
        idempotency_key=payload.idempotency_key,
    )
    db.add(job)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if payload.idempotency_key is not None:
            existing = db.scalar(
                select(ExecutionJob).where(
                    ExecutionJob.organization_id == organization_id,
                    ExecutionJob.idempotency_key == payload.idempotency_key,
                )
            )
            if existing is not None:
                return existing, False
        raise
    db.refresh(job)
    return job, True


def claim_next_jobs(
    db: Session,
    *,
    worker_id: str,
    limit: int = 1,
    lease_duration_seconds: int = 60,
    max_concurrent_jobs_per_org: int | None = None,
    now: datetime | None = None,
) -> list[ExecutionJob]:
    """Atomically claim eligible jobs with per-org concurrency caps and fair scheduling."""
    if limit <= 0:
        return []
    if max_concurrent_jobs_per_org is not None and max_concurrent_jobs_per_org < 1:
        raise ValueError("max_concurrent_jobs_per_org must be >= 1.")

    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)

    running_counts: dict[uuid.UUID, int] = {
        org_id: int(count)
        for org_id, count in db.execute(
            select(ExecutionJob.organization_id, func.count(ExecutionJob.id))
            .where(ExecutionJob.status == "running")
            .group_by(ExecutionJob.organization_id)
        ).all()
    }
    saturated_orgs = (
        [
            org_id
            for org_id, count in running_counts.items()
            if count >= max_concurrent_jobs_per_org
        ]
        if max_concurrent_jobs_per_org is not None
        else []
    )

    fetch_limit = (
        limit if max_concurrent_jobs_per_org is None else min(max(limit * 4, 16), 100)
    )
    stmt = (
        select(ExecutionJob)
        .where(
            ExecutionJob.status.in_(CLAIMABLE_JOB_STATUSES),
            ExecutionJob.scheduled_at <= ref_now,
            ExecutionJob.cancel_requested.is_(False),
        )
        .order_by(
            ExecutionJob.priority.desc(),
            ExecutionJob.scheduled_at.asc(),
            ExecutionJob.created_at.asc(),
        )
        .limit(fetch_limit)
    )
    if saturated_orgs:
        stmt = stmt.where(ExecutionJob.organization_id.notin_(saturated_orgs))
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    candidates = list(db.scalars(stmt).all())
    if not candidates:
        return []

    # Group candidates by organization, preserving priority/schedule order within each org
    by_org: dict[uuid.UUID, list[ExecutionJob]] = {}
    for job in candidates:
        by_org.setdefault(job.organization_id, []).append(job)

    # Order orgs by lowest active running count first for fairness, breaking ties by queue order
    org_order = sorted(by_org.keys(), key=lambda oid: running_counts.get(oid, 0))

    selected: list[ExecutionJob] = []
    while len(selected) < limit and org_order:
        next_round: list[uuid.UUID] = []
        for oid in org_order:
            if len(selected) >= limit:
                break
            current_running = running_counts.get(oid, 0)
            if max_concurrent_jobs_per_org is not None and (
                current_running >= max_concurrent_jobs_per_org
            ):
                continue
            org_queue = by_org[oid]
            if org_queue:
                selected.append(org_queue.pop(0))
                running_counts[oid] = current_running + 1
            if org_queue and (
                max_concurrent_jobs_per_org is None
                or running_counts[oid] < max_concurrent_jobs_per_org
            ):
                next_round.append(oid)
        org_order = next_round

    if not selected:
        db.commit()
        return []

    lease_expires = ref_now + timedelta(seconds=lease_duration_seconds)
    for job in selected:
        validate_job_transition(job.status, "running")
        job.status = "running"
        job.attempts += 1
        job.worker_id = worker_id
        if job.started_at is None:
            job.started_at = ref_now
        job.heartbeat_at = ref_now
        job.lease_expires_at = lease_expires

    db.commit()
    for job in selected:
        db.refresh(job)
    return selected


def renew_lease(
    db: Session,
    *,
    job_id: uuid.UUID,
    worker_id: str,
    lease_duration_seconds: int,
    now: datetime | None = None,
) -> tuple[bool, bool]:
    """Extend a running job's lease iff worker_id still owns it.

    Returns (lease_valid, cancel_requested).
    """
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    new_expiry = ref_now + timedelta(seconds=lease_duration_seconds)
    res = db.execute(
        update(ExecutionJob)
        .where(
            ExecutionJob.id == job_id,
            ExecutionJob.worker_id == worker_id,
            ExecutionJob.status == "running",
        )
        .values(
            heartbeat_at=ref_now,
            lease_expires_at=new_expiry,
            updated_at=ref_now,
        )
    )
    db.commit()
    if int(getattr(res, "rowcount", 0) or 0) == 0:
        return False, False

    cancel_req = db.scalar(
        select(ExecutionJob.cancel_requested).where(ExecutionJob.id == job_id)
    )
    return True, bool(cancel_req)


def complete_job(
    db: Session,
    *,
    job_id: uuid.UUID,
    worker_id: str,
    result_reference: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Atomically mark a job succeeded iff worker_id still owns the active lease."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    res = db.execute(
        update(ExecutionJob)
        .where(
            ExecutionJob.id == job_id,
            ExecutionJob.worker_id == worker_id,
            ExecutionJob.status == "running",
        )
        .values(
            status="succeeded",
            result_reference=result_reference,
            completed_at=ref_now,
            lease_expires_at=None,
            updated_at=ref_now,
        )
    )
    db.commit()
    return int(getattr(res, "rowcount", 0) or 0) == 1


def update_job_result_reference(
    db: Session,
    *,
    job_id: uuid.UUID,
    worker_id: str | None,
    result_reference: dict[str, Any],
    now: datetime | None = None,
) -> bool:
    """Persist intermediate result_reference (e.g. run ID) with ownership fencing."""
    if worker_id is None:
        return False
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    res = db.execute(
        update(ExecutionJob)
        .where(
            ExecutionJob.id == job_id,
            ExecutionJob.worker_id == worker_id,
            ExecutionJob.status == "running",
        )
        .values(
            result_reference=result_reference,
            updated_at=ref_now,
        )
    )
    db.commit()
    return int(getattr(res, "rowcount", 0) or 0) == 1


def upsert_worker_heartbeat(
    db: Session,
    *,
    worker_id: str,
    active_jobs: int,
    max_concurrent_jobs: int,
    status: str = "running",
    now: datetime | None = None,
) -> WorkerHeartbeat:
    """Insert or update a DurableWorker's liveness heartbeat record."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    hb = db.get(WorkerHeartbeat, worker_id)
    if hb is None:
        hb = WorkerHeartbeat(
            worker_id=worker_id,
            status=status,
            active_jobs=active_jobs,
            max_concurrent_jobs=max_concurrent_jobs,
            started_at=ref_now,
            last_heartbeat_at=ref_now,
            updated_at=ref_now,
        )
        db.add(hb)
    else:
        hb.status = status
        hb.active_jobs = active_jobs
        hb.max_concurrent_jobs = max_concurrent_jobs
        hb.last_heartbeat_at = ref_now
        hb.updated_at = ref_now
    db.commit()
    db.refresh(hb)
    return hb


def mark_worker_stopped(
    db: Session,
    *,
    worker_id: str,
    now: datetime | None = None,
) -> None:
    """Mark a DurableWorker as stopped during graceful shutdown."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    db.execute(
        update(WorkerHeartbeat)
        .where(WorkerHeartbeat.worker_id == worker_id)
        .values(
            status="stopped",
            active_jobs=0,
            last_heartbeat_at=ref_now,
            updated_at=ref_now,
        )
    )
    db.commit()


def list_worker_heartbeats(
    db: Session,
    *,
    stale_after_seconds: int = 45,
    now: datetime | None = None,
) -> tuple[list[WorkerHeartbeat], int]:
    """Return all recorded worker heartbeats and count of currently healthy workers."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    cutoff = ref_now - timedelta(seconds=stale_after_seconds)
    rows = list(
        db.scalars(
            select(WorkerHeartbeat).order_by(WorkerHeartbeat.last_heartbeat_at.desc())
        ).all()
    )
    healthy = sum(
        1
        for row in rows
        if row.status == "running" and _ensure_utc(row.last_heartbeat_at) >= cutoff
    )
    return rows, healthy


def fail_or_retry_job(
    db: Session,
    *,
    job_id: uuid.UUID,
    worker_id: str,
    error_category: str,
    error_message: str,
    retry_policy: RetryPolicy,
    result_reference: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> str | None:
    """Transition a running job to retrying, dead_letter, or failed with ownership fencing."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    stmt = select(ExecutionJob).where(
        ExecutionJob.id == job_id,
        ExecutionJob.worker_id == worker_id,
        ExecutionJob.status == "running",
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    job = db.scalar(stmt)
    if job is None:
        return None

    retryable = is_retryable_category(error_category)
    if retryable and job.attempts < job.max_attempts:
        delay_seconds = compute_backoff_seconds(
            job.attempts,
            base_delay=retry_policy.base_delay_seconds,
            max_delay=retry_policy.max_delay_seconds,
            jitter_ratio=retry_policy.jitter_ratio,
        )
        validate_job_transition(job.status, "retrying")
        job.status = "retrying"
        job.scheduled_at = ref_now + timedelta(seconds=delay_seconds)
    elif retryable:
        validate_job_transition(job.status, "dead_letter")
        job.status = "dead_letter"
        job.failed_at = ref_now
    else:
        validate_job_transition(job.status, "failed")
        job.status = "failed"
        job.failed_at = ref_now

    job.last_error_category = error_category
    job.last_error_message = error_message[:2000]
    if result_reference is not None:
        job.result_reference = result_reference
    job.worker_id = None
    job.lease_expires_at = None
    db.commit()
    return job.status


def get_job(
    db: Session,
    job_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> ExecutionJob:
    """Fetch an organization-scoped ExecutionJob by ID or raise JobNotFoundError."""
    job = db.scalar(
        select(ExecutionJob).where(
            ExecutionJob.id == job_id,
            ExecutionJob.organization_id == organization_id,
        )
    )
    if job is None:
        raise JobNotFoundError(f"ExecutionJob '{job_id}' not found.")
    return job


def list_jobs(
    db: Session,
    *,
    organization_id: uuid.UUID,
    status: str | None = None,
    job_type: str | None = None,
    worker_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[ExecutionJob], int]:
    """List organization-scoped ExecutionJobs with optional filters and pagination."""
    stmt = select(ExecutionJob).where(ExecutionJob.organization_id == organization_id)
    count_stmt = (
        select(func.count())
        .select_from(ExecutionJob)
        .where(ExecutionJob.organization_id == organization_id)
    )

    if status is not None:
        stmt = stmt.where(ExecutionJob.status == status)
        count_stmt = count_stmt.where(ExecutionJob.status == status)
    if job_type is not None:
        stmt = stmt.where(ExecutionJob.job_type == job_type)
        count_stmt = count_stmt.where(ExecutionJob.job_type == job_type)
    if worker_id is not None:
        stmt = stmt.where(ExecutionJob.worker_id == worker_id)
        count_stmt = count_stmt.where(ExecutionJob.worker_id == worker_id)

    total = int(db.scalar(count_stmt) or 0)
    items = list(
        db.scalars(
            stmt.order_by(ExecutionJob.created_at.desc()).offset(offset).limit(limit)
        ).all()
    )
    return items, total


def retry_job(
    db: Session,
    job_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
    now: datetime | None = None,
) -> ExecutionJob:
    """Manually re-enqueue an organization-owned failed or dead_letter ExecutionJob."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    stmt = select(ExecutionJob).where(
        ExecutionJob.id == job_id,
        ExecutionJob.organization_id == organization_id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    job = db.scalar(stmt)
    if job is None:
        raise JobNotFoundError(f"ExecutionJob '{job_id}' not found.")

    if job.status not in {"failed", "dead_letter"}:
        raise JobConflictError(
            f"Only 'failed' or 'dead_letter' jobs can be retried (status='{job.status}')."
        )

    validate_job_transition(job.status, "queued")
    job.status = "queued"
    job.attempts = 0
    job.scheduled_at = ref_now
    job.cancel_requested = False
    job.cancelled_at = None
    job.failed_at = None
    job.completed_at = None
    job.worker_id = None
    job.lease_expires_at = None
    db.commit()
    db.refresh(job)
    return job


def get_job_metrics(
    db: Session,
    *,
    organization_id: uuid.UUID,
    now: datetime | None = None,
) -> JobMetricsResponse:
    """Compute organization-scoped job queue metrics from persisted ExecutionJob rows."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    rows = db.execute(
        select(ExecutionJob.status, func.count(ExecutionJob.id))
        .where(ExecutionJob.organization_id == organization_id)
        .group_by(ExecutionJob.status)
    ).all()
    counts: dict[str, int] = {str(status_val): int(cnt) for status_val, cnt in rows}

    total_retries = int(
        db.scalar(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (ExecutionJob.attempts > 1, ExecutionJob.attempts - 1),
                            else_=0,
                        )
                    ),
                    0,
                )
            ).where(ExecutionJob.organization_id == organization_id)
        )
        or 0
    )
    active_workers = int(
        db.scalar(
            select(func.count(func.distinct(ExecutionJob.worker_id))).where(
                ExecutionJob.organization_id == organization_id,
                ExecutionJob.status == "running",
                ExecutionJob.worker_id.is_not(None),
            )
        )
        or 0
    )
    expired_leases = int(
        db.scalar(
            select(func.count(ExecutionJob.id)).where(
                ExecutionJob.organization_id == organization_id,
                ExecutionJob.status == "running",
                ExecutionJob.lease_expires_at.is_not(None),
                ExecutionJob.lease_expires_at < ref_now,
            )
        )
        or 0
    )

    timing_rows = db.execute(
        select(
            ExecutionJob.created_at,
            ExecutionJob.started_at,
            ExecutionJob.completed_at,
        )
        .where(
            ExecutionJob.organization_id == organization_id,
            ExecutionJob.started_at.is_not(None),
        )
        .order_by(ExecutionJob.started_at.desc())
        .limit(1000)
    ).all()
    wait_samples: list[float] = []
    exec_samples: list[float] = []
    for created_at, started_at, completed_at in timing_rows:
        if created_at is not None and started_at is not None:
            c_dt = _ensure_utc(created_at)
            s_dt = _ensure_utc(started_at)
            wait_samples.append(max(0.0, (s_dt - c_dt).total_seconds() * 1000.0))
        if started_at is not None and completed_at is not None:
            s_dt = _ensure_utc(started_at)
            e_dt = _ensure_utc(completed_at)
            exec_samples.append(max(0.0, (e_dt - s_dt).total_seconds() * 1000.0))

    avg_wait = (
        round(sum(wait_samples) / len(wait_samples), 2) if wait_samples else None
    )
    avg_exec = (
        round(sum(exec_samples) / len(exec_samples), 2) if exec_samples else None
    )

    queued = counts.get("queued", 0)
    scheduled = counts.get("scheduled", 0)
    retrying = counts.get("retrying", 0)

    return JobMetricsResponse(
        total_jobs=sum(counts.values()),
        queued=queued,
        scheduled=scheduled,
        running=counts.get("running", 0),
        retrying=retrying,
        succeeded=counts.get("succeeded", 0),
        failed=counts.get("failed", 0),
        cancelled=counts.get("cancelled", 0),
        dead_letter=counts.get("dead_letter", 0),
        queue_depth=queued + scheduled + retrying,
        total_retries=total_retries,
        active_workers=active_workers,
        expired_leases=expired_leases,
        avg_queue_wait_ms=avg_wait,
        avg_execution_duration_ms=avg_exec,
    )
