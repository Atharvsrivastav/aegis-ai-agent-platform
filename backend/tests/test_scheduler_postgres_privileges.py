"""PostgreSQL 16 integration tests for automated least-privilege aegis_scheduler provisioning."""

from __future__ import annotations

import os
import uuid

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.orchestration.provision import provision_scheduler_identity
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


def test_provision_scheduler_identity_idempotent_and_least_privilege() -> None:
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
        # 1. Fresh automated provisioning
        with Session(admin_engine) as db:
            created = provision_scheduler_identity(db, db_role=sched_role, password=sched_pw)
            assert created == sched_role
            # 2. Repeated provisioning is idempotent
            repeated = provision_scheduler_identity(db, db_role=sched_role, password=sched_pw)
            assert repeated == sched_role

        # 3. Existing elevated role MUST fail closed
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    f"CREATE ROLE {elevated_role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    f"BYPASSRLS PASSWORD '{elevated_pw}'"
                )
            )
        with Session(admin_engine) as db:
            with pytest.raises(RuntimeError, match="BYPASSRLS"):
                provision_scheduler_identity(db, db_role=elevated_role, password=elevated_pw)

        # 4. Existing role with unexpected role membership MUST fail closed
        member_role = f"m9_sched_mem_{uuid.uuid4().hex[:10]}"
        excess_role = f"m9_sched_exc_{uuid.uuid4().hex[:10]}"
        try:
            with admin_engine.begin() as conn:
                conn.execute(
                    text(
                        f"CREATE ROLE {member_role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        f"NOBYPASSRLS NOINHERIT PASSWORD '{elevated_pw}'"
                    )
                )
                conn.execute(text(f"GRANT aegis_app TO {member_role}"))
                conn.execute(
                    text(
                        f"CREATE ROLE {excess_role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        f"NOBYPASSRLS NOINHERIT PASSWORD '{elevated_pw}'"
                    )
                )
                conn.execute(text(f"GRANT SELECT ON TABLE public.users TO {excess_role}"))
            with Session(admin_engine) as db:
                with pytest.raises(RuntimeError, match="unexpected role membership"):
                    provision_scheduler_identity(db, db_role=member_role, password=elevated_pw)
                with pytest.raises(RuntimeError, match="excessive grant"):
                    provision_scheduler_identity(db, db_role=excess_role, password=elevated_pw)
        finally:
            with admin_engine.begin() as conn:
                conn.execute(
                    text(f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {excess_role}")
                )
                conn.execute(text(f"DROP ROLE IF EXISTS {member_role}"))
                conn.execute(text(f"DROP ROLE IF EXISTS {excess_role}"))

        sched_url = base_url.set(username=sched_role, password=sched_pw)
        sched_engine = create_engine(sched_url)
        verify_scheduler_db_role_least_privilege(sched_engine, _prod_settings(str(sched_url)))

        elevated_url = base_url.set(username=elevated_role, password=elevated_pw)
        elevated_engine = create_engine(elevated_url)
        with pytest.raises(RuntimeError, match="BYPASSRLS"):
            verify_scheduler_db_role_least_privilege(
                elevated_engine, _prod_settings(str(elevated_url))
            )

        with sched_engine.connect() as sconn:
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

            with pytest.raises(ProgrammingError):
                sconn.execute(text("DELETE FROM public.alert_rules WHERE false"))
                sconn.rollback()
            sconn.rollback()

            for rpc_only_table in ("alert_rules", "webhook_deliveries"):
                with pytest.raises(ProgrammingError):
                    sconn.execute(text(f"SELECT COUNT(*) FROM public.{rpc_only_table}"))
                    sconn.rollback()
                sconn.rollback()

        # Legacy PR #54 grant reconciliation: seed old direct-table + RLS-helper grants,
        # re-run provision_scheduler_identity(), and verify effective privileges are RPC-only.
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    f"GRANT EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) "
                    f"TO {sched_role}"
                )
            )
            conn.execute(text(f"GRANT SELECT ON TABLE public.organizations TO {sched_role}"))
            conn.execute(
                text(
                    f"GRANT SELECT, UPDATE (next_eval_at) ON TABLE public.alert_rules "
                    f"TO {sched_role}"
                )
            )
            conn.execute(text(f"GRANT SELECT ON TABLE public.webhook_deliveries TO {sched_role}"))
            conn.execute(
                text(f"GRANT SELECT, INSERT ON TABLE public.execution_jobs TO {sched_role}")
            )

        with Session(admin_engine) as db:
            provision_scheduler_identity(db, db_role=sched_role, password=sched_pw)

        with sched_engine.connect() as sconn:
            for legacy_table in (
                "organizations",
                "alert_rules",
                "webhook_deliveries",
                "execution_jobs",
            ):
                with pytest.raises(ProgrammingError):
                    sconn.execute(text(f"SELECT 1 FROM public.{legacy_table} LIMIT 1"))
                    sconn.rollback()
                sconn.rollback()
            assert (
                sconn.execute(
                    text(
                        "SELECT has_function_privilege("
                        "current_user, 'public._aegis_rls_org_allowed(uuid)', 'EXECUTE')"
                    )
                ).scalar_one()
                is False
            )
            for approved_rpc in (
                "public.aegis_scheduler_enqueue_due_alert_evaluations(timestamptz, integer)",
                "public.aegis_scheduler_enqueue_due_webhook_deliveries(timestamptz, integer)",
                "public.aegis_scheduler_enqueue_retention_cleanup(timestamptz, integer)",
            ):
                assert (
                    sconn.execute(
                        text("SELECT has_function_privilege(current_user, :fn, 'EXECUTE')"),
                        {"fn": approved_rpc},
                    ).scalar_one()
                    is True
                )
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
            conn.execute(text(f"DROP OWNED BY {sched_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {sched_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {elevated_role}"))
        admin_engine.dispose()
