"""Seed default versioned ModelPricing catalog rules from PROVIDER_CATALOG."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op
from app.runtime.provider_registry import PROVIDER_CATALOG

revision: str = "0022_seed_default_model_pricing"
down_revision: str | None = "0021_retention_cleanup_rpc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PRICING_VERSION = "catalog-v1"
_PRICING_SOURCE = "catalog_reference"


def upgrade() -> None:
    """Insert default catalog-v1 ModelPricing rows idempotently."""
    conn = op.get_bind()
    now = datetime.now(UTC)
    exists_stmt = sa.text(
        """
        SELECT 1 FROM model_pricings
        WHERE provider = :provider
          AND model_name = :model_name
          AND pricing_version = :pricing_version
        LIMIT 1
        """
    )
    stmt = sa.text(
        """
        INSERT INTO model_pricings (
            id,
            provider,
            model_name,
            pricing_version,
            pricing_source,
            input_cost_per_1m_tokens,
            output_cost_per_1m_tokens,
            currency,
            is_active,
            effective_from,
            created_at
        )
        VALUES (
            :id,
            :provider,
            :model_name,
            :pricing_version,
            :pricing_source,
            :input_cost,
            :output_cost,
            'USD',
            :is_active,
            :effective_from,
            :created_at
        )
        """
    )
    for provider_id, spec in PROVIDER_CATALOG.items():
        if provider_id == "test":
            continue
        for model in spec.models:
            if (
                model.input_cost_per_1m_usd is None
                or model.output_cost_per_1m_usd is None
            ):
                continue
            already = conn.execute(
                exists_stmt,
                {
                    "provider": provider_id,
                    "model_name": model.id,
                    "pricing_version": _PRICING_VERSION,
                },
            ).first()
            if already is not None:
                continue
            conn.execute(
                stmt,
                {
                    "id": str(uuid.uuid4()),
                    "provider": provider_id,
                    "model_name": model.id,
                    "pricing_version": _PRICING_VERSION,
                    "pricing_source": _PRICING_SOURCE,
                    "input_cost": str(model.input_cost_per_1m_usd),
                    "output_cost": str(model.output_cost_per_1m_usd),
                    "is_active": True,
                    "effective_from": now,
                    "created_at": now,
                },
            )


def downgrade() -> None:
    """Remove catalog-v1 seeded ModelPricing rows."""
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "DELETE FROM model_pricings "
            "WHERE pricing_version = :pv AND pricing_source = :ps"
        ),
        {"pv": _PRICING_VERSION, "ps": _PRICING_SOURCE},
    )
