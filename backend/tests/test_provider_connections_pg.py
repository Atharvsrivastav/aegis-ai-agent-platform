"""PostgreSQL 16 FORCE RLS integration tests for provider_connections."""

import base64
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.orchestration.provision import provision_api_identity, provision_worker_identity
from app.schemas.provider import ProviderConnectionCreateRequest
from app.services.maintenance_service import purge_expired_auth_and_rate_limit_records
from app.services.provider_service import (
    create_provider_connection,
    list_provider_connections,
)

POSTGRES_URL = os.getenv("AEGIS_TEST_POSTGRES_URL")


@pytest.mark.postgres
@pytest.mark.skipif(not POSTGRES_URL, reason="AEGIS_TEST_POSTGRES_URL is not set.")
def test_provider_connections_rls_isolation_pg() -> None:
    """Verify FORCE RLS isolates provider_connections across organizations."""
    assert POSTGRES_URL is not None
    admin_engine = create_engine(POSTGRES_URL)
    base_url = make_url(POSTGRES_URL)
    suffix = uuid.uuid4().hex[:8]
    api_role = f"m10_api_{suffix}"
    pw = f"pw_{uuid.uuid4().hex}"
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    settings = Settings(
        environment="test",
        database_url=POSTGRES_URL,
        api_key="test-key",
        provider_encryption_key=base64.b64encode(os.urandom(32)).decode("ascii"),
        provider_encryption_key_id="v1",
    )
    api_engine = None

    try:
        with admin_engine.begin() as conn:
            for oid, name, slug in (
                (org_a, "M10 Org A", f"m10-a-{suffix}"),
                (org_b, "M10 Org B", f"m10-b-{suffix}"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO organizations "
                        "(id, name, slug, status, created_at, updated_at) "
                        "VALUES (:id, :n, :s, 'active', now(), now())"
                    ),
                    {"id": oid, "n": name, "s": slug},
                )
        with Session(admin_engine) as db:
            provision_api_identity(db, db_role=api_role, password=pw)

        api_engine = create_engine(base_url.set(username=api_role, password=pw))
        with Session(api_engine) as db:
            db.info["organization_id"] = str(org_a)
            db.execute(
                text("SELECT set_config('app.current_organization_id', :o, true)"),
                {"o": str(org_a)},
            )
            created = create_provider_connection(
                db,
                settings,
                organization_id=org_a,
                actor_user_id=None,
                payload=ProviderConnectionCreateRequest(
                    name=f"conn-{suffix}",
                    provider="google",
                    auth_mode="byok",
                    credentials={"api_key": "AIzaSecretTestKey1234567890"},
                    config={},
                ),
            )
            assert created.organization_id == org_a

        with Session(api_engine) as db:
            db.execute(
                text("SELECT set_config('app.current_organization_id', :o, true)"),
                {"o": str(org_b)},
            )
            assert list_provider_connections(db, organization_id=org_a) == []
            assert list_provider_connections(db, organization_id=org_b) == []
    finally:
        if api_engine is not None:
            api_engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM security_audit_logs WHERE organization_id IN (:a, :b)"),
                {"a": org_a, "b": org_b},
            )
            conn.execute(
                text("DELETE FROM provider_connections WHERE organization_id IN (:a, :b)"),
                {"a": org_a, "b": org_b},
            )
            conn.execute(
                text("DELETE FROM organizations WHERE id IN (:a, :b)"),
                {"a": org_a, "b": org_b},
            )
            conn.execute(text(f"DROP OWNED BY {api_role}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {api_role}"))
        admin_engine.dispose()


@pytest.mark.postgres
@pytest.mark.skipif(not POSTGRES_URL, reason="AEGIS_TEST_POSTGRES_URL is not set.")
def test_worker_exec_retention_cleanup_rpc_pg() -> None:
    """Verify worker execution role runs retention_cleanup RPC without direct table grants."""
    assert POSTGRES_URL is not None
    admin_engine = create_engine(POSTGRES_URL)
    base_url = make_url(POSTGRES_URL)
    suffix = uuid.uuid4().hex[:8]
    worker_name = f"m10-ret-w-{suffix}"
    q_role = f"m10_ret_q_{suffix}"
    e_role = f"m10_ret_e_{suffix}"
    pw = f"pw_{uuid.uuid4().hex}"
    org_id = uuid.uuid4()
    exec_engine = None

    try:
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO organizations (id, name, slug, status, created_at, updated_at) "
                    "VALUES (:id, 'Retention Org', :s, 'active', now(), now())"
                ),
                {"id": org_id, "s": f"m10-ret-{suffix}"},
            )
        with Session(admin_engine) as db:
            provision_worker_identity(
                db,
                worker_name=worker_name,
                organization_ids=[org_id],
                queue_db_role=q_role,
                exec_db_role=e_role,
                create_pg_roles=True,
                queue_password=pw,
                exec_password=pw,
            )

        exec_engine = create_engine(base_url.set(username=e_role, password=pw))
        with Session(exec_engine) as db:
            counts = purge_expired_auth_and_rate_limit_records(
                db, rate_limit_retention_hours=24, commit=True
            )
            assert set(counts.keys()) == {
                "console_sessions_deleted",
                "login_rate_limits_deleted",
                "api_rate_limits_deleted",
            }
    finally:
        if exec_engine is not None:
            exec_engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM worker_principals WHERE db_role IN (:q, :e)"
                ),
                {"q": q_role, "e": e_role},
            )
            conn.execute(
                text(
                    "DELETE FROM worker_organization_scopes WHERE organization_id = :o"
                ),
                {"o": org_id},
            )
            conn.execute(text("DELETE FROM workers WHERE name = :w"), {"w": worker_name})
            conn.execute(text("DELETE FROM organizations WHERE id = :o"), {"o": org_id})
            for role in (q_role, e_role):
                conn.execute(text(f"DROP OWNED BY {role}"))
                conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin_engine.dispose()
