"""Durable job lifecycle states, legal transitions, and failure classification."""

from typing import Literal

JobStatus = Literal[
    "queued",
    "scheduled",
    "running",
    "retrying",
    "succeeded",
    "failed",
    "cancelled",
    "dead_letter",
]

JOB_STATUSES: tuple[JobStatus, ...] = (
    "queued",
    "scheduled",
    "running",
    "retrying",
    "succeeded",
    "failed",
    "cancelled",
    "dead_letter",
)

TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled", "dead_letter"}
)

CLAIMABLE_JOB_STATUSES: tuple[str, ...] = ("queued", "scheduled", "retrying")

LEGAL_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled", "scheduled"}),
    "scheduled": frozenset({"running", "cancelled", "queued"}),
    "running": frozenset({"succeeded", "failed", "retrying", "cancelled", "dead_letter"}),
    "retrying": frozenset({"running", "cancelled", "dead_letter"}),
    "succeeded": frozenset(),
    "failed": frozenset({"queued", "scheduled"}),
    "cancelled": frozenset(),
    "dead_letter": frozenset({"queued", "scheduled"}),
}

JobFailureCategory = Literal[
    "transient_provider_error",
    "provider_rate_limited",
    "provider_timeout",
    "worker_interrupted",
    "database_transient_error",
    "validation_error",
    "tool_permission_denied",
    "provider_auth_error",
    "budget_exceeded",
    "permanent_failure",
]

RETRYABLE_FAILURE_CATEGORIES: frozenset[str] = frozenset(
    {
        "transient_provider_error",
        "provider_rate_limited",
        "provider_timeout",
        "worker_interrupted",
        "database_transient_error",
    }
)

NON_RETRYABLE_FAILURE_CATEGORIES: frozenset[str] = frozenset(
    {
        "validation_error",
        "tool_permission_denied",
        "provider_auth_error",
        "budget_exceeded",
        "permanent_failure",
    }
)


class InvalidJobTransitionError(ValueError):
    """Raised when an illegal ExecutionJob status transition is attempted."""


def validate_job_transition(current_status: str, target_status: str) -> None:
    """Validate that transitioning from current_status to target_status is legal."""
    allowed = LEGAL_TRANSITIONS.get(current_status)
    if allowed is None or target_status not in allowed:
        raise InvalidJobTransitionError(
            f"Illegal job status transition: '{current_status}' -> '{target_status}'."
        )
