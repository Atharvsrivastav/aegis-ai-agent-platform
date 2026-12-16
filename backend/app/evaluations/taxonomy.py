"""Canonical failure taxonomy aligned with runtime and tool guardrails."""

from typing import Literal, get_args

FailureCategory = Literal[
    "timeout",
    "budget_exceeded",
    "validation_error",
    "tool_permission_denied",
    "provider_auth_error",
    "provider_error",
    "internal_error",
    "evaluator_assertion_failed",
    "judge_execution_failed",
]

_KNOWN_ERROR_CATEGORIES: frozenset[str] = frozenset(get_args(FailureCategory))


def classify_failure(
    *,
    run_status: str,
    run_error_category: str | None,
    judge_failed: bool,
    deterministic_passed: bool,
) -> FailureCategory | None:
    """Classify a single evaluation case outcome into the canonical FailureCategory."""
    if run_status == "timed_out":
        return "timeout"

    if run_status != "completed":
        if run_error_category in _KNOWN_ERROR_CATEGORIES:
            return run_error_category  # type: ignore[return-value]
        return "internal_error"

    if judge_failed:
        return "judge_execution_failed"

    if not deterministic_passed:
        return "evaluator_assertion_failed"

    return None
