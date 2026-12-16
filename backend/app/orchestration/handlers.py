"""Registered durable job handlers reusing existing AEGIS execution services."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.observability import ExecutionTrace
from app.orchestration.models import ExecutionJob
from app.orchestration.retry import classify_runtime_error_category
from app.orchestration.schemas import (
    AgentExecutionJobPayload,
    EvaluationExecutionJobPayload,
)
from app.schemas.agent import AgentRunCreateRequest, AgentRunInput
from app.schemas.evaluation import EvaluationRunCreateRequest
from app.services.agent_service import AgentNotFoundError
from app.services.evaluation_service import DatasetNotFoundError, run_evaluation_suite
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


async def handle_agent_execution(
    db: Session,
    settings: Settings,
    job: ExecutionJob,
) -> HandlerOutcome:
    """Execute an AgentRun through run_service, preserving guardrails and telemetry."""
    try:
        parsed = AgentExecutionJobPayload.model_validate(job.payload)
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
            timeout_override_seconds=parsed.timeout_override_seconds,
            max_total_tokens_override=parsed.max_total_tokens_override,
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
        select(ExecutionTrace).where(ExecutionTrace.run_id == agent_run.id)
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
    """Execute an EvaluationRun through evaluation_service with full isolation."""
    try:
        parsed = EvaluationExecutionJobPayload.model_validate(job.payload)
        eval_run = await run_evaluation_suite(
            db,
            settings,
            EvaluationRunCreateRequest(
                dataset_id=parsed.dataset_id,
                agent_id=parsed.agent_id,
                evaluator_config=parsed.evaluator_config,
            ),
        )
    except (AgentNotFoundError, DatasetNotFoundError) as exc:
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
    if eval_run.status == "timed_out":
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


JOB_HANDLERS: dict[str, JobHandlerFn] = {
    "agent_execution": handle_agent_execution,
    "evaluation_execution": handle_evaluation_execution,
}


def get_registered_handler(job_type: str) -> JobHandlerFn | None:
    """Look up a statically registered job handler by job_type."""
    return JOB_HANDLERS.get(job_type)
