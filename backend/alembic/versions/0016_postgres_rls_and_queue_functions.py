"""Enable 12-table PostgreSQL FORCE RLS, audit immutability, and role lockdown.

Revision ID: 0016_postgres_rls_and_queue
Revises: 0015_worker_identity_leases
Create Date: 2026-12-18
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016_postgres_rls_and_queue"
down_revision: str | Sequence[str] | None = "0015_worker_identity_leases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TOP_LEVEL_RLS_TABLES: tuple[str, ...] = (
    "agent_definitions",
    "agent_runs",
    "execution_traces",
    "tool_policies",
    "tool_audit_logs",
    "evaluation_datasets",
    "evaluation_runs",
    "execution_jobs",
)

_ALL_RLS_TABLES: tuple[str, ...] = (
    *_TOP_LEVEL_RLS_TABLES,
    "security_audit_logs",
    "execution_spans",
    "evaluation_cases",
    "evaluation_results",
)

_OPERATIONAL_TABLES: tuple[str, ...] = (
    "organizations",
    "users",
    "organization_memberships",
    "console_sessions",
    "login_rate_limits",
    "api_rate_limits",
    "model_pricings",
    "worker_heartbeats",
    "workers",
    "worker_principals",
    "worker_organization_scopes",
    "tenant_db_principals",
    *_TOP_LEVEL_RLS_TABLES,
    "execution_spans",
    "evaluation_cases",
    "evaluation_results",
)

_RLS_PREDICATE_FN_SQL = """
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
REVOKE ALL ON FUNCTION public._aegis_rls_org_allowed(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) TO aegis_app;
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aegis_app') THEN
                CREATE ROLE aegis_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
            END IF;
        END
        $$;
        """
    )

    op.execute("GRANT USAGE ON SCHEMA public TO aegis_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO aegis_app")
    for tbl in _OPERATIONAL_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{tbl} TO aegis_app")

    op.execute("REVOKE ALL ON public.security_audit_logs FROM PUBLIC, aegis_app")
    op.execute("GRANT SELECT, INSERT ON public.security_audit_logs TO aegis_app")
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM aegis_queue, aegis_reaper")

    op.execute(_RLS_PREDICATE_FN_SQL)

    for tbl in _ALL_RLS_TABLES:
        op.execute(f"ALTER TABLE public.{tbl} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{tbl} FORCE ROW LEVEL SECURITY")

    for tbl in _TOP_LEVEL_RLS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON public.{tbl}")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON public.{tbl}
            FOR ALL
            USING (public._aegis_rls_org_allowed(organization_id))
            WITH CHECK (public._aegis_rls_org_allowed(organization_id))
            """
        )

    op.execute(
        "DROP POLICY IF EXISTS security_audit_logs_tenant_select ON public.security_audit_logs"
    )
    op.execute(
        """
        CREATE POLICY security_audit_logs_tenant_select ON public.security_audit_logs
        FOR SELECT
        USING (public._aegis_rls_org_allowed(organization_id))
        """
    )
    op.execute(
        "DROP POLICY IF EXISTS security_audit_logs_tenant_insert ON public.security_audit_logs"
    )
    op.execute(
        """
        CREATE POLICY security_audit_logs_tenant_insert ON public.security_audit_logs
        FOR INSERT
        WITH CHECK (public._aegis_rls_org_allowed(organization_id))
        """
    )

    op.execute("DROP POLICY IF EXISTS execution_spans_tenant_isolation ON public.execution_spans")
    op.execute(
        """
        CREATE POLICY execution_spans_tenant_isolation ON public.execution_spans
        FOR ALL
        USING (
            EXISTS (
                SELECT 1 FROM public.execution_traces t
                WHERE t.trace_id = execution_spans.trace_id
                  AND public._aegis_rls_org_allowed(t.organization_id)
            )
        )
        WITH CHECK (
            EXISTS (
                SELECT 1 FROM public.execution_traces t
                WHERE t.trace_id = execution_spans.trace_id
                  AND public._aegis_rls_org_allowed(t.organization_id)
            )
        )
        """
    )

    op.execute("DROP POLICY IF EXISTS evaluation_cases_tenant_isolation ON public.evaluation_cases")
    op.execute(
        """
        CREATE POLICY evaluation_cases_tenant_isolation ON public.evaluation_cases
        FOR ALL
        USING (
            EXISTS (
                SELECT 1 FROM public.evaluation_datasets d
                WHERE d.id = evaluation_cases.dataset_id
                  AND public._aegis_rls_org_allowed(d.organization_id)
            )
        )
        WITH CHECK (
            EXISTS (
                SELECT 1 FROM public.evaluation_datasets d
                WHERE d.id = evaluation_cases.dataset_id
                  AND public._aegis_rls_org_allowed(d.organization_id)
            )
        )
        """
    )

    op.execute(
        "DROP POLICY IF EXISTS evaluation_results_tenant_isolation ON public.evaluation_results"
    )
    op.execute(
        """
        CREATE POLICY evaluation_results_tenant_isolation ON public.evaluation_results
        FOR ALL
        USING (
            EXISTS (
                SELECT 1 FROM public.evaluation_runs r
                WHERE r.id = evaluation_results.evaluation_run_id
                  AND public._aegis_rls_org_allowed(r.organization_id)
            )
        )
        WITH CHECK (
            EXISTS (
                SELECT 1 FROM public.evaluation_runs r
                WHERE r.id = evaluation_results.evaluation_run_id
                  AND public._aegis_rls_org_allowed(r.organization_id)
            )
        )
        """
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    for tbl in _TOP_LEVEL_RLS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON public.{tbl}")

    op.execute(
        "DROP POLICY IF EXISTS security_audit_logs_tenant_select ON public.security_audit_logs"
    )
    op.execute(
        "DROP POLICY IF EXISTS security_audit_logs_tenant_insert ON public.security_audit_logs"
    )
    op.execute("DROP POLICY IF EXISTS execution_spans_tenant_isolation ON public.execution_spans")
    op.execute("DROP POLICY IF EXISTS evaluation_cases_tenant_isolation ON public.evaluation_cases")
    op.execute(
        "DROP POLICY IF EXISTS evaluation_results_tenant_isolation ON public.evaluation_results"
    )

    for tbl in _ALL_RLS_TABLES:
        op.execute(f"ALTER TABLE public.{tbl} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{tbl} DISABLE ROW LEVEL SECURITY")

    op.execute("DROP FUNCTION IF EXISTS public._aegis_rls_org_allowed(UUID)")
    op.execute("REVOKE ALL ON public.security_audit_logs FROM aegis_app")
    for tbl in _OPERATIONAL_TABLES:
        op.execute(f"REVOKE ALL ON public.{tbl} FROM aegis_app")
    op.execute("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM aegis_app")
    op.execute("REVOKE USAGE ON SCHEMA public FROM aegis_app")
