"""Add least-privilege SECURITY DEFINER RPCs for the control-plane scheduler.

Revision ID: 0019_scheduler_rpcs
Revises: 0018_alerting_and_outbox
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op

revision = "0019_scheduler_rpcs"
down_revision = "0018_alerting_and_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.aegis_scheduler_enqueue_due_alert_evaluations(
            p_now TIMESTAMPTZ,
            p_limit INTEGER DEFAULT 50
        )
        RETURNS INTEGER
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            v_rule RECORD;
            v_interval INTEGER;
            v_bucket BIGINT;
            v_idem_key TEXT;
            v_inserted INTEGER := 0;
            v_rowcount INTEGER := 0;
        BEGIN
            FOR v_rule IN
                SELECT id, organization_id, evaluation_interval_seconds
                FROM public.alert_rules
                WHERE is_active = TRUE
                  AND next_eval_at <= p_now
                ORDER BY next_eval_at ASC
                LIMIT GREATEST(p_limit, 1)
                FOR UPDATE SKIP LOCKED
            LOOP
                v_interval := GREATEST(v_rule.evaluation_interval_seconds, 60);
                v_bucket := FLOOR(EXTRACT(EPOCH FROM p_now) / v_interval)::BIGINT;
                v_idem_key := 'alert_eval:' || v_rule.id::TEXT || ':' || v_bucket::TEXT;

                INSERT INTO public.execution_jobs (
                    id,
                    organization_id,
                    job_type,
                    status,
                    priority,
                    payload,
                    idempotency_key,
                    attempts,
                    max_attempts,
                    cancel_requested,
                    scheduled_at,
                    created_at,
                    updated_at
                )
                VALUES (
                    gen_random_uuid(),
                    v_rule.organization_id,
                    'alert_evaluation',
                    'queued',
                    0,
                    jsonb_build_object('rule_id', v_rule.id::TEXT),
                    v_idem_key,
                    0,
                    3,
                    FALSE,
                    p_now,
                    p_now,
                    p_now
                )
                ON CONFLICT (organization_id, idempotency_key) DO NOTHING;

                GET DIAGNOSTICS v_rowcount = ROW_COUNT;
                v_inserted := v_inserted + v_rowcount;

                UPDATE public.alert_rules
                SET next_eval_at = p_now + make_interval(secs => v_interval),
                    updated_at = p_now
                WHERE id = v_rule.id;
            END LOOP;

            RETURN v_inserted;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.aegis_scheduler_enqueue_due_webhook_deliveries(
            p_now TIMESTAMPTZ,
            p_limit INTEGER DEFAULT 50
        )
        RETURNS INTEGER
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            v_del RECORD;
            v_idem_key TEXT;
            v_inserted INTEGER := 0;
            v_rowcount INTEGER := 0;
        BEGIN
            FOR v_del IN
                SELECT id, organization_id, attempt_count
                FROM public.webhook_deliveries
                WHERE status IN ('pending', 'retrying')
                  AND next_attempt_at <= p_now
                ORDER BY next_attempt_at ASC
                LIMIT GREATEST(p_limit, 1)
                FOR UPDATE SKIP LOCKED
            LOOP
                v_idem_key := 'webhook_del:' || v_del.id::TEXT || ':att:' ||
                              (v_del.attempt_count + 1)::TEXT;

                INSERT INTO public.execution_jobs (
                    id,
                    organization_id,
                    job_type,
                    status,
                    priority,
                    payload,
                    idempotency_key,
                    attempts,
                    max_attempts,
                    cancel_requested,
                    scheduled_at,
                    created_at,
                    updated_at
                )
                VALUES (
                    gen_random_uuid(),
                    v_del.organization_id,
                    'webhook_delivery',
                    'queued',
                    0,
                    jsonb_build_object('delivery_id', v_del.id::TEXT),
                    v_idem_key,
                    0,
                    1,
                    FALSE,
                    p_now,
                    p_now,
                    p_now
                )
                ON CONFLICT (organization_id, idempotency_key) DO NOTHING;

                GET DIAGNOSTICS v_rowcount = ROW_COUNT;
                v_inserted := v_inserted + v_rowcount;
            END LOOP;

            RETURN v_inserted;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.aegis_scheduler_enqueue_retention_cleanup(
            p_now TIMESTAMPTZ,
            p_rate_limit_retention_hours INTEGER DEFAULT 24
        )
        RETURNS INTEGER
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            v_org RECORD;
            v_day_bucket TEXT;
            v_idem_key TEXT;
            v_inserted INTEGER := 0;
            v_rowcount INTEGER := 0;
        BEGIN
            v_day_bucket := to_char(p_now AT TIME ZONE 'UTC', 'YYYY-MM-DD');
            v_idem_key := 'retention_cleanup:' || v_day_bucket;

            FOR v_org IN
                SELECT id
                FROM public.organizations
                WHERE status = 'active'
                  AND is_legacy = FALSE
            LOOP
                INSERT INTO public.execution_jobs (
                    id,
                    organization_id,
                    job_type,
                    status,
                    priority,
                    payload,
                    idempotency_key,
                    attempts,
                    max_attempts,
                    cancel_requested,
                    scheduled_at,
                    created_at,
                    updated_at
                )
                VALUES (
                    gen_random_uuid(),
                    v_org.id,
                    'retention_cleanup',
                    'queued',
                    0,
                    jsonb_build_object(
                        'rate_limit_retention_hours',
                        GREATEST(p_rate_limit_retention_hours, 1)
                    ),
                    v_idem_key,
                    0,
                    2,
                    FALSE,
                    p_now,
                    p_now,
                    p_now
                )
                ON CONFLICT (organization_id, idempotency_key) DO NOTHING;

                GET DIAGNOSTICS v_rowcount = ROW_COUNT;
                v_inserted := v_inserted + v_rowcount;
            END LOOP;

            RETURN v_inserted;
        END;
        $$;
        """
    )

    op.execute(
        "REVOKE ALL ON FUNCTION public.aegis_scheduler_enqueue_due_alert_evaluations("
        "TIMESTAMPTZ, INTEGER) FROM PUBLIC"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.aegis_scheduler_enqueue_due_webhook_deliveries("
        "TIMESTAMPTZ, INTEGER) FROM PUBLIC"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.aegis_scheduler_enqueue_retention_cleanup("
        "TIMESTAMPTZ, INTEGER) FROM PUBLIC"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        "DROP FUNCTION IF EXISTS public.aegis_scheduler_enqueue_due_alert_evaluations("
        "TIMESTAMPTZ, INTEGER)"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS public.aegis_scheduler_enqueue_due_webhook_deliveries("
        "TIMESTAMPTZ, INTEGER)"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS public.aegis_scheduler_enqueue_retention_cleanup("
        "TIMESTAMPTZ, INTEGER)"
    )
