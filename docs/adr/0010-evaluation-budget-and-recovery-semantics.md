# ADR 0010: Persistent Evaluation Deadlines and Resume Budget Semantics

- **Status:** Accepted
- **Date:** 2026-12-17
- **Milestone:** 5.2 — Evaluation Budget Integrity & Recovery Edge Cases

## Context

In M5.1, `run_evaluation_suite(existing_run_id=...)` enabled resuming interrupted `EvaluationRun`s across `DurableWorker` retries. However, the suite deadline was computed in-memory via `time.perf_counter() + suite_deadline_seconds`, causing every retry or worker restart to grant a fresh deadline window.

## Decisions

### 1. Persistent UTC `deadline_at` on `EvaluationRun`

- `EvaluationRun` persists `deadline_at: DateTime(timezone=True)` and `recovery_count: Integer` (migration `0009_eval_deadline_and_recovery`).
- `deadline_at` is computed once when the `EvaluationRun` transitions to `running` on its initial attempt: `started_at + timedelta(seconds=suite_deadline_seconds)`.
- During any retry or recovery (`existing_run_id is not None`), `deadline_at` is **never extended**. Remaining wall-clock budget is always `(deadline_at - now_utc).total_seconds()`.
- If `deadline_at` has already expired before or during resume, unexecuted cases are marked `executed: False` with `failure_category="timeout"` and the run is finalized without invoking further agents or judges.

### 2. Token Budget Continuity & Judge Pre-Checks

- On resume, `cumulative_tokens` is initialized from persisted `eval_run.total_tokens`, and `evaluator_config` is loaded from `eval_run.evaluator_config` (preserving original `suite_token_budget` and `judge` settings).
- Before both `execute_agent_run` and `run_llm_judge`, remaining time and remaining tokens are checked. If `remaining_time <= 0` or `remaining_tokens <= 0`, no provider call is made.
- If either the target agent or LLM-as-judge fails due to the suite's remaining token cap (`budget_exceeded`), `suite_budget_exhausted` halts all subsequent cases.

### 3. Timeout Classification & Non-Retryable Suite Expiration

- Suite deadline expiration (`eval_run.deadline_at <= now_utc` or `eval_run.status == "timed_out"`) is treated as a terminal suite-level boundary, **not** a transient `provider_timeout`. `handle_evaluation_execution` classifies it as non-retryable (`permanent_failure`) so `DurableWorker` does not re-queue an expired evaluation.
- Individual provider timeouts within an active suite deadline remain distinguishable at the `AgentRun` / `EvaluationResult` level.

### 4. Concurrency & Transaction Boundaries

- `EvaluationRun` rows are locked briefly with `SELECT ... FOR UPDATE` only during state initialization/recovery/finalization—never across external LLM HTTP requests.
- `ExecutionJob` lease ownership (`worker_id` + `SKIP LOCKED`) prevents two workers from resuming the same job concurrently, and `uq_eval_result_run_case` prevents duplicate `EvaluationResult` rows.

## Consequences

- Original wall-clock and token budgets are strictly bounded across crashes, lease expirations, and worker restarts.
- External provider calls remain at-least-once if a worker crashes mid-LLM-call; database state and completed cases remain consistent and deduplicated.
