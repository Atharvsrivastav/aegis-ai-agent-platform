# AEGIS M6.1 — Security & Browser E2E Audit

- **Date:** 2026-12-17
- **Baseline Commit:** `a6106309ee64ec88d118ad55d978057554df3333` (`main`)
- **Migration Head:** `0009_eval_deadline_and_recovery`
- **Scope:** Operator login security, session lifecycle & revocation, CSRF/Origin & BFF controls, and Playwright browser E2E + responsive/a11y/performance verification.

## 1. Existing Authentication Architecture

- **Backend (`backend/app/core/security.py`):** Shared `API_KEY` validated via `secrets.compare_digest` in `require_api_key`, failing closed with `503` when unconfigured and `401` on mismatch.
- **Frontend BFF (`frontend/src/lib/api/client.ts`):** Server-side `aegisFetch` reads `AEGIS_API_KEY` from server environment variables and injects `X-API-Key`; no `NEXT_PUBLIC_` secrets exist.
- **Console Session (`frontend/src/lib/auth/session.ts`):** HMAC-SHA256 signed `HttpOnly`, `SameSite=Lax` cookie (`aegis_console_session`) with 12-hour expiry.

## 2. Verified Security Gaps & Attack Surfaces

| ID | Severity | File / Function | Finding | Recommended Fix |
| --- | --- | --- | --- | --- |
| **S1** | **High** | `frontend/src/app/api/auth/login/route.ts` | No rate limiting or request-body size limit on `POST /api/auth/login`, leaving the operator passphrase vulnerable to online brute-force guessing. | Add PostgreSQL-backed atomic rate limiting (`login_rate_limits`) with `429` + `Retry-After` and `4 KB` body limit. |
| **S2** | **High** | `frontend/src/lib/auth/session.ts`, `logout/route.ts` | Sessions are stateless HMAC tokens; `POST /api/auth/logout` only clears the browser cookie and does not revoke the token server-side. A stolen cookie remains valid until `exp`. | Add `jti` to session tokens, persist `sha256(jti)` in `console_sessions` (`0010_console_auth_state`), verify active status server-side, and revoke on logout. |
| **S3** | **High** | `frontend/src/app/api/console/**/route.ts` | BFF mutation routes check the session cookie (`SameSite=Lax`) but do not validate `Origin` / `Host` headers, body size limits, or path UUID format before forwarding. | Enforce `validateCsrfOrigin()`, `256 KB` body size cap, and UUID validation in `requireConsoleApiAuth(request, ...)`. |
| **S4** | **Medium** | `frontend/e2e/` | No real-browser Playwright E2E, responsive layout, screenshot, or axe accessibility verification exists yet; M6 only ran API-level integration checks. | Add Playwright E2E covering all 7 core workflows, 5 viewports, screenshots, `@axe-core/playwright`, and CI integration. |

## 3. Existing Protections Verified Correct

- Constant-time `secrets.compare_digest` in backend `require_api_key` and `crypto.timingSafeEqual` in frontend `verifyOperatorPassphrase` / `verifySessionToken`.
- `API_KEY` is never exposed to browser bundles or `NEXT_PUBLIC_` variables.
- Backend `ToolGuard` default-deny and `EvaluatorConfig` isolation cannot be bypassed from the frontend.

## 4. Architecture Decisions

- **PostgreSQL for Rate Limiting & Session Revocation:** Reuses the existing PostgreSQL 16 database (`0010_console_auth_state.py`) rather than introducing Redis, ensuring multi-instance safety across Next.js replicas without new infrastructure.
- **Trusted Proxy Handling:** `x-forwarded-for` and `x-forwarded-proto` / `x-forwarded-host` are only trusted when `AEGIS_TRUSTED_PROXY=true`.
