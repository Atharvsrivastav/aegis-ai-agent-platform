# AEGIS Development Roadmap

## Milestone 0: Backend Foundation (Current)
- [x] Architecture documentation and initial ADRs
- [x] FastAPI application skeleton (`create_app`, lifespan, typed config)
- [x] PostgreSQL Docker Compose configuration and `.env.example`
- [x] SQLAlchemy 2.0 connection management and Alembic baseline
- [x] `GET /health` and `GET /ready` endpoints
- [x] Initial Pytest suite

## Milestone 1: Agent Execution Core & Provider Abstraction
- Design and implement `AgentDefinition` and `AgentRun` domain models + Alembic migrations.
- Integrate PydanticAI with a clean LLM provider abstraction and structured output schemas.
- Implement `POST /api/v1/agents/runs` and `GET /api/v1/agents/runs/{run_id}`.
- Enforce per-run timeout and token budget limits.

## Milestone 2: Execution Tracing & Cost Accounting
- Instrument agent steps, LLM calls, and tool invocations with OpenTelemetry.
- Persist structured execution traces and token/cost breakdowns in PostgreSQL.
- Expose trace query endpoints for step-by-step inspection.

## Milestone 3: Tool Permission & Security Guardrails
- Implement default-deny tool registry and per-agent permission policies.
- Validate tool arguments with Pydantic schemas before execution.
- Add audit logging for allowed and denied tool calls.

## Milestone 4: Output Evaluation & Failure Analysis
- Build deterministic and LLM-as-judge evaluator pipelines.
- Classify failures (timeout, policy denial, schema validation error, provider error).
- Introduce Redis only if asynchronous job queueing or rate-limiting requires it.

## Milestone 5: Web Console (Next.js)
- Scaffold Next.js + TypeScript + Tailwind CSS + shadcn/ui frontend.
- Build trace timeline viewer, cost analytics, and tool policy management views.
