# ADR-0005: Milestone 2 Execution Tracing, Span Instrumentation, and Cost Intelligence

- **Status:** Accepted
- **Date:** 2026-12-17

## Context

Milestone 1 introduced bounded PydanticAI execution (`AgentDefinition` and `AgentRun`), but lacked step-level timing visibility, OpenTelemetry-compatible trace/span correlation, versioned model pricing, and reliability/latency metric aggregation.

## Decision

1. **PostgreSQL-Persisted Trace & Span Model**: Introduce `ExecutionTrace` (1:1 with `AgentRun`, keyed by a 32-char hex `trace_id`) and `ExecutionSpan` (1:N with `ExecutionTrace`, keyed by 16-char hex `span_id` with `parent_span_id`) stored in PostgreSQL rather than adding external OTLP collectors, Kafka, or Redis in Milestone 2.
2. **Stage-Level Span Instrumentation**: Instrument meaningful lifecycle stages (`agent_execution` root span, `agent_initialization`, `provider_resolution`, `model_invocation`, `structured_output_validation`, `token_usage_collection`, `cost_calculation`, and `database_persistence`) with UTC timestamps, `duration_ms`, `status`, and safe non-secret metadata (excluding prompts and model outputs by default).
3. **Versioned, Currency-Safe, Non-Fabricated Cost Accounting**: Introduce `ModelPricing` keyed uniquely by `(provider, model_name, pricing_version)`. The `test` provider records deterministic `0.000000` USD; live providers (`openai`, `anthropic`) only compute `estimated_input_cost`, `estimated_output_cost`, and `total_estimated_cost` when an active `ModelPricing` row exists with `effective_from <= calculation_timestamp`—otherwise remaining `null`. Aggregations never sum across currencies (`costs_by_currency` / `totals_by_currency` group strictly by `currency`), and `cost_per_priced_successful_execution` divides only by `priced_successful_executions` so unpriced runs do not dilute cost-per-success. Historical traces retain their `pricing_version` and calculated estimates independently of future pricing updates.
4. **Database Aggregation for Reliability Metrics**: Compute counts, token sums, and averages in SQL (`COUNT`, `SUM`, `AVG`, `CASE`) and compute P50/P95 latency percentiles cleanly without fabricating values on empty or partially priced datasets.

## Consequences

- **Positive:** Complete end-to-end execution reconstructability per run; auditable historical cost snapshots; zero external telemetry infrastructure overhead.
- **Negative:** Trace/span writes share the primary PostgreSQL database; P50/P95 percentile calculation on SQLite test DBs falls back to ordered scalar reads when `percentile_cont` is unavailable.
- **Reversibility:** `ExecutionTrace` and `ExecutionSpan` IDs use standard W3C/OpenTelemetry hex lengths, enabling straightforward OTLP export in future milestones.
