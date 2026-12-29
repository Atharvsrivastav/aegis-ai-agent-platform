"""Service layer for observability traces, spans, cost intelligence, and metrics."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from app.models.observability import ExecutionSpan, ExecutionTrace, ModelPricing
from app.schemas.observability import (
    CostBreakdownItem,
    CostSummaryResponse,
    CurrencyCostSummary,
    ObservabilityHealthResponse,
    ReliabilityMetricsResponse,
)
from app.services.agent_service import get_agent

_QUANTIZE_6 = Decimal("0.000001")


class TraceNotFoundError(Exception):
    """Raised when an ExecutionTrace cannot be found."""


def _apply_trace_filters(
    stmt: Any,
    *,
    organization_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: str | None = None,
    model: str | None = None,
    status: str | None = None,
) -> Any:
    """Apply mandatory organization filter and optional filters to ExecutionTrace."""
    stmt = stmt.where(ExecutionTrace.organization_id == organization_id)
    if start_date is not None:
        stmt = stmt.where(ExecutionTrace.started_at >= start_date)
    if end_date is not None:
        stmt = stmt.where(ExecutionTrace.started_at <= end_date)
    if agent_id is not None:
        stmt = stmt.where(ExecutionTrace.agent_id == agent_id)
    if provider is not None:
        stmt = stmt.where(ExecutionTrace.provider == provider)
    if model is not None:
        stmt = stmt.where(ExecutionTrace.model == model)
    if status is not None:
        stmt = stmt.where(ExecutionTrace.status == status)
    return stmt


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    """Compute percentile via linear interpolation on a pre-sorted list."""
    n = len(sorted_values)
    if n == 0:
        return None
    if n == 1:
        return round(sorted_values[0], 3)
    rank = (n - 1) * (pct / 100.0)
    lower_idx = int(rank)
    upper_idx = min(lower_idx + 1, n - 1)
    fraction = rank - lower_idx
    interpolated = sorted_values[lower_idx] + fraction * (
        sorted_values[upper_idx] - sorted_values[lower_idx]
    )
    return round(interpolated, 3)


def _compute_costs_by_currency(
    db: Session,
    *,
    organization_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: str | None = None,
    model: str | None = None,
    status: str | None = None,
) -> list[CurrencyCostSummary]:
    """Aggregate priced execution costs grouped strictly by currency."""
    stmt = (
        select(
            ExecutionTrace.currency,
            func.count(ExecutionTrace.id),
            func.coalesce(
                func.sum(
                    case(
                        (ExecutionTrace.status == "completed", 1),
                        else_=0,
                    )
                ),
                0,
            ),
            func.sum(ExecutionTrace.total_estimated_cost),
            func.sum(
                case(
                    (
                        ExecutionTrace.status == "completed",
                        ExecutionTrace.total_estimated_cost,
                    ),
                    else_=None,
                )
            ),
        )
        .where(ExecutionTrace.total_estimated_cost.is_not(None))
        .group_by(ExecutionTrace.currency)
        .order_by(ExecutionTrace.currency.asc())
    )
    stmt = _apply_trace_filters(
        stmt,
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=status,
    )
    summaries: list[CurrencyCostSummary] = []
    for row in db.execute(stmt).all():
        priced_count = int(row[1] or 0)
        priced_success_count = int(row[2] or 0)
        total_cost = Decimal(str(row[3])).quantize(_QUANTIZE_6)
        successful_priced_cost = (
            Decimal(str(row[4])).quantize(_QUANTIZE_6) if row[4] is not None else None
        )
        per_priced_success = (
            (successful_priced_cost / Decimal(priced_success_count)).quantize(_QUANTIZE_6)
            if priced_success_count > 0 and successful_priced_cost is not None
            else None
        )
        summaries.append(
            CurrencyCostSummary(
                currency=str(row[0]),
                priced_executions=priced_count,
                priced_successful_executions=priced_success_count,
                total_estimated_cost=total_cost,
                cost_per_priced_successful_execution=per_priced_success,
            )
        )
    return summaries


def compute_reliability_metrics(
    db: Session,
    *,
    organization_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: str | None = None,
    model: str | None = None,
    status: str | None = None,
) -> ReliabilityMetricsResponse:
    """Aggregate reliability, latency, token, and currency-safe cost metrics."""
    agg_stmt = select(
        func.count(ExecutionTrace.id),
        func.coalesce(
            func.sum(case((ExecutionTrace.status == "completed", 1), else_=0)),
            0,
        ),
        func.coalesce(
            func.sum(
                case(
                    (ExecutionTrace.status.in_(("failed", "timed_out")), 1),
                    else_=0,
                )
            ),
            0,
        ),
        func.coalesce(
            func.sum(case((ExecutionTrace.status == "timed_out", 1), else_=0)),
            0,
        ),
        func.avg(ExecutionTrace.duration_ms),
        func.coalesce(func.sum(ExecutionTrace.total_tokens), 0),
        func.avg(ExecutionTrace.total_tokens),
        func.coalesce(
            func.sum(
                case(
                    (ExecutionTrace.total_estimated_cost.is_not(None), 1),
                    else_=0,
                )
            ),
            0,
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        (ExecutionTrace.status == "completed")
                        & (ExecutionTrace.total_estimated_cost.is_not(None)),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ),
    )
    agg_stmt = _apply_trace_filters(
        agg_stmt,
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=status,
    )
    row = db.execute(agg_stmt).one()

    total_executions = int(row[0] or 0)
    successful_executions = int(row[1] or 0)
    failed_executions = int(row[2] or 0)
    timeout_count = int(row[3] or 0)
    avg_latency_raw = row[4]
    total_tokens = int(row[5] or 0)
    avg_tokens_raw = row[6]
    priced_executions = int(row[7] or 0)
    priced_successful_executions = int(row[8] or 0)

    if total_executions == 0:
        return ReliabilityMetricsResponse(
            total_executions=0,
            successful_executions=0,
            failed_executions=0,
            timeout_count=0,
            success_rate=0.0,
            failure_rate=0.0,
            total_tokens=0,
            priced_executions=0,
            unpriced_executions=0,
            priced_successful_executions=0,
        )

    durations_stmt = select(ExecutionTrace.duration_ms).order_by(
        ExecutionTrace.duration_ms.asc()
    )
    durations_stmt = _apply_trace_filters(
        durations_stmt,
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=status,
    )
    sorted_durations = [float(val) for val in db.scalars(durations_stmt).all()]

    costs_by_currency = _compute_costs_by_currency(
        db,
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=status,
    )
    single_currency = costs_by_currency[0] if len(costs_by_currency) == 1 else None

    return ReliabilityMetricsResponse(
        total_executions=total_executions,
        successful_executions=successful_executions,
        failed_executions=failed_executions,
        timeout_count=timeout_count,
        success_rate=round(successful_executions / total_executions, 4),
        failure_rate=round(failed_executions / total_executions, 4),
        avg_latency_ms=round(float(avg_latency_raw), 3)
        if avg_latency_raw is not None
        else None,
        p50_latency_ms=_percentile(sorted_durations, 50.0),
        p95_latency_ms=_percentile(sorted_durations, 95.0),
        total_tokens=total_tokens,
        avg_tokens_per_execution=round(float(avg_tokens_raw), 2)
        if avg_tokens_raw is not None
        else None,
        priced_executions=priced_executions,
        unpriced_executions=total_executions - priced_executions,
        priced_successful_executions=priced_successful_executions,
        costs_by_currency=costs_by_currency,
        total_estimated_cost=(
            single_currency.total_estimated_cost if single_currency else None
        ),
        cost_per_priced_successful_execution=(
            single_currency.cost_per_priced_successful_execution
            if single_currency
            else None
        ),
        currency=single_currency.currency if single_currency else None,
    )


def list_observability_runs(
    db: Session,
    *,
    organization_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: str | None = None,
    model: str | None = None,
    status: str | None = None,
) -> tuple[list[ExecutionTrace], int]:
    """Return paginated ExecutionTrace summaries scoped to an organization."""
    count_stmt = _apply_trace_filters(
        select(func.count()).select_from(ExecutionTrace),
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=status,
    )
    total: int = db.scalar(count_stmt) or 0

    items_stmt = _apply_trace_filters(
        select(ExecutionTrace),
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=status,
    )
    items = list(
        db.scalars(
            items_stmt.order_by(ExecutionTrace.started_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def get_trace_by_run_id(
    db: Session,
    run_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> ExecutionTrace:
    """Fetch an organization-scoped ExecutionTrace and its ordered spans by run_id."""
    trace = db.scalar(
        select(ExecutionTrace)
        .options(selectinload(ExecutionTrace.spans))
        .where(
            ExecutionTrace.run_id == run_id,
            ExecutionTrace.organization_id == organization_id,
        )
    )
    if trace is None:
        raise TraceNotFoundError(f"ExecutionTrace for run '{run_id}' not found.")
    return trace


def get_trace_by_trace_id(
    db: Session,
    trace_id: str,
    *,
    organization_id: uuid.UUID,
) -> ExecutionTrace:
    """Fetch an organization-scoped ExecutionTrace and its ordered spans by trace_id."""
    trace = db.scalar(
        select(ExecutionTrace)
        .options(selectinload(ExecutionTrace.spans))
        .where(
            ExecutionTrace.trace_id == trace_id,
            ExecutionTrace.organization_id == organization_id,
        )
    )
    if trace is None:
        raise TraceNotFoundError(f"ExecutionTrace '{trace_id}' not found.")
    return trace


def get_agent_metrics(
    db: Session,
    agent_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> ReliabilityMetricsResponse:
    """Compute ReliabilityMetricsResponse scoped to an organization-owned agent."""
    get_agent(db, agent_id, organization_id=organization_id)
    return compute_reliability_metrics(
        db,
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
    )


def get_cost_summary(
    db: Session,
    *,
    organization_id: uuid.UUID,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> CostSummaryResponse:
    """Compute cost breakdown grouped by provider, model, pricing_version, and currency."""
    stmt = select(
        ExecutionTrace.provider,
        ExecutionTrace.model,
        ExecutionTrace.pricing_version,
        ExecutionTrace.currency,
        func.count(ExecutionTrace.id),
        func.coalesce(
            func.sum(
                case(
                    (ExecutionTrace.total_estimated_cost.is_not(None), 1),
                    else_=0,
                )
            ),
            0,
        ),
        func.coalesce(func.sum(ExecutionTrace.input_tokens), 0),
        func.coalesce(func.sum(ExecutionTrace.output_tokens), 0),
        func.coalesce(func.sum(ExecutionTrace.total_tokens), 0),
        func.sum(ExecutionTrace.total_estimated_cost),
    ).group_by(
        ExecutionTrace.provider,
        ExecutionTrace.model,
        ExecutionTrace.pricing_version,
        ExecutionTrace.currency,
    )
    stmt = _apply_trace_filters(
        stmt,
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
    )
    rows = db.execute(stmt).all()

    items: list[CostBreakdownItem] = []
    grand_total_tokens = 0
    grand_priced = 0
    grand_unpriced = 0

    for r in rows:
        run_count = int(r[4] or 0)
        priced_count = int(r[5] or 0)
        total_tok = int(r[8] or 0)
        row_cost = (
            Decimal(str(r[9])).quantize(_QUANTIZE_6) if r[9] is not None else None
        )
        items.append(
            CostBreakdownItem(
                provider=str(r[0]),
                model=str(r[1]),
                pricing_version=r[2],
                currency=str(r[3]),
                run_count=run_count,
                priced_run_count=priced_count,
                input_tokens=int(r[6] or 0),
                output_tokens=int(r[7] or 0),
                total_tokens=total_tok,
                total_estimated_cost=row_cost,
            )
        )
        grand_total_tokens += total_tok
        grand_priced += priced_count
        grand_unpriced += run_count - priced_count

    totals_by_currency = _compute_costs_by_currency(
        db,
        organization_id=organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
    )
    single_currency = totals_by_currency[0] if len(totals_by_currency) == 1 else None

    return CostSummaryResponse(
        items=items,
        totals_by_currency=totals_by_currency,
        total_estimated_cost=(
            single_currency.total_estimated_cost if single_currency else None
        ),
        total_tokens=grand_total_tokens,
        priced_executions=grand_priced,
        unpriced_executions=grand_unpriced,
        currency=single_currency.currency if single_currency else None,
    )


def check_observability_health(
    db: Session,
    *,
    organization_id: uuid.UUID | None = None,
) -> ObservabilityHealthResponse:
    """Verify observability tables are queryable and return current counts."""
    trace_stmt = select(func.count()).select_from(ExecutionTrace)
    span_stmt = select(func.count()).select_from(ExecutionSpan)
    if organization_id is not None:
        trace_stmt = trace_stmt.where(ExecutionTrace.organization_id == organization_id)
        span_stmt = span_stmt.join(
            ExecutionTrace, ExecutionSpan.trace_id == ExecutionTrace.trace_id
        ).where(ExecutionTrace.organization_id == organization_id)
    traces_count: int = db.scalar(trace_stmt) or 0
    spans_count: int = db.scalar(span_stmt) or 0
    active_pricing: int = (
        db.scalar(
            select(func.count())
            .select_from(ModelPricing)
            .where(ModelPricing.is_active.is_(True))
        )
        or 0
    )
    return ObservabilityHealthResponse(
        status="ok",
        traces_count=traces_count,
        spans_count=spans_count,
        active_pricing_rules=active_pricing,
        timestamp=datetime.now(UTC),
    )
