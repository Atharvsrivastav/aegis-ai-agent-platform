"""M10.4: Least-privilege SECURITY DEFINER RPC for retention_cleanup worker execution."""

from collections.abc import Sequence

from alembic import op

revision: str = "0021_retention_cleanup_rpc"
down_revision: str | None = "0020_provider_connections"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FN_SQL = """
CREATE OR REPLACE FUNCTION public.aegis_purge_expired_auth_and_rate_limit_records(
    p_now TIMESTAMPTZ DEFAULT now(),
    p_rate_limit_retention_hours INTEGER DEFAULT 24
)
RETURNS TABLE(
    console_sessions_deleted INTEGER,
    login_rate_limits_deleted INTEGER,
    api_rate_limits_deleted INTEGER
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_cutoff TIMESTAMPTZ;
    v_sessions INTEGER := 0;
    v_login INTEGER := 0;
    v_api INTEGER := 0;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = session_user AND rolsuper
    ) THEN
        PERFORM public._aegis_resolve_active_worker('execution');
    END IF;

    IF p_rate_limit_retention_hours IS NULL
       OR p_rate_limit_retention_hours < 1
       OR p_rate_limit_retention_hours > 8760 THEN
        RAISE EXCEPTION 'rate_limit_retention_hours must be between 1 and 8760'
            USING ERRCODE = '22023';
    END IF;

    v_cutoff := COALESCE(p_now, now()) - make_interval(hours => p_rate_limit_retention_hours);

    DELETE FROM public.console_sessions
    WHERE expires_at < COALESCE(p_now, now());
    GET DIAGNOSTICS v_sessions = ROW_COUNT;

    DELETE FROM public.login_rate_limits
    WHERE window_started_at < v_cutoff;
    GET DIAGNOSTICS v_login = ROW_COUNT;

    DELETE FROM public.api_rate_limits
    WHERE window_expires_at < COALESCE(p_now, now());
    GET DIAGNOSTICS v_api = ROW_COUNT;

    RETURN QUERY SELECT v_sessions, v_login, v_api;
END;
$$;

REVOKE ALL ON FUNCTION public.aegis_purge_expired_auth_and_rate_limit_records(
    TIMESTAMPTZ, INTEGER
) FROM PUBLIC;
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(_FN_SQL)
    op.execute(
        """
        DO $$
        DECLARE
            r RECORD;
        BEGIN
            FOR r IN
                SELECT DISTINCT wp.db_role
                FROM public.worker_principals wp
                WHERE wp.role_kind = 'execution'
                  AND wp.status = 'active'
                  AND EXISTS (SELECT 1 FROM pg_roles pr WHERE pr.rolname = wp.db_role)
            LOOP
                EXECUTE format(
                    'GRANT EXECUTE ON FUNCTION '
                    'public.aegis_purge_expired_auth_and_rate_limit_records(TIMESTAMPTZ, INTEGER) '
                    'TO %I',
                    r.db_role
                );
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        "DROP FUNCTION IF EXISTS "
        "public.aegis_purge_expired_auth_and_rate_limit_records(TIMESTAMPTZ, INTEGER)"
    )
