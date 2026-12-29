"""PostgreSQL 16 effective-permission matrix tests for all four AEGIS DB identities.

Provisions and verifies:
1. API identity (``provision_api_identity`` -> ``aegis_app`` member)
2. Scheduler identity (``provision_scheduler_identity`` -> ``NOINHERIT``, minimum grants)
3. Worker queue identity (``provision_worker_identity`` -> ``aegis_queue`` member)
4. Worker execution identity (``provision_worker_identity`` -> tenant-scoped ``NOBYPASSRLS``)
5. ``PUBLIC`` execute denial on ``public._aegis_rls_org_allowed(UUID)``
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app.orchestration.provision import (
    UnsafePostgresRoleError,
    provision_api_identity,
    provision_reaper_identity,
    provision_scheduler_identity,
    provision_worker_identity,
)
from app.orchestration.scheduler_runner import run_scheduler_cycle

POSTGRES_URL = os.environ.get("AEGIS_TEST_POSTGRES_URL")
REQUIRE_POSTGRES = os.environ.get("AEGIS_REQUIRE_POSTGRES_TESTS") == "1"

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not POSTGRES_URL and not REQUIRE_POSTGRES,
        reason="AEGIS_TEST_POSTGRES_URL is not set; live PostgreSQL required.",
    ),
]


def test_effective_permission_matrix_across_all_four_identities() -> None:
    assert POSTGRES_URL is not None
    admin_engine = create_engine(POSTGRES_URL)
    base_url = make_url(POSTGRES_URL)

    suffix = uuid.uuid4().hex[:8]
    api_role = f"m9_mat_api_{suffix}"
    sched_role = f"m9_mat_sch_{suffix}"
    wq_role = f"m9_mat_wq_{suffix}"
    we_role = f"m9_mat_we_{suffix}"
    worker_name = f"m9-mat-worker-{suffix}"
    pw = f"pw_{uuid.uuid4().hex}"

    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    rule_a = uuid.uuid4()
    rule_b = uuid.uuid4()
    event_a = uuid.uuid4()
    delivery_a = uuid.uuid4()
    agent_a = uuid.uuid4()
    agent_b = uuid.uuid4()
    run_a = uuid.uuid4()
    run_b = uuid.uuid4()
    trace_a = uuid.uuid4()
    trace_b = uuid.uuid4()
    api_rule_a = uuid.uuid4()
    worker_id: uuid.UUID | None = None

    api_engine = None
    sched_engine = None
    wq_engine = None
    we_engine = None

    try:
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO organizations (id, name, slug, status, created_at, updated_at) "
                    "VALUES (:a, 'Mat Org A', :sa, 'active', now(), now()), "
                    "(:b, 'Mat Org B', :sb, 'active', now(), now())"
                ),
                {"a": org_a, "b": org_b, "sa": f"mata-{suffix}", "sb": f"matb-{suffix}"},
            )
            conn.execute(
                text(
                    "INSERT INTO alert_rules "
                    "(id, organization_id, name, metric_type, threshold, next_eval_at, "
                    "created_at, updated_at) "
                    "VALUES (:ra, :a, 'Rule A', 'worker_stale', 1, now(), now(), now()), "
                    "(:rb, :b, 'Rule B', 'worker_stale', 1, now(), now(), now())"
                ),
                {"ra": rule_a, "rb": rule_b, "a": org_a, "b": org_b},
            )
            conn.execute(
                text(
                    "INSERT INTO alert_events "
                    "(id, organization_id, rule_id, dedup_key, status, observed_value, "
                    "threshold, triggered_at) "
                    "VALUES (:ea, :a, :ra, :dk, 'firing', 2, 1, now())"
                ),
                {"ea": event_a, "a": org_a, "ra": rule_a, "dk": f"dk-{suffix}"},
            )
            conn.execute(
                text(
                    "INSERT INTO webhook_deliveries "
                    "(id, organization_id, event_id, notification_kind, idempotency_key, "
                    "status, attempt_count, next_attempt_at, created_at) "
                    "VALUES (:da, :a, :ea, 'initial', :ik, 'pending', 0, now(), now())"
                ),
                {"da": delivery_a, "a": org_a, "ea": event_a, "ik": f"wh-ik-{suffix}"},
            )
            conn.execute(
                text(
                    "INSERT INTO agent_definitions "
                    "(id, organization_id, name, model_provider, model_name, system_prompt, "
                    "configuration, created_at, updated_at) "
                    "VALUES (:aa, :a, 'Agent A', 'test', 'test', 'hi', '{}'::jsonb, now(), now()), "
                    "(:ab, :b, 'Agent B', 'test', 'test', 'hi', '{}'::jsonb, now(), now())"
                ),
                {"aa": agent_a, "ab": agent_b, "a": org_a, "b": org_b},
            )
            conn.execute(
                text(
                    "INSERT INTO agent_runs "
                    "(id, organization_id, agent_id, status, input, created_at) "
                    "VALUES (:ra, :a, :aa, 'completed', '{}'::jsonb, now()), "
                    "(:rb, :b, :ab, 'completed', '{}'::jsonb, now())"
                ),
                {"ra": run_a, "rb": run_b, "a": org_a, "b": org_b, "aa": agent_a, "ab": agent_b},
            )
            conn.execute(
                text(
                    "INSERT INTO execution_traces "
                    "(id, organization_id, trace_id, run_id, agent_id, provider, model, status, "
                    "started_at, duration_ms, input_tokens, output_tokens, total_tokens, "
                    "retry_count, currency, metadata, created_at) "
                    "VALUES (:ta, :a, :tida, :ra, :aa, 'test', 'test', 'completed', "
                    "now(), 0.0, 0, 0, 0, 0, 'USD', '{}'::jsonb, now()), "
                    "(:tb, :b, :tidb, :rb, :ab, 'test', 'test', 'completed', "
                    "now(), 0.0, 0, 0, 0, 0, 'USD', '{}'::jsonb, now())"
                ),
                {
                    "ta": trace_a,
                    "tb": trace_b,
                    "tida": f"tr-a-{suffix}",
                    "tidb": f"tr-b-{suffix}",
                    "ra": run_a,
                    "rb": run_b,
                    "a": org_a,
                    "b": org_b,
                    "aa": agent_a,
                    "ab": agent_b,
                },
            )

        with Session(admin_engine) as db:
            provision_api_identity(db, db_role=api_role, password=pw)
            provision_scheduler_identity(db, db_role=sched_role, password=pw)
            worker = provision_worker_identity(
                db,
                worker_name=worker_name,
                queue_db_role=wq_role,
                exec_db_role=we_role,
                organization_ids=[org_a],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            worker_id = worker.id

        with admin_engine.begin() as conn:
            pub_exec = bool(
                conn.execute(
                    text(
                        "SELECT has_function_privilege("
                        "'public', 'public._aegis_rls_org_allowed(uuid)', 'EXECUTE')"
                    )
                ).scalar_one()
            )
            assert pub_exec is False

            # All four roles must lack SUPERUSER / BYPASSRLS / CREATEROLE / CREATEDB
            for role in (api_role, sched_role, wq_role, we_role):
                attrs = conn.execute(
                    text(
                        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                        "FROM pg_roles WHERE rolname = :r"
                    ),
                    {"r": role},
                ).one()
                assert not any(attrs), f"{role} has forbidden role attribute(s): {attrs}"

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

        # 1. API role: positive same-tenant read, negative cross-tenant & audit DELETE
        api_engine = create_engine(base_url.set(username=api_role, password=pw))
        with api_engine.begin() as conn:
            assert (
                conn.execute(text("SELECT COUNT(*) FROM public.alert_rules")).scalar_one() == 0
            )
            conn.execute(
                text("SELECT set_config('app.current_organization_id', :o, true)"),
                {"o": str(org_a)},
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.alert_rules WHERE id = :r"), {"r": rule_a}
                ).scalar_one()
                == 1
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.alert_rules WHERE id = :r"), {"r": rule_b}
                ).scalar_one()
                == 0
            )
            # Positive tenant-scoped write for API role
            conn.execute(
                text(
                    "INSERT INTO public.alert_rules "
                    "(id, organization_id, name, metric_type, threshold, next_eval_at, "
                    "created_at, updated_at) "
                    "VALUES (:id, :o, 'API Created Rule', 'worker_stale', 1, now(), now(), now())"
                ),
                {"id": api_rule_a, "o": org_a},
            )
            # Cross-tenant UPDATE affects 0 rows under RLS
            updated = conn.execute(
                text("UPDATE public.alert_rules SET name = 'Tampered' WHERE id = :r"),
                {"r": rule_b},
            ).rowcount
            assert updated == 0
        with api_engine.connect() as conn:
            with pytest.raises(ProgrammingError):
                conn.execute(text("DELETE FROM public.security_audit_logs WHERE false"))
                conn.rollback()
            conn.rollback()

        # 2. Scheduler role: denied direct reads on ALL tenant/sensitive tables (RPC-only)
        sched_engine = create_engine(base_url.set(username=sched_role, password=pw))
        with sched_engine.connect() as conn:
            for denied_tbl in (
                "users",
                "agent_runs",
                "execution_traces",
                "security_audit_logs",
                "alert_rules",
                "webhook_deliveries",
                "execution_jobs",
                "organizations",
            ):
                with pytest.raises(ProgrammingError):
                    conn.execute(text(f"SELECT 1 FROM public.{denied_tbl} LIMIT 1"))
                    conn.rollback()
                conn.rollback()
            with pytest.raises(ProgrammingError):
                conn.execute(text("DELETE FROM public.alert_rules WHERE false"))
                conn.rollback()
            conn.rollback()
        # End-to-end scheduler runtime wiring via run_scheduler_cycle()
        sched_sf = sessionmaker(bind=sched_engine)
        counts_first = run_scheduler_cycle(sched_sf, limit=50, rate_limit_retention_hours=24)
        assert counts_first["alert_evaluations_enqueued"] >= 2
        assert counts_first["webhook_deliveries_enqueued"] >= 1
        assert counts_first["retention_cleanups_enqueued"] >= 2
        # Repeated sweep is idempotent
        counts_second = run_scheduler_cycle(sched_sf, limit=50, rate_limit_retention_hours=24)
        assert counts_second["alert_evaluations_enqueued"] == 0
        assert counts_second["webhook_deliveries_enqueued"] == 0
        assert counts_second["retention_cleanups_enqueued"] == 0
        # Verify next_eval_at was actually advanced for rule_a and webhook job payload matches
        with admin_engine.begin() as conn:
            is_future = bool(
                conn.execute(
                    text("SELECT next_eval_at > now() FROM public.alert_rules WHERE id = :r"),
                    {"r": rule_a},
                ).scalar_one()
            )
            assert is_future is True
            wh_job = conn.execute(
                text(
                    "SELECT organization_id, job_type, payload FROM public.execution_jobs "
                    "WHERE idempotency_key = :ik"
                ),
                {"ik": f"webhook_del:{delivery_a}:att:1"},
            ).one()
            assert wh_job.organization_id == org_a
            assert wh_job.job_type == "webhook_delivery"
            assert wh_job.payload == {"delivery_id": str(delivery_a)}

        # 3. Worker queue role: authorized SECURITY DEFINER RPC claims exact seeded job
        expected_job_id = uuid.uuid4()
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO public.execution_jobs "
                    "(id, organization_id, job_type, status, priority, payload, idempotency_key, "
                    "attempts, max_attempts, cancel_requested, scheduled_at, "
                    "created_at, updated_at) "
                    "VALUES (:id, :o, 'alert_evaluation', 'queued', 100, "
                    "jsonb_build_object('rule_id', CAST(:r AS text)), :ik, 0, 3, FALSE, "
                    "now(), now(), now())"
                ),
                {
                    "id": expected_job_id,
                    "o": org_a,
                    "r": str(rule_a),
                    "ik": f"queue_claim_exact:{suffix}",
                },
            )
        wq_engine = create_engine(base_url.set(username=wq_role, password=pw))
        with wq_engine.begin() as conn:
            claimed = conn.execute(
                text("SELECT * FROM public.aegis_claim_next_jobs(1, 30, 30)")
            ).all()
            assert len(claimed) == 1
            row = claimed[0]._mapping
            assert row["job_id"] == expected_job_id
            assert row["organization_id"] == org_a
            assert row["job_type"] == "alert_evaluation"
            assert row["status"] == "running"
            assert row["lease_token"]
            assert row["lease_expires_at"] > datetime.now(UTC)
            # Second claim must not re-claim the same leased job
            claimed_again = conn.execute(
                text("SELECT * FROM public.aegis_claim_next_jobs(1, 30, 30)")
            ).all()
            for r2 in claimed_again:
                assert r2._mapping["job_id"] != expected_job_id
        # Verify persisted state & lease owner via privileged test connection
        with admin_engine.begin() as conn:
            persisted = conn.execute(
                text(
                    "SELECT status, lease_expires_at > now() AS unexpired, worker_id "
                    "FROM public.execution_jobs WHERE id = :id"
                ),
                {"id": expected_job_id},
            ).one()
            assert persisted.status == "running"
            assert persisted.unexpired is True
            assert persisted.worker_id == worker_name
        with wq_engine.connect() as conn:
            for denied_tbl in ("organizations", "alert_rules", "alert_events", "users"):
                with pytest.raises(ProgrammingError):
                    conn.execute(text(f"SELECT 1 FROM public.{denied_tbl} LIMIT 1"))
                    conn.rollback()
                conn.rollback()

        # 4. Worker execution role: positive org_a & denied org_b read on domain tables
        we_engine = create_engine(base_url.set(username=we_role, password=pw))
        with we_engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.current_organization_id', :o, true)"),
                {"o": str(org_a)},
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": agent_a},
                ).scalar_one()
                == 1
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.agent_runs WHERE id = :id"),
                    {"id": run_a},
                ).scalar_one()
                == 1
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.execution_traces WHERE id = :id"),
                    {"id": trace_a},
                ).scalar_one()
                == 1
            )
            conn.execute(
                text("SELECT set_config('app.current_organization_id', :o, true)"),
                {"o": str(org_b)},
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": agent_b},
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.agent_runs WHERE id = :id"),
                    {"id": run_b},
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    text("SELECT COUNT(*) FROM public.execution_traces WHERE id = :id"),
                    {"id": trace_b},
                ).scalar_one()
                == 0
            )
        with we_engine.connect() as conn:
            with pytest.raises(ProgrammingError):
                conn.execute(text("SELECT 1 FROM public.alert_rules LIMIT 1"))
                conn.rollback()
            conn.rollback()
    finally:
        for eng in (api_engine, sched_engine, wq_engine, we_engine):
            if eng is not None:
                eng.dispose()
        with admin_engine.begin() as conn:
            if worker_id is not None:
                conn.execute(
                    text("DELETE FROM worker_organization_scopes WHERE worker_id = :w"),
                    {"w": worker_id},
                )
                conn.execute(
                    text("DELETE FROM worker_principals WHERE worker_id = :w"),
                    {"w": worker_id},
                )
                conn.execute(text("DELETE FROM workers WHERE id = :w"), {"w": worker_id})
            conn.execute(
                text("DELETE FROM execution_traces WHERE id IN (:ta, :tb)"),
                {"ta": trace_a, "tb": trace_b},
            )
            conn.execute(
                text("DELETE FROM agent_runs WHERE id IN (:ra, :rb)"),
                {"ra": run_a, "rb": run_b},
            )
            conn.execute(
                text("DELETE FROM agent_definitions WHERE id IN (:aa, :ab)"),
                {"aa": agent_a, "ab": agent_b},
            )
            conn.execute(
                text("DELETE FROM execution_jobs WHERE organization_id IN (:a, :b)"),
                {"a": org_a, "b": org_b},
            )
            conn.execute(
                text("DELETE FROM organizations WHERE id IN (:a, :b)"), {"a": org_a, "b": org_b}
            )
            for role in (sched_role, wq_role, we_role):
                exists = conn.execute(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
                ).scalar_one_or_none()
                if exists:
                    conn.execute(text(f"DROP OWNED BY {role}"))
                    conn.execute(
                        text(f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {role}")
                    )
            sched_exists = conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": sched_role}
            ).scalar_one_or_none()
            if sched_exists:
                conn.execute(
                    text(
                        "REVOKE EXECUTE ON FUNCTION public._aegis_rls_org_allowed(UUID) "
                        f"FROM {sched_role}"
                    )
                )
                conn.execute(text(f"REVOKE USAGE ON SCHEMA public FROM {sched_role}"))
            for role in (api_role, sched_role, wq_role, we_role):
                conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin_engine.dispose()


def test_provision_reaper_identity_and_lease_recovery() -> None:
    """Verify least-privilege reaper provisioning, unsafe-role rejection, and lease recovery."""
    assert POSTGRES_URL is not None
    admin_engine = create_engine(POSTGRES_URL)
    base_url = make_url(POSTGRES_URL)
    suffix = uuid.uuid4().hex[:8]
    reaper_role = f"m9_reaper_{suffix}"
    bad_role = f"m9_reaper_bad_{suffix}"
    pw = f"pw_{uuid.uuid4().hex}"
    org_id = uuid.uuid4()
    expired_job_id = uuid.uuid4()
    reaper_engine = None

    try:
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO organizations (id, name, slug, status, created_at, updated_at) "
                    "VALUES (:o, 'Reaper Org', :s, 'active', now(), now())"
                ),
                {"o": org_id, "s": f"reaper-{suffix}"},
            )
            conn.execute(
                text(
                    "INSERT INTO public.execution_jobs "
                    "(id, organization_id, job_type, status, priority, payload, idempotency_key, "
                    "attempts, max_attempts, cancel_requested, scheduled_at, "
                    "lease_expires_at, worker_id, created_at, updated_at) "
                    "VALUES (:id, :o, 'alert_evaluation', 'running', 0, "
                    "'{}'::jsonb, :ik, 1, 3, FALSE, now() - interval '10 minutes', "
                    "now() - interval '5 minutes', 'dead-worker', now(), now())"
                ),
                {"id": expired_job_id, "o": org_id, "ik": f"reaper-exp-{suffix}"},
            )
            conn.execute(text(f"CREATE ROLE {bad_role} LOGIN SUPERUSER PASSWORD 'badpw'"))

        with Session(admin_engine) as db:
            with pytest.raises(UnsafePostgresRoleError):
                provision_reaper_identity(db, db_role=bad_role, password=pw)
            db.rollback()
            provisioned = provision_reaper_identity(db, db_role=reaper_role, password=pw)
            assert provisioned == reaper_role
            # Idempotent repeat
            assert provision_reaper_identity(db, db_role=reaper_role, password=pw) == reaper_role

        # Adversarial privilege checks: single unexpected privilege per role
        adv_rep_role = f"m9_reaper_rep_{suffix}"
        adv_tbl_role = f"m9_reaper_tbl_{suffix}"
        adv_trunc_role = f"m9_reaper_trunc_{suffix}"
        adv_view_role = f"m9_reaper_view_{suffix}"
        adv_fn_role = f"m9_reaper_fn_{suffix}"
        adv_custom_fn_role = f"m9_reaper_cfn_{suffix}"
        adv_agg_role = f"m9_reaper_agg_{suffix}"
        adv_win_role = f"m9_reaper_win_{suffix}"
        adv_sch_role = f"m9_reaper_sch_{suffix}"
        adv_db_role = f"m9_reaper_db_{suffix}"
        adv_view_name = f"m9_reaper_v_{suffix}"
        adv_custom_fn_name = f"m9_custom_helper_{suffix}"
        adv_public_fn_name = f"m9_public_helper_{suffix}"
        adv_agg_name = f"m9_adv_agg_{suffix}"
        adv_win_name = f"m9_adv_win_{suffix}"
        with admin_engine.begin() as conn:
            conn.execute(text(f"CREATE ROLE {adv_rep_role} LOGIN REPLICATION PASSWORD 'badpw'"))
            for r_adv in (
                adv_tbl_role,
                adv_trunc_role,
                adv_view_role,
                adv_fn_role,
                adv_custom_fn_role,
                adv_agg_role,
                adv_win_role,
                adv_sch_role,
                adv_db_role,
            ):
                conn.execute(text(f"CREATE ROLE {r_adv} LOGIN PASSWORD 'badpw'"))
            conn.execute(text(f"GRANT SELECT ON TABLE public.agent_definitions TO {adv_tbl_role}"))
            conn.execute(
                text(f"GRANT TRUNCATE ON TABLE public.agent_definitions TO {adv_trunc_role}")
            )
            conn.execute(text(f"CREATE VIEW public.{adv_view_name} AS SELECT 1 AS x"))
            conn.execute(
                text(f"GRANT SELECT ON public.{adv_view_name} TO {adv_view_role}")
            )
            conn.execute(
                text(
                    "GRANT EXECUTE ON FUNCTION "
                    f"public.aegis_claim_next_jobs(INTEGER, INTEGER, INTEGER) TO {adv_fn_role}"
                )
            )
            conn.execute(
                text(
                    f"CREATE FUNCTION public.{adv_custom_fn_name}() "
                    "RETURNS INTEGER LANGUAGE SQL AS 'SELECT 1'"
                )
            )
            conn.execute(
                text(f"REVOKE ALL ON FUNCTION public.{adv_custom_fn_name}() FROM PUBLIC")
            )
            conn.execute(
                text(
                    f"GRANT EXECUTE ON FUNCTION public.{adv_custom_fn_name}() "
                    f"TO {adv_custom_fn_role}"
                )
            )
            conn.execute(
                text(
                    f"CREATE FUNCTION public.{adv_public_fn_name}() "
                    "RETURNS INTEGER LANGUAGE SQL AS 'SELECT 1'"
                )
            )
            conn.execute(
                text(
                    f"CREATE AGGREGATE public.{adv_agg_name}(INTEGER) "
                    "(SFUNC = int4pl, STYPE = INTEGER)"
                )
            )
            conn.execute(
                text(f"REVOKE ALL ON FUNCTION public.{adv_agg_name}(INTEGER) FROM PUBLIC")
            )
            conn.execute(
                text(
                    f"GRANT EXECUTE ON FUNCTION public.{adv_agg_name}(INTEGER) "
                    f"TO {adv_agg_role}"
                )
            )
            conn.execute(
                text(
                    f"CREATE FUNCTION public.{adv_win_name}() "
                    "RETURNS BIGINT LANGUAGE internal WINDOW STRICT AS 'window_row_number'"
                )
            )
            conn.execute(
                text(f"REVOKE ALL ON FUNCTION public.{adv_win_name}() FROM PUBLIC")
            )
            conn.execute(
                text(
                    f"GRANT EXECUTE ON FUNCTION public.{adv_win_name}() TO {adv_win_role}"
                )
            )
            conn.execute(text(f"GRANT CREATE ON SCHEMA public TO {adv_sch_role}"))
            db_name = base_url.database or "aegis"
            conn.execute(text(f"GRANT CREATE ON DATABASE {db_name} TO {adv_db_role}"))

        try:
            with Session(admin_engine) as db:
                for r_adv in (
                    adv_rep_role,
                    adv_tbl_role,
                    adv_trunc_role,
                    adv_view_role,
                    adv_fn_role,
                    adv_custom_fn_role,
                    adv_agg_role,
                    adv_win_role,
                    adv_sch_role,
                    adv_db_role,
                ):
                    with pytest.raises(UnsafePostgresRoleError):
                        provision_reaper_identity(db, db_role=r_adv, password=pw)
                    db.rollback()
                # Default PUBLIC EXECUTE on a non-AEGIS routine does not break reaper provisioning
                assert (
                    provision_reaper_identity(db, db_role=reaper_role, password=pw)
                    == reaper_role
                )
        finally:
            with admin_engine.begin() as conn:
                conn.execute(text(f"DROP AGGREGATE IF EXISTS public.{adv_agg_name}(INTEGER)"))
                conn.execute(text(f"DROP FUNCTION IF EXISTS public.{adv_win_name}()"))
                conn.execute(text(f"DROP FUNCTION IF EXISTS public.{adv_custom_fn_name}()"))
                conn.execute(text(f"DROP FUNCTION IF EXISTS public.{adv_public_fn_name}()"))
                conn.execute(text(f"DROP VIEW IF EXISTS public.{adv_view_name}"))
                for r_adv in (
                    adv_rep_role,
                    adv_tbl_role,
                    adv_trunc_role,
                    adv_view_role,
                    adv_fn_role,
                    adv_custom_fn_role,
                    adv_agg_role,
                    adv_win_role,
                    adv_sch_role,
                    adv_db_role,
                ):
                    conn.execute(text(f"DROP OWNED BY {r_adv}"))
                    conn.execute(text(f"DROP ROLE IF EXISTS {r_adv}"))

        with admin_engine.begin() as conn:
            attrs = conn.execute(
                text(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
                    "FROM pg_roles WHERE rolname = :r"
                ),
                {"r": reaper_role},
            ).one()
            assert not any(attrs)
            members: set[str] = set(
                conn.execute(
                    text(
                        "SELECT r.rolname FROM pg_auth_members m "
                        "JOIN pg_roles r ON r.oid = m.roleid "
                        "JOIN pg_roles mem ON mem.oid = m.member "
                        "WHERE mem.rolname = :r"
                    ),
                    {"r": reaper_role},
                )
                .scalars()
                .all()
            )
            assert members == {"aegis_reaper"}

        reaper_engine = create_engine(base_url.set(username=reaper_role, password=pw))
        with reaper_engine.connect() as conn:
            for denied_tbl in ("execution_jobs", "users", "alert_rules"):
                with pytest.raises(ProgrammingError):
                    conn.execute(text(f"SELECT 1 FROM public.{denied_tbl} LIMIT 1"))
                    conn.rollback()
                conn.rollback()

        with reaper_engine.begin() as conn:
            recovered = conn.execute(
                text("SELECT * FROM public.aegis_recover_expired_leases(10, 2.0, 60.0)")
            ).all()
            assert any(r._mapping["job_id"] == expired_job_id for r in recovered)

        with admin_engine.begin() as conn:
            job_status = str(
                conn.execute(
                    text("SELECT status FROM public.execution_jobs WHERE id = :id"),
                    {"id": expired_job_id},
                ).scalar_one()
            )
            assert job_status == "retrying"
    finally:
        if reaper_engine is not None:
            reaper_engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM public.execution_jobs WHERE id = :id"),
                {"id": expired_job_id},
            )
            conn.execute(text("DELETE FROM organizations WHERE id = :o"), {"o": org_id})
            for role in (reaper_role, bad_role):
                exists = conn.execute(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
                ).scalar_one_or_none()
                if exists:
                    conn.execute(text(f"DROP OWNED BY {role}"))
                    conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin_engine.dispose()
