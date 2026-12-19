"""Central RBAC permission definitions and role-to-permission mapping."""

from enum import StrEnum


class Permission(StrEnum):
    """Fine-grained organization-scoped permissions."""

    AGENTS_READ = "agents:read"
    AGENTS_WRITE = "agents:write"
    AGENTS_EXECUTE = "agents:execute"
    OBSERVABILITY_READ = "observability:read"
    COSTS_READ = "costs:read"
    TOOLS_READ = "tools:read"
    TOOLS_MANAGE = "tools:manage"
    EVALUATIONS_READ = "evaluations:read"
    EVALUATIONS_WRITE = "evaluations:write"
    JOBS_READ = "jobs:read"
    JOBS_MANAGE = "jobs:manage"
    ALERTS_READ = "alerts:read"
    ALERTS_WRITE = "alerts:write"
    MEMBERS_MANAGE = "members:manage"
    ORG_ADMIN = "org:admin"


ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "viewer": frozenset({
        Permission.AGENTS_READ,
        Permission.OBSERVABILITY_READ,
        Permission.COSTS_READ,
        Permission.TOOLS_READ,
        Permission.EVALUATIONS_READ,
        Permission.JOBS_READ,
        Permission.ALERTS_READ,
    }),
    "developer": frozenset({
        Permission.AGENTS_READ,
        Permission.AGENTS_WRITE,
        Permission.AGENTS_EXECUTE,
        Permission.OBSERVABILITY_READ,
        Permission.COSTS_READ,
        Permission.TOOLS_READ,
        Permission.EVALUATIONS_READ,
        Permission.EVALUATIONS_WRITE,
        Permission.JOBS_READ,
        Permission.JOBS_MANAGE,
        Permission.ALERTS_READ,
        Permission.ALERTS_WRITE,
    }),
    "admin": frozenset({
        Permission.AGENTS_READ,
        Permission.AGENTS_WRITE,
        Permission.AGENTS_EXECUTE,
        Permission.OBSERVABILITY_READ,
        Permission.COSTS_READ,
        Permission.TOOLS_READ,
        Permission.TOOLS_MANAGE,
        Permission.EVALUATIONS_READ,
        Permission.EVALUATIONS_WRITE,
        Permission.JOBS_READ,
        Permission.JOBS_MANAGE,
        Permission.ALERTS_READ,
        Permission.ALERTS_WRITE,
        Permission.MEMBERS_MANAGE,
    }),
    "owner": frozenset(Permission),
}


def permissions_for_role(role: str) -> frozenset[Permission]:
    """Return the immutable permission set for an organization role."""
    return ROLE_PERMISSIONS.get(role, frozenset())


def has_permission(role: str, permission: Permission) -> bool:
    """Check whether a role grants the requested permission."""
    return permission in permissions_for_role(role)
