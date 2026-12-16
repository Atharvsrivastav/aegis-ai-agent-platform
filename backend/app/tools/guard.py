"""Default-deny tool permission and argument guardrail enforcement."""

import json
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tool import ToolAuditLog, ToolPolicy
from app.telemetry.tracer import ExecutionTracer
from app.tools.registry import DEFAULT_TOOL_REGISTRY, ToolRegistry


class ToolPermissionDeniedError(Exception):
    """Raised when a tool invocation is blocked by policy, schema, or budget."""


class ToolArgumentConstraints(BaseModel):
    """Optional policy-level constraints on tool arguments."""

    model_config = ConfigDict(extra="forbid")

    max_arg_bytes: int = Field(default=4096, ge=64, le=32768)
    blocked_substrings: list[str] = Field(default_factory=list, max_length=20)


def _summarize_arguments(raw_args: dict[str, Any]) -> dict[str, Any]:
    """Create a bounded, non-sensitive metadata summary of tool arguments."""
    serialized = json.dumps(raw_args, ensure_ascii=False, sort_keys=True, default=str)
    return {
        "keys": sorted(str(k) for k in raw_args),
        "byte_length": len(serialized.encode("utf-8")),
    }


class ToolGuard:
    """Enforces default-deny ToolPolicy rules, schema validation, and audit logging."""

    def __init__(
        self,
        *,
        db: Session,
        organization_id: uuid.UUID,
        agent_id: uuid.UUID,
        run_id: uuid.UUID,
        tracer: ExecutionTracer,
        registry: ToolRegistry = DEFAULT_TOOL_REGISTRY,
    ) -> None:
        self._db = db
        self._organization_id = organization_id
        self._agent_id = agent_id
        self._run_id = run_id
        self._tracer = tracer
        self._registry = registry
        self._call_counts: dict[str, int] = {}

    def _record_audit(
        self,
        *,
        tool_name: str,
        decision: Literal["allowed", "denied"],
        reason: str,
        arguments_summary: dict[str, Any],
        execution_status: Literal["succeeded", "failed", "blocked"],
        duration_ms: float,
    ) -> None:
        self._db.add(
            ToolAuditLog(
                organization_id=self._organization_id,
                run_id=self._run_id,
                agent_id=self._agent_id,
                trace_id=self._tracer.trace_id,
                tool_name=tool_name,
                decision=decision,
                reason=reason[:255],
                arguments_summary=arguments_summary,
                execution_status=execution_status,
                duration_ms=max(0.0, round(duration_ms, 3)),
            )
        )

    def _deny(
        self,
        *,
        tool_name: str,
        reason: str,
        arguments_summary: dict[str, Any],
        perf_start: float,
        exc_message: str | None = None,
    ) -> ToolPermissionDeniedError:
        elapsed = (time.perf_counter() - perf_start) * 1000.0
        self._record_audit(
            tool_name=tool_name,
            decision="denied",
            reason=reason,
            arguments_summary=arguments_summary,
            execution_status="blocked",
            duration_ms=elapsed,
        )
        return ToolPermissionDeniedError(exc_message or reason)

    def invoke(self, tool_name: str, raw_arguments: dict[str, Any]) -> dict[str, Any]:
        """Validate policy, budget, constraints, and schema before executing a tool."""
        perf_start = time.perf_counter()
        summary = _summarize_arguments(raw_arguments)

        spec = self._registry.get(tool_name)
        if spec is None:
            raise self._deny(
                tool_name=tool_name,
                reason="Tool is not registered in ToolRegistry.",
                arguments_summary=summary,
                perf_start=perf_start,
                exc_message=f"Tool '{tool_name}' is not registered.",
            )

        policy = self._db.scalar(
            select(ToolPolicy).where(
                ToolPolicy.organization_id == self._organization_id,
                ToolPolicy.agent_id == self._agent_id,
                ToolPolicy.tool_name == tool_name,
            )
        )
        if policy is None or not policy.is_active or policy.effect != "allow":
            reason = (
                "Denied by default-deny policy (no active allow rule)."
                if policy is None or not policy.is_active
                else "Explicitly denied by ToolPolicy."
            )
            raise self._deny(
                tool_name=tool_name,
                reason=reason,
                arguments_summary=summary,
                perf_start=perf_start,
            )

        current_calls = self._call_counts.get(tool_name, 0)
        if current_calls >= policy.max_calls_per_run:
            raise self._deny(
                tool_name=tool_name,
                reason=(
                    f"Per-run tool call limit ({policy.max_calls_per_run}) "
                    f"exceeded for '{tool_name}'."
                ),
                arguments_summary=summary,
                perf_start=perf_start,
            )

        constraints = ToolArgumentConstraints.model_validate(
            policy.argument_constraints or {}
        )
        serialized = json.dumps(
            raw_arguments,
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        if len(serialized.encode("utf-8")) > constraints.max_arg_bytes:
            raise self._deny(
                tool_name=tool_name,
                reason=(
                    f"Tool arguments exceed max_arg_bytes ({constraints.max_arg_bytes})."
                ),
                arguments_summary=summary,
                perf_start=perf_start,
            )

        lowered_args = serialized.lower()
        for blocked in constraints.blocked_substrings:
            if blocked and blocked.lower() in lowered_args:
                raise self._deny(
                    tool_name=tool_name,
                    reason="Tool arguments contain a blocked substring.",
                    arguments_summary=summary,
                    perf_start=perf_start,
                )

        try:
            validated_args = spec.args_schema.model_validate(raw_arguments)
        except ValidationError as exc:
            raise self._deny(
                tool_name=tool_name,
                reason="Tool arguments failed schema validation.",
                arguments_summary=summary,
                perf_start=perf_start,
                exc_message=f"Invalid arguments for tool '{tool_name}'.",
            ) from exc

        self._call_counts[tool_name] = current_calls + 1
        try:
            with self._tracer.span(
                f"tool_invocation:{tool_name}",
                metadata={"tool_name": tool_name, "decision": "allowed"},
            ):
                output = spec.handler(validated_args)
        except Exception as exc:
            elapsed = (time.perf_counter() - perf_start) * 1000.0
            self._record_audit(
                tool_name=tool_name,
                decision="allowed",
                reason=f"Tool execution failed ({type(exc).__name__}).",
                arguments_summary=summary,
                execution_status="failed",
                duration_ms=elapsed,
            )
            raise

        elapsed = (time.perf_counter() - perf_start) * 1000.0
        self._record_audit(
            tool_name=tool_name,
            decision="allowed",
            reason="Allowed by active ToolPolicy.",
            arguments_summary=summary,
            execution_status="succeeded",
            duration_ms=elapsed,
        )
        return output
