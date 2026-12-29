"""Service operations for AgentDefinition registry."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.agent import AgentDefinition
from app.models.provider import ProviderConnection
from app.runtime.schemas import AgentConfiguration
from app.schemas.agent import AgentCreateRequest, AgentUpdateRequest


class AgentNameConflictError(Exception):
    """Raised when an AgentDefinition with the same name already exists."""


class AgentNotFoundError(Exception):
    """Raised when an AgentDefinition cannot be found."""


def _resolve_agent_connection_status(
    db: Session,
    *,
    organization_id: uuid.UUID,
    provider: str,
    provider_connection_id: uuid.UUID | None,
) -> str:
    if provider_connection_id is None:
        return "validated" if provider == "test" else "unvalidated"
    conn = db.scalar(
        select(ProviderConnection).where(
            ProviderConnection.id == provider_connection_id,
            ProviderConnection.organization_id == organization_id,
        )
    )
    if conn is None:
        raise ValueError("Selected provider connection was not found in this organization.")
    if conn.provider != provider:
        raise ValueError(
            f"Provider connection '{conn.name}' is for '{conn.provider}', not '{provider}'."
        )
    if conn.status == "revoked":
        raise ValueError(f"Provider connection '{conn.name}' has been revoked.")
    if conn.status == "healthy":
        return "validated"
    if conn.status == "error":
        return "invalid"
    return "unvalidated"


def create_agent(
    db: Session,
    payload: AgentCreateRequest,
    *,
    organization_id: uuid.UUID,
) -> AgentDefinition:
    """Persist a new AgentDefinition scoped to an organization."""
    existing = db.scalar(
        select(AgentDefinition).where(
            AgentDefinition.organization_id == organization_id,
            AgentDefinition.name == payload.name,
        )
    )
    if existing is not None:
        raise AgentNameConflictError(f"Agent '{payload.name}' already exists.")

    validation_status = _resolve_agent_connection_status(
        db,
        organization_id=organization_id,
        provider=payload.model_provider,
        provider_connection_id=payload.provider_connection_id,
    )

    agent = AgentDefinition(
        organization_id=organization_id,
        name=payload.name,
        description=payload.description,
        model_provider=payload.model_provider,
        model_name=payload.model_name,
        provider_connection_id=payload.provider_connection_id,
        validation_status=validation_status,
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


def get_agent(
    db: Session,
    agent_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> AgentDefinition:
    """Fetch an organization-scoped AgentDefinition by ID or raise AgentNotFoundError."""
    agent = db.scalar(
        select(AgentDefinition).where(
            AgentDefinition.id == agent_id,
            AgentDefinition.organization_id == organization_id,
        )
    )
    if agent is None:
        raise AgentNotFoundError(f"Agent '{agent_id}' not found.")
    return agent


def list_agents(
    db: Session,
    *,
    organization_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[AgentDefinition], int]:
    """Return a paginated list of AgentDefinitions for an organization."""
    total: int = (
        db.scalar(
            select(func.count())
            .select_from(AgentDefinition)
            .where(AgentDefinition.organization_id == organization_id)
        )
        or 0
    )
    items = list(
        db.scalars(
            select(AgentDefinition)
            .where(AgentDefinition.organization_id == organization_id)
            .order_by(AgentDefinition.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def update_agent(
    db: Session,
    agent_id: uuid.UUID,
    payload: AgentUpdateRequest,
    *,
    organization_id: uuid.UUID,
    environment: str,
) -> AgentDefinition:
    """Update mutable fields of an AgentDefinition with provider/config validation."""
    agent = get_agent(db, agent_id, organization_id=organization_id)
    new_provider = payload.model_provider or agent.model_provider
    if new_provider == "test" and environment in {"staging", "production"}:
        raise ValueError(
            "The 'test' model provider is not permitted in staging or production."
        )

    new_config = (
        payload.configuration
        if payload.configuration is not None
        else AgentConfiguration.model_validate(agent.configuration)
    )
    if new_provider != "test" and new_config.test_behavior is not None:
        raise ValueError(
            "test_behavior is only supported when model_provider is 'test'."
        )

    new_conn_id = (
        payload.provider_connection_id
        if "provider_connection_id" in payload.model_fields_set
        else agent.provider_connection_id
    )
    validation_status = _resolve_agent_connection_status(
        db,
        organization_id=organization_id,
        provider=new_provider,
        provider_connection_id=new_conn_id,
    )

    if "description" in payload.model_fields_set:
        agent.description = payload.description
    if payload.model_provider is not None:
        agent.model_provider = payload.model_provider
    if payload.model_name is not None:
        agent.model_name = payload.model_name
    if "provider_connection_id" in payload.model_fields_set:
        agent.provider_connection_id = payload.provider_connection_id
    agent.validation_status = validation_status
    if payload.system_prompt is not None:
        agent.system_prompt = payload.system_prompt
    if payload.configuration is not None:
        agent.configuration = new_config.model_dump(mode="json")

    db.commit()
    db.refresh(agent)
    return agent
