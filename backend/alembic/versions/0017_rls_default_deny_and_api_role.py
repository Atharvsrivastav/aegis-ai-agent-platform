"""Enforce default-deny in _aegis_rls_org_allowed for unregistered DB roles.

Revision ID: 0017_rls_default_deny_api_role
Revises: 0016_postgres_rls_and_queue
Create Date: 2026-12-18 17:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017_rls_default_deny_api_role"
down_revision: str | None = "0016_postgres_rls_and_queue"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_DENY_RLS_FN_SQL = """
CREATE OR REPLACE FUNCTION public._aegis_rls_org_allowed(p_org_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_raw_ctx TEXT := pg_catalog.current_setting('app.current_organization_id', true);
    v_ctx_org UUID;
BEGIN
    IF p_org_id IS NULL OR v_raw_ctx IS NULL THEN
        RETURN false;
    END IF;
    IF v_raw_ctx !~
        '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    THEN
        RETURN false;
    END IF;
    v_ctx_org := v_raw_ctx::uuid;
    IF v_ctx_org <> p_org_id THEN
        RETURN false;
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.worker_principals wp_any WHERE wp_any.db_role = session_user
    ) THEN
        RETURN EXISTS (
            SELECT 1
            FROM public.worker_principals wp
            JOIN public.workers w ON w.id = wp.worker_id
            JOIN public.worker_organization_scopes wos ON wos.worker_id = w.id
            WHERE wp.db_role = session_user
              AND wp.role_kind = 'execution'
              AND wp.status = 'active'
              AND w.status = 'active'
              AND wos.organization_id = p_org_id
              AND wos.status = 'active'
        );
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.tenant_db_principals tp_any WHERE tp_any.db_role = session_user
    ) THEN
        RETURN EXISTS (
            SELECT 1
            FROM public.tenant_db_principals tp
            WHERE tp.db_role = session_user
              AND tp.role_kind = 'execution'
              AND tp.status = 'active'
              AND tp.organization_id = p_org_id
        );
    END IF;

    -- Default-deny for any unregistered role; only explicit aegis_app runtime members
    -- (excluding queue and reaper roles) are permitted.
    RETURN pg_has_role(session_user, 'aegis_app', 'MEMBER')
       AND NOT pg_has_role(session_user, 'aegis_queue', 'MEMBER')
       AND NOT pg_has_role(session_user, 'aegis_reaper', 'MEMBER');
END;
$$;
REVOKE ALL ON FUNCTION public._aegis_rls_org_allowed(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) TO aegis_app;
"""

_PREVIOUS_RLS_FN_SQL = """
CREATE OR REPLACE FUNCTION public._aegis_rls_org_allowed(p_org_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_raw_ctx TEXT := pg_catalog.current_setting('app.current_organization_id', true);
    v_ctx_org UUID;
BEGIN
    IF p_org_id IS NULL OR v_raw_ctx IS NULL THEN
        RETURN false;
    END IF;
    IF v_raw_ctx !~
        '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
    THEN
        RETURN false;
    END IF;
    v_ctx_org := v_raw_ctx::uuid;
    IF v_ctx_org <> p_org_id THEN
        RETURN false;
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.worker_principals wp_any WHERE wp_any.db_role = session_user
    ) THEN
        RETURN EXISTS (
            SELECT 1
            FROM public.worker_principals wp
            JOIN public.workers w ON w.id = wp.worker_id
            JOIN public.worker_organization_scopes wos ON wos.worker_id = w.id
            WHERE wp.db_role = session_user
              AND wp.role_kind = 'execution'
              AND wp.status = 'active'
              AND w.status = 'active'
              AND wos.organization_id = p_org_id
              AND wos.status = 'active'
        );
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.tenant_db_principals tp_any WHERE tp_any.db_role = session_user
    ) THEN
        RETURN EXISTS (
            SELECT 1
            FROM public.tenant_db_principals tp
            WHERE tp.db_role = session_user
              AND tp.role_kind = 'execution'
              AND tp.status = 'active'
              AND tp.organization_id = p_org_id
        );
    END IF;

    RETURN true;
END;
$$;
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(_DEFAULT_DENY_RLS_FN_SQL)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(_PREVIOUS_RLS_FN_SQL)
