"""Versioned model pricing lookup and cost calculation."""

from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.observability import ModelPricing
from app.runtime.provider_registry import get_model_capability

_QUANTIZE_6 = Decimal("0.000001")
_ONE_MILLION = Decimal("1000000")


class CostBreakdown(BaseModel):
    """Estimated cost breakdown for a single execution."""

    pricing_source: str | None = None
    pricing_version: str | None = None
    estimated_input_cost: Decimal | None = None
    estimated_output_cost: Decimal | None = None
    total_estimated_cost: Decimal | None = None
    currency: str = "USD"


def calculate_cost_for_execution(
    db: Session,
    *,
    provider: str,
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    as_of: datetime | None = None,
) -> CostBreakdown:
    """Calculate estimated cost using active versioned pricing, or return nulls."""
    if provider == "test":
        zero = Decimal("0.000000")
        return CostBreakdown(
            pricing_source="test_deterministic",
            pricing_version="test-v1",
            estimated_input_cost=zero,
            estimated_output_cost=zero,
            total_estimated_cost=zero,
            currency="USD",
        )

    effective_at = as_of or datetime.now(UTC)
    pricing = db.scalar(
        select(ModelPricing)
        .where(
            ModelPricing.provider == provider,
            ModelPricing.model_name == model_name,
            ModelPricing.is_active.is_(True),
            ModelPricing.effective_from <= effective_at,
        )
        .order_by(
            ModelPricing.effective_from.desc(),
            ModelPricing.created_at.desc(),
        )
        .limit(1)
    )
    if pricing is None:
        cap = get_model_capability(provider, model_name)
        if (
            cap is None
            or cap.input_cost_per_1m_usd is None
            or cap.output_cost_per_1m_usd is None
        ):
            return CostBreakdown()
        input_cost = (
            (Decimal(input_tokens) / _ONE_MILLION) * cap.input_cost_per_1m_usd
        ).quantize(_QUANTIZE_6)
        output_cost = (
            (Decimal(output_tokens) / _ONE_MILLION) * cap.output_cost_per_1m_usd
        ).quantize(_QUANTIZE_6)
        total_cost = (input_cost + output_cost).quantize(_QUANTIZE_6)
        return CostBreakdown(
            pricing_source="catalog_reference",
            pricing_version="catalog-v1",
            estimated_input_cost=input_cost,
            estimated_output_cost=output_cost,
            total_estimated_cost=total_cost,
            currency="USD",
        )

    input_cost = (
        (Decimal(input_tokens) / _ONE_MILLION) * pricing.input_cost_per_1m_tokens
    ).quantize(_QUANTIZE_6)
    output_cost = (
        (Decimal(output_tokens) / _ONE_MILLION) * pricing.output_cost_per_1m_tokens
    ).quantize(_QUANTIZE_6)
    total_cost = (input_cost + output_cost).quantize(_QUANTIZE_6)

    return CostBreakdown(
        pricing_source=pricing.pricing_source,
        pricing_version=pricing.pricing_version,
        estimated_input_cost=input_cost,
        estimated_output_cost=output_cost,
        total_estimated_cost=total_cost,
        currency=pricing.currency,
    )
