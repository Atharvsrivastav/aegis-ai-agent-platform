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

## 7. Security, Key Rotation & Rate Limiting Plan

### Authentication & Key Rotation
- All `/api/v1/agents*` endpoints require `X-API-Key` validated with constant-time comparison (`secrets.compare_digest`).
- If `API_KEY` is unset, protected endpoints fail closed with `503 Service Unavailable`. `staging` and `production` reject startup when `API_KEY` or a non-default `DATABASE_URL` is missing.
- **Rotation Procedure (Single-Key Model)**: Until multi-key / per-tenant RBAC is introduced, rotate `API_KEY` by updating the secret in the deployment secret manager, rolling the backend pods/containers, and updating authorized clients. Never log `API_KEY`, `OPENAI_API_KEY`, or `ANTHROPIC_API_KEY`.
- **Deployment Requirements**: Terminate TLS at the ingress/reverse proxy so `X-API-Key` is encrypted in transit; inject all secrets via environment/secret manager; disable `/docs` and `/redoc` (`ENVIRONMENT=production`).

### Rate Limiting Plan (Deferred to Redis Introduction)
- An in-memory per-process rate limiter is intentionally omitted because it is bypassed across multiple Uvicorn workers or horizontally scaled replicas.
- When Redis is introduced (per ADR-0002), implement a distributed sliding-window or token-bucket rate limiter (keyed by API key hash / client IP) as a FastAPI dependency on `/api/v1/agents/runs` and `/api/v1/agents`, returning `429 Too Many Requests` with `Retry-After`.

## 8. Testing Strategy

- Tests live in `backend/tests/`.
- `GET /health` is tested for status code, required fields, and valid ISO-8601 UTC timestamp.
- `GET /ready` is tested against:
  1. An operational SQLAlchemy engine (in-memory SQLite for fast, dependency-free CI/local runs) returning `200 OK` and `database: "ok"`.
  2. A failing database check returning `503 Service Unavailable` and `database: "unavailable"` without leaking exception internals.
- Configuration validation is tested to ensure `Settings` enforces environment constraints.
