# AEGIS Development Roadmap

## Milestone 0: Backend Foundation
- [x] Architecture documentation and initial ADRs
- [x] FastAPI application skeleton (`create_app`, lifespan, typed config)
- [x] PostgreSQL Docker Compose configuration and `.env.example`
- [x] SQLAlchemy 2.0 connection management and Alembic baseline
- [x] `GET /health` and `GET /ready` endpoints
- [x] Initial Pytest suite

## Milestone 1: Agent Execution Core & Provider Abstraction
- [x] Design and implement `AgentDefinition` and `AgentRun` domain models + Alembic migrations
- [x] Integrate PydanticAI with LLM provider abstraction (`test`, `openai`, `anthropic`) and structured output schemas
- [x] Implement `POST/GET /api/v1/agents` and `POST/GET /api/v1/agents/runs` with pagination
- [x] Enforce per-run timeout, input size limits, and token budget limits

## Milestone 2: Execution Tracing & Cost Accounting (Current)
- [x] Persist structured `ExecutionTrace` and hierarchical `ExecutionSpan` records per run
- [x] Implement versioned `ModelPricing` cost accounting without fabricated pricing
- [x] Expose authenticated `/api/v1/observability/*` trace, cost, and reliability metrics endpoints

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
