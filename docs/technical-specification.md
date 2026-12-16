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
- `alembic/env.py` imports `Settings` and `Base.metadata` so migrations always use the configured `DATABASE_URL` rather than hardcoded credentials in `alembic.ini`.
- No domain tables are created in Milestone 0; the initial migration establishes the Alembic baseline (`alembic_version` tracking).

## 6. Testing Strategy

- Tests live in `backend/tests/`.
- `GET /health` is tested for status code, required fields, and valid ISO-8601 UTC timestamp.
- `GET /ready` is tested against:
  1. An operational SQLAlchemy engine (in-memory SQLite for fast, dependency-free CI/local runs) returning `200 OK` and `database: "ok"`.
  2. A failing database check returning `503 Service Unavailable` and `database: "unavailable"` without leaking exception internals.
- Configuration validation is tested to ensure `Settings` enforces environment constraints.
