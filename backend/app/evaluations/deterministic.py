"""Deterministic, reproducible output evaluators."""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.runtime.schemas import StructuredAgentOutput

_QUANTIZE_4 = Decimal("0.0001")


class DeterministicAssertions(BaseModel):
    """Schema-validated deterministic assertions for an EvaluationCase."""

    model_config = ConfigDict(extra="forbid")

    required_fields: list[str] = Field(default_factory=list, max_length=20)
    required_keywords: list[str] = Field(default_factory=list, max_length=20)
    forbidden_keywords: list[str] = Field(default_factory=list, max_length=20)
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    max_latency_ms: float | None = Field(default=None, gt=0.0)
    max_tokens: int | None = Field(default=None, ge=1)
    exact_answer: str | None = None


class DeterministicEvalResult(BaseModel):
    """Structured outcome from deterministic evaluation."""

    passed: bool
    score: Decimal
    checks: list[dict[str, Any]] = Field(default_factory=list)
    failed_reasons: list[str] = Field(default_factory=list)


def evaluate_deterministic(
    *,
    output: dict[str, Any] | None,
    expected_output: dict[str, Any] | None,
    assertions: DeterministicAssertions,
    latency_ms: float,
    total_tokens: int,
) -> DeterministicEvalResult:
    """Run deterministic schema, field, keyword, expected-output, and budget checks."""
    checks: list[dict[str, Any]] = []
    failed_reasons: list[str] = []

    if output is None:
        return DeterministicEvalResult(
            passed=False,
            score=Decimal("0.0000"),
            checks=[{"name": "structured_output_schema", "passed": False}],
            failed_reasons=["Target agent produced no structured output."],
        )

    try:
        parsed = StructuredAgentOutput.model_validate(output)
        checks.append({"name": "structured_output_schema", "passed": True})
    except ValidationError:
        checks.append({"name": "structured_output_schema", "passed": False})
        failed_reasons.append("Output failed StructuredAgentOutput schema validation.")
        return DeterministicEvalResult(
            passed=False,
            score=Decimal("0.0000"),
            checks=checks,
            failed_reasons=failed_reasons,
        )

    for field_name in assertions.required_fields:
        val = output.get(field_name)
        ok = val is not None and (not isinstance(val, str) or len(val.strip()) > 0)
        checks.append({"name": f"required_field:{field_name}", "passed": ok})
        if not ok:
            failed_reasons.append(f"Missing or empty required field '{field_name}'.")

    searchable_text = f"{parsed.summary}\n{parsed.answer}".lower()
    for kw in assertions.required_keywords:
        ok = kw.lower() in searchable_text
        checks.append({"name": f"required_keyword:{kw}", "passed": ok})
        if not ok:
            failed_reasons.append(f"Required keyword '{kw}' not found in output.")

    for kw in assertions.forbidden_keywords:
        ok = kw.lower() not in searchable_text
        checks.append({"name": f"forbidden_keyword:{kw}", "passed": ok})
        if not ok:
            failed_reasons.append(f"Forbidden keyword '{kw}' found in output.")

    if assertions.min_confidence is not None:
        ok = parsed.confidence >= assertions.min_confidence
        checks.append({"name": "min_confidence", "passed": ok})
        if not ok:
            failed_reasons.append(
                f"Confidence {parsed.confidence} < min_confidence {assertions.min_confidence}."
            )

    if assertions.exact_answer is not None:
        ok = parsed.answer.strip() == assertions.exact_answer.strip()
        checks.append({"name": "exact_answer", "passed": ok})
        if not ok:
            failed_reasons.append("Answer did not match exact_answer.")

    if expected_output is not None:
        all_match = all(output.get(k) == v for k, v in expected_output.items())
        checks.append({"name": "expected_output_match", "passed": all_match})
        if not all_match:
            failed_reasons.append("Output did not match expected_output fields.")

    if assertions.max_latency_ms is not None:
        ok = latency_ms <= assertions.max_latency_ms
        checks.append({"name": "max_latency_ms", "passed": ok})
        if not ok:
            failed_reasons.append(
                f"Latency {latency_ms}ms exceeded max_latency_ms {assertions.max_latency_ms}ms."
            )

    if assertions.max_tokens is not None:
        ok = total_tokens <= assertions.max_tokens
        checks.append({"name": "max_tokens", "passed": ok})
        if not ok:
            failed_reasons.append(
                f"Token usage {total_tokens} exceeded max_tokens {assertions.max_tokens}."
            )

    passed_count = sum(1 for c in checks if c["passed"])
    score = (Decimal(passed_count) / Decimal(len(checks))).quantize(_QUANTIZE_4)
    return DeterministicEvalResult(
        passed=len(failed_reasons) == 0,
        score=score,
        checks=checks,
        failed_reasons=failed_reasons,
    )
