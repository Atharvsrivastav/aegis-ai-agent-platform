# AEGIS M6 — Enterprise Web Console Audit

- **Date:** 2026-12-17
- **Baseline Commit:** `8f77f8f0a32446541f45f9a9d5aca109fd4af7ca` (`main`)
- **Migration Head:** `0009_eval_deadline_and_recovery`
- **Node/npm Verified:** `v24.19.0` / `11.17.0`

## 1. Existing API Capabilities & Endpoint-to-Page Mapping

| Console Page | Backend Endpoints Used | Auth Required |
| --- | --- | --- |
| `/overview` | `GET /health`, `GET /ready`, `GET /health/orchestration`, `GET /api/v1/observability/overview`, `GET /api/v1/observability/runs`, `GET /api/v1/jobs/metrics`, `GET /api/v1/jobs/workers`, `GET /api/v1/evaluations/runs` | Public health + `X-API-Key` |
| `/agents` & `/agents/[id]` | `GET /api/v1/agents`, `POST /api/v1/agents`, `GET /api/v1/agents/{id}`, `PATCH /api/v1/agents/{id}` *(added in M6)*, `GET /api/v1/agents/{id}/runs`, `POST /api/v1/agents/runs`, `POST /api/v1/jobs`, `GET /api/v1/agents/{id}/tool-policies`, `GET /api/v1/observability/agents/{id}/metrics` | `X-API-Key` |
| `/executions` & `/executions/[id]` | `GET /api/v1/observability/runs` (filters: `status`, `agent_id`, `provider`, `start_date`, `end_date`), `GET /api/v1/agents/runs/{run_id}`, `GET /api/v1/observability/runs/{run_id}`, `GET /api/v1/jobs` | `X-API-Key` |
| `/traces` & `/traces/[id]` | `GET /api/v1/observability/runs`, `GET /api/v1/observability/traces/{trace_id}` | `X-API-Key` |
| `/evaluations`, `/evaluations/datasets/[id]`, `/evaluations/runs/[id]` | `GET/POST /api/v1/evaluations/datasets`, `GET /api/v1/evaluations/datasets/{id}`, `POST /api/v1/evaluations/datasets/{name}/versions`, `GET/POST/PATCH/DELETE /api/v1/evaluations/datasets/{id}/cases`, `GET/POST /api/v1/evaluations/runs`, `GET /api/v1/evaluations/runs/{id}`, `POST /api/v1/evaluations/runs/{id}/recover`, `POST /api/v1/jobs` | `X-API-Key` |
| `/tools` & `/tools/policies/[agentId]` | `GET /api/v1/tools`, `GET /api/v1/tools/audit-logs`, `GET/PUT/DELETE /api/v1/agents/{id}/tool-policies` | `X-API-Key` |
| `/jobs`, `/jobs/[id]`, `/jobs/workers` | `GET/POST /api/v1/jobs`, `GET /api/v1/jobs/{id}`, `POST /api/v1/jobs/{id}/cancel`, `POST /api/v1/jobs/{id}/retry`, `GET /api/v1/jobs/dead-letter`, `GET /api/v1/jobs/metrics`, `GET /api/v1/jobs/workers` | `X-API-Key` |
| `/costs` | `GET /api/v1/observability/costs`, `GET /api/v1/observability/overview`, `GET /api/v1/evaluations/runs` | `X-API-Key` |
| `/settings` | `GET /health`, `GET /ready`, `GET /health/orchestration`, `GET /api/v1/observability/health` | Public + `X-API-Key` |

## 2. Missing Backend Capabilities Identified

1. **Agent Update (`PATCH /api/v1/agents/{agent_id}`)**:
   - **Gap:** `backend/app/api/routes/agents.py` supports `POST`, `GET` (list), and `GET /{agent_id}`, but has no `PATCH /{agent_id}` endpoint to edit description, system_prompt, model_provider/model_name, or configuration.
   - **Resolution:** Add a backward-compatible `PATCH /api/v1/agents/{agent_id}` endpoint with strict `AgentUpdateRequest` validation (preserving `test` provider restriction in staging/production) and unit + PostgreSQL integration tests.

## 3. Authentication & Security Architecture

- **Backend Auth:** Shared `X-API-Key` header (`require_api_key`).
- **Browser Isolation:** The browser never receives `AEGIS_API_KEY` or `NEXT_PUBLIC_` secrets. All backend calls execute inside Next.js Server Components, Server Actions, or Route Handlers (`src/lib/api/client.ts`), which inject `X-API-Key` server-side from `AEGIS_API_KEY`.
- **Console Operator Gate:** Because the backend uses a single shared `API_KEY` without multi-user RBAC, the frontend provides a server-side operator access gate (`/login`) backed by `AEGIS_CONSOLE_ACCESS_SECRET` (or `AEGIS_API_KEY` fallback in local dev) and an `HttpOnly`, `SameSite=Lax`, `Secure` (in production) HMAC-signed session cookie (`aegis_console_session`).

## 4. Frontend Architecture & Implementation Sequence

- `frontend/` using Next.js App Router, TypeScript strict mode, Tailwind CSS, Lucide icons, Recharts, Zod, and a typed server-side API client (`agents.api.ts`, `executions.api.ts`, `traces.api.ts`, `evaluations.api.ts`, `tools.api.ts`, `jobs.api.ts`, `costs.api.ts`, `health.api.ts`).
- Increment sequence:
  1. Minimal backend `PATCH /api/v1/agents/{agent_id}` + tests.
  2. `frontend/` foundation, design tokens, auth gate, server API client, app shell.
  3. Overview, Agents, Executions, Traces.
  4. Evaluations, Tools, Jobs & Workers, Costs, Settings.
  5. Unit/component tests, live backend-to-frontend verification, screenshots, CI, docs, and merge.
