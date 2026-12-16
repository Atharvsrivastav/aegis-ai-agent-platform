# AEGIS Frontend Architecture

## Overview

`frontend/` is a Next.js App Router application (TypeScript strict mode, Tailwind CSS, Recharts, Lucide) acting as the operational Web Console for AEGIS.

## Security & BFF Boundary

- **Server-Side API Client (`src/lib/api/client.ts`)**: All FastAPI requests execute server-side in Server Components or Next.js Route Handlers (`/api/console/*`), injecting `X-API-Key` from `AEGIS_API_KEY`.
- **Zero Browser Secrets**: `NEXT_PUBLIC_` is never used for credentials; `AEGIS_API_KEY` and `AEGIS_CONSOLE_ACCESS_SECRET` never enter client JS bundles.
- **Operator Session Gate (`src/lib/auth/session.ts`)**: `/login` and `/api/auth/login` issue an `HttpOnly`, `SameSite=Lax` HMAC-SHA256 signed session cookie (`aegis_console_session`).

## Application Structure

- `src/app/(console)/`: Authenticated console shell (`ConsoleShell`) wrapping:
  - `/overview` — Platform health (`/health`, `/ready`, `/health/orchestration`), execution outcome chart, queue/worker status, recent runs & failures.
  - `/agents` & `/agents/[id]` — Agent registry, create/edit (`PATCH /api/v1/agents/{id}`), synchronous run or durable job submission, tool permissions, reliability metrics.
  - `/executions` & `/executions/[id]` — Filterable run explorer, structured input/output, failure diagnostics, trace link.
  - `/traces` & `/traces/[id]` — Interactive hierarchical `TraceTreeViewer` with span selection and metadata inspector.
  - `/evaluations`, `/evaluations/datasets/[id]`, `/evaluations/runs/[id]` — Dataset creation, case management, durable evaluation job launch, `deadline_at` & `recovery_count` inspection.
  - `/tools` & `/tools/policies/[agentId]` — Built-in tool registry, audit logs, and policy management with confirmation dialogs.
  - `/jobs`, `/jobs/[id]`, `/jobs/workers` — Queue metrics, dead-letter filter, cancel/retry actions, and `worker_heartbeats` liveness table.
  - `/costs` — Currency-separated cost summaries (`totals_by_currency`), provider/model breakdown, and unpriced execution visibility.
  - `/settings` — Backend connectivity probes and security boundary summary.
