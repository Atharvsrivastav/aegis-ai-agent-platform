"""PostgreSQL-backed durable job queue operations with SKIP LOCKED claiming."""

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.identity import Organization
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


def _generate_lease_token() -> str:
    """Generate a 256-bit cryptographically random opaque lease token."""
    return secrets.token_hex(32)


def _hash_lease_token(token: str) -> bytes:
    """Compute SHA-256 digest of a plaintext lease token."""
    return hashlib.sha256(token.encode("utf-8")).digest()


def _verify_lease_token(expected_hash: bytes | None, token: str | None) -> bool:
    """Constant-time verification of a plaintext lease token against its stored SHA-256 hash."""
    if expected_hash is None or not token:
        return False
    return hmac.compare_digest(expected_hash, _hash_lease_token(token))


def get_job_lease_token(job: ExecutionJob) -> str | None:
    """Return the transient in-memory lease token attached to a claimed ExecutionJob."""
    token = getattr(job, "_lease_token", None)
    return str(token) if token is not None else None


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
    use_db_principal: bool = False,
) -> list[ExecutionJob]:
    """Atomically claim eligible jobs with per-org concurrency caps and fair scheduling.

    When ``use_db_principal=True`` on PostgreSQL, identity, organization scopes,
    and opaque lease tokens are enforced inside ``public.aegis_claim_next_jobs(...)``
    using ``session_user`` (ignoring caller-supplied ``worker_id``).
    """
    if limit <= 0:
        return []
    if max_concurrent_jobs_per_org is not None and max_concurrent_jobs_per_org < 1:
        raise ValueError("max_concurrent_jobs_per_org must be >= 1.")

    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"

    if use_db_principal and is_pg:
        rows = db.execute(
            text(
                "SELECT job_id, organization_id, job_type, status, priority, payload, "
                "result_reference, attempts, max_attempts, scheduled_at, started_at, "
                "heartbeat_at, lease_expires_at, worker_id, lease_token, created_at, updated_at "
                "FROM public.aegis_claim_next_jobs(:limit, :lease_secs, :max_per_org, :now)"
            ),
            {
                "limit": limit,
                "lease_secs": lease_duration_seconds,
                "max_per_org": max_concurrent_jobs_per_org,
                "now": ref_now,
            },
        ).all()
        db.commit()
        claimed_jobs: list[ExecutionJob] = []
        for row in rows:
            job = ExecutionJob(
                id=row.job_id,
                organization_id=row.organization_id,
                job_type=row.job_type,
                status=row.status,
                priority=row.priority,
                payload=row.payload,
                result_reference=row.result_reference,
                attempts=row.attempts,
                max_attempts=row.max_attempts,
                scheduled_at=row.scheduled_at,
                started_at=row.started_at,
                heartbeat_at=row.heartbeat_at,
                lease_expires_at=row.lease_expires_at,
                worker_id=row.worker_id,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            job._lease_token = row.lease_token  # type: ignore[attr-defined]
            claimed_jobs.append(job)
        return claimed_jobs

    if max_concurrent_jobs_per_org is None:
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
            .limit(limit)
        )
        if is_pg:
            stmt = stmt.with_for_update(skip_locked=True)
        selected = list(db.scalars(stmt).all())
        if not selected:
            return []
    else:
        # Step 1: Discover distinct organizations with currently claimable jobs (bounded).
        candidate_org_ids = list(
            db.scalars(
                select(ExecutionJob.organization_id)
                .where(
                    ExecutionJob.status.in_(CLAIMABLE_JOB_STATUSES),
                    ExecutionJob.scheduled_at <= ref_now,
                    ExecutionJob.cancel_requested.is_(False),
                )
                .distinct()
                .limit(100)
            ).all()
        )
        if not candidate_org_ids:
            return []

        # Step 2: Lock Organization rows in deterministic UUID order to serialize
        # concurrent capacity checks per organization without deadlocks.
        org_lock_stmt = (
            select(Organization.id)
            .where(Organization.id.in_(candidate_org_ids))
            .order_by(Organization.id.asc())
        )
        if is_pg:
            org_lock_stmt = org_lock_stmt.with_for_update()
        locked_org_ids = list(db.scalars(org_lock_stmt).all())
        if not locked_org_ids:
            db.commit()
            return []

        # Step 3: Under the organization locks, read exact committed running counts.
        running_counts: dict[uuid.UUID, int] = {
            org_id: int(count)
            for org_id, count in db.execute(
                select(ExecutionJob.organization_id, func.count(ExecutionJob.id))
                .where(
                    ExecutionJob.status == "running",
                    ExecutionJob.organization_id.in_(locked_org_ids),
                )
                .group_by(ExecutionJob.organization_id)
            ).all()
        }

        eligible_orgs = [
            oid
            for oid in locked_org_ids
            if running_counts.get(oid, 0) < max_concurrent_jobs_per_org
        ]
        if not eligible_orgs:
            db.commit()
            return []

        # Order organizations by lowest active running count first, then highest queued priority.
        top_priority_by_org: dict[uuid.UUID, int] = {
            org_id: int(max_prio)
            for org_id, max_prio in db.execute(
                select(ExecutionJob.organization_id, func.max(ExecutionJob.priority))
                .where(
                    ExecutionJob.organization_id.in_(eligible_orgs),
                    ExecutionJob.status.in_(CLAIMABLE_JOB_STATUSES),
                    ExecutionJob.scheduled_at <= ref_now,
                    ExecutionJob.cancel_requested.is_(False),
                )
                .group_by(ExecutionJob.organization_id)
            ).all()
        }
        org_order = sorted(
            eligible_orgs,
            key=lambda oid: (running_counts.get(oid, 0), -top_priority_by_org.get(oid, 0)),
        )

        # Step 4: Fair round-robin claiming, locking only the exact jobs selected.
        selected = []
        selected_ids: set[uuid.UUID] = set()
        while len(selected) < limit and org_order:
            next_round: list[uuid.UUID] = []
            for oid in org_order:
                if len(selected) >= limit:
                    break
                current_running = running_counts.get(oid, 0)
                if current_running >= max_concurrent_jobs_per_org:
                    continue
                job_stmt = (
                    select(ExecutionJob)
                    .where(
                        ExecutionJob.organization_id == oid,
                        ExecutionJob.status.in_(CLAIMABLE_JOB_STATUSES),
                        ExecutionJob.scheduled_at <= ref_now,
                        ExecutionJob.cancel_requested.is_(False),
                    )
                    .order_by(
                        ExecutionJob.priority.desc(),
                        ExecutionJob.scheduled_at.asc(),
                        ExecutionJob.created_at.asc(),
                    )
                    .limit(1)
                )
                if selected_ids:
                    job_stmt = job_stmt.where(ExecutionJob.id.notin_(selected_ids))
                if is_pg:
                    job_stmt = job_stmt.with_for_update(skip_locked=True)
                picked = db.scalar(job_stmt)
                if picked is not None:
                    selected.append(picked)
                    selected_ids.add(picked.id)
                    running_counts[oid] = current_running + 1
                    if running_counts[oid] < max_concurrent_jobs_per_org:
                        next_round.append(oid)
            org_order = next_round

        if not selected:
            db.commit()
            return []

    lease_expires = ref_now + timedelta(seconds=lease_duration_seconds)
    issued_tokens: dict[uuid.UUID, str] = {}
    for job in selected:
        validate_job_transition(job.status, "running")
        token = _generate_lease_token()
        issued_tokens[job.id] = token
        job.status = "running"
        job.attempts += 1
        job.worker_id = worker_id
        job.lease_token_hash = _hash_lease_token(token)
        if job.started_at is None:
            job.started_at = ref_now
        job.heartbeat_at = ref_now
        job.lease_expires_at = lease_expires

    db.commit()
    for job in selected:
        db.refresh(job)
        job._lease_token = issued_tokens[job.id]  # type: ignore[attr-defined]
    return selected


def renew_lease(
    db: Session,
    *,
    job_id: uuid.UUID,
    worker_id: str,
    lease_duration_seconds: int,
    lease_token: str | None = None,
    use_db_principal: bool = False,
    now: datetime | None = None,
) -> tuple[bool, bool]:
    """Extend a running job's lease iff worker_id and lease_token still own it.

    Returns (lease_valid, cancel_requested).
    """
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        if not lease_token:
            return False, False
        row = db.execute(
            text(
                "SELECT lease_valid, cancel_requested "
                "FROM public.aegis_renew_lease(:job_id, :lease_token, :lease_secs, :now)"
            ),
            {
                "job_id": job_id,
                "lease_token": lease_token,
                "lease_secs": lease_duration_seconds,
                "now": ref_now,
            },
        ).one()
        db.commit()
        return bool(row.lease_valid), bool(row.cancel_requested)

    job = db.get(ExecutionJob, job_id)
    if (
        job is None
        or job.status != "running"
        or job.worker_id != worker_id
        or job.lease_expires_at is None
        or _ensure_utc(job.lease_expires_at) < ref_now
    ):
        return False, False
    if job.lease_token_hash is not None and not _verify_lease_token(
        job.lease_token_hash, lease_token
    ):
        return False, False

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
    lease_token: str | None = None,
    use_db_principal: bool = False,
    result_reference: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Atomically mark a job succeeded iff worker_id and lease_token still own it."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        if not lease_token:
            return False
        saved = bool(
            db.execute(
                text(
                    "SELECT public.aegis_complete_job("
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
    if (
        job is None
        or job.status != "running"
        or job.worker_id != worker_id
        or job.lease_expires_at is None
        or _ensure_utc(job.lease_expires_at) < ref_now
    ):
        return False
    if job.lease_token_hash is not None and not _verify_lease_token(
        job.lease_token_hash, lease_token
    ):
        return False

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
            lease_token_hash=None,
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
    lease_token: str | None = None,
    use_db_principal: bool = False,
    now: datetime | None = None,
) -> bool:
    """Persist intermediate result_reference (e.g. run ID) with ownership fencing."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        if not lease_token:
            return False
        saved = bool(
            db.execute(
                text(
                    "SELECT public.aegis_update_job_result_reference("
                    ":job_id, :lease_token, CAST(:result_reference AS jsonb), :now)"
                ),
                {
                    "job_id": job_id,
                    "lease_token": lease_token,
                    "result_reference": json.dumps(result_reference),
                    "now": ref_now,
                },
            ).scalar_one()
        )
        db.commit()
        return saved

    if worker_id is None:
        return False
    job = db.get(ExecutionJob, job_id)
    if (
        job is None
        or job.status != "running"
        or job.worker_id != worker_id
        or job.lease_expires_at is None
        or _ensure_utc(job.lease_expires_at) < ref_now
    ):
        return False
    if job.lease_token_hash is not None and not _verify_lease_token(
        job.lease_token_hash, lease_token
    ):
        return False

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
    use_db_principal: bool = False,
    now: datetime | None = None,
) -> WorkerHeartbeat:
    """Insert or update a DurableWorker's liveness heartbeat record."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        resolved_worker = str(
            db.execute(
                text(
                    "SELECT public.aegis_upsert_worker_heartbeat("
                    ":active_jobs, :max_concurrent, :status, :now)"
                ),
                {
                    "active_jobs": active_jobs,
                    "max_concurrent": max_concurrent_jobs,
                    "status": status,
                    "now": ref_now,
                },
            ).scalar_one()
        )
        db.commit()
        return WorkerHeartbeat(
            worker_id=resolved_worker,
            status=status,
            active_jobs=active_jobs,
            max_concurrent_jobs=max_concurrent_jobs,
            started_at=ref_now,
            last_heartbeat_at=ref_now,
            updated_at=ref_now,
        )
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
    use_db_principal: bool = False,
    now: datetime | None = None,
) -> None:
    """Mark a DurableWorker as stopped during graceful shutdown."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        db.execute(
            text("SELECT public.aegis_upsert_worker_heartbeat(0, 1, 'stopped', :now)"),
            {"now": ref_now},
        )
        db.commit()
        return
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
    lease_token: str | None = None,
    use_db_principal: bool = False,
    attempts: int | None = None,
    max_attempts: int | None = None,
    result_reference: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> str | None:
    """Transition a running job to retrying, dead_letter, or failed with ownership fencing."""
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    is_pg = db.bind is not None and db.bind.dialect.name == "postgresql"
    if use_db_principal and is_pg:
        if not lease_token:
            return None
        eff_attempts = attempts if attempts is not None else 1
        eff_max_attempts = max_attempts if max_attempts is not None else 1
        retryable = is_retryable_category(error_category)
        if retryable and eff_attempts < eff_max_attempts:
            delay_seconds = compute_backoff_seconds(
                eff_attempts,
                base_delay=retry_policy.base_delay_seconds,
                max_delay=retry_policy.max_delay_seconds,
                jitter_ratio=retry_policy.jitter_ratio,
            )
            next_status = "retrying"
            scheduled_at = ref_now + timedelta(seconds=delay_seconds)
        elif retryable:
            next_status = "dead_letter"
            scheduled_at = ref_now
        else:
            next_status = "failed"
            scheduled_at = ref_now

        resulting: str | None = db.execute(
            text(
                "SELECT public.aegis_fail_or_retry_job("
                ":job_id, :lease_token, :error_category, :error_message, "
                ":next_status, :scheduled_at, CAST(:result_reference AS jsonb), :now)"
            ),
            {
                "job_id": job_id,
                "lease_token": lease_token,
                "error_category": error_category,
                "error_message": error_message[:2000],
                "next_status": next_status,
                "scheduled_at": scheduled_at,
                "result_reference": json.dumps(result_reference)
                if result_reference is not None
                else None,
                "now": ref_now,
            },
        ).scalar_one()
        db.commit()
        return str(resulting) if resulting is not None else None

    stmt = select(ExecutionJob).where(
        ExecutionJob.id == job_id,
        ExecutionJob.worker_id == worker_id,
        ExecutionJob.status == "running",
    )
    if is_pg:
        stmt = stmt.with_for_update()

    job = db.scalar(stmt)
    if (
        job is None
        or job.lease_expires_at is None
        or _ensure_utc(job.lease_expires_at) < ref_now
    ):
        return None
    if job.lease_token_hash is not None and not _verify_lease_token(
        job.lease_token_hash, lease_token
    ):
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
    job.lease_token_hash = None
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
    job.lease_token_hash = None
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
