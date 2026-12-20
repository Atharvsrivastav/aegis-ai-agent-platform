# AEGIS Development Roadmap

## Milestone 0: Backend Foundation
- [x] Architecture documentation and initial ADRs
- [x] FastAPI application skeleton (`create_app`, lifespan, typed config)
- [x] PostgreSQL Docker Compose configuration and `.env.example`
- [x] SQLAlchemy 2.0 connection management and Alembic baseline
- [x] `GET /health` and `GET /ready` endpoints
- [x] Initial Pytest suite

## Milestone 1: Agent Execution Core & Provider Abstraction
- [x] Design and implement `AgentDefinition` and `AgentRun` domain models + Alembic migrations
- [x] Integrate PydanticAI with LLM provider abstraction (`test`, `openai`, `anthropic`) and structured output schemas
- [x] Implement `POST/GET /api/v1/agents` and `POST/GET /api/v1/agents/runs` with pagination
- [x] Enforce per-run timeout, input size limits, and token budget limits

## Milestone 2: Execution Tracing & Cost Accounting
- [x] Persist structured `ExecutionTrace` and hierarchical `ExecutionSpan` records per run
- [x] Implement versioned `ModelPricing` cost accounting without fabricated pricing
- [x] Expose authenticated `/api/v1/observability/*` trace, cost, and reliability metrics endpoints

## Milestone 3: Tool Permission & Security Guardrails
- [x] Implement default-deny `ToolRegistry` (`echo`, `utc_now`, `text_stats`, AST-only `safe_math`)
- [x] Enforce per-agent `ToolPolicy`, per-run call limits, and strict Pydantic argument schemas
- [x] Persist immutable `ToolAuditLog` records and `tool_invocation:<name>` spans for allowed/denied calls

## Milestone 4: Output Evaluation & Failure Analysis (Completed)
- [x] Finalize architecture, threat model, and schema design ([ADR-0007](adr/0007-output-evaluation-and-failure-analysis.md))
- [x] Implement `EvaluationDataset`, `EvaluationCase`, `EvaluationRun`, and `EvaluationResult` models + migration `0005_eval_suites_results`
- [x] Build deterministic evaluators + isolated tool-free LLM-as-judge evaluator
- [x] Implement canonical failure taxonomy classifier and `/api/v1/evaluations/*` APIs
- [x] Add unit and PostgreSQL 16 integration tests
- [x] Harden evaluation runtime: per-call token/deadline propagation, incremental persistence, `uq_eval_result_run_case`, and stale-run recovery (`0006_eval_result_unique`)

## Milestone 5: Durable Agent Orchestration & Background Execution (Completed)
- [x] PostgreSQL-backed `ExecutionJob` queue (`0007_durable_execution_jobs`) with `FOR UPDATE SKIP LOCKED` claiming ([ADR-0008](adr/0008-durable-job-orchestration.md))
- [x] Standalone `DurableWorker` (`python -m app.orchestration.worker`) with bounded concurrency, lease heartbeats, expired-lease recovery, exponential backoff + jitter, dead-letter queue, cooperative cancellation, and `/api/v1/jobs` APIs
- [x] **M5.1 Production Readiness & Reliability Hardening** ([ADR-0009](adr/0009-production-deployment-and-reliability.md)): resumable `EvaluationRun` retries, idempotent `AgentRun` retry short-circuit, `worker_heartbeats` (`0008_worker_heartbeats`), `/health/orchestration`, `/api/v1/jobs/workers`, multi-stage `backend/Dockerfile`, and independent-process PostgreSQL 16 E2E tests
- [x] **M5.2 Evaluation Budget Integrity & Recovery Edge Cases** ([ADR-0010](adr/0010-evaluation-budget-and-recovery-semantics.md)): persistent `EvaluationRun.deadline_at` & `recovery_count` (`0009_eval_deadline_and_recovery`), judge token/deadline pre-checks, non-retryable expired suite deadlines, and deterministic-clock / concurrent PG 16 recovery tests

## Milestone 6: Web Console (Completed)
- [x] Next.js App Router, TypeScript strict mode, Tailwind CSS, dark-first operator UI ([ADR-0011](adr/0011-web-console-architecture.md))
- [x] Server-side BFF `X-API-Key` isolation and HMAC-signed `HttpOnly` operator session gate (`/login`)
- [x] Implemented all operational views: `/overview`, `/agents`, `/executions`, `/traces`, `/evaluations`, `/tools`, `/jobs`, `/jobs/workers`, `/costs`, and `/settings`
- [x] **M6.1 Security Hardening & Browser E2E Verification** ([ADR-0012](adr/0012-console-security-hardening.md), [Verification Report](m6-1-verification-report.md)): PostgreSQL-backed login rate limiting (`429` + `Retry-After`), server-side `console_sessions` revocation (`0010_console_auth_state`), `Origin`/`Host` CSRF + bounded JSON BFF validation, real-browser Playwright E2E, responsive viewports, and `@axe-core/playwright` WCAG 2.1 AA verification

## Milestone 7: Multi-Tenant Identity, Isolation & Production Readiness (Completed)
- [x] **M7.1 Identity & Organization Foundation** ([ADR-0013](adr/0013-identity-and-organization-foundation.md), [Verification Report](m7-1-verification-report.md)): `Organization`, `User`, `OrganizationMembership` (`0011_identity_organization_foundation`), Argon2id password hashing, `/api/v1/auth/*`, `ConsoleShell` organization switcher, and initial Owner bootstrap CLI
- [x] **M7.2 Authorization & Tenant Isolation**: `organization_id` scoping on domain models, service-level isolation, and cross-tenant IDOR test suite (`docs/adr/0014-authorization-and-tenant-isolation.md`, `docs/m7-2-verification-report.md`)
- [x] **M7.3 Background Job Isolation** ([ADR-0015](adr/0015-worker-tenant-isolation-and-fairness.md), [Verification Report](m7-3-verification-report.md)): Worker-side tenant/resource preflight verification, per-organization concurrency caps, fair round-robin `SKIP LOCKED` scheduling, and adversarial worker isolation tests
- [x] **M7.3.1 Atomic Tenant Concurrency Enforcement** ([ADR-0016](adr/0016-atomic-tenant-concurrency-control.md), [Verification Report](m7-3-1-verification-report.md)): Deterministic `Organization`-row locking (`FOR UPDATE`) + `SKIP LOCKED` atomic concurrency enforcement and barrier-synchronized PostgreSQL 16 race tests
- [x] **M7.4 Frontend Organization Experience** ([Verification Report](m7-4-verification-report.md)): Organization & member management UI (`/organization`, `/api/v1/organizations/current*`), centralized frontend RBAC gating, stale-free organization switcher, and multi-org Playwright E2E against PostgreSQL 16
- [x] **M7.5 Production Readiness, Deployment & Operational Reliability** ([ADR-0017](adr/0017-concurrent-last-owner-protection.md), [Verification Report](m7-5-verification-report.md)): Concurrent last-Owner PostgreSQL serialization, `frontend/Dockerfile` + `docker-compose.prod.yml`, structured JSON logging with secret redaction, operational runbooks, and CI container + `pg_dump`/`pg_restore` drill verification

## Milestone 8: Enterprise Security & Trust (Completed)
- [x] **M8 Phase 0** (`PR #17`): Comprehensive security audit, threat model, tenant-isolation & RBAC matrices, and RLS architecture assessment (`docs/security/`)
- [x] **M8.1** (`PR #18`): PostgreSQL-backed atomic API rate limiting (`0013_api_rate_limits`), tenant-scoped append-only security audit logging (`0014_security_audit_logs`), dynamic `Retry-After` propagation
- [x] **M8.2A** (`PR #19`): Canonical worker registry, `worker_principals`, `worker_organization_scopes`, `tenant_db_principals`, `lease_token_hash`, `aegis_queue`/`aegis_reaper` separation (`0015_worker_identity_leases`)
- [x] **M8.2B** (`PR #20`, remediated in `PR #21`): 12-table PostgreSQL `FORCE ROW LEVEL SECURITY` (`0016_postgres_rls_and_queue`), default-deny `_aegis_rls_org_allowed(UUID)` (`0017_rls_default_deny_api_role`), least-privilege `aegis_api` (`NOBYPASSRLS`) runtime identity & startup guard, `MIGRATION_DATABASE_URL` separation
- [x] **M8.3** (`PR #22`, `PR #25`): `ALLOW_PUBLIC_REGISTRATION` policy, legacy `/api/v1/console-auth/*` removal, CSP & security headers, `API_KEY_PREVIOUS` rotation, secret redaction, strict `pip-audit`, validated `npm audit` exception gate, and unconditional PR CI triggers
- [x] **M8.4** (`PR #26`): `.github/CODEOWNERS` & security posture / remediation assessment (`docs/security/M8_4_SECURITY_POSTURE_AND_REMEDIATION.md`)
- [x] **M8.5** (`PR #27`): Callable expired auth/rate-limit retention cleanup (`purge_expired_auth_and_rate_limit_records()`; automatic scheduling **NOT IMPLEMENTED**) & pinned Trivy `0.59.1` archive scan with artifact upload (report-only, exit code `0`)
- [x] **M8.6** (`PR #29`, `PR #30`, `PR #31`): Compatibility-tested major dependency upgrades (`zod@4.6.7`, `vitest@5.1.2`, `next@16.5.3`, `eslint-config-next@16.5.3`), removing all 5 high/critical advisories (`docs/security/vulnerability-exceptions.json` now `exceptions: []`)
- [ ] **Operational Follow-ups** (tracked separately; do not block formal closure of the approved M8 implementation scope):
  - Schedule `purge_expired_auth_and_rate_limit_records()` via a controlled operational job/cron
  - Re-enable `Require approvals` in `main` branch protection once a second trusted collaborator joins
  - Review `trivy-backend-report` CI artifacts periodically and define an enforcement policy before promoting Trivy to a blocking gate

## Milestone 9: Proactive Alerting, Cost-Budget Monitoring & Incident Detection (Completed)
- [x] **M9.1** (`PR #35`): Migration `0018_alerting_and_outbox`, 4 `FORCE RLS` tables (`alert_rules`, `alert_events`, `webhook_deliveries`, `webhook_delivery_attempts`), composite tenant-aware FKs, `aegis_app` grants, AES-256-GCM encryption + key rotation, replay-safe HMAC-SHA256 verification, and PG16 RLS integration tests
- [x] **M9.2** (`PR #36`): SSRF-safe HTTPS/443 webhook dispatcher with DNS IP pinning (`webhook_ssrf.py`), currency-safe `cost_budget_usd` / `error_rate` / `eval_score_drop` / `worker_stale` evaluators, incident lifecycle + cooldown, atomic outbox persistence, and 5-attempt exponential-backoff delivery (`alerting_service.py`)
- [x] **M9.3** (`PR #37` + `/alerts` console UI): `alerts:read`/`alerts:write` RBAC, encrypted webhook key config, `/api/v1/alerts/{rules,events,deliveries}` endpoints with `SecurityAuditLog` entries, BFF routes, and `/alerts` console page
