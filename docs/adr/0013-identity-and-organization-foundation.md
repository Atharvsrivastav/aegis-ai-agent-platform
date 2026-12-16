# ADR-0013: Identity and Organization Foundation (M7.1)

- **Status**: Accepted
- **Date**: 2026-12-17
- **Milestone**: M7.1 — Identity & Organization Foundation

## Context

Prior to M7.1, AEGIS used a single shared `API_KEY` for FastAPI routes and a single shared `AEGIS_CONSOLE_ACCESS_SECRET` passphrase for the Next.js operator console. Supporting multiple organizations and users requires persistent user identities, password security, organization memberships, RBAC roles, and session-to-organization binding without breaking the existing BFF security boundary.

## Decision

1. **Identity Models (`0011_identity_organization_foundation`)**:
   - `Organization` (`id`, `name`, `slug` unique, `status` in `active|suspended|archived`, `is_legacy`).
   - `User` (`id`, `email` normalized lowercase unique, `password_hash`, `full_name`, `status` in `active|inactive|suspended`, `email_verified_at`, `last_login_at`).
   - `OrganizationMembership` (`id`, `organization_id`, `user_id`, unique `(organization_id, user_id)`, `role` in `owner|admin|developer|viewer`, `status` in `active|suspended|revoked`).
   - `ConsoleSession` extended with `user_id` (`CASCADE`) and `active_organization_id` (`SET NULL`); pre-M7 anonymous sessions are deleted during migration `0011`.
2. **Password Security (`argon2-cffi`)**:
   - Argon2id (`Type.ID`) with `time_cost=3`, `memory_cost=65536` (64 MiB), `parallelism=4`, `hash_len=32`, `salt_len=16`, automatic `check_needs_rehash` on login, and constant-work dummy verification for unknown emails.
3. **RBAC Permission Matrix (`backend/app/auth/permissions.py`)**:
   - Explicit `Permission` enum mapped from `owner`, `admin`, `developer`, `viewer`. Last active `owner` demotion or deactivation is blocked transactionally (`FOR UPDATE` on PostgreSQL).
4. **Session & BFF Boundary**:
   - The `aegis_console_session` `HttpOnly` cookie holds only `{ sub, jti, exp }` signed with HMAC-SHA256. Every protected request verifies `X-Session-Hash` (`sha256(jti)`) against PostgreSQL (`console_sessions`, `users`, `organizations`, `organization_memberships`).
   - `POST /api/v1/auth/switch-organization` updates `active_organization_id` only after verifying active membership.
5. **Initial Owner Bootstrap & Legacy Organization**:
   - Migration `0011` creates a controlled `legacy-default` organization (`is_legacy=True`) for pre-M7 data backfill in M7.2. Self-registration creates a new non-legacy workspace and never attaches users to `legacy-default`.
   - `python -m app.cli.bootstrap` explicitly provisions the initial non-legacy Organization and Owner with operator-supplied credentials (no default passwords).

## Temporary Security Boundary (Until M7.2 / M7.3)

- Existing domain tables (`agent_definitions`, `agent_runs`, `execution_traces`, `tool_policies`, `evaluation_datasets`, `execution_jobs`) do **not** yet carry `organization_id` in M7.1.
- Existing `/api/v1/*` domain routers remain gated by the internal BFF `X-API-Key` boundary. AEGIS must not be treated as tenant-isolated until M7.2 (tenant resource scoping) and M7.3 (background job isolation) are complete.
