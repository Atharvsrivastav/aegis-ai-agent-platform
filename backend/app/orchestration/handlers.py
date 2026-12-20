"""Registered durable job handlers reusing existing AEGIS execution services."""

import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.agent import AgentDefinition, AgentRun
from app.models.evaluation import EvaluationDataset, EvaluationRun
from app.models.identity import Organization
from app.models.observability import ExecutionTrace
from app.orchestration.models import ExecutionJob
from app.orchestration.queue import get_job_lease_token, update_job_result_reference
from app.orchestration.retry import classify_runtime_error_category
from app.orchestration.schemas import (
    AgentExecutionJobPayload,
    EvaluationExecutionJobPayload,
)
from app.schemas.agent import AgentRunCreateRequest, AgentRunInput
from app.schemas.evaluation import EvaluationRunCreateRequest
from app.services.agent_service import AgentNotFoundError
from app.services.alerting_service import (
    dispatch_webhook_delivery,
    evaluate_rule_and_persist_outbox,
)
from app.services.evaluation_service import (
    DatasetNotFoundError,
    EvaluationRunNotFoundError,
    run_evaluation_suite,
)
from app.services.maintenance_service import purge_expired_auth_and_rate_limit_records
from app.services.run_service import execute_agent_run


@dataclass(frozen=True)
class HandlerOutcome:
    """Normalized outcome returned by a registered job handler."""

    succeeded: bool
    result_reference: dict[str, Any] | None = None
    error_category: str | None = None
    error_message: str | None = None


JobHandlerFn = Callable[
    [Session, Settings, ExecutionJob],
    Coroutine[Any, Any, HandlerOutcome],
]


def _verify_active_organization(db: Session, organization_id: uuid.UUID) -> HandlerOutcome | None:
    """Fail closed if the job's organization is missing, inactive, or legacy."""
    org = db.get(Organization, organization_id)
    if org is None or org.status != "active" or org.is_legacy:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message=f"Organization '{organization_id}' is inactive or unavailable.",
        )
    return None


async def handle_agent_execution(
    db: Session,
    settings: Settings,
    job: ExecutionJob,
) -> HandlerOutcome:
    """Execute an AgentRun through run_service, preserving guardrails and telemetry."""
    org_err = _verify_active_organization(db, job.organization_id)
    if org_err is not None:
        return org_err

    # Idempotent short-circuit: if a previous attempt already completed the AgentRun
    # before crashing prior to complete_job(), reuse the completed run without re-calling LLM.
    if isinstance(job.result_reference, dict) and job.result_reference.get("agent_run_id"):
        try:
            prev_run_id = uuid.UUID(str(job.result_reference["agent_run_id"]))
            prev_run = db.scalar(
                select(AgentRun).where(
                    AgentRun.id == prev_run_id,
                    AgentRun.organization_id == job.organization_id,
                )
            )
            if prev_run is not None and prev_run.status == "completed":
                trace = db.scalar(
                    select(ExecutionTrace).where(
                        ExecutionTrace.run_id == prev_run.id,
                        ExecutionTrace.organization_id == job.organization_id,
                    )
                )
                return HandlerOutcome(
                    succeeded=True,
                    result_reference={
                        "agent_run_id": str(prev_run.id),
                        "trace_id": trace.trace_id if trace is not None else None,
                        "agent_run_status": prev_run.status,
                    },
                )
        except ValueError:
            pass

    def _on_agent_run_created(run_id: uuid.UUID) -> None:
        q_factory = getattr(job, "_queue_session_factory", None)
        lease_token = get_job_lease_token(job)
        if q_factory is not None:
            with q_factory() as q_db:
                update_job_result_reference(
                    q_db,
                    job_id=job.id,
                    worker_id=job.worker_id,
                    lease_token=lease_token,
                    use_db_principal=True,
                    result_reference={"agent_run_id": str(run_id)},
                )
        else:
            update_job_result_reference(
                db,
                job_id=job.id,
                worker_id=job.worker_id,
                lease_token=lease_token,
                result_reference={"agent_run_id": str(run_id)},
            )

    try:
        parsed = AgentExecutionJobPayload.model_validate(job.payload)
        agent_row = db.scalar(
            select(AgentDefinition).where(
                AgentDefinition.id == parsed.agent_id,
                AgentDefinition.organization_id == job.organization_id,
            )
        )
        if agent_row is None:
            return HandlerOutcome(
                succeeded=False,
                error_category="permanent_failure",
                error_message=f"Agent '{parsed.agent_id}' not found for job organization.",
            )
        agent_run = await execute_agent_run(
            db,
            settings,
            AgentRunCreateRequest(
                agent_id=parsed.agent_id,
                input=AgentRunInput(
                    prompt=parsed.prompt,
                    context=parsed.context,
                ),
            ),
            organization_id=job.organization_id,
            timeout_override_seconds=parsed.timeout_override_seconds,
            max_total_tokens_override=parsed.max_total_tokens_override,
            on_run_created=_on_agent_run_created,
        )
    except AgentNotFoundError as exc:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message=str(exc),
        )
    except ValueError as exc:
        return HandlerOutcome(
            succeeded=False,
            error_category="validation_error",
            error_message=str(exc),
        )

    trace = db.scalar(
        select(ExecutionTrace).where(
            ExecutionTrace.run_id == agent_run.id,
            ExecutionTrace.organization_id == job.organization_id,
        )
    )
    result_ref: dict[str, Any] = {
        "agent_run_id": str(agent_run.id),
        "trace_id": trace.trace_id if trace is not None else None,
        "agent_run_status": agent_run.status,
    }
    if agent_run.status == "completed":
        return HandlerOutcome(succeeded=True, result_reference=result_ref)

    err_dict = agent_run.error if isinstance(agent_run.error, dict) else {}
    raw_cat = err_dict.get("category")
    raw_msg = str(err_dict.get("message") or f"AgentRun ended with status '{agent_run.status}'.")
    job_category = classify_runtime_error_category(
        str(raw_cat) if raw_cat is not None else None,
        raw_msg,
    )
    return HandlerOutcome(
        succeeded=False,
        result_reference=result_ref,
        error_category=job_category,
        error_message=raw_msg,
    )


async def handle_evaluation_execution(
    db: Session,
    settings: Settings,
    job: ExecutionJob,
) -> HandlerOutcome:
    """Execute or resume an EvaluationRun through evaluation_service."""
    org_err = _verify_active_organization(db, job.organization_id)
    if org_err is not None:
        return org_err

    existing_eval_run_id: uuid.UUID | None = None
    if isinstance(job.result_reference, dict) and job.result_reference.get(
        "evaluation_run_id"
    ):
        try:
            existing_eval_run_id = uuid.UUID(
                str(job.result_reference["evaluation_run_id"])
            )
        except ValueError:
            return HandlerOutcome(
                succeeded=False,
                error_category="permanent_failure",
                error_message="Invalid evaluation_run_id in job result_reference.",
            )

    def _on_eval_run_created(eval_run_id: uuid.UUID) -> None:
        q_factory = getattr(job, "_queue_session_factory", None)
        lease_token = get_job_lease_token(job)
        if q_factory is not None:
            with q_factory() as q_db:
                update_job_result_reference(
                    q_db,
                    job_id=job.id,
                    worker_id=job.worker_id,
                    lease_token=lease_token,
                    use_db_principal=True,
                    result_reference={"evaluation_run_id": str(eval_run_id)},
                )
        else:
            update_job_result_reference(
                db,
                job_id=job.id,
                worker_id=job.worker_id,
                lease_token=lease_token,
                result_reference={"evaluation_run_id": str(eval_run_id)},
            )

    try:
        parsed = EvaluationExecutionJobPayload.model_validate(job.payload)
        dataset_row = db.scalar(
            select(EvaluationDataset).where(
                EvaluationDataset.id == parsed.dataset_id,
                EvaluationDataset.organization_id == job.organization_id,
            )
        )
        if dataset_row is None:
            return HandlerOutcome(
                succeeded=False,
                error_category="permanent_failure",
                error_message=(
                    f"EvaluationDataset '{parsed.dataset_id}' not found for job organization."
                ),
            )
        agent_row = db.scalar(
            select(AgentDefinition).where(
                AgentDefinition.id == parsed.agent_id,
                AgentDefinition.organization_id == job.organization_id,
            )
        )
        if agent_row is None:
            return HandlerOutcome(
                succeeded=False,
                error_category="permanent_failure",
                error_message=f"Agent '{parsed.agent_id}' not found for job organization.",
            )
        if existing_eval_run_id is not None:
            existing_eval = db.scalar(
                select(EvaluationRun).where(
                    EvaluationRun.id == existing_eval_run_id,
                    EvaluationRun.organization_id == job.organization_id,
                    EvaluationRun.dataset_id == parsed.dataset_id,
                    EvaluationRun.agent_id == parsed.agent_id,
                )
            )
            if existing_eval is None:
                return HandlerOutcome(
                    succeeded=False,
                    error_category="permanent_failure",
                    error_message=(
                        f"EvaluationRun '{existing_eval_run_id}' does not match job "
                        "organization or target resources."
                    ),
                )
        eval_run = await run_evaluation_suite(
            db,
            settings,
            EvaluationRunCreateRequest(
                dataset_id=parsed.dataset_id,
                agent_id=parsed.agent_id,
                evaluator_config=parsed.evaluator_config,
            ),
            organization_id=job.organization_id,
            existing_run_id=existing_eval_run_id,
            on_run_created=_on_eval_run_created,
        )
    except (AgentNotFoundError, DatasetNotFoundError, EvaluationRunNotFoundError) as exc:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message=str(exc),
        )
    except ValueError as exc:
        return HandlerOutcome(
            succeeded=False,
            error_category="validation_error",
            error_message=str(exc),
        )

    result_ref: dict[str, Any] = {
        "evaluation_run_id": str(eval_run.id),
        "evaluation_status": eval_run.status,
        "completed_cases": eval_run.completed_cases,
        "total_cases": eval_run.total_cases,
    }
    if eval_run.status in {"completed", "partial_failure"}:
        return HandlerOutcome(succeeded=True, result_reference=result_ref)

    err_msg = eval_run.error_message or f"EvaluationRun ended with status '{eval_run.status}'."
    deadline_expired = False
    if eval_run.deadline_at is not None:
        dl = (
            eval_run.deadline_at.replace(tzinfo=UTC)
            if eval_run.deadline_at.tzinfo is None
            else eval_run.deadline_at.astimezone(UTC)
        )
        deadline_expired = dl <= datetime.now(UTC)

    if deadline_expired or "suite deadline" in err_msg.lower():
        category = "permanent_failure"
    elif eval_run.status == "timed_out":
        category = "provider_timeout"
    elif "budget" in err_msg.lower():
        category = "budget_exceeded"
    else:
        category = "permanent_failure"

    return HandlerOutcome(
        succeeded=False,
        result_reference=result_ref,
        error_category=category,
        error_message=err_msg,
    )


async def handle_alert_evaluation(
    db: Session,
    _settings: Settings,
    job: ExecutionJob,
) -> HandlerOutcome:
    """Evaluate one tenant-scoped AlertRule and persist event + outbox atomically."""
    org_err = _verify_active_organization(db, job.organization_id)
    if org_err is not None:
        return org_err

    raw_rule_id = job.payload.get("rule_id") if isinstance(job.payload, dict) else None
    if not raw_rule_id:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message="Missing rule_id in alert_evaluation job payload.",
        )
    try:
        rule_id = uuid.UUID(str(raw_rule_id))
    except ValueError:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message="Invalid rule_id UUID in alert_evaluation job payload.",
        )

    summary = evaluate_rule_and_persist_outbox(db, job.organization_id, rule_id)
    return HandlerOutcome(
        succeeded=True,
        result_reference={
            "rule_id": str(summary.rule_id),
            "status": summary.status,
            "reason": summary.reason,
            "event_id": str(summary.event_id) if summary.event_id is not None else None,
            "delivery_id": str(summary.delivery_id) if summary.delivery_id is not None else None,
        },
    )


async def handle_webhook_delivery(
    db: Session,
    settings: Settings,
    job: ExecutionJob,
) -> HandlerOutcome:
    """Dispatch one tenant-scoped WebhookDelivery outbox row with bounded retries."""
    org_err = _verify_active_organization(db, job.organization_id)
    if org_err is not None:
        return org_err

    raw_delivery_id = job.payload.get("delivery_id") if isinstance(job.payload, dict) else None
    if not raw_delivery_id:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message="Missing delivery_id in webhook_delivery job payload.",
        )
    try:
        delivery_id = uuid.UUID(str(raw_delivery_id))
    except ValueError:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message="Invalid delivery_id UUID in webhook_delivery job payload.",
        )

    cur_key = (
        settings.webhook_encryption_key.get_secret_value()
        if settings.webhook_encryption_key is not None
        else None
    )
    prev_key = (
        settings.webhook_encryption_key_previous.get_secret_value()
        if settings.webhook_encryption_key_previous is not None
        else None
    )
    delivery_status = dispatch_webhook_delivery(
        db,
        job.organization_id,
        delivery_id,
        current_key_b64=cur_key,
        current_key_id=settings.webhook_encryption_key_id,
        previous_key_b64=prev_key,
        previous_key_id=settings.webhook_encryption_key_previous_id,
    )
    if delivery_status == "retrying":
        return HandlerOutcome(
            succeeded=False,
            result_reference={"delivery_id": str(delivery_id), "status": delivery_status},
            error_category="provider_timeout",
            error_message="Webhook delivery failed transiently and is scheduled for retry.",
        )
    return HandlerOutcome(
        succeeded=True,
        result_reference={"delivery_id": str(delivery_id), "status": delivery_status},
    )


async def handle_retention_cleanup(
    db: Session,
    _settings: Settings,
    job: ExecutionJob,
) -> HandlerOutcome:
    """Purge expired auth sessions and stale rate-limit windows; never touches audit logs."""
    org_err = _verify_active_organization(db, job.organization_id)
    if org_err is not None:
        return org_err

    hours = 24
    if isinstance(job.payload, dict) and job.payload.get("rate_limit_retention_hours") is not None:
        try:
            hours = int(job.payload["rate_limit_retention_hours"])
        except (TypeError, ValueError):
            return HandlerOutcome(
                succeeded=False,
                error_category="permanent_failure",
                error_message="Invalid rate_limit_retention_hours in payload.",
            )

    try:
        counts = purge_expired_auth_and_rate_limit_records(
            db, rate_limit_retention_hours=hours, commit=True
        )
    except ValueError as exc:
        return HandlerOutcome(
            succeeded=False,
            error_category="permanent_failure",
            error_message=str(exc),
        )
    return HandlerOutcome(succeeded=True, result_reference=counts)


JOB_HANDLERS: dict[str, JobHandlerFn] = {
    "agent_execution": handle_agent_execution,
    "evaluation_execution": handle_evaluation_execution,
    "alert_evaluation": handle_alert_evaluation,
    "webhook_delivery": handle_webhook_delivery,
    "retention_cleanup": handle_retention_cleanup,
}


def get_registered_handler(job_type: str) -> JobHandlerFn | None:
    """Look up a statically registered job handler by job_type."""
    return JOB_HANDLERS.get(job_type)
