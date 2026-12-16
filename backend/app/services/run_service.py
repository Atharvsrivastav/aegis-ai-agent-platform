"""Service operations for executing and querying AgentRuns."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.agent import AgentRun
from app.runtime.executor import AgentExecutor
from app.runtime.schemas import AgentConfiguration
from app.schemas.agent import AgentRunCreateRequest
from app.services.agent_service import get_agent


class AgentRunNotFoundError(Exception):
    """Raised when an AgentRun cannot be found."""


async def execute_agent_run(
    db: Session,
    settings: Settings,
    payload: AgentRunCreateRequest,
) -> AgentRun:
    """Create, execute, and persist an AgentRun with explicit lifecycle transitions."""
    if len(payload.input.prompt) > settings.max_input_chars:
        raise ValueError(
            f"Prompt length exceeds maximum of {settings.max_input_chars} characters."
        )

    agent = get_agent(db, payload.agent_id)
    config = AgentConfiguration.model_validate(agent.configuration)

    run = AgentRun(
        agent_id=agent.id,
        status="pending",
        input=payload.input.model_dump(mode="json"),
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    run.status = "running"
    run.started_at = datetime.now(UTC)
    db.commit()
    db.refresh(run)

    executor = AgentExecutor(settings)
    try:
        result = await executor.execute(
            model_provider=agent.model_provider,
            model_name=agent.model_name,
            system_prompt=agent.system_prompt,
            config=config,
            prompt=payload.input.prompt,
            context=payload.input.context,
        )
    except Exception:
        db.rollback()
        run.status = "failed"
        run.error = {
            "category": "internal_error",
            "message": "Agent execution failed unexpectedly.",
            "retryable": False,
        }
        run.completed_at = datetime.now(UTC)
        db.commit()
        db.refresh(run)
        return run

    run.status = result.status
    run.output = result.output.model_dump(mode="json") if result.output else None
    run.error = result.error.model_dump(mode="json") if result.error else None
    run.token_usage = (
        result.token_usage.model_dump(mode="json") if result.token_usage else None
    )
    run.estimated_cost = result.estimated_cost
    run.completed_at = datetime.now(UTC)

    db.commit()
    db.refresh(run)
    return run


def get_run(db: Session, run_id: uuid.UUID) -> AgentRun:
    """Fetch an AgentRun by ID or raise AgentRunNotFoundError."""
    run = db.get(AgentRun, run_id)
    if run is None:
        raise AgentRunNotFoundError(f"AgentRun '{run_id}' not found.")
    return run


def list_runs_for_agent(
    db: Session,
    agent_id: uuid.UUID,
    *,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[AgentRun], int]:
    """Return a paginated list of AgentRuns for an existing agent."""
    get_agent(db, agent_id)
    total: int = (
        db.scalar(
            select(func.count())
            .select_from(AgentRun)
            .where(AgentRun.agent_id == agent_id)
        )
        or 0
    )
    items = list(
        db.scalars(
            select(AgentRun)
            .where(AgentRun.agent_id == agent_id)
            .order_by(AgentRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total
