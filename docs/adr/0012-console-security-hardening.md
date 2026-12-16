# ADR 0012: Console Security Hardening (Rate Limiting, Revocation, and CSRF)

- **Status:** Accepted
- **Date:** 2026-12-17
- **Milestone:** 6.1 — Security Hardening & Browser E2E Verification

## Context

The M6.1 security audit (`docs/audits/m6-1-security-browser-audit.md`) identified three security hardening requirements for the Next.js operator console:
1. Brute-force rate limiting on `POST /api/auth/login` that works across multiple Next.js instances.
2. Server-side session revocation on logout (`POST /api/auth/logout`) and rejection of reused cookies.
3. Explicit `Origin`/`Host` CSRF validation, body size caps, and UUID validation on `/api/console/*` BFF endpoints.

## Decisions

### 1. PostgreSQL-Backed Auth State (`0010_console_auth_state`)

- Added two lightweight tables in PostgreSQL:
  - `console_sessions`: `session_id_hash` (PK, SHA-256 of `jti`), `expires_at`, `revoked_at`, `created_at`.
  - `login_rate_limits`: `client_hash` (PK, HMAC-SHA256 of client IP), `attempt_count`, `window_started_at`, `blocked_until`, `updated_at`.
- FastAPI exposes internal `X-API-Key`-authenticated endpoints under `/api/v1/console-auth/*` (`login-attempt`, `sessions`, `sessions/verify`, `sessions/revoke`).
- Raw passphrases, raw session tokens, and raw client IP addresses are never persisted in the database or logged.

### 2. Fail-Closed Session & Rate-Limit Behavior

- If a `console_sessions` row is revoked or expired, `sessions/verify` returns `active: false` and the console rejects the request (`401` on BFF routes, redirect to `/login` on pages).
- Failed login attempts atomically increment `attempt_count` in PostgreSQL; exceeding `CONSOLE_LOGIN_MAX_ATTEMPTS` (default `5` per `60s`) returns `429` with `Retry-After`.

### 3. CSRF & BFF Hardening

- Every state-changing `/api/console/*` route calls `requireConsoleApiAuth(request)` which validates:
  - `Origin` against `AEGIS_APP_ORIGIN` / request `Host` (returning `403` on missing or mismatched `Origin`).
  - Request body size (`<= 256 KB` for BFF routes, `<= 4 KB` for `/api/auth/login`).
  - Operator session token + server-side non-revoked check.
- `x-forwarded-*` headers are ignored unless `AEGIS_TRUSTED_PROXY=true`.

## Consequences

- Security state survives Next.js restarts and works across horizontally scaled frontend/backend containers without introducing Redis.
- Logout immediately invalidates the session server-side, preventing cookie replay.
