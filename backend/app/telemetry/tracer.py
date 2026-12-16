"""In-process OpenTelemetry-compatible trace and span collector."""

import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class SpanRecord(BaseModel):
    """Captured span for a single execution stage."""

    span_id: str
    parent_span_id: str | None = None
    trace_id: str
    operation_name: str
    started_at: datetime
    ended_at: datetime
    duration_ms: float = Field(ge=0.0)
    status: Literal["ok", "error"]
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExecutionTracer:
    """Collects hierarchical spans for a single AgentRun."""

    def __init__(self) -> None:
        self.trace_id: str = uuid.uuid4().hex
        self.root_span_id: str = uuid.uuid4().hex[:16]
        self.started_at: datetime = datetime.now(UTC)
        self._perf_start: float = time.perf_counter()
        self._spans: list[SpanRecord] = []

    @contextmanager
    def span(
        self,
        operation_name: str,
        *,
        parent_span_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Time an execution stage and record a SpanRecord."""
        span_id = uuid.uuid4().hex[:16]
        resolved_parent = parent_span_id if parent_span_id is not None else self.root_span_id
        span_meta: dict[str, Any] = dict(metadata) if metadata else {}
        started_at = datetime.now(UTC)
        perf_begin = time.perf_counter()
        span_status: Literal["ok", "error"] = "ok"

        try:
            yield span_meta
        except Exception as exc:
            span_status = "error"
            span_meta["error_type"] = type(exc).__name__
            raise
        finally:
            ended_at = datetime.now(UTC)
            duration_ms = round((time.perf_counter() - perf_begin) * 1000.0, 3)
            self._spans.append(
                SpanRecord(
                    span_id=span_id,
                    parent_span_id=resolved_parent,
                    trace_id=self.trace_id,
                    operation_name=operation_name,
                    started_at=started_at,
                    ended_at=ended_at,
                    duration_ms=max(0.0, duration_ms),
                    status=span_status,
                    metadata=span_meta,
                )
            )

    def finalize_root_span(
        self,
        *,
        status: Literal["ok", "error"],
        metadata: dict[str, Any] | None = None,
    ) -> tuple[datetime, float, list[SpanRecord]]:
        """Finalize the root span and return (ended_at, total_duration_ms, all_spans)."""
        ended_at = datetime.now(UTC)
        total_duration_ms = max(
            0.0,
            round((time.perf_counter() - self._perf_start) * 1000.0, 3),
        )
        root_span = SpanRecord(
            span_id=self.root_span_id,
            parent_span_id=None,
            trace_id=self.trace_id,
            operation_name="agent_execution",
            started_at=self.started_at,
            ended_at=ended_at,
            duration_ms=total_duration_ms,
            status=status,
            metadata=dict(metadata) if metadata else {},
        )
        return ended_at, total_duration_ms, [root_span, *self._spans]
