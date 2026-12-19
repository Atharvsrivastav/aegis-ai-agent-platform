"""PostgreSQL 16 integration tests for M9.1 alerting FORCE RLS, composite FKs, and constraints."""

from __future__ import annotations

import os
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from alembic import command

POSTGRES_URL = os.environ.get("AEGIS_TEST_POSTGRES_URL")
REQUIRE_POSTGRES = os.environ.get("AEGIS_REQUIRE_POSTGRES_TESTS") == "1"

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not POSTGRES_URL and not REQUIRE_POSTGRES,
        reason="AEGIS_TEST_POSTGRES_URL is not set; live PostgreSQL required.",
    ),
]

_TABLES = (
    "alert_rules",
    "alert_events",
    "webhook_deliveries",
    "webhook_delivery_attempts",
)


def _alembic_config() -> Config:
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    return cfg


def test_alerting_force_rls_enabled_and_migration_roundtrip() -> None:
    assert POSTGRES_URL is not None
    cfg = _alembic_config()
    command.downgrade(cfg, "0017_rls_default_deny_api_role")
    command.upgrade(cfg, "0018_alerting_and_outbox")

    engine = create_engine(POSTGRES_URL)
    try:
        with engine.connect() as conn:
            for table in _TABLES:
                row = conn.execute(
                    text(
                        "SELECT relrowsecurity, relforcerowsecurity "
                        "FROM pg_class WHERE relname = :t"
                    ),
                    {"t": table},
                ).one()
                assert row.relrowsecurity is True, f"{table} missing ENABLE RLS"
                assert row.relforcerowsecurity is True, f"{table} missing FORCE RLS"
    finally:
        engine.dispose()


def test_alerting_rls_isolation_and_composite_fk_enforcement() -> None:
    assert POSTGRES_URL is not None
    engine = create_engine(POSTGRES_URL)
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    rule_a = uuid.uuid4()
    ev_a = uuid.uuid4()
    ev_b = uuid.uuid4()
    del_a = uuid.uuid4()

    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO organizations (id, name, slug, status, created_at, updated_at) "
                    "VALUES (:a, 'M9 Org A', :sa, 'active', now(), now()), "
                    "(:b, 'M9 Org B', :sb, 'active', now(), now())"
                ),
                {
                    "a": org_a,
                    "b": org_b,
                    "sa": f"m9a-{org_a.hex[:8]}",
                    "sb": f"m9b-{org_b.hex[:8]}",
                },
            )
            conn.execute(
                text(
                    "INSERT INTO alert_rules "
                    "(id, organization_id, name, metric_type, threshold, next_eval_at, "
                    "created_at, updated_at) "
                    "VALUES (:r, :a, 'Budget', 'cost_budget_usd', 10, now(), now(), now())"
                ),
                {"r": rule_a, "a": org_a},
            )
            conn.execute(
                text(
                    "INSERT INTO alert_events "
                    "(id, organization_id, rule_id, dedup_key, status, observed_value, "
                    "threshold, triggered_at) "
                    "VALUES (:e, :a, :r, 'shared-key', 'firing', 12, 10, now())"
                ),
                {"e": ev_a, "a": org_a, "r": rule_a},
            )
            # Identical dedup_key in Org B succeeds
            conn.execute(
                text(
                    "INSERT INTO alert_events "
                    "(id, organization_id, dedup_key, status, observed_value, "
                    "threshold, triggered_at) "
                    "VALUES (:e, :b, 'shared-key', 'firing', 12, 10, now())"
                ),
                {"e": ev_b, "b": org_b},
            )
            conn.execute(
                text(
                    "INSERT INTO webhook_deliveries "
                    "(id, organization_id, event_id, notification_kind, idempotency_key, "
                    "status, attempt_count, next_attempt_at, created_at) "
                    "VALUES (:d, :a, :e, 'initial', :k, 'pending', 0, now(), now())"
                ),
                {"d": del_a, "a": org_a, "e": ev_a, "k": f"idem-{del_a.hex}"},
            )

        # Cross-tenant composite FK rejection: Org B event referencing Org A rule
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO alert_events "
                        "(id, organization_id, rule_id, dedup_key, status, observed_value, "
                        "threshold, triggered_at) "
                        "VALUES (:e, :b, :r, 'bad-fk', 'firing', 1, 1, now())"
                    ),
                    {"e": uuid.uuid4(), "b": org_b, "r": rule_a},
                )

        # Cross-tenant composite FK rejection: Org B delivery referencing Org A event
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO webhook_deliveries "
                        "(id, organization_id, event_id, notification_kind, idempotency_key, "
                        "status, attempt_count, next_attempt_at, created_at) "
                        "VALUES (:d, :b, :e, 'initial', :k, 'pending', 0, now(), now())"
                    ),
                    {"d": uuid.uuid4(), "b": org_b, "e": ev_a, "k": f"bad-{uuid.uuid4().hex}"},
                )

        # Cross-tenant composite FK rejection: Org B attempt referencing Org A delivery
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO webhook_delivery_attempts "
                        "(id, organization_id, delivery_id, attempt_number, attempted_at) "
                        "VALUES (:id, :b, :d, 1, now())"
                    ),
                    {"id": uuid.uuid4(), "b": org_b, "d": del_a},
                )

        # Duplicate active dedup_key in SAME organization rejected
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO alert_events "
                        "(id, organization_id, rule_id, dedup_key, status, observed_value, "
                        "threshold, triggered_at) "
                        "VALUES (:e, :a, :r, 'shared-key', 'firing', :v, 10, now())"
                    ),
                    {"e": uuid.uuid4(), "a": org_a, "r": rule_a, "v": Decimal("15")},
                )

        # RLS check via SET LOCAL ROLE: session_user is still superuser, so _aegis_rls_org_allowed
        # denies by default (even with app.current_organization_id set).
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE aegis_app"))
            cnt_unset: int = conn.execute(text("SELECT COUNT(*) FROM alert_rules")).scalar_one()
            assert cnt_unset == 0
            conn.execute(
                text("SELECT set_config('app.current_organization_id', :org, true)"),
                {"org": str(org_b)},
            )
            visible_ev_b_denied: int = conn.execute(
                text("SELECT COUNT(*) FROM alert_events WHERE id = :e"), {"e": ev_b}
            ).scalar_one()
            assert visible_ev_b_denied == 0

        # RLS check via a real LOGIN NOBYPASSRLS role that is a member of aegis_app.
        test_role = f"m9_rls_test_{uuid.uuid4().hex[:10]}"
        test_pw = f"pw_{uuid.uuid4().hex}"
        base_url = make_url(POSTGRES_URL)
        role_url = base_url.set(username=test_role, password=test_pw)
        role_engine = None
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        f"CREATE ROLE {test_role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        f"NOBYPASSRLS PASSWORD '{test_pw}'"
                    )
                )
                conn.execute(text(f"GRANT aegis_app TO {test_role}"))

            role_engine = create_engine(role_url)
            with role_engine.begin() as rconn:
                # Unset tenant context -> 0 rows (default-deny)
                cnt_role_unset: int = rconn.execute(
                    text("SELECT COUNT(*) FROM alert_rules")
                ).scalar_one()
                assert cnt_role_unset == 0
                # Org B context -> cannot see Org A rule, CAN see Org B event
                rconn.execute(
                    text("SELECT set_config('app.current_organization_id', :org, true)"),
                    {"org": str(org_b)},
                )
                visible_rules: int = rconn.execute(
                    text("SELECT COUNT(*) FROM alert_rules WHERE id = :r"), {"r": rule_a}
                ).scalar_one()
                assert visible_rules == 0
                visible_ev_b: int = rconn.execute(
                    text("SELECT COUNT(*) FROM alert_events WHERE id = :e"), {"e": ev_b}
                ).scalar_one()
                assert visible_ev_b == 1
        finally:
            if role_engine is not None:
                role_engine.dispose()
            with engine.begin() as conn:
                conn.execute(text(f"DROP ROLE IF EXISTS {test_role}"))
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM organizations WHERE id IN (:a, :b)"), {"a": org_a, "b": org_b}
            )
        engine.dispose()
