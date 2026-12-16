# ADR-0007: Milestone 4 Output Evaluation, Regression Suites & Failure Analysis

- **Status:** Accepted (Design Finalized; Implementation Pending)
- **Date:** 2026-12-17

## Context

AEGIS now supports bounded agent execution (Milestone 1), OpenTelemetry-compatible tracing and currency-safe cost intelligence (Milestone 2), and default-deny tool guardrails with audit logging (Milestone 3). To measure output quality systematically, detect regressions across model/prompt changes, and classify failure modes, AEGIS requires an evaluation and failure-analysis subsystem within the existing modular monolith.

## Threat Model & Data-Integrity Controls

1. **LLM-as-Judge Isolation & Zero Tool Access**:
   - Untrusted agent outputs passed to an LLM judge could contain prompt injections attempting to hijack judge scoring or invoke tools.
   - *Control*: Deterministic evaluators are preferred by default. When LLM-as-judge is explicitly enabled in `evaluator_config`, the judge runs with `tool_guard=None` (`tools=[]` guaranteed—zero access to `ToolRegistry`), uses a dedicated `JudgeVerdict` structured output schema (`passed`, `score`, `reasoning`), and is bounded by `AgentExecutor` timeout and `Settings.max_allowed_total_tokens`.
2. **Preventing Evaluation Data Leakage into Agent Execution**:
   - Passing ground-truth `expected_output`, `assertions`, or `rubric` into the target agent's prompt/context would invalidate benchmarks and leak test answers.
   - *Control*: Target agent execution receives **only** `EvaluationCase.input_prompt` and `EvaluationCase.input_context`. Expected outputs and assertion rules remain strictly isolated inside the evaluation service after `AgentRun` completes.
3. **Evaluation Reproducibility & Dataset Versioning**:
   - Mutating a dataset or agent definition after an evaluation run makes historical comparisons invalid.
   - *Control*: `EvaluationDataset` enforces a unique `(name, version)` pair. Once an `EvaluationRun` references a dataset version, its cases are locked against mutation (new edits require creating a new dataset version). `EvaluationRun` snapshots `agent_id`, `dataset_id`, `dataset_version`, `agent_model_provider`, `agent_model_name`, `agent_configuration_snapshot`, and `evaluator_config`.
4. **Token & Cost Budgets (Credit Abuse Prevention)**:
   - Unbounded regression suites could exhaust provider credits.
   - *Control*: `EvaluationRun` enforces `max_cases_per_run` (capped at `50`), optional suite-level `max_total_tokens_budget` (halting remaining cases as `budget_exceeded` if exhausted), and `X-API-Key` authentication on all endpoints. Costs are aggregated using Milestone 2's currency-safe `CurrencyCostSummary` (never summing across currencies).
5. **Failure Taxonomy Consistency**:
   - Failure categories must align 1:1 with Milestone 1/3 `ErrorCategory` (`timeout`, `budget_exceeded`, `validation_error`, `tool_permission_denied`, `provider_auth_error`, `provider_error`, `internal_error`) plus evaluation-specific `evaluator_assertion_failed` and `judge_execution_failed`.

## Schema & Migration Design (Planned Revision `0005_eval_suites_results`)

- Revision ID `0005_eval_suites_results` (24 chars, within PostgreSQL's 32-char `alembic_version.version_num` limit).
- **`evaluation_datasets`**: `id` (UUID PK), `name` (`String(120)`), `version` (`Integer >= 1`), `description`, `is_immutable` (`Boolean`), `created_at` (UTC). Unique `(name, version)`.
- **`evaluation_cases`**: `id` (UUID PK), `dataset_id` (FK → `evaluation_datasets.id`, `ON DELETE CASCADE`), `case_key` (`String(120)`), `input_prompt` (`Text`), `input_context` (`JSON`/`JSONB`), `expected_output` (`JSON`/`JSONB`, nullable), `assertions` (`JSON`/`JSONB`), `created_at` (UTC). Unique `(dataset_id, case_key)`.
- **`evaluation_runs`**: `id` (UUID PK), `dataset_id` (FK → `evaluation_datasets.id`, `ON DELETE RESTRICT`), `agent_id` (FK → `agent_definitions.id`, `ON DELETE RESTRICT`), `status` (`pending`, `running`, `completed`, `failed`), `dataset_version` (`Integer`), `agent_snapshot` (`JSON`/`JSONB`), `evaluator_config` (`JSON`/`JSONB`), `total_cases`, `passed_cases`, `failed_cases`, `pass_rate` (`Float`), `total_tokens` (`Integer`), `costs_by_currency` (`JSON`/`JSONB`), `started_at`, `completed_at`, `created_at` (UTC).
- **`evaluation_results`**: `id` (UUID PK), `evaluation_run_id` (FK → `evaluation_runs.id`, `ON DELETE CASCADE`), `case_id` (FK → `evaluation_cases.id`, `ON DELETE RESTRICT`), `agent_run_id` (FK → `agent_runs.id`, `ON DELETE RESTRICT`), `trace_id` (`String(64)`, nullable, indexed), `passed` (`Boolean`), `score` (`Numeric(6, 4)`), `failure_category` (`String(64)`, nullable, indexed), `details` (`JSON`/`JSONB`), `created_at` (UTC).

## Consequences

- **Positive:** Fully reproducible regression suites; strict isolation between ground-truth answers and agent execution; zero tool access for LLM judges; consistent failure taxonomy across runtime, tools, and evaluations.
- **Negative:** Synchronous `EvaluationRun` execution over `POST /api/v1/evaluations/runs` must be bounded by `max_cases_per_run` and `Settings.max_execution_timeout_seconds` until async background workers are introduced.
