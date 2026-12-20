export const AEGIS_PERMISSIONS = {
  AGENTS_READ: "agents:read",
  AGENTS_WRITE: "agents:write",
  AGENTS_EXECUTE: "agents:execute",
  OBSERVABILITY_READ: "observability:read",
  COSTS_READ: "costs:read",
  TOOLS_READ: "tools:read",
  TOOLS_MANAGE: "tools:manage",
  EVALUATIONS_READ: "evaluations:read",
  EVALUATIONS_WRITE: "evaluations:write",
  JOBS_READ: "jobs:read",
  JOBS_MANAGE: "jobs:manage",
  ALERTS_READ: "alerts:read",
  ALERTS_WRITE: "alerts:write",
  MEMBERS_MANAGE: "members:manage",
  ORG_ADMIN: "org:admin",
} as const;

export type AegisPermission =
  (typeof AEGIS_PERMISSIONS)[keyof typeof AEGIS_PERMISSIONS];

export function hasPermission(
  permissions: readonly string[] | undefined,
  permission: AegisPermission,
): boolean {
  if (!permissions) return false;
  return permissions.includes(permission);
}

export function hasAnyPermission(
  permissions: readonly string[] | undefined,
  required: readonly AegisPermission[],
): boolean {
  if (!permissions) return false;
  return required.some((perm) => permissions.includes(perm));
}
