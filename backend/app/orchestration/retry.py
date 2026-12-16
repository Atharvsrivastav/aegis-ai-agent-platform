"""Retry policy, exponential backoff with jitter, and failure classification."""

import random
from dataclasses import dataclass

from sqlalchemy.exc import OperationalError

from app.orchestration.states import (
    RETRYABLE_FAILURE_CATEGORIES,
    JobFailureCategory,
)


@dataclass(frozen=True)
class RetryPolicy:
    """Configurable exponential backoff policy for durable jobs."""

    base_delay_seconds: float = 2.0
    max_delay_seconds: float = 60.0
    jitter_ratio: float = 0.25

    def __post_init__(self) -> None:
        if self.base_delay_seconds <= 0:
            raise ValueError("base_delay_seconds must be positive.")
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueError("max_delay_seconds must be >= base_delay_seconds.")
        if not (0.0 <= self.jitter_ratio <= 1.0):
            raise ValueError("jitter_ratio must be between 0.0 and 1.0.")


def compute_backoff_seconds(
    attempt: int,
    *,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    jitter_ratio: float = 0.25,
    rng: random.Random | None = None,
) -> float:
    """Compute exponential backoff delay: min(base_delay * 2**(attempt-1), max_delay) + jitter."""
    effective_attempt = max(1, attempt)
    raw_delay = min(base_delay * (2 ** (effective_attempt - 1)), max_delay)
    if jitter_ratio <= 0.0:
        return float(raw_delay)
    random_gen = rng or random.SystemRandom()
    jitter_span = raw_delay * jitter_ratio
    jittered = raw_delay + random_gen.uniform(0.0, jitter_span)
    return float(min(jittered, max_delay * (1.0 + jitter_ratio)))


def is_retryable_category(category: str) -> bool:
    """Return True only for explicitly retryable job failure categories."""
    return category in RETRYABLE_FAILURE_CATEGORIES


def classify_runtime_error_category(
    error_category: str | None,
    error_message: str | None = None,
) -> JobFailureCategory:
    """Map AgentRun / EvaluationRun error categories into job failure taxonomy."""
    msg = (error_message or "").lower()
    if error_category == "timeout":
        return "provider_timeout"
    if error_category == "budget_exceeded":
        return "budget_exceeded"
    if error_category == "validation_error":
        return "validation_error"
    if error_category == "tool_permission_denied":
        return "tool_permission_denied"
    if error_category == "provider_auth_error":
        return "provider_auth_error"
    if error_category == "provider_error":
        if "rate limit" in msg or "429" in msg:
            return "provider_rate_limited"
        return "transient_provider_error"
    if error_category == "worker_interrupted":
        return "worker_interrupted"
    if error_category == "database_transient_error":
        return "database_transient_error"
    return "permanent_failure"


def classify_exception(exc: BaseException) -> JobFailureCategory:
    """Classify an unhandled Python exception into a safe JobFailureCategory."""
    if isinstance(exc, TimeoutError):
        return "provider_timeout"
    if isinstance(exc, OperationalError):
        return "database_transient_error"
    if isinstance(exc, ValueError):
        return "validation_error"
    return "permanent_failure"
