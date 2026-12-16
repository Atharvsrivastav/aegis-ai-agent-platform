# AEGIS Architecture

## 1. Architectural Overview

AEGIS is designed as a **modular monolith** in its initial phase, separating domain responsibilities into well-defined Python packages under `backend/app/` while sharing a single deployable FastAPI service and PostgreSQL database. This avoids premature distributed-systems overhead while keeping module boundaries clean enough to extract services later if scale demands it.

```text
+-------------------------------------------------------------------+
|                        Next.js Frontend                           |
|          (Planned: Trace Viewer, Policy UI, Cost Dashboards)      |
+---------------------------------+---------------------------------+
                                  | HTTPS / JSON
                                  v
+-------------------------------------------------------------------+
|                     FastAPI Application (API)                     |
|  - Input/Output Validation (Pydantic v2)                          |
|  - Health & Readiness Probes (/health, /ready)                    |
|  - Planned: Agents, Traces, Policies, Evaluations                 |
+---------------------------------+---------------------------------+
                                  |
        +-------------------------+-------------------------+
        v                         v                         v
+---------------+       +-------------------+       +---------------+
| Core & Config |       |   Domain Modules  |       |  DB Layer     |
| - Settings    |       | (Planned)         |       | - SQLAlchemy  |
| - Logging     |       | - Agent Runtime   |       | - Alembic     |
| - Security    |       | - Tool Guardrails |       | - Session Mgmt|
+---------------+       | - Cost & Telemetry|       +-------+-------+
                        +-------------------+               |
                                                            v
                                                    +---------------+
                                                    |  PostgreSQL   |
                                                    +---------------+
```

## 2. Implemented Module Boundaries (Milestone 0, 1, 2 & 3)

- **`app/core/`**: Application configuration via `pydantic-settings` (`Settings`), `X-API-Key` authentication (`security.py`), `SecretStr` provider keys, and centralized constants.
- **`app/db/`**: SQLAlchemy 2.0 `Engine` and `sessionmaker` lifecycle management, declarative `Base`, and database health-check utilities.
- **`app/models/`**: SQLAlchemy 2.0 ORM models (`AgentDefinition`, `AgentRun`, `ExecutionTrace`, `ExecutionSpan`, `ModelPricing`, `ToolPolicy`, `ToolAuditLog`).
- **`app/schemas/`**: Strict Pydantic v2 request/response schemas decoupled from ORM models (`health`, `agent`, `observability`, `tools`).
- **`app/runtime/`**: PydanticAI-based execution engine (`executor.py`), LLM provider abstraction (`providers.py`), structured output contracts (`schemas.py`), error classification, and timeout/token-budget enforcement.
- **`app/telemetry/`**: In-process trace/span collector (`tracer.py`) and versioned `ModelPricing` cost calculator (`pricing.py`).
- **`app/tools/`**: Default-deny built-in tool registry (`registry.py`), safe tool implementations (`builtins.py`), and policy/argument enforcement guard (`guard.py`).
- **`app/services/`**: Domain service layer (`agent_service.py`, `run_service.py`, `observability_service.py`, `tool_service.py`).
- **`app/api/`**: FastAPI routers (`/health`, `/ready`, `/api/v1/agents/...`, `/api/v1/observability/...`, `/api/v1/tools/...`).
- **`app/main.py`**: Application factory (`create_app()`), lifespan management, and router registration.

### Agent Execution Lifecycle (Milestone 1)

```text
POST /api/v1/agents/runs
  │
  ├─► Validate input size & resolve AgentDefinition
  ├─► Persist AgentRun (status="pending")
  ├─► Transition AgentRun (status="running", started_at=now)
  ├─► Execute PydanticAI Agent under asyncio.wait_for(timeout) + UsageLimits(max_total_tokens)
  │     ├─ Success ─► status="completed", output, token_usage, estimated_cost, completed_at
  │     ├─ Timeout ─► status="timed_out", error(category="timeout"), completed_at
  │     └─ Error   ─► status="failed", error(category=...), completed_at
  └─► Return AgentRunResponse
```

## 3. Planned Domain Modules (Future Milestones)

1. **Observability & Cost Accounting (`app/telemetry/`, Milestone 2)**: OpenTelemetry span instrumentation for agent steps, LLM calls, and detailed trace persistence.
2. **Tool Permission & Policy Engine (`app/policies/`, Milestone 3)**: Default-deny tool allowlists, parameter validation, and approval gates before side-effecting tool calls execute.
3. **Evaluation & Failure Analysis (`app/evaluations/`, Milestone 4)**: Deterministic and LLM-assisted output evaluators, failure taxonomy classification, and regression tracking.

## 4. Planned Frontend Architecture (Milestone 5)

The web console is not implemented in Milestone 0. When introduced under `frontend/`, it will follow this architecture:

- **Framework & Styling:** Next.js (App Router) with strict TypeScript, Tailwind CSS, and `shadcn/ui` primitives.
- **Rendering Boundary:**
  - **Server Components** for initial data fetching (run lists, trace summaries, cost aggregates) via a typed server-side API client talking to FastAPI over internal/private networking.
  - **Client Components** for interactive trace timeline inspection, JSON payload diffing, and live run status polling/streaming.
- **API Contract & Security:**
  - All requests/responses validated against schemas derived from FastAPI's OpenAPI specification (`openapi-typescript`).
  - No LLM provider keys or direct database access in `frontend/`; all mutations (agent runs, policy updates) pass through FastAPI with server-side validation.

## 5. Security & Reliability Principles

- **Zero Hardcoded Secrets**: All credentials and connection strings are injected via environment variables.
- **Strict Validation**: Every API boundary uses Pydantic v2 models; invalid payloads fail fast with structured 422 responses.
- **Safe Error Reporting**: Readiness failures return `503 Service Unavailable` without exposing database credentials, internal hostnames, or raw stack traces.
- **Graceful Lifecycle**: Database engines are initialized cleanly and disposed during FastAPI lifespan shutdown.
