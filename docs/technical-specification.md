# AEGIS Technical Specification (Milestone 0: Backend Foundation)

## 1. Scope

This specification defines the initial backend foundation for AEGIS: configuration management, FastAPI application structure, PostgreSQL connectivity, Alembic migrations, health/readiness endpoints, and automated testing.

## 2. Technology Choices

| Component | Technology | Rationale |
| --- | --- | --- |
| Web Framework | FastAPI | Native OpenAPI schema, dependency injection, Pydantic v2 integration |
| Validation & Config | Pydantic v2, pydantic-settings | Strict runtime validation and typed environment configuration |
| ORM & Query Layer | SQLAlchemy 2.0 | Explicit session management, typed mappings, broad PostgreSQL support |
| Database Driver | psycopg 3 (`psycopg[binary]`) | Modern PostgreSQL driver with clean SQLAlchemy 2.0 support |
| Migrations | Alembic | Version-controlled schema migrations |
| Primary Datastore | PostgreSQL 16 | ACID transactions, JSONB support for future traces/evals |
| Testing | Pytest, FastAPI TestClient (httpx) | Fast, isolated unit and API integration tests |

## 3. Configuration Specification

Configuration is loaded via `app.core.config.Settings` (`pydantic_settings.BaseSettings`):

| Variable | Type | Default | Description |
| --- | --- | --- | --- |
| `APP_NAME` | `str` | `"AEGIS"` | Service display name |
| `APP_VERSION` | `str` | `"0.1.0"` | Semantic version reported by `/health` |
| `ENVIRONMENT` | `Literal["development", "test", "staging", "production"]` | `"development"` | Runtime environment |
| `DEBUG` | `bool` | `false` | Enables debug mode (disabled in production) |
| `LOG_LEVEL` | `str` | `"INFO"` | Application log level |
| `DATABASE_URL` | `str` | `"postgresql+psycopg://aegis:aegis_local_dev_password@localhost:5432/aegis"` | SQLAlchemy database connection URL (must be overridden in `staging`/`production`) |
| `DB_POOL_SIZE` | `int` | `5` | SQLAlchemy connection pool size (for pooled dialects) |
| `DB_MAX_OVERFLOW` | `int` | `10` | Max overflow connections beyond `DB_POOL_SIZE` |
| `DB_CONNECT_TIMEOUT` | `int` | `5` | PostgreSQL connection timeout in seconds |
| `DB_ECHO` | `bool` | `false` | Log SQL statements (development debugging only) |
| `API_KEY` | `SecretStr \| None` | `None` | Required `X-API-Key` secret for `/api/v1/*` endpoints (fail-closed if unset; required in `staging`/`production`) |
| `MAX_ALLOWED_TOTAL_TOKENS` | `int` | `16384` | Global server-side ceiling capping per-agent `max_total_tokens` |

## 4. API Contract

### `GET /health`

Purpose: Liveness probe indicating the FastAPI process is running and able to serve requests. Does not require database connectivity.

- **Status Code:** `200 OK`
- **Response Schema (`HealthResponse`):**
  ```json
  {
    "status": "ok",
    "service": "AEGIS",
    "version": "0.1.0",
    "environment": "development",
    "timestamp": "2026-12-16T18:02:03Z"
  }
  ```

### `GET /ready`

Purpose: Readiness probe verifying that the application and its required PostgreSQL database connection are operational by executing `SELECT 1`.

- **Status Code (Operational):** `200 OK`
  ```json
  {
    "status": "ready",
    "service": "AEGIS",
    "checks": {
      "database": "ok"
    },
    "timestamp": "2026-12-16T18:02:03Z"
  }
  ```
- **Status Code (Degraded / Database Unavailable):** `503 Service Unavailable`
  ```json
  {
    "status": "not_ready",
    "service": "AEGIS",
    "checks": {
      "database": "unavailable"
    },
    "timestamp": "2026-12-16T18:02:03Z"
  }
  ```

## 5. Database & Migration Strategy

- `app.db.base.Base` provides the shared SQLAlchemy `DeclarativeBase`.
- `app.db.session` constructs the SQLAlchemy `Engine` and `SessionLocal` factory.
- `alembic/env.py` imports `Settings`, `app.models`, and `Base.metadata` so migrations always use the configured `DATABASE_URL`.
- Revision `0001_baseline` establishes `alembic_version`.
- Revision `0002_agent_definitions_and_runs` creates `agent_definitions` and `agent_runs` (JSONB on PostgreSQL, `Numeric(12, 6)` for `estimated_cost`, `RESTRICT` foreign key on `agent_runs.agent_id`, and composite index `ix_agent_runs_agent_id_created_at`).
- Revision `0003_observability_and_pricing` creates `execution_traces` (1:1 with `agent_runs`), `execution_spans` (1:N with `execution_traces` via `trace_id`, `ON DELETE CASCADE`), and `model_pricings` (unique `(provider, model_name, pricing_version)`).
- Revision `0004_tool_policies_and_audit_logs` creates `tool_policies` (unique `(agent_id, tool_name)`) and `tool_audit_logs` (immutable audit trail of allowed/denied tool invocations).
- Revision `0005_eval_suites_results` creates `evaluation_datasets`, `evaluation_cases`, `evaluation_runs`, and `evaluation_results` (see [ADR-0007](adr/0007-output-evaluation-and-failure-analysis.md)).
- Revision `0006_eval_result_unique` adds `uq_eval_result_run_case` on `(evaluation_run_id, case_id)` to prevent duplicate results during recovery.

## 6. Milestone 1 API Contract (`/api/v1/agents`)

### `POST /api/v1/agents`
Register a new `AgentDefinition` (`201 Created`, `409 Conflict` on duplicate `name`, `422` on invalid provider/configuration).

**Example Request:**
```json
{
  "name": "summary-agent",
  "description": "Concise technical summarizer",
  "model_provider": "test",
  "model_name": "test-model-v1",
  "system_prompt": "Summarize the user request clearly.",
  "configuration": {
    "temperature": 0.0,
    "max_tokens": 1024,
    "max_total_tokens": 4096,
    "timeout_seconds": 30
  }
}
```

### `GET /api/v1/agents?limit=20&offset=0`
List registered agents with pagination (`total`, `limit`, `offset`, `items`).

### `GET /api/v1/agents/{agent_id}`
Fetch a single `AgentDefinition` (`200 OK` or `404 Not Found`).

### `POST /api/v1/agents/runs`
Execute a registered agent under bounded timeout and token limits (`201 Created`).

**Example Request:**
```json
{
  "agent_id": "11111111-1111-1111-1111-111111111111",
  "input": {
    "prompt": "Summarize AEGIS reliability goals.",
    "context": {"env": "staging"}
  }
}
```

**Example Response (`201 Created`):**
```json
{
  "id": "22222222-2222-2222-2222-222222222222",
  "agent_id": "11111111-1111-1111-1111-111111111111",
  "status": "completed",
  "input": {
    "prompt": "Summarize AEGIS reliability goals.",
    "context": {"env": "staging"}
  },
  "output": {
    "summary": "Processed request with test-model-v1",
    "answer": "Deterministic response for: ...",
    "confidence": 0.95,
    "metadata": {"provider": "test", "model": "test-model-v1"}
  },
  "error": null,
  "token_usage": {
    "input_tokens": 24,
    "output_tokens": 36,
    "total_tokens": 60
  },
  "estimated_cost": "0.000000",
  "started_at": "2026-12-16T18:30:00Z",
  "completed_at": "2026-12-16T18:30:00Z",
  "created_at": "2026-12-16T18:30:00Z"
}
```

### `GET /api/v1/agents/runs/{run_id}`
Fetch a persisted `AgentRun` (`200 OK` or `404 Not Found`).

### `GET /api/v1/agents/{agent_id}/runs?limit=20&offset=0`
List paginated runs for a registered agent (`200 OK` or `404 Not Found` if `agent_id` does not exist).

## 7. Milestone 2 Observability & Cost Intelligence

### Trace & Span Lifecycle
- Every `execute_agent_run` creates an `ExecutionTracer` with a 32-char hex `trace_id` and 16-char hex root `span_id` (`agent_execution`).
- Child spans are recorded for `agent_initialization`, `provider_resolution`, `model_invocation`, `structured_output_validation`, `token_usage_collection`, `cost_calculation`, and `database_persistence`.
- Prompts, model outputs, and API keys are never stored in trace or span metadata.

### Cost Accounting & Pricing Limitations
- The `test` provider records deterministic `0.000000` USD (`pricing_source="test_deterministic"`, `pricing_version="test-v1"`).
- Live providers (`openai`, `anthropic`) look up the latest active `ModelPricing` row by `(provider, model_name)` where `effective_from <= calculation_timestamp` ordered by `effective_from DESC`. Future-dated pricing rules are excluded. If no active effective row exists, cost fields remain `null` (estimated costs are never fabricated and are distinct from actual provider billing).
- Traces snapshot `pricing_version`, `pricing_source`, `estimated_input_cost`, `estimated_output_cost`, and `total_estimated_cost` at execution time.
- Aggregations (`overview`, `agents/{agent_id}/metrics`, `costs`) never sum across different currencies: `costs_by_currency` and `totals_by_currency` report partial cost totals per currency. Top-level `total_estimated_cost` and `currency` are populated only when all priced runs share a single currency (`None` otherwise).

### Reliability Metrics Formulas
- `success_rate = successful_executions / total_executions` (`0.0` if `total_executions == 0`)
- `failure_rate = failed_executions / total_executions` (where `failed_executions` includes `failed` and `timed_out`)
- `p50_latency_ms` & `p95_latency_ms`: linear interpolation on sorted `duration_ms` (`None` on empty dataset)
- `priced_successful_executions`: count of executions with `status == "completed"` and non-null `total_estimated_cost`
- `cost_per_priced_successful_execution = sum(total_estimated_cost where status == "completed" and total_estimated_cost is not null) / priced_successful_executions` (per currency; `None` if `priced_successful_executions == 0`)

### Observability Endpoints (`/api/v1/observability`, `X-API-Key` required)
- `GET /api/v1/observability/overview` — Platform reliability, latency, token, and cost metrics (filterable by `start_date`, `end_date`, `agent_id`, `provider`, `model`, `status`)
- `GET /api/v1/observability/runs` — Paginated `ExecutionTraceSummary` list
- `GET /api/v1/observability/runs/{run_id}` — Full `ExecutionTraceDetail` with ordered `spans`
- `GET /api/v1/observability/traces/{trace_id}` — Full `ExecutionTraceDetail` by `trace_id`
- `GET /api/v1/observability/agents/{agent_id}/metrics` — Agent-scoped `ReliabilityMetricsResponse`
- `GET /api/v1/observability/costs` — Grouped cost breakdown by `(provider, model, pricing_version, currency)`
- `GET /api/v1/observability/health` — Observability table health and counts

## 8. Milestone 3 Tool Permission & Security Guardrails

### Default-Deny Policy & Safe Built-In Registry
- Built-in tools (`echo`, `utc_now`, `text_stats`, `safe_math` using AST-only arithmetic) are registered in `DEFAULT_TOOL_REGISTRY`. Shell, `eval`/`exec`, arbitrary filesystem, and outbound HTTP tools are excluded.
- `ToolGuard` enforces default-deny: every `(agent_id, tool_name)` requires an active `ToolPolicy` with `effect="allow"`, within `max_calls_per_run`, passing `argument_constraints` (`max_arg_bytes`, `blocked_substrings`), and passing the tool's strict Pydantic `args_schema`.
- Every allowed and denied attempt is persisted to `tool_audit_logs` and allowed executions record a `tool_invocation:<tool_name>` span.

### Tool & Policy Endpoints (`X-API-Key` required)
- `GET /api/v1/tools` — List registered built-in tools and JSON parameter schemas
- `PUT /api/v1/agents/{agent_id}/tool-policies/{tool_name}` — Create/update `ToolPolicy`
- `GET /api/v1/agents/{agent_id}/tool-policies` — List policies for an agent
- `DELETE /api/v1/agents/{agent_id}/tool-policies/{tool_name}` — Delete policy (reverts to default-deny)
- `GET /api/v1/tools/audit-logs` — Paginated `ToolAuditLog` query (`agent_id`, `run_id`, `tool_name`, `decision`, `start_date`, `end_date`)

## 9. Security, Key Rotation & Rate Limiting Plan

### Authentication & Key Rotation
- All `/api/v1/agents*` endpoints require `X-API-Key` validated with constant-time comparison (`secrets.compare_digest`).
- If `API_KEY` is unset, protected endpoints fail closed with `503 Service Unavailable`. `staging` and `production` reject startup when `API_KEY` or a non-default `DATABASE_URL` is missing.
- **Rotation Procedure (Single-Key Model)**: Until multi-key / per-tenant RBAC is introduced, rotate `API_KEY` by updating the secret in the deployment secret manager, rolling the backend pods/containers, and updating authorized clients. Never log `API_KEY`, `OPENAI_API_KEY`, or `ANTHROPIC_API_KEY`.
- **Deployment Requirements**: Terminate TLS at the ingress/reverse proxy so `X-API-Key` is encrypted in transit; inject all secrets via environment/secret manager; disable `/docs` and `/redoc` (`ENVIRONMENT=production`).

### Rate Limiting Plan (Deferred to Redis Introduction)
- An in-memory per-process rate limiter is intentionally omitted because it is bypassed across multiple Uvicorn workers or horizontally scaled replicas.
- When Redis is introduced (per ADR-0002), implement a distributed sliding-window or token-bucket rate limiter (keyed by API key hash / client IP) as a FastAPI dependency on `/api/v1/agents/runs` and `/api/v1/agents`, returning `429 Too Many Requests` with `Retry-After`.

## 10. Evaluation Runtime Hardening (Milestone 4.1)

- **Strict Budget & Deadline Propagation**: `EvaluationRun` persists `deadline_at` (`started_at + suite_deadline_seconds`) and `recovery_count` (`0009_eval_deadline_and_recovery`). Before every target agent and LLM-as-judge call, `run_evaluation_suite` computes remaining suite tokens (`suite_token_budget - cumulative_tokens`) and remaining UTC time (`(deadline_at - now_utc).total_seconds()`), passing them as `max_total_tokens_override` and `timeout_override_seconds`. Resumed evaluations never extend `deadline_at` or reset `suite_token_budget`, and expired suite deadlines are classified as non-retryable in `handle_evaluation_execution`.
- **Provider Limitations**: A timeout or `UsageLimits` passed to an external LLM provider cancels the local `asyncio.wait_for` wait and marks the run `timed_out`/`budget_exceeded`, but does not guarantee immediate remote cancellation of in-flight provider work, and a provider may still return usage exceeding a requested limit (which is recorded when available).
- **Incremental Persistence & Stale-Run Recovery**: Each case commits its `EvaluationResult` and updated `EvaluationRun` counters immediately. Interrupted `running`/`pending` runs can be idempotently finalized via `POST /api/v1/evaluations/runs/{run_id}/recover?stale_after_seconds=300` (with `SELECT ... FOR UPDATE` locking).

## 11. Durable Job Orchestration (Milestone 5)

- **API Endpoints** (all `X-API-Key` authenticated):
  - `POST /api/v1/jobs` (`202 Accepted` with `job_id`, `status`, `status_url`, `created_at`; supports `idempotency_key`, `priority`, `max_attempts`, `scheduled_at`)
  - `GET /api/v1/jobs/{job_id}`, `GET /api/v1/jobs` (paginated, filterable by `status`, `job_type`, `worker_id`)
  - `POST /api/v1/jobs/{job_id}/cancel` (immediate for `queued`/`scheduled`/`retrying`, cooperative `cancel_requested` for `running`, idempotent for `cancelled`, `409` for terminal states)
  - `POST /api/v1/jobs/{job_id}/retry` (re-enqueues `failed` or `dead_letter` jobs)
  - `GET /api/v1/jobs/dead-letter`, `GET /api/v1/jobs/dead-letter/{job_id}`, `GET /api/v1/jobs/metrics`, `GET /api/v1/jobs/workers`
  - `GET /health/orchestration` (verifies PostgreSQL connectivity AND fresh worker heartbeats in `worker_heartbeats`)
- **Worker Entrypoint & Config**: `uv run python -m app.orchestration.worker` configured via `WORKER_ID`, `WORKER_POLL_INTERVAL_SECONDS`, `WORKER_MAX_CONCURRENT_JOBS`, `WORKER_LEASE_DURATION_SECONDS`, `WORKER_HEARTBEAT_INTERVAL_SECONDS`, `WORKER_SHUTDOWN_GRACE_SECONDS`, `JOB_RETRY_BASE_DELAY_SECONDS`, `JOB_RETRY_MAX_DELAY_SECONDS`. `Settings` enforces `WORKER_HEARTBEAT_INTERVAL_SECONDS < WORKER_LEASE_DURATION_SECONDS` and `JOB_RETRY_BASE_DELAY_SECONDS <= JOB_RETRY_MAX_DELAY_SECONDS`.
- **Delivery & Idempotency Guarantees**: At-least-once job delivery with idempotent DB submission (`uq_execution_jobs_idempotency_key`), fenced worker updates, idempotent `AgentRun` completion short-circuit, and resumable `EvaluationRun` execution (`uq_eval_result_run_case`). External LLM calls are not guaranteed to be exactly-once across crash retries and may incur additional provider costs. Single shared `API_KEY` authentication (`require_api_key`) does not provide per-caller RBAC or dual-key zero-downtime rotation.

## 12. Testing Strategy

- Tests live in `backend/tests/`.
- `GET /health` is tested for status code, required fields, and valid ISO-8601 UTC timestamp.
- `GET /ready` is tested against:
  1. An operational SQLAlchemy engine (in-memory SQLite for fast, dependency-free CI/local runs) returning `200 OK` and `database: "ok"`.
  2. A failing database check returning `503 Service Unavailable` and `database: "unavailable"` without leaking exception internals.
- Configuration validation is tested to ensure `Settings` enforces environment constraints.
