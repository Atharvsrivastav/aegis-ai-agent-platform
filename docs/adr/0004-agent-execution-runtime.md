# ADR-0004: Milestone 1 Agent Execution Runtime & Provider Abstraction

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

AEGIS requires a typed, observable, and safe execution runtime for AI agents with persistent agent definitions, persistent run records, structured output validation, timeout/token-budget enforcement, and provider independence—without requiring live external LLM API keys in automated tests.

## Decision

1. **Runtime Framework**: Use **PydanticAI** (`pydantic-ai-slim`) as the core agent execution engine, leveraging `Agent` with `output_type` for strict structured output validation and `UsageLimits` for token budget enforcement.
2. **Provider Abstraction**: Wrap model resolution behind `app/runtime/providers.py`, mapping `(model_provider, model_name)` to PydanticAI model implementations (`test`, `openai`, `anthropic`). Provider API keys are read exclusively from environment variables via `Settings` (`SecretStr`) and are never stored in `AgentDefinition` or `AgentRun` database records.
3. **Deterministic Test Provider**: Provide a built-in `"test"` provider backed by PydanticAI's `FunctionModel` / `TestModel` so automated tests exercise real PydanticAI execution, structured output validation, token accounting, timeout handling, and error classification deterministically without external network calls.
4. **Execution Safety Boundaries**:
   - Synchronous HTTP request -> bounded `asyncio.wait_for` execution inside `POST /api/v1/agents/runs` (deferring async job queues/Redis until Milestone 2+).
   - Explicit status machine: `pending` -> `running` -> (`completed` | `failed` | `timed_out`). Cancellation is intentionally omitted until safe background task cancellation is implemented.
   - Zero arbitrary code execution and zero tool registration in Milestone 1 (tool registry & permissions are Milestone 3).

## Consequences

- **Positive:** End-to-end type safety from HTTP request to PydanticAI structured output to PostgreSQL persistence; deterministic, fast CI without API key secrets; clean separation between runtime and API layers.
- **Negative:** `POST /api/v1/agents/runs` blocks the HTTP request for the duration of the bounded run (capped by `MAX_EXECUTION_TIMEOUT_SECONDS`).
- **Reversibility:** `AgentExecutor` is decoupled from FastAPI routes, allowing future extraction to background workers or OpenTelemetry-instrumented pipelines in Milestone 2.
