# ADR 0011: Enterprise Web Console Architecture & Security Boundary

- **Status:** Accepted
- **Date:** 2026-12-17
- **Milestone:** 6 — Enterprise Web Console

## Context

AEGIS exposes REST APIs across `/api/v1/agents`, `/api/v1/observability`, `/api/v1/tools`, `/api/v1/evaluations`, `/api/v1/jobs`, and `/health*`, protected by a shared server-side `X-API-Key`. We need an operational Next.js web console under `frontend/` that never leaks `API_KEY` or provider credentials to browser bundles.

## Decisions

### 1. Server-Side BFF Boundary (No Browser-Direct Backend Auth)

- All backend requests run on the Next.js server (`src/lib/api/client.ts`) using `AEGIS_BACKEND_URL` and `AEGIS_API_KEY` (never `NEXT_PUBLIC_`).
- Client components perform mutations through Next.js Route Handlers (`/api/console/*`), which verify the operator session cookie before forwarding validated payloads to FastAPI.

### 2. Single-Operator Console Session Gate

- `/login` and `src/lib/auth/session.ts` implement a lightweight, fail-closed operator gate using HMAC-SHA256 signed `HttpOnly`, `SameSite=Lax` cookies.
- This accurately reflects AEGIS's current single-operator shared-key model without fabricating multi-tenant RBAC.

### 3. Restrained Dark-First Developer UI

- Neutral slate/charcoal palette (`#09090b` / `#111114` / `#18181b`) with subtle `1px` borders, `indigo`/`emerald`/`amber`/`rose` semantic status tokens, monospace IDs/metrics, skeleton/empty/error states, and `prefers-reduced-motion` support.

## Consequences

- Browser DevTools and client JS bundles never contain `AEGIS_API_KEY`.
- Adding multi-user OAuth/RBAC in a future milestone only requires swapping `src/lib/auth/session.ts` and backend `require_api_key`.
