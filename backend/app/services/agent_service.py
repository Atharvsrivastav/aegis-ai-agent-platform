"""Service operations for AgentDefinition registry."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.agent import AgentDefinition
from app.schemas.agent import AgentCreateRequest


class AgentNameConflictError(Exception):
    """Raised when an AgentDefinition with the same name already exists."""


class AgentNotFoundError(Exception):
    """Raised when an AgentDefinition cannot be found."""


def create_agent(db: Session, payload: AgentCreateRequest) -> AgentDefinition:
    """Persist a new AgentDefinition."""
    existing = db.scalar(
        select(AgentDefinition).where(AgentDefinition.name == payload.name)
    )
    if existing is not None:
        raise AgentNameConflictError(f"Agent '{payload.name}' already exists.")

    agent = AgentDefinition(
        name=payload.name,
        description=payload.description,
        model_provider=payload.model_provider,
        model_name=payload.model_name,
        system_prompt=payload.system_prompt,
        configuration=payload.configuration.model_dump(mode="json"),
    )
    db.add(agent)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AgentNameConflictError(f"Agent '{payload.name}' already exists.") from exc
    db.refresh(agent)
    return agent


def get_agent(db: Session, agent_id: uuid.UUID) -> AgentDefinition:
    """Fetch an AgentDefinition by ID or raise AgentNotFoundError."""
    agent = db.get(AgentDefinition, agent_id)
    if agent is None:
        raise AgentNotFoundError(f"Agent '{agent_id}' not found.")
    return agent


def list_agents(
    db: Session,
    *,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[AgentDefinition], int]:
    """Return a paginated list of AgentDefinitions and total count."""
    total: int = db.scalar(select(func.count()).select_from(AgentDefinition)) or 0
    items = list(
        db.scalars(
            select(AgentDefinition)
            .order_by(AgentDefinition.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total
