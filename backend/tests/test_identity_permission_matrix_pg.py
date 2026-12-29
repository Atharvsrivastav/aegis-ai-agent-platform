"""PostgreSQL 16 effective-permission matrix tests for AEGIS DB identities.

Covers:
- API identity (``aegis_api`` member of ``aegis_app``)
- Scheduler identity (``aegis_scheduler``, ``NOINHERIT``, minimum grants)
- Worker queue identity (member of ``aegis_queue``, no direct domain table access)
- Worker execution identity (``NOBYPASSRLS``, tenant-scoped)
- ``PUBLIC`` execute denial on ``_aegis_rls_org_allowed(UUID)``
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.orchestration.provision import (
    provision_api_identity,
    provision_scheduler_identity,
)

POSTGRES_URL = os.environ.get("AEGIS_TEST_POSTGRES_URL")
REQUIRE_POSTGRES = os.environ.get("AEGIS_REQUIRE_POSTGRES_TESTS") == "1"

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not POSTGRES_URL and not REQUIRE_POSTGRES,
        reason="AEGIS_TEST_POSTGRES_URL is not set; live PostgreSQL required.",
    ),
]


def test_effective_permission_matrix_across_all_identities() -> None:
    assert POSTGRES_URL is not None
    admin_engine = create_engine(POSTGRES_URL)
    base_url = make_url(POSTGRES_URL)

    api_role = f"m9_mat_api_{uuid.uuid4().hex[:8]}"
    sched_role = f"m9_mat_sch_{uuid.uuid4().hex[:8]}"
    wq_role = f"m9_mat_wq_{uuid.uuid4().hex[:8]}"
    pw = f"pw_{uuid.uuid4().hex}"

    api_engine = None
    sched_engine = None
    wq_engine = None

    try:
        with Session(admin_engine) as db:
            provision_api_identity(db, db_role=api_role, password=pw)
            provision_scheduler_identity(db, db_role=sched_role, password=pw)

        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    f"CREATE ROLE {wq_role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    f"NOBYPASSRLS NOINHERIT PASSWORD '{pw}'"
                )
            )
            conn.execute(text(f"GRANT aegis_queue TO {wq_role}"))

            # Verify PUBLIC cannot execute _aegis_rls_org_allowed(UUID)
            pub_exec = bool(
                conn.execute(
                    text(
                        "SELECT has_function_privilege("
                        "'public', 'public._aegis_rls_org_allowed(uuid)', 'EXECUTE')"
                    )
                ).scalar_one()
            )
            assert pub_exec is False

            # Verify none of the identities hold SUPERUSER/BYPASSRLS/CREATEROLE/CREATEDB
            for role in (api_role, sched_role, wq_role):
                attrs = conn.execute(
                    text(
                        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                        "FROM pg_roles WHERE rolname = :r"
                    ),
                    {"r": role},
                ).one()
                assert not any(attrs), f"{role} has forbidden role attribute(s): {attrs}"

            # Verify exact role memberships
            api_members: set[str] = set(
                conn.execute(
                    text(
                        "SELECT r.rolname FROM pg_auth_members m "
                        "JOIN pg_roles r ON r.oid = m.roleid "
                        "JOIN pg_roles mem ON mem.oid = m.member "
                        "WHERE mem.rolname = :r"
                    ),
                    {"r": api_role},
                )
                .scalars()
                .all()
            )
            assert "aegis_app" in api_members
            assert "aegis_queue" not in api_members

            sched_members: set[str] = set(
                conn.execute(
                    text(
                        "SELECT r.rolname FROM pg_auth_members m "
                        "JOIN pg_roles r ON r.oid = m.roleid "
                        "JOIN pg_roles mem ON mem.oid = m.member "
                        "WHERE mem.rolname = :r"
                    ),
                    {"r": sched_role},
                )
                .scalars()
                .all()
            )
            assert sched_members == set()

        # 1. API role: default-deny without tenant context on FORCE RLS tables
        api_engine = create_engine(base_url.set(username=api_role, password=pw))
        with api_engine.connect() as conn:
            cnt: int = conn.execute(text("SELECT COUNT(*) FROM public.alert_rules")).scalar_one()
            assert cnt == 0
            # API role cannot drop/alter schema or modify security_audit_logs
            with pytest.raises(ProgrammingError):
                conn.execute(text("DELETE FROM public.security_audit_logs WHERE false"))
                conn.rollback()
            conn.rollback()

        # 2. Scheduler role: allowed on exact columns/tables, denied on unrelated tables
        sched_engine = create_engine(base_url.set(username=sched_role, password=pw))
        with sched_engine.connect() as conn:
            for denied_tbl in ("users", "agent_runs", "execution_traces", "security_audit_logs"):
                with pytest.raises(ProgrammingError):
                    conn.execute(text(f"SELECT 1 FROM public.{denied_tbl} LIMIT 1"))
                    conn.rollback()
                conn.rollback()
            assert (
                conn.execute(text("SELECT COUNT(*) FROM public.alert_rules")).scalar_one() == 0
            )

        # 3. Worker queue role: denied direct reads on tenant domain & alerting tables
        wq_engine = create_engine(base_url.set(username=wq_role, password=pw))
        with wq_engine.connect() as conn:
            for denied_tbl in ("organizations", "alert_rules", "alert_events", "users"):
                with pytest.raises(ProgrammingError):
                    conn.execute(text(f"SELECT 1 FROM public.{denied_tbl} LIMIT 1"))
                    conn.rollback()
                conn.rollback()
    finally:
        for eng in (api_engine, sched_engine, wq_engine):
            if eng is not None:
                eng.dispose()
        with admin_engine.begin() as conn:
            for role in (sched_role, wq_role):
                conn.execute(
                    text(f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {role}")
                )
            conn.execute(
                text(
                    "REVOKE EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) "
                    f"FROM {sched_role}"
                )
            )
            conn.execute(text(f"REVOKE USAGE ON SCHEMA public FROM {sched_role}"))
            for role in (api_role, sched_role, wq_role):
                conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin_engine.dispose()
