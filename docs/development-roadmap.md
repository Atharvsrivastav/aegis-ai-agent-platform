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

## Milestone 2: Execution Tracing & Cost Accounting
- [x] Persist structured `ExecutionTrace` and hierarchical `ExecutionSpan` records per run
- [x] Implement versioned `ModelPricing` cost accounting without fabricated pricing
- [x] Expose authenticated `/api/v1/observability/*` trace, cost, and reliability metrics endpoints

## Milestone 3: Tool Permission & Security Guardrails
- [x] Implement default-deny `ToolRegistry` (`echo`, `utc_now`, `text_stats`, AST-only `safe_math`)
- [x] Enforce per-agent `ToolPolicy`, per-run call limits, and strict Pydantic argument schemas
- [x] Persist immutable `ToolAuditLog` records and `tool_invocation:<name>` spans for allowed/denied calls

## Milestone 4: Output Evaluation & Failure Analysis (Design Finalized — Implementation Next)
- [x] Finalize architecture, threat model, and schema design ([ADR-0007](adr/0007-output-evaluation-and-failure-analysis.md))
- [ ] Implement `EvaluationDataset`, `EvaluationCase`, `EvaluationRun`, and `EvaluationResult` models + migration `0005_eval_suites_results`
- [ ] Build deterministic evaluators + isolated tool-free LLM-as-judge evaluator
- [ ] Implement canonical failure taxonomy classifier and `/api/v1/evaluations/*` APIs
- [ ] Add unit and PostgreSQL 16 integration tests

## Milestone 5: Web Console (Next.js)
- Scaffold Next.js + TypeScript + Tailwind CSS + shadcn/ui frontend.
- Build trace timeline viewer, cost analytics, and tool policy management views.
