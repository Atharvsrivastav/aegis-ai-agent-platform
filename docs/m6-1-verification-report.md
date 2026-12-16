# AEGIS M6.1 — Security Hardening & Browser E2E Verification Report

## Scope & Architecture

- **Milestone**: M6.1 Security Hardening & Browser E2E Verification ([ADR-0012](adr/0012-console-security-hardening.md))
- **Audit Baseline**: [M6.1 Security & Browser Audit](audits/m6-1-security-browser-audit.md)
- **Database Migration**: `0010_console_auth_state` (`console_sessions`, `login_rate_limits`)

## Security Controls Implemented & Verified

1. **PostgreSQL-Backed Login Rate Limiting (`POST /api/auth/login` + `/api/v1/console-auth/login-attempt`)**:
   - SHA-256 client-IP hashing (`hashClientIp`) with `AEGIS_TRUSTED_PROXY` gating (`x-forwarded-for` / `x-real-ip` ignored unless `AEGIS_TRUSTED_PROXY=true`).
   - Atomic row-level locking (`SELECT ... FOR UPDATE` on PostgreSQL) enforcing `console_login_max_attempts=5` per `console_login_window_seconds=60`.
   - Returns HTTP `429` with `Retry-After` header upon threshold exhaustion; clears rate-limit state on valid login.
   - `4 KB` login JSON body limit (`413` on oversize, `400` on malformed JSON) and timing-safe passphrase verification (`crypto.timingSafeEqual`).
2. **Server-Side Session Persistence & Revocation (`console_sessions`)**:
   - Every session token embeds a random `jti` (`crypto.randomBytes(16)`), signed with HMAC-SHA256.
   - Only SHA-256(`jti`) is stored in `console_sessions` (no raw tokens or secrets persisted).
   - `POST /api/auth/logout` revokes the session server-side (`/api/v1/console-auth/sessions/revoke`) before clearing the `HttpOnly`, `SameSite=Lax` cookie.
   - Replayed cookies after logout are rejected by `/api/v1/console-auth/sessions/verify` and redirected to `/login`.
3. **CSRF & BFF Route Hardening (`src/lib/auth/csrf.ts`, `src/lib/auth/bff.ts`)**:
   - `validateCsrfRequest` enforces `Origin` / `Referer` vs `Host` (with `AEGIS_TRUSTED_PROXY` awareness for `x-forwarded-host`/`x-forwarded-proto`) on state-changing requests (`403` on mismatch or missing origin).
   - `parseBoundedJson` enforces `256 KB` body limit across all `/api/console/**` BFF routes (`413`/`400`).
   - `validateUuidParam` validates UUID route parameters before upstream forwarding (`422` on invalid UUIDs).

## Real-Browser Playwright E2E, Accessibility & Responsive Verification

- **Playwright Suite (`frontend/e2e/console.spec.ts`)**:
  - **Workflow 1**: Invalid login (`401`), valid login (`/overview`), `POST /api/auth/logout`, cookie replay rejection (redirect to `/login` + `401/403` on `/api/console/agents`), missing-`Origin` CSRF rejection (`403`), 5 failed attempts (`401`), and 6th attempt rate-limited (`429` + `Retry-After`).
  - **Workflows 2–7**: Agent creation, config edit (`PATCH`), synchronous execution (`POST /api/console/runs`), `/executions` & `/executions/[id]`, `/traces/[id]` span inspection, evaluation dataset creation + case addition (`required_keywords`) + evaluation job queue & cancel (`/jobs/[id]`), `/jobs/workers`, `/tools/policies/[agentId]` (`max_arg_bytes` / `blocked_substrings`), `/tools`, `/costs`, `/settings`, with zero browser console errors and zero unexpected 4xx/5xx responses.
  - **Responsive & Accessibility**: Tested across `1440x900`, `1280x800`, `1024x768`, `768x1024`, and `390x844` (zero horizontal overflow), `@axe-core/playwright` WCAG 2.1 AA audit across all 9 console routes (`0` serious/critical violations), and 18 screenshots saved in `docs/screenshots/m6-1/`.
- **Real Bugs Discovered & Fixed via Playwright**:
  1. `dataset-actions-client.tsx` sent `required_substrings` instead of `required_keywords` (caught by `422` during E2E case creation).
  2. `tool-policy-manager-client.tsx` & `api/console/tools/policies/route.ts` sent `allowed_keys` / `max_string_length` instead of `max_arg_bytes` (caught by `422` during E2E tool policy save).
  3. `text-zinc-500` on `#111114` had `3.9:1` contrast ratio (caught by `axe-core` WCAG 2.1 AA `color-contrast` check; upgraded to `text-zinc-400`).
  4. `<select>` filters on `/executions` and `/jobs` lacked accessible names (caught by `axe-core` `select-name`; added `aria-label`).
  5. `agents-registry-client.tsx` HTML `pattern` regex unescaped `-` threw `SyntaxError` under Chromium `/v` mode.
  6. Missing `/evaluations/datasets`, `/tools/policies`, and `/icon.svg` routes caused Next.js `404` prefetches.

## Performance & Bundle Notes

- `next build` route sizes: shared First Load JS `103 kB`; `/login` `2.07 kB` (`105 kB` total); `/overview` `107 kB` (`213 kB` total, includes Recharts); all other console routes `164 B`–`4.14 kB` (`103 kB`–`120 kB` total).
- Full Playwright E2E suite (3 end-to-end specs against live FastAPI + Next.js production server) completed in `16.2s`.
- Standalone Lighthouse CLI was not run in this environment; bundle metrics above are taken directly from `next build` output.
