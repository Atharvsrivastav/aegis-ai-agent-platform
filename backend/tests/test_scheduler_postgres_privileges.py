"""PostgreSQL 16 integration tests for least-privilege aegis_scheduler DB role."""

from __future__ import annotations

import os
import uuid

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from app.core.config import Settings
from app.orchestration.scheduler_runner import verify_scheduler_db_role_least_privilege

POSTGRES_URL = os.environ.get("AEGIS_TEST_POSTGRES_URL")
REQUIRE_POSTGRES = os.environ.get("AEGIS_REQUIRE_POSTGRES_TESTS") == "1"

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not POSTGRES_URL and not REQUIRE_POSTGRES,
        reason="AEGIS_TEST_POSTGRES_URL is not set; live PostgreSQL required.",
    ),
]


def _prod_settings(db_url: str) -> Settings:
    return Settings(
        app_name="AEGIS",
        app_version="0.1.0",
        environment="production",
        debug=False,
        log_level="WARNING",
        database_url=db_url,
        api_key=SecretStr("pg-sched-audit-key"),
    )


def test_scheduler_least_privilege_role_enforces_exact_grants_and_rls() -> None:
    assert POSTGRES_URL is not None
    admin_engine = create_engine(POSTGRES_URL)
    sched_role = f"m9_sched_{uuid.uuid4().hex[:10]}"
    sched_pw = f"pw_{uuid.uuid4().hex}"
    elevated_role = f"m9_sched_bad_{uuid.uuid4().hex[:10]}"
    elevated_pw = f"pw_{uuid.uuid4().hex}"
    base_url = make_url(POSTGRES_URL)
    sched_engine = None
    elevated_engine = None

    try:
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    f"CREATE ROLE {sched_role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    f"NOBYPASSRLS NOINHERIT PASSWORD '{sched_pw}'"
                )
            )
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {sched_role}"))
            conn.execute(text(f"GRANT SELECT ON TABLE public.organizations TO {sched_role}"))
            conn.execute(
                text(
                    f"GRANT SELECT, UPDATE (next_eval_at) ON TABLE public.alert_rules "
                    f"TO {sched_role}"
                )
            )
            conn.execute(
                text(f"GRANT SELECT ON TABLE public.webhook_deliveries TO {sched_role}")
            )
            conn.execute(
                text(f"GRANT SELECT, INSERT ON TABLE public.execution_jobs TO {sched_role}")
            )
            conn.execute(
                text(
                    "GRANT EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) "
                    f"TO {sched_role}"
                )
            )

            conn.execute(
                text(
                    f"CREATE ROLE {elevated_role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    f"BYPASSRLS PASSWORD '{elevated_pw}'"
                )
            )

        sched_url = base_url.set(username=sched_role, password=sched_pw)
        sched_engine = create_engine(sched_url)
        # Least-privilege role passes startup verification
        verify_scheduler_db_role_least_privilege(sched_engine, _prod_settings(str(sched_url)))

        elevated_url = base_url.set(username=elevated_role, password=elevated_pw)
        elevated_engine = create_engine(elevated_url)
        # BYPASSRLS role fails closed
        with pytest.raises(RuntimeError, match="BYPASSRLS"):
            verify_scheduler_db_role_least_privilege(
                elevated_engine, _prod_settings(str(elevated_url))
            )

        with sched_engine.connect() as sconn:
            # Unauthorized tables must raise InsufficientPrivilege / ProgrammingError
            for forbidden_table in (
                "users",
                "agent_runs",
                "execution_traces",
                "security_audit_logs",
            ):
                with pytest.raises(ProgrammingError):
                    sconn.execute(text(f"SELECT 1 FROM public.{forbidden_table} LIMIT 1"))
                    sconn.rollback()
                sconn.rollback()

            # DELETE must be forbidden on alert_rules and execution_jobs
            with pytest.raises(ProgrammingError):
                sconn.execute(text("DELETE FROM public.alert_rules WHERE false"))
                sconn.rollback()
            sconn.rollback()

            # FORCE RLS still hides tenant rows when app.current_organization_id is unset
            visible_rules: int = sconn.execute(
                text("SELECT COUNT(*) FROM public.alert_rules")
            ).scalar_one()
            assert visible_rules == 0
            visible_deliveries: int = sconn.execute(
                text("SELECT COUNT(*) FROM public.webhook_deliveries")
            ).scalar_one()
            assert visible_deliveries == 0
    finally:
        if sched_engine is not None:
            sched_engine.dispose()
        if elevated_engine is not None:
            elevated_engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(
                text(f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {sched_role}")
            )
            conn.execute(
                text(
                    "REVOKE EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) "
                    f"FROM {sched_role}"
                )
            )
            conn.execute(text(f"REVOKE USAGE ON SCHEMA public FROM {sched_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {sched_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {elevated_role}"))
        admin_engine.dispose()
