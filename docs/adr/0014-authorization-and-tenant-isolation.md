# ADR-0014: Authorization & Tenant Isolation (M7.2)

- **Status:** Accepted
- **Date:** 2026-12-17
- **Deciders:** AEGIS Architecture & Security Engineering

## Context

Milestone 7.1 established PostgreSQL-backed `Organization`, `User`, `OrganizationMembership`, `ConsoleSession` (with `active_organization_id`), and `Permission` / `ROLE_PERMISSIONS` primitives. However, all domain tables (`AgentDefinition`, `AgentRun`, `ExecutionTrace`, `ToolPolicy`, `ToolAuditLog`, `EvaluationDataset`, `EvaluationRun`, `ExecutionJob`) remained globally scoped, and domain API routes checked only the shared API key (`require_api_key`) rather than verifying user session, organization membership, and RBAC permissions.

M7.2 requires strict multi-tenant data isolation and centralized role-based access control across all domain APIs, services, and the Next.js BFF, while keeping M7.3 (worker-level tenant isolation) and M7.4 (member-management UI) cleanly separated.

## Decisions

### 1. Central RBAC & Session-Derived Organization Context

- Expanded `Permission` (`backend/app/auth/permissions.py`) to cover all domain capabilities: `AGENTS_READ`, `AGENTS_WRITE`, `AGENTS_EXECUTE`, `OBSERVABILITY_READ`, `COSTS_READ`, `TOOLS_READ`, `TOOLS_MANAGE`, `EVALUATIONS_READ`, `EVALUATIONS_WRITE`, `JOBS_READ`, `JOBS_MANAGE`, `MEMBERS_MANAGE`, `ORG_ADMIN`.
- Implemented `OrganizationContext`, `require_authenticated_user`, `require_active_organization`, and `require_permission(permission)` in `backend/app/auth/dependencies.py`.
- Domain routes never accept `organization_id` from browser headers, query parameters, or request bodies. The active organization is resolved exclusively from the server-verified `ConsoleSession` (`X-Session-Token` or `X-Session-Hash` derived by the BFF from the HMAC-signed `HttpOnly` cookie).
- `require_active_organization` verifies:
  1. Valid, unrevoked, unexpired `ConsoleSession`
  2. Active `User`
  3. Active `Organization` with `is_legacy == False`
  4. Active `OrganizationMembership`
  5. Role holds the required `Permission`.

### 2. Legacy Organization Containment

- Existing pre-M7.2 domain rows are backfilled to the controlled `legacy-default` organization (`is_legacy=True`) in migration `0012_tenant_resource_isolation`.
- Both `auth_service._load_active_memberships` and `require_active_organization` reject `is_legacy=True` organizations for customer sessions, ensuring legacy data is never exposed to ordinary customer memberships.

### 3. Domain Ownership & Inherited Ownership

- Added non-nullable, indexed `organization_id` (`ForeignKey("organizations.id", ondelete="RESTRICT")`) to:
  - `AgentDefinition` (`uq_agent_definitions_org_name` on `(organization_id, name)`)
  - `AgentRun`
  - `ExecutionTrace`
  - `ToolPolicy`
  - `ToolAuditLog`
  - `EvaluationDataset` (`uq_eval_dataset_org_name_version` on `(organization_id, name, version)`)
  - `EvaluationRun`
  - `ExecutionJob` (`uq_execution_jobs_org_idempotency` on `(organization_id, idempotency_key)`)
- Child entities (`ExecutionSpan` -> `ExecutionTrace`, `EvaluationCase` -> `EvaluationDataset`, `EvaluationResult` -> `EvaluationRun`) inherit ownership from their parent and are queried via parent ownership joins or validated parent `organization_id`.

### 4. Mandatory Service-Level Isolation & 404 Parity

- Every service function (`agent_service`, `run_service`, `tool_service`, `observability_service`, `evaluation_service`, `ToolGuard`, `orchestration.queue`, `orchestration.cancellation`, `orchestration.handlers`) requires `organization_id` and filters queries by `organization_id`.
- Cross-entity relationships (e.g., `EvaluationRun` agent + dataset, `ToolPolicy` agent, `ToolAuditLog` agent + run, `ExecutionJob` target agent/dataset) are verified to belong to the same `organization_id`.
- Foreign-org and nonexistent resource lookups both return HTTP `404` with identical error templates, preventing cross-tenant existence disclosure.

### 5. Application-Level Filtering vs. PostgreSQL RLS

- Mandatory application-level `WHERE organization_id = :org_id` filtering is enforced at every service boundary.
- PostgreSQL Row-Level Security (RLS) is deferred to M7.3/M7.5 because:
  1. `DurableWorker` claims jobs across organizations on a shared `execution_jobs` queue using `FOR UPDATE SKIP LOCKED`, which would require `BYPASSRLS` or per-claim session variable switching.
  2. Local SQLite test suites cannot execute PostgreSQL RLS policies, creating divergence between unit and integration test engines.

### 6. Frontend BFF Session Hash Propagation

- Extracted `frontend/src/lib/auth/token.ts` (`SESSION_COOKIE_NAME`, `hashSessionId`, `parseAndVerifySessionToken`) and updated `aegisFetch` (`frontend/src/lib/api/client.ts`) to derive `X-Session-Hash` exclusively from the verified `HttpOnly` cookie on the server.

## Consequences

- **Positive:** Complete tenant isolation across all domain endpoints, aggregations, cost reports, tool policies, evaluations, and job submissions; identical `404` behavior for foreign vs. missing IDs; zero trust of client-supplied organization IDs.
- **Deferred:** Worker-level runtime tenant isolation (`DurableWorker` handler re-verification and per-org execution quotas) remains scoped to M7.3; organization member-management UI remains scoped to M7.4.
