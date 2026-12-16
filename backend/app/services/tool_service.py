"""Service operations for ToolPolicy management and ToolAuditLog queries."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.tool import ToolAuditLog, ToolPolicy
from app.schemas.tool import ToolPolicyUpsertRequest
from app.services.agent_service import get_agent
from app.tools.registry import DEFAULT_TOOL_REGISTRY


class ToolNotFoundError(Exception):
    """Raised when a tool name is not registered in ToolRegistry."""


class ToolPolicyNotFoundError(Exception):
    """Raised when a ToolPolicy does not exist for an agent and tool."""


def upsert_tool_policy(
    db: Session,
    agent_id: uuid.UUID,
    tool_name: str,
    payload: ToolPolicyUpsertRequest,
    *,
    organization_id: uuid.UUID,
) -> ToolPolicy:
    """Create or update a ToolPolicy for an org-owned agent and registered tool."""
    get_agent(db, agent_id, organization_id=organization_id)
    if not DEFAULT_TOOL_REGISTRY.has_tool(tool_name):
        raise ToolNotFoundError(f"Tool '{tool_name}' is not registered.")

    policy = db.scalar(
        select(ToolPolicy).where(
            ToolPolicy.organization_id == organization_id,
            ToolPolicy.agent_id == agent_id,
            ToolPolicy.tool_name == tool_name,
        )
    )
    if policy is None:
        policy = ToolPolicy(
            organization_id=organization_id,
            agent_id=agent_id,
            tool_name=tool_name,
            effect=payload.effect,
            is_active=payload.is_active,
            max_calls_per_run=payload.max_calls_per_run,
            argument_constraints=payload.argument_constraints.model_dump(mode="json"),
        )
        db.add(policy)
    else:
        policy.effect = payload.effect
        policy.is_active = payload.is_active
        policy.max_calls_per_run = payload.max_calls_per_run
        policy.argument_constraints = payload.argument_constraints.model_dump(
            mode="json"
        )

    db.commit()
    db.refresh(policy)
    return policy


def list_agent_tool_policies(
    db: Session,
    agent_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> list[ToolPolicy]:
    """List all ToolPolicies configured for an org-owned agent."""
    get_agent(db, agent_id, organization_id=organization_id)
    return list(
        db.scalars(
            select(ToolPolicy)
            .where(
                ToolPolicy.organization_id == organization_id,
                ToolPolicy.agent_id == agent_id,
            )
            .order_by(ToolPolicy.tool_name.asc())
        ).all()
    )


def delete_tool_policy(
    db: Session,
    agent_id: uuid.UUID,
    tool_name: str,
    *,
    organization_id: uuid.UUID,
) -> None:
    """Delete a ToolPolicy (reverting the agent+tool pair to default-deny)."""
    get_agent(db, agent_id, organization_id=organization_id)
    policy = db.scalar(
        select(ToolPolicy).where(
            ToolPolicy.organization_id == organization_id,
            ToolPolicy.agent_id == agent_id,
            ToolPolicy.tool_name == tool_name,
        )
    )
    if policy is None:
        raise ToolPolicyNotFoundError(
            f"No ToolPolicy found for agent '{agent_id}' and tool '{tool_name}'."
        )
    db.delete(policy)
    db.commit()


def _apply_audit_filters(
    stmt: Any,
    *,
    organization_id: uuid.UUID,
    agent_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    tool_name: str | None = None,
    decision: str | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> Any:
    stmt = stmt.where(ToolAuditLog.organization_id == organization_id)
    if agent_id is not None:
        stmt = stmt.where(ToolAuditLog.agent_id == agent_id)
    if run_id is not None:
        stmt = stmt.where(ToolAuditLog.run_id == run_id)
    if tool_name is not None:
        stmt = stmt.where(ToolAuditLog.tool_name == tool_name)
    if decision is not None:
        stmt = stmt.where(ToolAuditLog.decision == decision)
    if start_date is not None:
        stmt = stmt.where(ToolAuditLog.created_at >= start_date)
    if end_date is not None:
        stmt = stmt.where(ToolAuditLog.created_at <= end_date)
    return stmt


def list_tool_audit_logs(
    db: Session,
    *,
    organization_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
    agent_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    tool_name: str | None = None,
    decision: str | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> tuple[list[ToolAuditLog], int]:
    """Return paginated ToolAuditLog entries scoped to an organization."""
    count_stmt = _apply_audit_filters(
        select(func.count()).select_from(ToolAuditLog),
        organization_id=organization_id,
        agent_id=agent_id,
        run_id=run_id,
        tool_name=tool_name,
        decision=decision,
        start_date=start_date,
        end_date=end_date,
    )
    total: int = db.scalar(count_stmt) or 0

    items_stmt = _apply_audit_filters(
        select(ToolAuditLog),
        organization_id=organization_id,
        agent_id=agent_id,
        run_id=run_id,
        tool_name=tool_name,
        decision=decision,
        start_date=start_date,
        end_date=end_date,
    )
    items = list(
        db.scalars(
            items_stmt.order_by(ToolAuditLog.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total
