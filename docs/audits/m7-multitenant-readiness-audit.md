# AEGIS M7 — Multi-Tenant Readiness & Architecture Audit

**Audit Date**: 2026-12-17  
**Baseline `main` SHA**: `249ccf9dafaec909c42bf28d7162530f458049b3`  
**Working Tree**: Clean (`git status --short` empty)  
**Latest Merged PRs**: `#10` (M6.1), `#9` (M6), `#8` (M5.2), `#7` (M5.1), `#6` (M5)  
**Alembic Revision Chain**: `0001_baseline` -> `0002_agent_definitions_and_runs` -> `0003_observability_and_pricing` -> `0004_tool_policies_and_audit_logs` -> `0005_eval_suites_results` -> `0006_eval_result_unique` -> `0007_durable_execution_jobs` -> `0008_worker_heartbeats` -> `0009_eval_deadline_and_recovery` -> `0010_console_auth_state`

---

## 1. Existing Architecture

AEGIS is a **modular monolith** built on:
- **Backend (`backend/app/`)**: Python 3.12, FastAPI, SQLAlchemy 2.0, PostgreSQL 16 (with SQLite compatibility for unit tests), Alembic, Pydantic v2, PydanticAI.
- **Orchestration (`backend/app/orchestration/`)**: PostgreSQL-backed durable queue (`ExecutionJob` + `FOR UPDATE SKIP LOCKED`), standalone `DurableWorker` (`python -m app.orchestration.worker`), lease heartbeats (`WorkerHeartbeat`), exponential backoff + dead-lettering, cooperative cancellation, and resumable `EvaluationRun` execution.
- **Frontend (`frontend/src/`)**: Next.js 15 App Router, TypeScript strict mode, Tailwind CSS, server-side BFF (`/api/console/**`, `/api/auth/**`) injecting `X-API-Key` so backend credentials never enter browser bundles.

---

## 2. Existing Authentication Model

- **Backend API (`backend/app/core/security.py`)**: Single shared `X-API-Key` validated via `secrets.compare_digest` in `require_api_key()`. Fails closed (`503` if unconfigured, `401` if invalid/missing). Applied at router level on all 6 protected routers (`agents`, `observability`, `tools`, `evaluations`, `jobs`, `console_auth`).
- **Console Operator Gate (`frontend/src/lib/auth/session.ts`, `frontend/src/app/api/auth/login/route.ts`, `logout/route.ts`)**: Single shared passphrase (`AEGIS_CONSOLE_ACCESS_SECRET` / `AEGIS_API_KEY`) verified with `crypto.timingSafeEqual`. Issues an `HttpOnly`, `SameSite=Lax` HMAC-SHA256 cookie (`aegis_console_session`) containing `{ iat, exp, jti }`.
- **Reusable M6.1 Hardening Controls**:
  - `LoginRateLimit` (`backend/app/models/console_auth.py`, `backend/app/api/routes/console_auth.py`): Atomic PostgreSQL `FOR UPDATE` per-client-IP-hash rate limiting (`5` attempts / `60s` -> `429` + `Retry-After`).
  - `ConsoleSession`: Server-side SHA-256(`jti`) persistence and revocation on logout.
  - `validateCsrfRequest` (`frontend/src/lib/auth/csrf.ts`): Same-origin `Origin`/`Referer` vs `Host` enforcement gated by `AEGIS_TRUSTED_PROXY`.
  - `parseBoundedJson` & `validateUuidParam` (`frontend/src/lib/auth/bff.ts`): Bounded payloads (`4 KB` login, `256 KB` BFF) and UUID validation.

**Gap**: Authentication is **single-operator, shared-secret only**. There is no `User`, no `Organization`, no `OrganizationMembership`, no RBAC, and `ConsoleSession` has no `user_id` or `active_organization_id`.

---

## 3. Complete Entity Ownership Map

| Entity (`Table`) | Primary Key | Foreign Keys | Current Ownership | Unique Constraints | Multi-Tenant Target Scope |
|---|---|---|---|---|---|
| `AgentDefinition` (`agent_definitions`) | `id` (UUID) | None | **Unscoped** | `name` (global unique) | **Org-owned** (`organization_id`, unique `(organization_id, name)`) |
| `AgentRun` (`agent_runs`) | `id` (UUID) | `agent_id -> agent_definitions.id` (RESTRICT) | **Unscoped** | None | **Org-owned** (explicit `organization_id` + matches `agent.organization_id`) |
| `ExecutionTrace` (`execution_traces`) | `id` (UUID) | `run_id -> agent_runs.id` (RESTRICT, unique), `agent_id -> agent_definitions.id` (RESTRICT) | **Unscoped** | `trace_id`, `run_id` | **Org-owned** (explicit `organization_id` for fast scoped observability queries) |
| `ExecutionSpan` (`execution_spans`) | `id` (UUID) | `trace_id -> execution_traces.trace_id` (CASCADE) | **Unscoped** | `span_id` | **Inherited** via `trace_id -> execution_traces.organization_id` (or explicit `organization_id`) |
| `ModelPricing` (`model_pricings`) | `id` (UUID) | None | Platform catalog | `(provider, model_name, pricing_version)` | **Platform-global** (read-only to orgs; admin-managed) |
| `ToolPolicy` (`tool_policies`) | `id` (UUID) | `agent_id -> agent_definitions.id` (RESTRICT) | **Unscoped** | `(agent_id, tool_name)` | **Org-owned** (explicit `organization_id` + matches `agent.organization_id`) |
| `ToolAuditLog` (`tool_audit_logs`) | `id` (UUID) | `run_id -> agent_runs.id` (RESTRICT), `agent_id -> agent_definitions.id` (RESTRICT) | **Unscoped** | None | **Org-owned** (explicit `organization_id` for fast scoped audit queries) |
| `EvaluationDataset` (`evaluation_datasets`) | `id` (UUID) | None | **Unscoped** | `(name, version)` | **Org-owned** (`organization_id`, unique `(organization_id, name, version)`) |
| `EvaluationCase` (`evaluation_cases`) | `id` (UUID) | `dataset_id -> evaluation_datasets.id` (CASCADE) | **Unscoped** | `(dataset_id, case_key)` | **Inherited** via `dataset_id` (parent `EvaluationDataset` owns org) |
| `EvaluationRun` (`evaluation_runs`) | `id` (UUID) | `dataset_id -> evaluation_datasets.id` (RESTRICT), `agent_id -> agent_definitions.id` (RESTRICT) | **Unscoped** | None | **Org-owned** (`organization_id`; must match BOTH `dataset.organization_id` and `agent.organization_id`) |
| `EvaluationResult` (`evaluation_results`) | `id` (UUID) | `evaluation_run_id -> evaluation_runs.id` (CASCADE), `case_id -> evaluation_cases.id` (RESTRICT), `agent_run_id -> agent_runs.id` (RESTRICT, nullable) | **Unscoped** | `(evaluation_run_id, case_id)` | **Inherited** via `evaluation_run_id` (with cross-FK org validation) |
| `ExecutionJob` (`execution_jobs`) | `id` (UUID) | None (uses `payload` JSONB) | **Unscoped** | `idempotency_key` (global unique) | **Org-owned** (`organization_id`, unique `(organization_id, idempotency_key)`) |
| `WorkerHeartbeat` (`worker_heartbeats`) | `worker_id` (String) | None | Platform infra | PK `worker_id` | **Platform-global** (shared worker fleet; expose summary only or admin-only) |
| `ConsoleSession` (`console_sessions`) | `session_id_hash` (String 64) | None | **Unscoped** | PK `session_id_hash` | **User-owned** (`user_id` FK, `active_organization_id` nullable FK) |
| `LoginRateLimit` (`login_rate_limits`) | `client_hash` (String 64) | None | Pre-auth IP hash | PK `client_hash` | **Pre-auth global** (keyed by IP hash; optionally add account-email hash key) |

---

## 4. API Authorization Map & Findings

Every endpoint in the 6 routers currently authorizes only via `Depends(require_api_key)` (`backend/app/core/security.py`), performing **zero** tenant/user/role checks:

- **[CRITICAL] Unscoped Direct Object Access (IDOR across all detail/mutation routes)**:
  - `agents.py`: `GET/PATCH /api/v1/agents/{agent_id}`, `GET /api/v1/agents/runs/{run_id}`, `GET /api/v1/agents/{agent_id}/runs` — lookup by primary key without `organization_id` filter.
  - `observability.py`: `GET /overview`, `/runs`, `/runs/{run_id}`, `/traces/{trace_id}`, `/agents/{agent_id}/metrics`, `/costs` — aggregates across the entire database (`ExecutionTrace`, `AgentRun`).
  - `tools.py`: `GET/PUT/DELETE /api/v1/agents/{agent_id}/tool-policies*`, `GET /api/v1/tools/audit-logs` — any caller can read/modify any agent's tool permissions or view all audit logs.
  - `evaluations.py`: All dataset, case, evaluation run, result, and agent metrics endpoints operate globally without `organization_id`.
  - `jobs.py`: `GET /api/v1/jobs`, `GET /api/v1/jobs/{job_id}`, `POST /api/v1/jobs/{job_id}/cancel`, `POST /api/v1/jobs/{job_id}/retry`, `GET /api/v1/jobs/metrics` — any caller can inspect, cancel, or retry any job.
- **[HIGH] Cross-Tenant Infrastructure Endpoints**:
  - `GET /api/v1/jobs/workers` (`jobs.py`) and `GET /health/orchestration` (`health.py`) expose global worker fleet state (`worker_id`, active job counts). In multi-tenant mode, worker details should be restricted or anonymized for non-platform-admins.
  - `POST /api/v1/console-auth/*` (`console_auth.py`) is an internal BFF-to-backend endpoint protected by `X-API-Key` and must never be callable with a user-scoped token.

---

## 5. Worker Isolation Analysis (`backend/app/orchestration/`)

- **[CRITICAL] `ExecutionJob.idempotency_key` Global Collision & Leakage (`models.py:115`, `queue.py:40-48`)**:
  - `ExecutionJob.idempotency_key` is globally unique, and `enqueue_job()` queries `ExecutionJob.idempotency_key == payload.idempotency_key` without `organization_id`, returning `existing, False`. If Org A and Org B submit the same `idempotency_key`, Org B receives Org A's `ExecutionJob` (cross-tenant IDOR).
- **[CRITICAL] Unverified Resource Ownership in Job Handlers (`handlers.py:49-234`)**:
  - `handle_agent_execution` (`handlers.py:85-99`) passes `parsed.agent_id` directly to `execute_agent_run()` without verifying `agent.organization_id == job.organization_id`.
  - `handle_evaluation_execution` (`handlers.py:139-234`) passes `parsed.dataset_id` and `parsed.agent_id` directly to `run_evaluation_suite()` without verifying both belong to `job.organization_id`.
- **[HIGH] Job Recovery, Cancellation & Retry Scoping (`queue.py`, `recovery.py`, `cancellation.py`)**:
  - `cancel_job` and `retry_job` must validate `job.organization_id == caller_org_id` before mutating state.
  - `EvaluationRun` resumption (`existing_run_id` in `result_reference`) must also verify `eval_run.organization_id == job.organization_id`.

---

## 6. Tenant Data Leakage Risks

1. **[CRITICAL] Global Uniqueness Collisions**: `AgentDefinition.name` (`agent.py:42`), `EvaluationDataset(name, version)` (`evaluation.py:39`), and `ExecutionJob.idempotency_key` (`orchestration/models.py:118`) leak existence of another tenant's names/keys via `409 Conflict` or idempotent return.
2. **[CRITICAL] Cross-Tenant Dataset/Agent Pairing**: `EvaluationRun` has independent FKs to `dataset_id` and `agent_id` (`evaluation.py:137-148`). Without explicit `organization_id` matching in `evaluation_service.py` (and/or composite FKs), Org A could evaluate Org B's dataset or agent.
3. **[HIGH] Unscoped Observability & Cost Aggregation**: `observability_service.py` aggregates `ExecutionTrace` rows globally; without mandatory `organization_id` filtering on every `select(...)`, `/overview` and `/costs` leak cross-tenant metrics and spend.
4. **[MEDIUM] HTTP Status Code Enumeration**: Returning `403` when a resource exists in another org vs `404` when it does not exist leaks resource UUID existence. All tenant-scoped lookups should filter by `WHERE id = :id AND organization_id = :org_id` and return `404` consistently.

---

## 7. Migration Risks

- **Existing Rows Without `organization_id`**: Existing deployments upgrading from `0010_console_auth_state` may contain rows in `agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `tool_audit_logs`, `evaluation_datasets`, `evaluation_runs`, `execution_jobs`, and `console_sessions`.
  - **Safe Migration Strategy**:
    1. Create `organizations`, `users`, `organization_memberships`, and `organization_invitations` (if used) tables.
    2. Add `organization_id` columns as **nullable** initially, backfill existing rows to a deterministic bootstrap/default `Organization` (or require explicit migration script in production), then alter `organization_id` to `NOT NULL` with `ForeignKey("organizations.id", ondelete="RESTRICT")` and indexes.
    3. Drop global unique constraints (`agent_definitions.name`, `uq_eval_dataset_name_version`, `execution_jobs.idempotency_key`) and replace with composite `(organization_id, ...)` unique constraints.
    4. `console_sessions`: invalidate/delete pre-M7 anonymous sessions during migration or require `user_id NOT NULL` after clearing `console_sessions`.
- **SQLite vs PostgreSQL Compatibility**: Alembic migrations must continue to work on SQLite (unit tests) and PostgreSQL 16 (CI/production) using `batch_alter_table` where altering constraints/nullability.

---

## 8. Frontend Changes Required

- **Auth & Session (`frontend/src/lib/auth/session.ts`, `frontend/src/app/api/auth/login/route.ts`)**:
  - Replace single shared passphrase login with user credentials (email + password, or OIDC/IdP) backed by backend `/api/v1/auth/*` endpoints.
  - Session cookie (`aegis_console_session`) continues to store only `{ iat, exp, jti }` (signed HMAC-SHA256) or opaque session ID; backend `/api/v1/auth/sessions/verify` resolves `user`, `active_organization_id`, `role`, and `permissions`.
- **BFF Boundary (`frontend/src/lib/api/client.ts`, `frontend/src/app/api/console/**`)**:
  - BFF must forward **verified server-side** user/org context (e.g., short-lived signed internal assertion or user session token + `X-API-Key` service secret) — **never** trust an `organization_id` header/param sent directly from browser JS without verifying active membership server-side.
- **UI Additions (`frontend/src/components/layout/console-shell.tsx`, new pages)**:
  - Organization switcher in `ConsoleShell` (triggers `POST /api/auth/switch-org` updating `console_sessions.active_organization_id`).
  - Role-aware navigation (`Owner`, `Admin`, `Developer`, `Viewer`) and explicit `403` Access-Denied UI states.
  - Organization settings & member management pages (`/settings/organization`, `/settings/members`, `/settings/account`).

---

## 9. Deployment & Infrastructure Gaps (`0.6`)

1. **[HIGH] Frontend Containerization Missing**: `backend/Dockerfile` and `docker-compose.yml` (`api`, `worker`, `postgres`) exist, but there is no `frontend/Dockerfile` or `frontend` service in `docker-compose.yml`.
2. **[HIGH] Branch Protection Incomplete**: `Frontend Typecheck, Lint, Test, Build & Playwright E2E` is not yet configured as a required status check on `main` (only `Backend Lint, Typecheck, Migrations & Tests` is required).
3. **[MEDIUM] Structured Logging**: Backend uses default Python/Uvicorn text logging without structured JSON formatting or `organization_id`/`user_id`/`request_id` correlation fields.
4. **[MEDIUM] Production Runbooks & Backups**: No documented PostgreSQL backup/restore verification script, migration pre-flight runbook, or alerting rules.
5. **[LOW] Session/Rate-Limit Cleanup**: `console_sessions` (expired/revoked) and `login_rate_limits` (expired windows) have no periodic cleanup job yet.

---

## 10. Recommended Architecture

1. **Identity & Authentication**:
   - Implement internal email + Argon2id/scrypt password authentication (`users`, `organizations`, `organization_memberships`) inside the modular monolith, with `ConsoleSession` bound to `(user_id, active_organization_id)`.
   - **Why internal + PostgreSQL-backed sessions**: Preserves zero external IdP dependency for self-hosted/CI deployments while keeping clean boundaries to add OIDC/SSO later behind the same `User` + `ConsoleSession` model.
2. **RBAC & Permission Framework**:
   - Define explicit permissions (`agents:read`, `agents:write`, `agents:execute`, `tools:manage`, `evaluations:write`, `jobs:manage`, `members:manage`, `org:admin`) mapped cleanly from `Owner`, `Admin`, `Developer`, `Viewer` in a central `app/auth/permissions.py` module.
3. **Tenant Isolation Strategy**:
   - **Primary**: Explicit `organization_id` column on all top-level and query-heavy entities (`AgentDefinition`, `AgentRun`, `ExecutionTrace`, `ToolPolicy`, `ToolAuditLog`, `EvaluationDataset`, `EvaluationRun`, `ExecutionJob`), mandatory `organization_id` parameter in all service/repository queries (`WHERE id = :id AND organization_id = :org_id` returning `404` on mismatch), and cross-entity org verification in services and worker handlers.
   - **Defense-in-Depth (PostgreSQL RLS)**: Evaluate enabling PostgreSQL Row-Level Security (`SET LOCAL app.current_org_id = '...'`) on tenant tables in a dedicated session/transaction helper, while keeping explicit service-layer `WHERE organization_id = ...` filters so SQLite unit tests and PostgreSQL both enforce isolation identically. (Note: `DurableWorker` claims across orgs and sets transaction-local `app.current_org_id` per job after claiming.)
4. **Dual Auth Boundary (BFF + Programmatic API)**:
   - Support **user session verification** (for Console BFF) and **org-scoped API keys** (hashed with SHA-256 + prefix, bound to `organization_id` + role, replacing/supplementing global `API_KEY` for programmatic SDK/CI clients).

---

## 11. Alternatives Considered

| Decision | Chosen Approach | Alternative | Tradeoff |
|---|---|---|---|
| **Tenant Isolation** | Shared DB + `organization_id` + service scoping (+ optional PG RLS) | Separate PostgreSQL schema or DB per tenant | Schema/DB-per-tenant breaks `DurableWorker` single-queue `SKIP LOCKED` and complicates migrations at scale. |
| **Identity** | Internal `User` + Argon2id/scrypt + `ConsoleSession` | External OIDC-only (Auth0/Clerk) | External IdP prevents hermetic offline/CI E2E testing; internal auth with clean provider interface supports OIDC later. |
| **Authorization** | Centralized permission enum + FastAPI `Depends(require_permission(...))` | Inline `if role in (...)` checks | Central permission mapping prevents authorization drift across routes and services. |

---

## 12. Prioritized Implementation Sequence

1. **M7.1 — Identity & Organization Foundation**: `Organization`, `User`, `OrganizationMembership`, `OrgApiKey` models, password hashing, user login/logout/session/org-switch endpoints, Alembic migration `0011`, and identity unit/PG tests.
2. **M7.2 — Authorization & Tenant Isolation**: Add `organization_id` to all tenant-owned tables (migration `0012` with safe backfill & composite unique constraints), central `require_permission` dependency, tenant-scoped services, and two-org (`Org A` vs `Org B`) IDOR/isolation test suite.
3. **M7.3 — Background Job Isolation**: Propagate `organization_id` through `ExecutionJob`, scope `idempotency_key` to `(organization_id, idempotency_key)`, enforce handler-level ownership revalidation before execution/resumption, and add cross-tenant worker integration tests.
4. **M7.4 — Frontend Organization Experience**: User login UI, organization switcher, role-based navigation, member/org settings pages, access-denied states, and Playwright multi-org E2E + responsive tests.
5. **M7.5 — Production Deployment Readiness**: `frontend/Dockerfile`, full `docker-compose.yml`, structured JSON logging with `organization_id`/`request_id`, backup/restore & migration runbooks, and branch protection update.
