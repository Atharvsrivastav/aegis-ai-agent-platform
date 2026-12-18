"""Create worker identity tables, lease_token_hash, and PostgreSQL queue functions.

Revision ID: 0015_worker_identity_leases
Revises: 0014_security_audit_logs
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0015_worker_identity_leases"
down_revision: str | Sequence[str] | None = "0014_security_audit_logs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PG_ROLES_SQL = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aegis_queue') THEN
        CREATE ROLE aegis_queue NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aegis_reaper') THEN
        CREATE ROLE aegis_reaper NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;
"""

_PG_FUNCTIONS_SQL = """
CREATE OR REPLACE FUNCTION public._aegis_resolve_active_worker(p_expected_kind TEXT)
RETURNS TABLE(worker_id UUID, worker_name TEXT)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_role TEXT := session_user;
BEGIN
    IF p_expected_kind NOT IN ('queue', 'execution') THEN
        RAISE EXCEPTION 'Invalid worker principal role_kind' USING ERRCODE = '22023';
    END IF;

    RETURN QUERY
    SELECT w.id, w.name::TEXT
    FROM public.worker_principals wp
    JOIN public.workers w ON w.id = wp.worker_id
    WHERE wp.db_role = v_role
      AND wp.role_kind = p_expected_kind
      AND wp.status = 'active'
      AND w.status = 'active';

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Caller "%" is not an active % worker principal', v_role, p_expected_kind
            USING ERRCODE = '42501';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_claim_next_jobs(
    p_limit INTEGER DEFAULT 1,
    p_lease_duration_seconds INTEGER DEFAULT 60,
    p_max_concurrent_jobs_per_org INTEGER DEFAULT NULL
)
RETURNS TABLE(
    job_id UUID,
    organization_id UUID,
    job_type TEXT,
    status TEXT,
    priority INTEGER,
    payload JSONB,
    result_reference JSONB,
    attempts INTEGER,
    max_attempts INTEGER,
    scheduled_at TIMESTAMPTZ,
    started_at TIMESTAMPTZ,
    heartbeat_at TIMESTAMPTZ,
    lease_expires_at TIMESTAMPTZ,
    worker_id TEXT,
    lease_token TEXT,
    created_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_worker_id UUID;
    v_worker_name TEXT;
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
    v_lease_expires TIMESTAMPTZ;
    v_org RECORD;
    v_running_count INTEGER;
    v_picked RECORD;
    v_token TEXT;
    v_token_hash BYTEA;
    v_claimed_count INTEGER := 0;
BEGIN
    IF p_limit IS NULL OR p_limit < 1 OR p_limit > 100 THEN
        RAISE EXCEPTION 'p_limit must be between 1 and 100' USING ERRCODE = '22023';
    END IF;
    IF p_lease_duration_seconds IS NULL
       OR p_lease_duration_seconds < 5
       OR p_lease_duration_seconds > 3600 THEN
        RAISE EXCEPTION 'p_lease_duration_seconds must be between 5 and 3600'
            USING ERRCODE = '22023';
    END IF;
    IF p_max_concurrent_jobs_per_org IS NOT NULL
       AND (p_max_concurrent_jobs_per_org < 1 OR p_max_concurrent_jobs_per_org > 64) THEN
        RAISE EXCEPTION 'p_max_concurrent_jobs_per_org must be between 1 and 64'
            USING ERRCODE = '22023';
    END IF;

    SELECT w.worker_id, w.worker_name
    INTO v_worker_id, v_worker_name
    FROM public._aegis_resolve_active_worker('queue') w;

    v_lease_expires := v_now + pg_catalog.make_interval(secs => p_lease_duration_seconds);

    UPDATE public.workers
    SET last_seen_at = v_now,
        updated_at = v_now
    WHERE id = v_worker_id;

    -- Lock authorized active non-legacy organizations with claimable jobs in deterministic order.
    FOR v_org IN
        SELECT o.id AS org_id
        FROM public.organizations o
        JOIN public.worker_organization_scopes wos
          ON wos.organization_id = o.id
        WHERE wos.worker_id = v_worker_id
          AND wos.status = 'active'
          AND o.status = 'active'
          AND o.is_legacy = false
          AND EXISTS (
              SELECT 1
              FROM public.execution_jobs ej
              WHERE ej.organization_id = o.id
                AND ej.status IN ('queued', 'scheduled', 'retrying')
                AND ej.scheduled_at <= v_now
                AND ej.cancel_requested = false
          )
        ORDER BY o.id ASC
        FOR UPDATE OF o
    LOOP
        EXIT WHEN v_claimed_count >= p_limit;

        IF p_max_concurrent_jobs_per_org IS NOT NULL THEN
            SELECT pg_catalog.count(*)::INTEGER
            INTO v_running_count
            FROM public.execution_jobs ej
            WHERE ej.organization_id = v_org.org_id
              AND ej.status = 'running';

            CONTINUE WHEN v_running_count >= p_max_concurrent_jobs_per_org;
        ELSE
            v_running_count := 0;
        END IF;

        WHILE v_claimed_count < p_limit
          AND (
              p_max_concurrent_jobs_per_org IS NULL
              OR v_running_count < p_max_concurrent_jobs_per_org
          )
        LOOP
            SELECT ej.id
            INTO v_picked
            FROM public.execution_jobs ej
            WHERE ej.organization_id = v_org.org_id
              AND ej.status IN ('queued', 'scheduled', 'retrying')
              AND ej.scheduled_at <= v_now
              AND ej.cancel_requested = false
            ORDER BY ej.priority DESC, ej.scheduled_at ASC, ej.created_at ASC
            LIMIT 1
            FOR UPDATE OF ej SKIP LOCKED;

            EXIT WHEN NOT FOUND;

            v_token := pg_catalog.replace(pg_catalog.gen_random_uuid()::TEXT, '-', '')
                || pg_catalog.replace(pg_catalog.gen_random_uuid()::TEXT, '-', '');
            v_token_hash := pg_catalog.sha256(pg_catalog.convert_to(v_token, 'UTF8'));

            UPDATE public.execution_jobs ej
            SET status = 'running',
                attempts = ej.attempts + 1,
                worker_id = v_worker_name,
                lease_token_hash = v_token_hash,
                started_at = COALESCE(ej.started_at, v_now),
                heartbeat_at = v_now,
                lease_expires_at = v_lease_expires,
                updated_at = v_now
            WHERE ej.id = v_picked.id
            RETURNING
                ej.id,
                ej.organization_id,
                ej.job_type::TEXT,
                ej.status::TEXT,
                ej.priority,
                ej.payload,
                ej.result_reference,
                ej.attempts,
                ej.max_attempts,
                ej.scheduled_at,
                ej.started_at,
                ej.heartbeat_at,
                ej.lease_expires_at,
                ej.worker_id::TEXT,
                v_token,
                ej.created_at,
                ej.updated_at
            INTO
                job_id,
                organization_id,
                job_type,
                status,
                priority,
                payload,
                result_reference,
                attempts,
                max_attempts,
                scheduled_at,
                started_at,
                heartbeat_at,
                lease_expires_at,
                worker_id,
                lease_token,
                created_at,
                updated_at;

            v_claimed_count := v_claimed_count + 1;
            v_running_count := v_running_count + 1;
            RETURN NEXT;
        END LOOP;
    END LOOP;
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_renew_lease(
    p_job_id UUID,
    p_lease_token TEXT,
    p_lease_duration_seconds INTEGER DEFAULT 60
)
RETURNS TABLE(lease_valid BOOLEAN, cancel_requested BOOLEAN)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_worker_id UUID;
    v_worker_name TEXT;
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
    v_token_hash BYTEA;
    v_cancel BOOLEAN;
BEGIN
    SELECT w.worker_id, w.worker_name
    INTO v_worker_id, v_worker_name
    FROM public._aegis_resolve_active_worker('queue') w;

    IF p_job_id IS NULL OR p_lease_token IS NULL OR pg_catalog.length(p_lease_token) = 0 THEN
        RETURN QUERY SELECT false, false;
        RETURN;
    END IF;
    IF p_lease_duration_seconds IS NULL
       OR p_lease_duration_seconds < 5
       OR p_lease_duration_seconds > 3600 THEN
        RAISE EXCEPTION 'p_lease_duration_seconds must be between 5 and 3600'
            USING ERRCODE = '22023';
    END IF;

    v_token_hash := pg_catalog.sha256(pg_catalog.convert_to(p_lease_token, 'UTF8'));

    UPDATE public.execution_jobs ej
    SET heartbeat_at = v_now,
        lease_expires_at = v_now + pg_catalog.make_interval(secs => p_lease_duration_seconds),
        updated_at = v_now
    FROM public.worker_organization_scopes wos
    JOIN public.organizations o ON o.id = wos.organization_id
    WHERE ej.id = p_job_id
      AND ej.worker_id = v_worker_name
      AND ej.status = 'running'
      AND ej.lease_token_hash IS NOT NULL
      AND ej.lease_token_hash = v_token_hash
      AND ej.lease_expires_at IS NOT NULL
      AND ej.lease_expires_at >= v_now
      AND wos.worker_id = v_worker_id
      AND wos.organization_id = ej.organization_id
      AND wos.status = 'active'
      AND o.status = 'active'
      AND o.is_legacy = false
    RETURNING ej.cancel_requested INTO v_cancel;

    IF NOT FOUND THEN
        RETURN QUERY SELECT false, false;
        RETURN;
    END IF;

    UPDATE public.workers
    SET last_seen_at = v_now,
        updated_at = v_now
    WHERE id = v_worker_id;

    RETURN QUERY SELECT true, COALESCE(v_cancel, false);
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_complete_job(
    p_job_id UUID,
    p_lease_token TEXT,
    p_result_reference JSONB DEFAULT NULL
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_worker_id UUID;
    v_worker_name TEXT;
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
    v_token_hash BYTEA;
BEGIN
    SELECT w.worker_id, w.worker_name
    INTO v_worker_id, v_worker_name
    FROM public._aegis_resolve_active_worker('queue') w;

    IF p_job_id IS NULL OR p_lease_token IS NULL OR pg_catalog.length(p_lease_token) = 0 THEN
        RETURN false;
    END IF;

    v_token_hash := pg_catalog.sha256(pg_catalog.convert_to(p_lease_token, 'UTF8'));

    UPDATE public.execution_jobs ej
    SET status = 'succeeded',
        result_reference = p_result_reference,
        completed_at = v_now,
        lease_token_hash = NULL,
        lease_expires_at = NULL,
        updated_at = v_now
    FROM public.worker_organization_scopes wos
    JOIN public.organizations o ON o.id = wos.organization_id
    WHERE ej.id = p_job_id
      AND ej.worker_id = v_worker_name
      AND ej.status = 'running'
      AND ej.lease_token_hash IS NOT NULL
      AND ej.lease_token_hash = v_token_hash
      AND ej.lease_expires_at IS NOT NULL
      AND ej.lease_expires_at >= v_now
      AND wos.worker_id = v_worker_id
      AND wos.organization_id = ej.organization_id
      AND wos.status = 'active'
      AND o.status = 'active'
      AND o.is_legacy = false;

    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_fail_or_retry_job(
    p_job_id UUID,
    p_lease_token TEXT,
    p_error_category TEXT,
    p_error_message TEXT,
    p_next_status TEXT,
    p_retry_delay_seconds DOUBLE PRECISION DEFAULT 0.0,
    p_result_reference JSONB DEFAULT NULL
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_worker_id UUID;
    v_worker_name TEXT;
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
    v_token_hash BYTEA;
    v_resulting_status TEXT;
    v_clamped_delay DOUBLE PRECISION;
BEGIN
    SELECT w.worker_id, w.worker_name
    INTO v_worker_id, v_worker_name
    FROM public._aegis_resolve_active_worker('queue') w;

    IF p_job_id IS NULL OR p_lease_token IS NULL OR pg_catalog.length(p_lease_token) = 0 THEN
        RETURN NULL;
    END IF;
    IF p_error_category IS NULL
       OR pg_catalog.length(p_error_category) = 0
       OR pg_catalog.length(p_error_category) > 64 THEN
        RAISE EXCEPTION 'p_error_category must be 1..64 characters' USING ERRCODE = '22023';
    END IF;
    IF p_next_status IS NULL OR p_next_status NOT IN ('retrying', 'dead_letter', 'failed') THEN
        RAISE EXCEPTION 'Invalid failure transition status "%"', p_next_status
            USING ERRCODE = '22023';
    END IF;
    IF p_retry_delay_seconds IS NULL
       OR p_retry_delay_seconds = 'NaN'::DOUBLE PRECISION
       OR p_retry_delay_seconds < 0.0
       OR p_retry_delay_seconds > 3600.0 THEN
        RAISE EXCEPTION 'p_retry_delay_seconds must be between 0.0 and 3600.0'
            USING ERRCODE = '22023';
    END IF;

    v_clamped_delay := LEAST(GREATEST(p_retry_delay_seconds, 0.0), 3600.0);
    v_token_hash := pg_catalog.sha256(pg_catalog.convert_to(p_lease_token, 'UTF8'));

    UPDATE public.execution_jobs ej
    SET status = p_next_status,
        scheduled_at = CASE
            WHEN p_next_status = 'retrying'
            THEN v_now + pg_catalog.make_interval(secs => v_clamped_delay)
            ELSE ej.scheduled_at
        END,
        failed_at = CASE
            WHEN p_next_status IN ('dead_letter', 'failed') THEN v_now
            ELSE ej.failed_at
        END,
        last_error_category = p_error_category,
        last_error_message = pg_catalog.left(COALESCE(p_error_message, ''), 2000),
        result_reference = COALESCE(p_result_reference, ej.result_reference),
        worker_id = NULL,
        lease_token_hash = NULL,
        lease_expires_at = NULL,
        updated_at = v_now
    FROM public.worker_organization_scopes wos
    JOIN public.organizations o ON o.id = wos.organization_id
    WHERE ej.id = p_job_id
      AND ej.worker_id = v_worker_name
      AND ej.status = 'running'
      AND ej.lease_token_hash IS NOT NULL
      AND ej.lease_token_hash = v_token_hash
      AND ej.lease_expires_at IS NOT NULL
      AND ej.lease_expires_at >= v_now
      AND wos.worker_id = v_worker_id
      AND wos.organization_id = ej.organization_id
      AND wos.status = 'active'
      AND o.status = 'active'
      AND o.is_legacy = false
    RETURNING ej.status::TEXT INTO v_resulting_status;

    RETURN v_resulting_status;
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_finalize_cancelled_job(
    p_job_id UUID,
    p_lease_token TEXT,
    p_result_reference JSONB DEFAULT NULL
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_worker_id UUID;
    v_worker_name TEXT;
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
    v_token_hash BYTEA;
BEGIN
    SELECT w.worker_id, w.worker_name
    INTO v_worker_id, v_worker_name
    FROM public._aegis_resolve_active_worker('queue') w;

    IF p_job_id IS NULL OR p_lease_token IS NULL OR pg_catalog.length(p_lease_token) = 0 THEN
        RETURN false;
    END IF;

    v_token_hash := pg_catalog.sha256(pg_catalog.convert_to(p_lease_token, 'UTF8'));

    UPDATE public.execution_jobs ej
    SET status = 'cancelled',
        cancel_requested = true,
        cancelled_at = v_now,
        result_reference = COALESCE(p_result_reference, ej.result_reference),
        worker_id = NULL,
        lease_token_hash = NULL,
        lease_expires_at = NULL,
        updated_at = v_now
    FROM public.worker_organization_scopes wos
    JOIN public.organizations o ON o.id = wos.organization_id
    WHERE ej.id = p_job_id
      AND ej.worker_id = v_worker_name
      AND ej.status = 'running'
      AND ej.lease_token_hash IS NOT NULL
      AND ej.lease_token_hash = v_token_hash
      AND ej.lease_expires_at IS NOT NULL
      AND ej.lease_expires_at >= v_now
      AND wos.worker_id = v_worker_id
      AND wos.organization_id = ej.organization_id
      AND wos.status = 'active'
      AND o.status = 'active'
      AND o.is_legacy = false;

    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_update_job_result_reference(
    p_job_id UUID,
    p_lease_token TEXT,
    p_result_reference JSONB
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_worker_id UUID;
    v_worker_name TEXT;
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
    v_token_hash BYTEA;
BEGIN
    SELECT w.worker_id, w.worker_name
    INTO v_worker_id, v_worker_name
    FROM public._aegis_resolve_active_worker('queue') w;

    IF p_job_id IS NULL
       OR p_lease_token IS NULL
       OR pg_catalog.length(p_lease_token) = 0
       OR p_result_reference IS NULL THEN
        RETURN false;
    END IF;

    v_token_hash := pg_catalog.sha256(pg_catalog.convert_to(p_lease_token, 'UTF8'));

    UPDATE public.execution_jobs ej
    SET result_reference = p_result_reference,
        updated_at = v_now
    FROM public.worker_organization_scopes wos
    JOIN public.organizations o ON o.id = wos.organization_id
    WHERE ej.id = p_job_id
      AND ej.worker_id = v_worker_name
      AND ej.status = 'running'
      AND ej.lease_token_hash IS NOT NULL
      AND ej.lease_token_hash = v_token_hash
      AND ej.lease_expires_at IS NOT NULL
      AND ej.lease_expires_at >= v_now
      AND wos.worker_id = v_worker_id
      AND wos.organization_id = ej.organization_id
      AND wos.status = 'active'
      AND o.status = 'active'
      AND o.is_legacy = false;

    RETURN FOUND;
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_upsert_worker_heartbeat(
    p_active_jobs INTEGER DEFAULT 0,
    p_max_concurrent_jobs INTEGER DEFAULT 4,
    p_status TEXT DEFAULT 'running'
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_worker_id UUID;
    v_worker_name TEXT;
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
BEGIN
    SELECT w.worker_id, w.worker_name
    INTO v_worker_id, v_worker_name
    FROM public._aegis_resolve_active_worker('queue') w;

    IF p_status IS NULL OR p_status NOT IN ('running', 'stopped') THEN
        RAISE EXCEPTION 'Invalid heartbeat status "%"', p_status USING ERRCODE = '22023';
    END IF;
    IF p_active_jobs IS NULL OR p_active_jobs < 0 OR p_active_jobs > 1000 THEN
        RAISE EXCEPTION 'p_active_jobs must be between 0 and 1000' USING ERRCODE = '22023';
    END IF;
    IF p_max_concurrent_jobs IS NULL
       OR p_max_concurrent_jobs < 1
       OR p_max_concurrent_jobs > 1000 THEN
        RAISE EXCEPTION 'p_max_concurrent_jobs must be between 1 and 1000'
            USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.worker_heartbeats (
        worker_id,
        status,
        active_jobs,
        max_concurrent_jobs,
        started_at,
        last_heartbeat_at,
        updated_at
    )
    VALUES (
        v_worker_name,
        p_status,
        p_active_jobs,
        p_max_concurrent_jobs,
        v_now,
        v_now,
        v_now
    )
    ON CONFLICT (worker_id) DO UPDATE
    SET status = EXCLUDED.status,
        active_jobs = EXCLUDED.active_jobs,
        max_concurrent_jobs = EXCLUDED.max_concurrent_jobs,
        last_heartbeat_at = EXCLUDED.last_heartbeat_at,
        updated_at = EXCLUDED.updated_at;

    UPDATE public.workers
    SET last_seen_at = v_now,
        updated_at = v_now
    WHERE id = v_worker_id;

    RETURN v_worker_name;
END;
$$;

CREATE OR REPLACE FUNCTION public.aegis_recover_expired_leases(
    p_limit INTEGER DEFAULT 50,
    p_base_delay_seconds DOUBLE PRECISION DEFAULT 2.0,
    p_max_delay_seconds DOUBLE PRECISION DEFAULT 60.0
)
RETURNS TABLE(job_id UUID, resulting_status TEXT)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := pg_catalog.clock_timestamp();
    v_cand RECORD;
    v_target_status TEXT;
    v_scheduled_at TIMESTAMPTZ;
    v_failed_at TIMESTAMPTZ;
    v_cancelled_at TIMESTAMPTZ;
    v_err_cat TEXT;
    v_err_msg TEXT;
    v_delay DOUBLE PRECISION;
BEGIN
    IF p_limit IS NULL OR p_limit < 1 OR p_limit > 500 THEN
        RAISE EXCEPTION 'p_limit must be between 1 and 500' USING ERRCODE = '22023';
    END IF;
    IF p_base_delay_seconds IS NULL
       OR p_base_delay_seconds <= 0.0
       OR p_base_delay_seconds > 300.0 THEN
        RAISE EXCEPTION 'p_base_delay_seconds must be in (0.0, 300.0]'
            USING ERRCODE = '22023';
    END IF;
    IF p_max_delay_seconds IS NULL
       OR p_max_delay_seconds < p_base_delay_seconds
       OR p_max_delay_seconds > 3600.0 THEN
        RAISE EXCEPTION 'p_max_delay_seconds must be in [p_base_delay_seconds, 3600.0]'
            USING ERRCODE = '22023';
    END IF;

    FOR v_cand IN
        SELECT ej.*
        FROM public.execution_jobs ej
        WHERE ej.status = 'running'
          AND ej.lease_expires_at IS NOT NULL
          AND ej.lease_expires_at < v_now
        ORDER BY ej.lease_expires_at ASC
        LIMIT p_limit
        FOR UPDATE OF ej SKIP LOCKED
    LOOP
        IF v_cand.cancel_requested THEN
            v_target_status := 'cancelled';
            v_scheduled_at := v_cand.scheduled_at;
            v_failed_at := NULL;
            v_cancelled_at := COALESCE(v_cand.cancelled_at, v_now);
            v_err_cat := v_cand.last_error_category;
            v_err_msg := v_cand.last_error_message;
        ELSIF v_cand.attempts < v_cand.max_attempts THEN
            v_target_status := 'retrying';
            v_delay := LEAST(
                p_max_delay_seconds,
                p_base_delay_seconds * pg_catalog.power(2.0, GREATEST(v_cand.attempts - 1, 0))
            );
            v_scheduled_at := v_now + pg_catalog.make_interval(secs => v_delay);
            v_failed_at := NULL;
            v_cancelled_at := NULL;
            v_err_cat := 'worker_interrupted';
            v_err_msg := 'Worker lease expired before job completion; scheduled for retry.';
        ELSE
            v_target_status := 'dead_letter';
            v_scheduled_at := v_cand.scheduled_at;
            v_failed_at := v_now;
            v_cancelled_at := NULL;
            v_err_cat := 'worker_interrupted';
            v_err_msg := 'Worker lease expired and maximum retry attempts exhausted.';
        END IF;

        UPDATE public.execution_jobs
        SET status = v_target_status,
            scheduled_at = v_scheduled_at,
            failed_at = v_failed_at,
            cancelled_at = v_cancelled_at,
            worker_id = NULL,
            lease_token_hash = NULL,
            lease_expires_at = NULL,
            last_error_category = v_err_cat,
            last_error_message = v_err_msg,
            updated_at = v_now
        WHERE id = v_cand.id;

        job_id := v_cand.id;
        resulting_status := v_target_status;
        RETURN NEXT;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION public._aegis_resolve_active_worker(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_claim_next_jobs(INTEGER, INTEGER, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_renew_lease(UUID, TEXT, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_complete_job(UUID, TEXT, JSONB) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_fail_or_retry_job(
    UUID, TEXT, TEXT, TEXT, TEXT, DOUBLE PRECISION, JSONB
) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_finalize_cancelled_job(UUID, TEXT, JSONB) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_update_job_result_reference(UUID, TEXT, JSONB) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_upsert_worker_heartbeat(INTEGER, INTEGER, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.aegis_recover_expired_leases(
    INTEGER, DOUBLE PRECISION, DOUBLE PRECISION
) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.aegis_claim_next_jobs(
    INTEGER, INTEGER, INTEGER
) TO aegis_queue;
GRANT EXECUTE ON FUNCTION public.aegis_renew_lease(
    UUID, TEXT, INTEGER
) TO aegis_queue;
GRANT EXECUTE ON FUNCTION public.aegis_complete_job(
    UUID, TEXT, JSONB
) TO aegis_queue;
GRANT EXECUTE ON FUNCTION public.aegis_fail_or_retry_job(
    UUID, TEXT, TEXT, TEXT, TEXT, DOUBLE PRECISION, JSONB
) TO aegis_queue;
GRANT EXECUTE ON FUNCTION public.aegis_finalize_cancelled_job(
    UUID, TEXT, JSONB
) TO aegis_queue;
GRANT EXECUTE ON FUNCTION public.aegis_update_job_result_reference(
    UUID, TEXT, JSONB
) TO aegis_queue;
GRANT EXECUTE ON FUNCTION public.aegis_upsert_worker_heartbeat(
    INTEGER, INTEGER, TEXT
) TO aegis_queue;

GRANT EXECUTE ON FUNCTION public.aegis_recover_expired_leases(
    INTEGER, DOUBLE PRECISION, DOUBLE PRECISION
) TO aegis_reaper;
"""

_PG_DROP_FUNCTIONS_SQL = """
DROP FUNCTION IF EXISTS public.aegis_recover_expired_leases(
    INTEGER, DOUBLE PRECISION, DOUBLE PRECISION
);
DROP FUNCTION IF EXISTS public.aegis_upsert_worker_heartbeat(INTEGER, INTEGER, TEXT);
DROP FUNCTION IF EXISTS public.aegis_update_job_result_reference(UUID, TEXT, JSONB);
DROP FUNCTION IF EXISTS public.aegis_finalize_cancelled_job(UUID, TEXT, JSONB);
DROP FUNCTION IF EXISTS public.aegis_fail_or_retry_job(
    UUID, TEXT, TEXT, TEXT, TEXT, DOUBLE PRECISION, JSONB
);
DROP FUNCTION IF EXISTS public.aegis_complete_job(UUID, TEXT, JSONB);
DROP FUNCTION IF EXISTS public.aegis_renew_lease(UUID, TEXT, INTEGER);
DROP FUNCTION IF EXISTS public.aegis_claim_next_jobs(INTEGER, INTEGER, INTEGER);
DROP FUNCTION IF EXISTS public._aegis_resolve_active_worker(TEXT);
"""


def upgrade() -> None:
    """Create worker identity tables, lease_token_hash, and PG queue/reaper functions."""
    op.create_table(
        "workers",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('active', 'revoked')", name="ck_workers_status_valid"),
        sa.PrimaryKeyConstraint("id", name="pk_workers"),
        sa.UniqueConstraint("name", name="uq_workers_name"),
    )
    op.create_index("ix_workers_status", "workers", ["status"], unique=False)

    op.create_table(
        "worker_principals",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("db_role", sa.String(length=128), nullable=False),
        sa.Column("worker_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("role_kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role_kind IN ('queue', 'execution')",
            name="ck_worker_principals_role_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked')",
            name="ck_worker_principals_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["workers.id"],
            name="fk_worker_principals_worker_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_worker_principals"),
        sa.UniqueConstraint("db_role", name="uq_worker_principals_db_role"),
    )
    op.create_index(
        "ix_worker_principals_worker_id", "worker_principals", ["worker_id"], unique=False
    )
    op.create_index("ix_worker_principals_status", "worker_principals", ["status"], unique=False)
    op.create_index(
        "uq_worker_principals_active_worker_kind",
        "worker_principals",
        ["worker_id", "role_kind"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "worker_organization_scopes",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("worker_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'revoked')",
            name="ck_worker_org_scopes_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_worker_org_scopes_organization_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["workers.id"],
            name="fk_worker_org_scopes_worker_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_worker_organization_scopes"),
        sa.UniqueConstraint(
            "worker_id",
            "organization_id",
            name="uq_worker_org_scopes_worker_org",
        ),
    )
    op.create_index(
        "ix_worker_organization_scopes_worker_id",
        "worker_organization_scopes",
        ["worker_id"],
        unique=False,
    )
    op.create_index(
        "ix_worker_organization_scopes_organization_id",
        "worker_organization_scopes",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_worker_organization_scopes_status",
        "worker_organization_scopes",
        ["status"],
        unique=False,
    )

    op.create_table(
        "tenant_db_principals",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("db_role", sa.String(length=128), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("role_kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role_kind IN ('queue', 'execution')",
            name="ck_tenant_db_principals_role_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked')",
            name="ck_tenant_db_principals_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_tenant_db_principals_organization_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tenant_db_principals"),
        sa.UniqueConstraint("db_role", name="uq_tenant_db_principals_db_role"),
    )
    op.create_index(
        "ix_tenant_db_principals_organization_id",
        "tenant_db_principals",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_tenant_db_principals_status",
        "tenant_db_principals",
        ["status"],
        unique=False,
    )
    op.create_index(
        "uq_tenant_db_principals_active_org_kind",
        "tenant_db_principals",
        ["organization_id", "role_kind"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )

    op.add_column(
        "execution_jobs",
        sa.Column("lease_token_hash", sa.LargeBinary(length=32), nullable=True),
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(_PG_ROLES_SQL)
        op.execute(_PG_FUNCTIONS_SQL)


def downgrade() -> None:
    """Drop PG queue/reaper functions, lease_token_hash, and worker identity tables."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_PG_DROP_FUNCTIONS_SQL)

    op.drop_column("execution_jobs", "lease_token_hash")

    op.drop_index("uq_tenant_db_principals_active_org_kind", table_name="tenant_db_principals")
    op.drop_index("ix_tenant_db_principals_status", table_name="tenant_db_principals")
    op.drop_index("ix_tenant_db_principals_organization_id", table_name="tenant_db_principals")
    op.drop_table("tenant_db_principals")

    op.drop_index("ix_worker_organization_scopes_status", table_name="worker_organization_scopes")
    op.drop_index(
        "ix_worker_organization_scopes_organization_id", table_name="worker_organization_scopes"
    )
    op.drop_index(
        "ix_worker_organization_scopes_worker_id", table_name="worker_organization_scopes"
    )
    op.drop_table("worker_organization_scopes")

    op.drop_index("uq_worker_principals_active_worker_kind", table_name="worker_principals")
    op.drop_index("ix_worker_principals_status", table_name="worker_principals")
    op.drop_index("ix_worker_principals_worker_id", table_name="worker_principals")
    op.drop_table("worker_principals")

    op.drop_index("ix_workers_status", table_name="workers")
    op.drop_table("workers")
