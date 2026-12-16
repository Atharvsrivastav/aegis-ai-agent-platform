# AEGIS M7.2 Verification Report — Authorization & Tenant Isolation

**Date:** 2026-12-17  
**Branch:** `feature/m7-2-tenant-isolation`  
**Base `main` SHA:** `f77b9bd4615e5ef1f71e0247307f4a775618d1e3`  
**Alembic Head:** `0012_tenant_resource_isolation`

---

## 1. Summary of Changes

1. **Centralized RBAC & Session-Scoped Dependencies**
   - `backend/app/auth/permissions.py`: Added domain-granular `Permission` values (`AGENTS_*`, `OBSERVABILITY_READ`, `COSTS_READ`, `TOOLS_*`, `EVALUATIONS_*`, `JOBS_*`, `MEMBERS_MANAGE`, `ORG_ADMIN`).
   - `backend/app/auth/dependencies.py`: Added `OrganizationContext`, `require_authenticated_user`, `require_active_organization` (rejects `is_legacy=True`), and `require_permission(permission)`.
   - `backend/app/services/auth_service.py`: Excluded `Organization.is_legacy.is_(False)` in `_load_active_memberships`.

2. **Domain Model Ownership & Migration `0012`**
   - Added `organization_id` (`Uuid`, `ForeignKey("organizations.id", ondelete="RESTRICT")`, `nullable=False`, indexed) to `AgentDefinition`, `AgentRun`, `ExecutionTrace`, `ToolPolicy`, `ToolAuditLog`, `EvaluationDataset`, `EvaluationRun`, and `ExecutionJob`.
   - Replaced global unique constraints with organization-scoped constraints:
     - `uq_agent_definitions_org_name` (`organization_id`, `name`)
     - `uq_eval_dataset_org_name_version` (`organization_id`, `name`, `version`)
     - `uq_execution_jobs_org_idempotency` (`organization_id`, `idempotency_key`)
   - `backend/alembic/versions/0012_tenant_resource_isolation.py`: Backfills existing rows to `legacy-default`, verifies zero NULL `organization_id` rows before enforcing `NOT NULL`, adds FKs/indexes, and supports upgrade and downgrade.

3. **Service, Guardrail, Orchestration & Route Isolation**
   - Updated `agent_service`, `run_service`, `tool_service`, `observability_service`, `evaluation_service`, `ToolGuard`, `orchestration.queue`, `orchestration.cancellation`, `orchestration.handlers`, and all domain routers (`agents`, `tools`, `jobs`, `observability`, `evaluations`) to require `organization_id` and `require_permission(...)`.
   - Enforced cross-entity organization consistency (evaluation dataset + agent, tool policy + agent, tool audit log + agent/run, job submission target validation).

4. **Frontend BFF Session Hash Propagation**
   - `frontend/src/lib/auth/token.ts` & `frontend/src/lib/api/client.ts`: `aegisFetch` derives `X-Session-Hash` exclusively from the verified `HttpOnly` cookie.

5. **Security & Integration Test Coverage**
   - `backend/tests/test_tenant_isolation.py`: Two-organization test suite covering cross-tenant read/update/execute/cancel/retry isolation, `404` parity, scoped uniqueness across orgs, Viewer/Developer RBAC enforcement, suspended membership/org rejection, and `legacy-default` rejection.
   - `backend/tests/test_postgres_integration.py`: Added `test_postgres_two_organization_isolation_and_migration_0012` verifying migration `0012` zero-NULL integrity, scoped uniqueness, and cross-tenant isolation on PostgreSQL 16.

---

## 2. Verification Results (Local)

- **Backend Ruff (`uv run --no-sync ruff check app tests`)**: `All checks passed!`
- **Backend Mypy (`uv run --no-sync mypy app tests`)**: `Success: no issues found in 83 source files`
- **Backend Pytest (`uv run --no-sync pytest -q --tb=short`)**: `78 passed, 15 skipped` (the 15 skipped tests are live PostgreSQL 16 integration tests in `tests/test_postgres_integration.py`, which run unskipped in GitHub Actions `Backend CI`).
- **Frontend Typecheck (`npm run typecheck`)**: Passed (`tsc --noEmit`).
- **Frontend Lint (`npm run lint`)**: Passed (`eslint .`).
- **Frontend Unit Tests (`npm test`)**: `5` test files, `12` tests passed.
- **Frontend Production Build (`npm run build`)**: Passed (`next build`).
- **Playwright Browser E2E (`run_playwright_e2e.py`)**: `4 passed` against live FastAPI (`0012_tenant_resource_isolation`) + Next.js production server.

---

## 3. Remaining Scope (Separate Milestones)

- **M7.3**: Worker-level tenant isolation (`DurableWorker` handler re-verification, per-org concurrency/fairness, and PostgreSQL RLS evaluation).
- **M7.4**: Organization member-management & role-switching UI.
- **M7.5**: Production deployment hardening & release checklist.
