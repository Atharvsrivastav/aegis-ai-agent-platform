# AEGIS

**AI Agent Reliability, Security & Observability Platform**

AEGIS is a production-oriented platform for executing AI agents, inspecting execution traces, evaluating outputs, controlling tool permissions, analyzing failures, and monitoring execution costs.

> **Current Status:** Milestones 0–9 completed on `main` (verified in PostgreSQL 16 & Playwright CI; live cloud deployment not yet executed). Core FastAPI service, Alembic migrations `0001`–`0019`, PydanticAI execution runtime, tracing & cost intelligence, default-deny tool guardrails, evaluation suites, durable worker orchestration with separate queue/execution/reaper DB identities, Next.js 16.5.3 console, multi-tenant `FORCE RLS`, and proactive alerting/SSRF-safe webhooks are implemented. See the [Development Roadmap](docs/development-roadmap.md) and [M9 Acceptance Audit](docs/M9_ACCEPTANCE_AUDIT.md).

## Technology Stack

- **Backend:** Python 3.12+, FastAPI, Pydantic v2, pydantic-settings, SQLAlchemy 2.0, Alembic, psycopg 3, Pytest
- **Frontend:** Next.js 16.5.3, TypeScript, Tailwind CSS, Vitest 5.1.2, Zod 4.6.7, Playwright
- **AI Layer:** PydanticAI (`pydantic-ai-slim`), LLM provider abstraction (`test`, `openai`, `anthropic`), structured outputs
- **Infrastructure:** Docker, Docker Compose, PostgreSQL 16, OpenTelemetry (planned), Redis (deferred until needed)

## Repository Structure

```text
AEGIS/
├── README.md
├── .env.example
├── docker-compose.yml
├── docs/
│   ├── architecture.md
│   ├── technical-specification.md
│   ├── development-roadmap.md
│   └── adr/
│       ├── 0001-modular-monolith-backend.md
│       ├── 0002-postgresql-sqlalchemy-alembic.md
│       └── 0003-pydantic-settings-and-strict-typing.md
└── backend/
    ├── pyproject.toml
    ├── alembic.ini
    ├── alembic/
    │   ├── env.py
    │   ├── script.py.mako
    │   └── versions/
    ├── app/
    │   ├── __init__.py
    │   ├── main.py
    │   ├── api/
    │   │   ├── __init__.py
    │   │   └── routes/
    │   │       ├── __init__.py
    │   │       └── health.py
    │   ├── core/
    │   │   ├── __init__.py
    │   │   └── config.py
    │   ├── db/
    │   │   ├── __init__.py
    │   │   ├── base.py
    │   │   └── session.py
    │   └── schemas/
    │       ├── __init__.py
    │       └── health.py
    └── tests/
        ├── __init__.py
        ├── conftest.py
        └── test_health.py
```

## Local Setup

### 1. Configure Environment Variables

Copy `.env.example` to `.env` at the repository root (and/or `backend/.env` if running commands directly inside `backend/`):

```bash
cp .env.example .env
```

Review `.env` and set `DATABASE_URL` and any environment-specific settings. Never commit `.env` or real credentials.

### 2. Start PostgreSQL with Docker Compose

```bash
docker compose up -d postgres
```

### 3. Install Backend Dependencies

Using `uv` (recommended):

```bash
cd backend
uv venv
uv pip install -e ".[dev]"
```

Or using `pip`:

```bash
cd backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

### 4. Run Database Migrations

```bash
cd backend
alembic upgrade head
```

### 5. Run the API Server

```bash
cd backend
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### 6. Run the Durable Background Worker

```bash
cd backend
uv run python -m app.orchestration.worker
```

### 7. Run the Enterprise Web Console (`frontend/`)

```bash
cd frontend
cp .env.example .env.local
npm ci
npm run dev
```

Open `http://localhost:3000` and sign in with an email/password account (or create one on `/login`, or bootstrap an initial Organization and Owner via `cd backend && uv run python -m app.cli.bootstrap --org-name "My Org" --org-slug my-org --email owner@example.com --full-name "Owner"` with `AEGIS_BOOTSTRAP_PASSWORD` set; see [Frontend Development Guide](docs/frontend-development.md) and [M7.1 Verification Report](docs/m7-1-verification-report.md)). Console login enforces Argon2id password hashing, PostgreSQL-backed rate limiting (`0010_console_auth_state`), user/organization session binding (`0011_identity_organization_foundation`), and `Origin`/`Host` CSRF protection.

Verify the endpoints:
- `GET http://localhost:8000/health` — Service liveness information
- `GET http://localhost:8000/ready` — Application and PostgreSQL readiness check
- `GET http://localhost:8000/health/orchestration` — Overall orchestration health (PostgreSQL + active worker fleet)
- `GET http://localhost:8000/docs` — Interactive OpenAPI documentation (enabled in non-production environments)
- `POST http://localhost:8000/api/v1/jobs` — Submit durable background `agent_execution` or `evaluation_execution` jobs (`202 Accepted`; resumed evaluations preserve their original `deadline_at` and `suite_token_budget`)

### 6. Run Tests

```bash
cd backend
pytest
```

## Documentation

- [Architecture](docs/architecture.md)
- [Technical Specification](docs/technical-specification.md)
- [Development Roadmap](docs/development-roadmap.md)
- [Architecture Decision Records](docs/adr/)
