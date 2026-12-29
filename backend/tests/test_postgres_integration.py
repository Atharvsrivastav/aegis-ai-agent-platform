"""PostgreSQL integration tests requiring a live PostgreSQL 16 instance.

Set AEGIS_TEST_POSTGRES_URL (e.g.
postgresql+psycopg://aegis:aegis_local_dev_password@localhost:5432/aegis)
to execute these tests against a real PostgreSQL server.
"""

import contextlib
import os
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from starlette.requests import Request

from alembic import command
from app.core.config import Settings, get_settings
from app.db.session import check_database_connection, create_db_engine, get_db
from app.main import create_app

POSTGRES_URL = os.environ.get("AEGIS_TEST_POSTGRES_URL")
REQUIRE_POSTGRES = os.environ.get("AEGIS_REQUIRE_POSTGRES_TESTS") == "1"

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not POSTGRES_URL and not REQUIRE_POSTGRES,
        reason="AEGIS_TEST_POSTGRES_URL is not set; live PostgreSQL required.",
    ),
]


@pytest.fixture
def pg_settings() -> Settings:
    """Provide Settings configured for the live PostgreSQL test database."""
    if not POSTGRES_URL:
        pytest.fail(
            "AEGIS_TEST_POSTGRES_URL must be set when AEGIS_REQUIRE_POSTGRES_TESTS=1."
        )
    return Settings(
        app_name="AEGIS",
        app_version="0.1.0",
        environment="test",
        debug=False,
        log_level="WARNING",
        database_url=POSTGRES_URL,
        db_connect_timeout=2,
        api_key=SecretStr("pg-integration-api-key"),
    )


def _alembic_config() -> Config:
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    return cfg


def test_postgres_connectivity(pg_settings: Settings) -> None:
    """Verify genuine TCP/SQL connectivity against PostgreSQL."""
    engine = create_db_engine(pg_settings)
    try:
        assert check_database_connection(engine) is True
        with engine.connect() as conn:
            result: int = conn.execute(text("SELECT 1")).scalar_one()
            version: str = conn.execute(text("SHOW server_version")).scalar_one()
        assert result == 1
        assert isinstance(version, str) and len(version) > 0
    finally:
        engine.dispose()


def test_postgres_session_lifecycle(pg_settings: Settings) -> None:
    """Verify get_db yields an operational PostgreSQL Session and closes cleanly."""
    app = create_app(pg_settings)
    with TestClient(app):
        mock_request = MagicMock(spec=Request)
        mock_request.app = app

        gen = get_db(mock_request)
        session = next(gen)
        assert session.execute(text("SELECT 1")).scalar_one() == 1
        with pytest.raises(StopIteration):
            next(gen)


def test_postgres_transaction_rollback(pg_settings: Settings) -> None:
    """Verify get_db rolls back uncommitted writes when an exception occurs."""
    app = create_app(pg_settings)
    engine = create_db_engine(pg_settings)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS _aegis_rollback_probe "
                    "(id INTEGER PRIMARY KEY)"
                )
            )
            conn.execute(text("DELETE FROM _aegis_rollback_probe"))

        with TestClient(app):
            mock_request = MagicMock(spec=Request)
            mock_request.app = app

            with pytest.raises(RuntimeError, match="trigger rollback"):
                with contextlib.contextmanager(get_db)(mock_request) as session:
                    session.execute(
                        text("INSERT INTO _aegis_rollback_probe (id) VALUES (42)")
                    )
                    raise RuntimeError("trigger rollback")

        with engine.connect() as conn:
            count: int = conn.execute(
                text("SELECT COUNT(*) FROM _aegis_rollback_probe")
            ).scalar_one()
        assert count == 0
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS _aegis_rollback_probe"))
        engine.dispose()


def test_postgres_migration_upgrade_and_consistency(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Alembic upgrade, schema check, and downgrade against PostgreSQL."""
    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    get_settings.cache_clear()
    try:
        cfg = _alembic_config()
        command.upgrade(cfg, "head")
        command.check(cfg)

        engine = create_db_engine(pg_settings)
        try:
            with engine.connect() as conn:
                version: str = conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
            assert version == "0022_seed_default_model_pricing"
        finally:
            engine.dispose()

        command.downgrade(cfg, "0016_postgres_rls_and_queue")
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "0015_worker_identity_leases")
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
    finally:
        get_settings.cache_clear()


def test_postgres_readiness_endpoint(pg_settings: Settings) -> None:
    """GET /ready should return 200 when connected to live PostgreSQL."""
    app = create_app(pg_settings)
    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["service"] == "AEGIS"
    assert data["checks"] == {"database": "ok"}


def test_postgres_connection_failure_handling() -> None:
    """GET /ready should return 503 without leaking credentials on PG failure."""
    unreachable_settings = Settings(
        app_name="AEGIS",
        app_version="0.1.0",
        environment="test",
        debug=False,
        log_level="WARNING",
        database_url="postgresql+psycopg://aegis:secret_pg_pass@127.0.0.1:59999/aegis",
        db_connect_timeout=1,
    )
    app = create_app(unreachable_settings)
    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "not_ready"
    assert data["checks"] == {"database": "unavailable"}
    assert "secret_pg_pass" not in response.text
    assert "59999" not in response.text


def test_postgres_agent_and_run_persistence(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify AgentDefinition and AgentRun JSONB/Numeric persistence on PostgreSQL."""
    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    get_settings.cache_clear()
    cfg = _alembic_config()
    command.upgrade(cfg, "head")

    from tests.auth_helpers import authenticate_test_client

    app = create_app(pg_settings)
    agent_id: str | None = None
    run_id: str | None = None
    try:
        with TestClient(app) as client:
            authenticate_test_client(
                client,
                api_key="pg-integration-api-key",
                email=f"pg-agent-{uuid.uuid4().hex[:8]}@example.com",
            )
            agent_resp = client.post(
                "/api/v1/agents",
                json={
                    "name": "pg-integration-agent",
                    "description": "PG JSONB persistence test",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "Be concise.",
                },
            )
            assert agent_resp.status_code == 201
            agent_id = agent_resp.json()["id"]

            run_resp = client.post(
                "/api/v1/agents/runs",
                json={
                    "agent_id": agent_id,
                    "input": {"prompt": "Verify PostgreSQL persistence."},
                },
            )
            assert run_resp.status_code == 201
            run_data = run_resp.json()
            run_id = run_data["id"]
            assert run_data["status"] == "completed"
            assert run_data["output"]["confidence"] == 0.95
            assert run_data["estimated_cost"] == "0.000000"
    finally:
        engine = create_db_engine(pg_settings)
        try:
            with engine.begin() as conn:
                if run_id is not None:
                    conn.execute(
                        text("DELETE FROM execution_traces WHERE run_id = :rid"),
                        {"rid": run_id},
                    )
                    conn.execute(
                        text("DELETE FROM agent_runs WHERE id = :rid"),
                        {"rid": run_id},
                    )
                if agent_id is not None:
                    conn.execute(
                        text("DELETE FROM agent_definitions WHERE id = :aid"),
                        {"aid": agent_id},
                    )
        finally:
            engine.dispose()
        get_settings.cache_clear()


def test_postgres_observability_and_pricing_persistence(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ExecutionTrace, ExecutionSpan, and ModelPricing persistence on PostgreSQL."""
    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    get_settings.cache_clear()
    cfg = _alembic_config()
    command.upgrade(cfg, "head")

    from tests.auth_helpers import authenticate_test_client

    app = create_app(pg_settings)
    agent_id: str | None = None
    run_id: str | None = None
    try:
        with TestClient(app) as client:
            authenticate_test_client(
                client,
                api_key="pg-integration-api-key",
                email=f"pg-obs-{uuid.uuid4().hex[:8]}@example.com",
            )
            agent_resp = client.post(
                "/api/v1/agents",
                json={
                    "name": "pg-obs-agent",
                    "description": "PG observability test",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "Be concise.",
                },
            )
            assert agent_resp.status_code == 201
            agent_id = agent_resp.json()["id"]

            run_resp = client.post(
                "/api/v1/agents/runs",
                json={
                    "agent_id": agent_id,
                    "input": {"prompt": "Trace on PostgreSQL."},
                },
            )
            assert run_resp.status_code == 201
            run_id = run_resp.json()["id"]

            trace_resp = client.get(f"/api/v1/observability/runs/{run_id}")
            assert trace_resp.status_code == 200
            trace_data = trace_resp.json()
            assert trace_data["run_id"] == run_id
            assert len(trace_data["spans"]) >= 6

            overview_resp = client.get(
                f"/api/v1/observability/overview?agent_id={agent_id}"
            )
            assert overview_resp.status_code == 200
            assert overview_resp.json()["total_executions"] == 1
    finally:
        engine = create_db_engine(pg_settings)
        try:
            with engine.begin() as conn:
                if run_id is not None:
                    conn.execute(
                        text("DELETE FROM execution_traces WHERE run_id = :rid"),
                        {"rid": run_id},
                    )
                    conn.execute(
                        text("DELETE FROM agent_runs WHERE id = :rid"),
                        {"rid": run_id},
                    )
                if agent_id is not None:
                    conn.execute(
                        text("DELETE FROM agent_definitions WHERE id = :aid"),
                        {"aid": agent_id},
                    )
        finally:
            engine.dispose()
        get_settings.cache_clear()


def test_postgres_tool_policy_and_audit_persistence(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ToolPolicy and ToolAuditLog persistence and enforcement on PostgreSQL."""
    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    get_settings.cache_clear()
    cfg = _alembic_config()
    command.upgrade(cfg, "head")

    from tests.auth_helpers import authenticate_test_client

    app = create_app(pg_settings)
    agent_id: str | None = None
    run_id: str | None = None
    try:
        with TestClient(app) as client:
            authenticate_test_client(
                client,
                api_key="pg-integration-api-key",
                email=f"pg-tool-{uuid.uuid4().hex[:8]}@example.com",
            )
            agent_resp = client.post(
                "/api/v1/agents",
                json={
                    "name": "pg-tool-agent",
                    "description": "PG tool policy test",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "Use tools safely.",
                    "configuration": {"test_behavior": "tool_call"},
                },
            )
            assert agent_resp.status_code == 201
            agent_id = agent_resp.json()["id"]

            put_resp = client.put(
                f"/api/v1/agents/{agent_id}/tool-policies/echo",
                json={"effect": "allow", "max_calls_per_run": 2},
            )
            assert put_resp.status_code == 200

            run_resp = client.post(
                "/api/v1/agents/runs",
                json={
                    "agent_id": agent_id,
                    "input": {
                        "prompt": "Call echo",
                        "context": {"tool_name": "echo", "tool_args": {"message": "pg-ok"}},
                    },
                },
            )
            assert run_resp.status_code == 201
            run_data = run_resp.json()
            run_id = run_data["id"]
            assert run_data["status"] == "completed"

            audit_resp = client.get(f"/api/v1/tools/audit-logs?run_id={run_id}")
            assert audit_resp.status_code == 200
            assert audit_resp.json()["total"] == 1
            assert audit_resp.json()["items"][0]["decision"] == "allowed"
    finally:
        engine = create_db_engine(pg_settings)
        try:
            with engine.begin() as conn:
                if run_id is not None:
                    conn.execute(
                        text("DELETE FROM tool_audit_logs WHERE run_id = :rid"),
                        {"rid": run_id},
                    )
                    conn.execute(
                        text("DELETE FROM execution_traces WHERE run_id = :rid"),
                        {"rid": run_id},
                    )
                    conn.execute(
                        text("DELETE FROM agent_runs WHERE id = :rid"),
                        {"rid": run_id},
                    )
                if agent_id is not None:
                    conn.execute(
                        text("DELETE FROM tool_policies WHERE agent_id = :aid"),
                        {"aid": agent_id},
                    )
                    conn.execute(
                        text("DELETE FROM agent_definitions WHERE id = :aid"),
                        {"aid": agent_id},
                    )
        finally:
            engine.dispose()
        get_settings.cache_clear()


def test_postgres_evaluation_suite_and_immutability(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify EvaluationDataset, EvaluationRun, Results, and immutability on PG."""
    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    get_settings.cache_clear()
    cfg = _alembic_config()
    command.upgrade(cfg, "head")

    from tests.auth_helpers import authenticate_test_client

    app = create_app(pg_settings)
    agent_id: str | None = None
    dataset_id: str | None = None
    eval_run_id: str | None = None
    agent_run_ids: list[str] = []
    try:
        with TestClient(app) as client:
            authenticate_test_client(
                client,
                api_key="pg-integration-api-key",
                email=f"pg-eval-{uuid.uuid4().hex[:8]}@example.com",
            )
            agent_resp = client.post(
                "/api/v1/agents",
                json={
                    "name": "pg-eval-agent",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "Be concise.",
                },
            )
            assert agent_resp.status_code == 201
            agent_id = agent_resp.json()["id"]

            ds_resp = client.post(
                "/api/v1/evaluations/datasets",
                json={"name": "pg-eval-suite", "description": "PG integration suite"},
            )
            assert ds_resp.status_code == 201
            dataset_id = ds_resp.json()["id"]

            case_resp = client.post(
                f"/api/v1/evaluations/datasets/{dataset_id}/cases",
                json={
                    "case_key": "case-1",
                    "input_prompt": "Summarize PostgreSQL ACID.",
                    "assertions": {"required_keywords": ["Deterministic"]},
                },
            )
            assert case_resp.status_code == 201

            run_resp = client.post(
                "/api/v1/evaluations/runs",
                json={"dataset_id": dataset_id, "agent_id": agent_id},
            )
            assert run_resp.status_code == 201
            run_data = run_resp.json()
            eval_run_id = run_data["id"]
            assert run_data["status"] == "completed"
            assert run_data["passed_cases"] == 1
            agent_run_ids = [
                r["agent_run_id"]
                for r in run_data["results"]
                if r["agent_run_id"] is not None
            ]

            # Dataset must now be immutable (409 on case addition)
            mut_resp = client.post(
                f"/api/v1/evaluations/datasets/{dataset_id}/cases",
                json={"case_key": "case-2", "input_prompt": "Should fail"},
            )
            assert mut_resp.status_code == 409

            # Recovering an already-completed run is idempotent
            rec_resp = client.post(
                f"/api/v1/evaluations/runs/{eval_run_id}/recover?stale_after_seconds=1"
            )
            assert rec_resp.status_code == 200
            assert len(rec_resp.json()["results"]) == 1
    finally:
        engine = create_db_engine(pg_settings)
        try:
            with engine.begin() as conn:
                if eval_run_id is not None:
                    conn.execute(
                        text("DELETE FROM evaluation_runs WHERE id = :erid"),
                        {"erid": eval_run_id},
                    )
                for arid in agent_run_ids:
                    conn.execute(
                        text("DELETE FROM execution_traces WHERE run_id = :rid"),
                        {"rid": arid},
                    )
                    conn.execute(
                        text("DELETE FROM agent_runs WHERE id = :rid"),
                        {"rid": arid},
                    )
                if dataset_id is not None:
                    conn.execute(
                        text("DELETE FROM evaluation_datasets WHERE id = :did"),
                        {"did": dataset_id},
                    )
                if agent_id is not None:
                    conn.execute(
                        text("DELETE FROM agent_definitions WHERE id = :aid"),
                        {"aid": agent_id},
                    )
        finally:
            engine.dispose()
        get_settings.cache_clear()


def test_postgres_skip_locked_concurrent_claiming_and_fencing(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PostgreSQL 16 FOR UPDATE SKIP LOCKED, idempotency, lease recovery, and fencing."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta

    from app.db.session import create_session_factory
    from app.orchestration.cancellation import request_job_cancellation
    from app.orchestration.queue import claim_next_jobs, complete_job, enqueue_job
    from app.orchestration.recovery import recover_expired_leases
    from app.orchestration.retry import RetryPolicy
    from app.orchestration.schemas import JobSubmitRequest

    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    monkeypatch.setenv("API_KEY", "pg-test-key")
    get_settings.cache_clear()

    from app.models.identity import Organization

    engine = create_db_engine(pg_settings)
    session_factory = create_session_factory(engine)
    created_ids: list[str] = []
    pg_org_id: uuid.UUID | None = None
    try:
        now = datetime.now(UTC)
        idem_key = f"pg-idem-{uuid.uuid4()}"
        with session_factory() as db:
            pg_org = Organization(
                name=f"PG Queue Org {uuid.uuid4().hex[:8]}",
                slug=f"pg-queue-{uuid.uuid4().hex[:8]}",
                status="active",
            )
            db.add(pg_org)
            db.commit()
            db.refresh(pg_org)
            pg_org_id = pg_org.id

            j1, created1 = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(uuid.uuid4()), "prompt": "p1"},
                    idempotency_key=idem_key,
                ),
                organization_id=pg_org_id,
                validate_resources=False,
                now=now,
            )
            j1_dup, created2 = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(uuid.uuid4()), "prompt": "p1"},
                    idempotency_key=idem_key,
                ),
                organization_id=pg_org_id,
                validate_resources=False,
                now=now,
            )
            assert created1 is True
            assert created2 is False
            assert j1_dup.id == j1.id
            created_ids.append(str(j1.id))

            for idx in range(5):
                j, _ = enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(uuid.uuid4()), "prompt": f"batch-{idx}"},
                    ),
                    organization_id=pg_org_id,
                    validate_resources=False,
                    now=now,
                )
                created_ids.append(str(j.id))

        # 4 concurrent workers claiming 2 jobs each -> 6 total jobs, 0 duplicates
        def _worker_claim(wid: str) -> list[str]:
            with session_factory() as wdb:
                claimed = claim_next_jobs(
                    wdb,
                    worker_id=wid,
                    limit=2,
                    lease_duration_seconds=10,
                    now=now,
                )
                return [str(c.id) for c in claimed]

        with ThreadPoolExecutor(max_workers=4) as pool:
            batches = list(pool.map(_worker_claim, ["pg-w1", "pg-w2", "pg-w3", "pg-w4"]))

        claimed_all = [jid for batch in batches for jid in batch]
        assert len(claimed_all) == 6
        assert len(set(claimed_all)) == 6

        # Lease expiration + recovery + stale worker fencing
        with session_factory() as db:
            assert pg_org_id is not None
            target_cancel = uuid.UUID(claimed_all[0])
            cancelled = request_job_cancellation(
                db, target_cancel, organization_id=pg_org_id, now=now
            )
            assert cancelled.cancel_requested is True

            recovered = recover_expired_leases(
                db,
                retry_policy=RetryPolicy(
                    base_delay_seconds=1.0, max_delay_seconds=5.0, jitter_ratio=0.0
                ),
                now=now + timedelta(seconds=30),
            )
            assert len(recovered) == 6
            for r_job in recovered:
                assert (
                    complete_job(
                        db,
                        job_id=r_job.id,
                        worker_id="pg-w1",
                        now=now + timedelta(seconds=31),
                    )
                    is False
                )
    finally:
        with engine.begin() as conn:
            for jid in created_ids:
                conn.execute(
                    text("DELETE FROM execution_jobs WHERE id = :jid"),
                    {"jid": jid},
                )
            if pg_org_id is not None:
                conn.execute(
                    text("DELETE FROM organizations WHERE id = :oid"),
                    {"oid": pg_org_id},
                )
        engine.dispose()
        get_settings.cache_clear()


def test_postgres_independent_api_and_worker_processes(
    pg_settings: Settings,
) -> None:
    """End-to-end verification across separate API and Worker OS processes on PostgreSQL 16."""
    import socket
    import subprocess
    import sys
    import time

    import httpx

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    backend_dir = str(Path(__file__).resolve().parents[1])
    worker_id = f"pg-e2e-worker-{uuid.uuid4().hex[:8]}"
    env = os.environ.copy()
    env.update(
        {
            "ENVIRONMENT": "test",
            "DATABASE_URL": pg_settings.database_url,
            "API_KEY": "pg-e2e-secret-key",
            "WORKER_ID": worker_id,
            "WORKER_POLL_INTERVAL_SECONDS": "0.2",
            "WORKER_HEARTBEAT_INTERVAL_SECONDS": "1.0",
            "WORKER_LEASE_DURATION_SECONDS": "10",
            "WORKER_SHUTDOWN_GRACE_SECONDS": "5.0",
        }
    )

    api_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=backend_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    worker_proc = subprocess.Popen(
        [sys.executable, "-m", "app.orchestration.worker"],
        cwd=backend_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    base_url = f"http://127.0.0.1:{port}"
    headers = {"X-API-Key": "pg-e2e-secret-key"}
    created_job_ids: list[str] = []
    created_agent_id: str | None = None
    created_dataset_id: str | None = None
    created_agent_run_ids: list[str] = []
    created_eval_run_id: str | None = None

    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=5.0) as http:
            # Wait for API + worker fleet health
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                try:
                    if http.get("/health/orchestration").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.25)
            else:
                raise AssertionError("API/Worker failed to report healthy orchestration.")

            # Register & log in user for session-scoped API calls
            e2e_email = f"pg-e2e-{uuid.uuid4().hex[:8]}@example.com"
            reg_resp = http.post(
                "/api/v1/auth/register",
                json={
                    "email": e2e_email,
                    "password": "PgE2eStrongPassword!123",
                    "full_name": "PG E2E Owner",
                    "organization_name": f"PG E2E Org {uuid.uuid4().hex[:8]}",
                },
            )
            assert reg_resp.status_code == 201, reg_resp.text
            login_resp = http.post(
                "/api/v1/auth/login",
                json={"email": e2e_email, "password": "PgE2eStrongPassword!123"},
            )
            assert login_resp.status_code == 200, login_resp.text
            http.headers["X-Session-Token"] = login_resp.json()["session_token"]

            # Register agent & submit agent_execution job
            agent_resp = http.post(
                "/api/v1/agents",
                json={
                    "name": f"pg-e2e-agent-{uuid.uuid4().hex[:8]}",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "Be concise.",
                },
            )
            assert agent_resp.status_code == 201
            created_agent_id = agent_resp.json()["id"]

            j1_resp = http.post(
                "/api/v1/jobs",
                json={
                    "job_type": "agent_execution",
                    "payload": {
                        "agent_id": created_agent_id,
                        "prompt": "Separate process hello",
                    },
                },
            )
            assert j1_resp.status_code == 202
            j1_id = j1_resp.json()["job_id"]
            created_job_ids.append(j1_id)

            # Poll until worker process completes job 1
            j1_data: dict[str, object] = {}
            poll_end = time.monotonic() + 20.0
            while time.monotonic() < poll_end:
                j1_data = http.get(f"/api/v1/jobs/{j1_id}").json()
                if j1_data["status"] in {"succeeded", "failed", "dead_letter"}:
                    break
                time.sleep(0.2)
            assert j1_data["status"] == "succeeded"
            ref1 = j1_data["result_reference"]
            assert isinstance(ref1, dict)
            assert ref1.get("agent_run_id") is not None
            assert ref1.get("trace_id") is not None
            created_agent_run_ids.append(str(ref1["agent_run_id"]))

            # Create dataset + 2 cases and submit evaluation_execution job
            ds_resp = http.post(
                "/api/v1/evaluations/datasets",
                json={"name": f"pg-e2e-ds-{uuid.uuid4().hex[:8]}"},
            )
            assert ds_resp.status_code == 201
            created_dataset_id = ds_resp.json()["id"]
            for idx in range(2):
                http.post(
                    f"/api/v1/evaluations/datasets/{created_dataset_id}/cases",
                    json={"case_key": f"e2e-{idx}", "input_prompt": f"Case {idx}"},
                )

            j2_resp = http.post(
                "/api/v1/jobs",
                json={
                    "job_type": "evaluation_execution",
                    "payload": {
                        "dataset_id": created_dataset_id,
                        "agent_id": created_agent_id,
                    },
                },
            )
            assert j2_resp.status_code == 202
            j2_id = j2_resp.json()["job_id"]
            created_job_ids.append(j2_id)

            j2_data: dict[str, object] = {}
            poll_end2 = time.monotonic() + 25.0
            while time.monotonic() < poll_end2:
                j2_data = http.get(f"/api/v1/jobs/{j2_id}").json()
                if j2_data["status"] in {"succeeded", "failed", "dead_letter"}:
                    break
                time.sleep(0.2)
            assert j2_data["status"] == "succeeded"
            ref2 = j2_data["result_reference"]
            assert isinstance(ref2, dict)
            created_eval_run_id = str(ref2["evaluation_run_id"])
            assert ref2.get("completed_cases") == 2

            # Graceful worker shutdown updates worker_heartbeats to stopped
            worker_proc.terminate()
            worker_proc.wait(timeout=10)
            assert worker_proc.returncode == 0
            orch_after = http.get("/health/orchestration")
            assert orch_after.status_code == 503
    finally:
        for proc in (worker_proc, api_proc):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        engine = create_db_engine(pg_settings)
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM worker_heartbeats WHERE worker_id = :wid"),
                    {"wid": worker_id},
                )
                for jid in created_job_ids:
                    conn.execute(
                        text("DELETE FROM execution_jobs WHERE id = :jid"),
                        {"jid": jid},
                    )
                if created_eval_run_id is not None:
                    conn.execute(
                        text("DELETE FROM evaluation_runs WHERE id = :erid"),
                        {"erid": created_eval_run_id},
                    )
                for arid in created_agent_run_ids:
                    conn.execute(
                        text("DELETE FROM execution_traces WHERE run_id = :rid"),
                        {"rid": arid},
                    )
                    conn.execute(
                        text("DELETE FROM agent_runs WHERE id = :rid"),
                        {"rid": arid},
                    )
                if created_dataset_id is not None:
                    conn.execute(
                        text("DELETE FROM evaluation_datasets WHERE id = :did"),
                        {"did": created_dataset_id},
                    )
                if created_agent_id is not None:
                    conn.execute(
                        text("DELETE FROM execution_traces WHERE agent_id = :aid"),
                        {"aid": created_agent_id},
                    )
                    conn.execute(
                        text("DELETE FROM agent_runs WHERE agent_id = :aid"),
                        {"aid": created_agent_id},
                    )
                    conn.execute(
                        text("DELETE FROM agent_definitions WHERE id = :aid"),
                        {"aid": created_agent_id},
                    )
        finally:
            engine.dispose()
        get_settings.cache_clear()


def test_postgres_concurrent_evaluation_recovery_and_budget_integrity(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PG 16 concurrent recover_stale_evaluation_run and deadline_at preservation."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta

    from app.db.session import create_session_factory
    from app.models.evaluation import EvaluationResult, EvaluationRun
    from app.services.evaluation_service import recover_stale_evaluation_run
    from tests.auth_helpers import authenticate_test_client

    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    monkeypatch.setenv("API_KEY", "pg-test-key")
    get_settings.cache_clear()

    engine = create_db_engine(pg_settings)
    session_factory = create_session_factory(engine)
    agent_id: str | None = None
    dataset_id: str | None = None
    eval_run_id: str | None = None

    try:
        app = create_app()
        with TestClient(app) as client:
            org_id = authenticate_test_client(
                client,
                api_key="pg-test-key",
                email=f"pg-m52-{uuid.uuid4().hex[:8]}@example.com",
            )
            agent_id = client.post(
                "/api/v1/agents",
                json={
                    "name": f"pg-m52-agent-{uuid.uuid4().hex[:8]}",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "Be concise.",
                },
            ).json()["id"]
            dataset_id = client.post(
                "/api/v1/evaluations/datasets",
                json={"name": f"pg-m52-ds-{uuid.uuid4().hex[:8]}"},
            ).json()["id"]
            for i in range(2):
                client.post(
                    f"/api/v1/evaluations/datasets/{dataset_id}/cases",
                    json={"case_key": f"pgc-{i}", "input_prompt": f"Prompt {i}"},
                )

        orig_deadline = datetime.now(UTC) - timedelta(minutes=1)
        with session_factory() as db:
            er = EvaluationRun(
                organization_id=org_id,
                dataset_id=uuid.UUID(dataset_id),
                agent_id=uuid.UUID(agent_id),
                status="running",
                dataset_version=1,
                agent_snapshot={"id": agent_id},
                evaluator_config={"suite_deadline_seconds": 60, "suite_token_budget": 100},
                total_cases=2,
                recovery_count=0,
                started_at=datetime.now(UTC) - timedelta(minutes=10),
                deadline_at=orig_deadline,
            )
            db.add(er)
            db.commit()
            db.refresh(er)
            eval_run_id = str(er.id)

        def _recover_worker(_idx: int) -> str:
            with session_factory() as wdb:
                rec = recover_stale_evaluation_run(
                    wdb,
                    uuid.UUID(eval_run_id),
                    organization_id=org_id,
                    stale_after_seconds=60,
                )
                return rec.status

        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = list(pool.map(_recover_worker, range(4)))

        assert all(s == "failed" for s in statuses)
        with session_factory() as db:
            results = db.query(EvaluationResult).filter(
                EvaluationResult.evaluation_run_id == uuid.UUID(eval_run_id)
            ).all()
            assert len(results) == 2
            refreshed = db.get(EvaluationRun, uuid.UUID(eval_run_id))
            assert refreshed is not None
            assert refreshed.deadline_at is not None
            assert abs((refreshed.deadline_at - orig_deadline).total_seconds()) < 1.0
    finally:
        with engine.begin() as conn:
            if eval_run_id is not None:
                conn.execute(
                    text("DELETE FROM evaluation_runs WHERE id = :erid"),
                    {"erid": eval_run_id},
                )
            if dataset_id is not None:
                conn.execute(
                    text("DELETE FROM evaluation_datasets WHERE id = :did"),
                    {"did": dataset_id},
                )
            if agent_id is not None:
                conn.execute(
                    text("DELETE FROM agent_definitions WHERE id = :aid"),
                    {"aid": agent_id},
                )
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.postgres
def test_postgres_identity_session_and_membership_concurrency(pg_settings: Settings) -> None:
    """Verify M7.1 PG 16 user/org/session persistence and concurrent last-owner protection."""
    from concurrent.futures import ThreadPoolExecutor

    from app.db.session import create_session_factory
    from app.models.identity import OrganizationMembership
    from app.services.auth_service import (
        AuthConflictError,
        AuthSessionError,
        login_user,
        register_user_and_organization,
        revoke_user_session,
        update_membership_role_or_status,
        verify_user_session,
    )

    engine = create_db_engine(pg_settings)
    session_factory = create_session_factory(engine)
    created_org_ids: list[str] = []
    created_user_ids: list[str] = []

    try:
        suffix = uuid.uuid4().hex[:8]
        with session_factory() as db:
            u1, org1, _ = register_user_and_organization(
                db,
                pg_settings,
                email=f"pg-owner-{suffix}@example.com",
                password="PgStrongPassword!123",
                full_name="PG Owner",
                organization_name=f"PG Org {suffix}",
            )
            u2, org2, _ = register_user_and_organization(
                db,
                pg_settings,
                email=f"pg-second-{suffix}@example.com",
                password="PgStrongPassword!123",
                full_name="PG Second",
                organization_name=f"PG Org2 {suffix}",
            )
            created_org_ids.extend([str(org1.id), str(org2.id)])
            created_user_ids.extend([str(u1.id), str(u2.id)])

            # Add u2 as second owner on org1
            db.add(
                OrganizationMembership(
                    organization_id=org1.id,
                    user_id=u2.id,
                    role="owner",
                    status="active",
                )
            )
            db.commit()

            ctx, raw_token = login_user(
                db,
                pg_settings,
                email=f"pg-owner-{suffix}@example.com",
                password="PgStrongPassword!123",
            )
            assert raw_token is not None
            assert ctx.active_organization is not None
            sess_hash = ctx.session.session_id_hash

            # Concurrent demotion attempts on the two owners: at least one must remain active owner
            def _demote(target_uid: uuid.UUID) -> str:
                with session_factory() as wdb:
                    try:
                        update_membership_role_or_status(
                            wdb,
                            organization_id=org1.id,
                            user_id=target_uid,
                            new_role="admin",
                        )
                        return "demoted"
                    except AuthConflictError:
                        return "blocked"

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(_demote, [u1.id, u2.id]))
            assert "blocked" in outcomes or outcomes.count("demoted") <= 1

            # Revoke session and confirm replay fails
            assert revoke_user_session(db, session_id_hash=sess_hash) is True
            with pytest.raises(AuthSessionError):
                verify_user_session(db, session_id_hash=sess_hash)
    finally:
        with engine.begin() as conn:
            for uid in created_user_ids:
                conn.execute(
                    text("DELETE FROM console_sessions WHERE user_id = :uid"),
                    {"uid": uid},
                )
                conn.execute(
                    text("DELETE FROM organization_memberships WHERE user_id = :uid"),
                    {"uid": uid},
                )
            for oid in created_org_ids:
                conn.execute(
                    text("DELETE FROM security_audit_logs WHERE organization_id = :oid"),
                    {"oid": oid},
                )
                conn.execute(
                    text("DELETE FROM organization_memberships WHERE organization_id = :oid"),
                    {"oid": oid},
                )
                conn.execute(
                    text("DELETE FROM organizations WHERE id = :oid"),
                    {"oid": oid},
                )
            for uid in created_user_ids:
                conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        engine.dispose()
        get_settings.cache_clear()


def test_postgres_two_organization_isolation_and_migration_0012(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify M7.2 two-org isolation, scoped uniqueness, and migration 0012 integrity on PG 16."""
    from fastapi.testclient import TestClient

    from alembic import command
    from app.auth.passwords import hash_password
    from app.db.session import create_db_engine, create_session_factory
    from app.main import create_app
    from app.models.identity import Organization, OrganizationMembership, User
    from app.services.auth_service import login_user

    assert pg_settings.api_key is not None
    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    monkeypatch.setenv("API_KEY", pg_settings.api_key.get_secret_value())
    monkeypatch.setenv("ENVIRONMENT", pg_settings.environment)
    get_settings.cache_clear()

    cfg = _alembic_config()
    command.upgrade(cfg, "head")

    engine = create_db_engine(pg_settings)
    session_factory = create_session_factory(engine)
    suffix = uuid.uuid4().hex[:8]
    created_org_ids: list[uuid.UUID] = []
    created_user_ids: list[uuid.UUID] = []

    try:
        # 1. Verify zero NULL organization_id rows across all 8 tenant-scoped tables
        with engine.connect() as conn:
            for table_name in (
                "agent_definitions",
                "agent_runs",
                "execution_traces",
                "tool_policies",
                "tool_audit_logs",
                "evaluation_datasets",
                "evaluation_runs",
                "execution_jobs",
            ):
                null_count: int = conn.execute(
                    text(f"SELECT COUNT(*) FROM {table_name} WHERE organization_id IS NULL")
                ).scalar_one()
                assert null_count == 0, f"{table_name} has NULL organization_id rows"

        # 2. Seed Org A, Org B, and owners
        with session_factory() as db:
            org_a = Organization(name=f"PG Org A {suffix}", slug=f"pg-a-{suffix}", status="active")
            org_b = Organization(name=f"PG Org B {suffix}", slug=f"pg-b-{suffix}", status="active")
            db.add_all([org_a, org_b])
            db.flush()
            created_org_ids.extend([org_a.id, org_b.id])

            ua = User(
                email=f"pg-a-{suffix}@example.com",
                password_hash=hash_password("PgStrongPassword!123"),
                full_name="PG Owner A",
                status="active",
            )
            ub = User(
                email=f"pg-b-{suffix}@example.com",
                password_hash=hash_password("PgStrongPassword!123"),
                full_name="PG Owner B",
                status="active",
            )
            db.add_all([ua, ub])
            db.flush()
            created_user_ids.extend([ua.id, ub.id])

            db.add_all([
                OrganizationMembership(
                    organization_id=org_a.id, user_id=ua.id, role="owner", status="active"
                ),
                OrganizationMembership(
                    organization_id=org_b.id, user_id=ub.id, role="owner", status="active"
                ),
            ])
            db.commit()

            _, raw_a = login_user(
                db, pg_settings, email=ua.email, password="PgStrongPassword!123"
            )
            _, raw_b = login_user(
                db, pg_settings, email=ub.email, password="PgStrongPassword!123"
            )

        assert raw_a is not None
        assert raw_b is not None
        api_key = pg_settings.api_key.get_secret_value()
        hdr_a: dict[str, str] = {"X-API-Key": api_key, "X-Session-Token": raw_a}
        hdr_b: dict[str, str] = {"X-API-Key": api_key, "X-Session-Token": raw_b}

        app = create_app(pg_settings)
        with TestClient(app) as client:
            # 3. Create identically named resources in Org A and Org B
            a_agent = client.post(
                "/api/v1/agents",
                headers=hdr_a,
                json={
                    "name": f"pg-shared-agent-{suffix}",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "PG Alpha",
                },
            )
            assert a_agent.status_code == 201, a_agent.text
            b_agent = client.post(
                "/api/v1/agents",
                headers=hdr_b,
                json={
                    "name": f"pg-shared-agent-{suffix}",
                    "model_provider": "test",
                    "model_name": "test-model-v1",
                    "system_prompt": "PG Beta",
                },
            )
            assert b_agent.status_code == 201, b_agent.text

            a_ds = client.post(
                "/api/v1/evaluations/datasets",
                headers=hdr_a,
                json={"name": f"pg-shared-ds-{suffix}"},
            )
            assert a_ds.status_code == 201, a_ds.text
            b_ds = client.post(
                "/api/v1/evaluations/datasets",
                headers=hdr_b,
                json={"name": f"pg-shared-ds-{suffix}"},
            )
            assert b_ds.status_code == 201, b_ds.text

            a_job = client.post(
                "/api/v1/jobs",
                headers=hdr_a,
                json={
                    "job_type": "agent_execution",
                    "payload": {"agent_id": a_agent.json()["id"], "prompt": "hi"},
                    "idempotency_key": f"pg-idem-{suffix}",
                },
            )
            assert a_job.status_code == 202, a_job.text
            b_job = client.post(
                "/api/v1/jobs",
                headers=hdr_b,
                json={
                    "job_type": "agent_execution",
                    "payload": {"agent_id": b_agent.json()["id"], "prompt": "hi"},
                    "idempotency_key": f"pg-idem-{suffix}",
                },
            )
            assert b_job.status_code == 202, b_job.text

            # 4. Cross-tenant isolation on PostgreSQL 16
            assert (
                client.get(f"/api/v1/agents/{a_agent.json()['id']}", headers=hdr_b).status_code
                == 404
            )
            assert (
                client.get(
                    f"/api/v1/evaluations/datasets/{a_ds.json()['id']}", headers=hdr_b
                ).status_code
                == 404
            )
            assert (
                client.get(f"/api/v1/jobs/{a_job.json()['job_id']}", headers=hdr_b).status_code
                == 404
            )
    finally:
        with engine.begin() as conn:
            for oid in created_org_ids:
                conn.execute(
                    text("DELETE FROM execution_jobs WHERE organization_id = :oid"), {"oid": oid}
                )
                conn.execute(
                    text("DELETE FROM evaluation_datasets WHERE organization_id = :oid"),
                    {"oid": oid},
                )
                conn.execute(
                    text("DELETE FROM agent_definitions WHERE organization_id = :oid"), {"oid": oid}
                )
            for uid in created_user_ids:
                conn.execute(
                    text("DELETE FROM console_sessions WHERE user_id = :uid"), {"uid": uid}
                )
                conn.execute(
                    text("DELETE FROM organization_memberships WHERE user_id = :uid"),
                    {"uid": uid},
                )
            for oid in created_org_ids:
                conn.execute(
                    text("DELETE FROM security_audit_logs WHERE organization_id = :oid"),
                    {"oid": oid},
                )
                conn.execute(
                    text("DELETE FROM organizations WHERE id = :oid"), {"oid": oid}
                )
            for uid in created_user_ids:
                conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        engine.dispose()
        get_settings.cache_clear()


def test_postgres_worker_tenant_isolation_fairness_and_fencing(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify M7.3 PG 16 fair scheduling, per-org concurrency, worker isolation & fencing."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from app.db.session import create_session_factory
    from app.models.agent import AgentDefinition, AgentRun
    from app.models.identity import Organization
    from app.orchestration.models import ExecutionJob
    from app.orchestration.queue import claim_next_jobs, complete_job, enqueue_job
    from app.orchestration.recovery import recover_expired_leases
    from app.orchestration.retry import RetryPolicy
    from app.orchestration.schemas import JobSubmitRequest
    from app.orchestration.worker import DurableWorker, WorkerConfig

    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    monkeypatch.setenv("API_KEY", "pg-m73-key")
    get_settings.cache_clear()

    engine = create_db_engine(pg_settings)
    session_factory = create_session_factory(engine)
    suffix = uuid.uuid4().hex[:8]
    created_org_ids: list[uuid.UUID] = []

    try:
        with session_factory() as db:
            org_a = Organization(
                name=f"M73 Org A {suffix}", slug=f"m73-a-{suffix}", status="active"
            )
            org_b = Organization(
                name=f"M73 Org B {suffix}", slug=f"m73-b-{suffix}", status="active"
            )
            db.add_all([org_a, org_b])
            db.flush()
            created_org_ids.extend([org_a.id, org_b.id])

            agent_a = AgentDefinition(
                organization_id=org_a.id,
                name=f"m73-agent-a-{suffix}",
                model_provider="test",
                model_name="test-model-v1",
                system_prompt="Alpha",
                configuration={},
            )
            agent_b = AgentDefinition(
                organization_id=org_b.id,
                name=f"m73-agent-b-{suffix}",
                model_provider="test",
                model_name="test-model-v1",
                system_prompt="Beta",
                configuration={},
            )
            db.add_all([agent_a, agent_b])
            db.commit()
            org_a_id, org_b_id = org_a.id, org_b.id
            agent_a_id, agent_b_id = agent_a.id, agent_b.id

        now = datetime.now(UTC)
        with session_factory() as db:
            for i in range(6):
                enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(agent_a_id), "prompt": f"a-{i}"},
                        priority=50,
                    ),
                    organization_id=org_a_id,
                    now=now,
                )
            for i in range(2):
                enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(agent_b_id), "prompt": f"b-{i}"},
                        priority=0,
                    ),
                    organization_id=org_b_id,
                    now=now,
                )

        # 1. Two concurrent workers claim with max_concurrent_jobs_per_org=2
        def _claim(wid: str) -> list[tuple[uuid.UUID, uuid.UUID]]:
            with session_factory() as wdb:
                jobs = claim_next_jobs(
                    wdb,
                    worker_id=wid,
                    limit=2,
                    max_concurrent_jobs_per_org=2,
                    lease_duration_seconds=30,
                    now=now,
                )
                return [(j.id, j.organization_id) for j in jobs]

        with ThreadPoolExecutor(max_workers=2) as pool:
            res_batches = list(pool.map(_claim, ["pg-m73-w1", "pg-m73-w2"]))

        claimed_pairs = [pair for batch in res_batches for pair in batch]
        claimed_ids = [jid for jid, _ in claimed_pairs]
        assert len(claimed_ids) == len(set(claimed_ids))
        running_a = sum(1 for _, oid in claimed_pairs if oid == org_a_id)
        running_b = sum(1 for _, oid in claimed_pairs if oid == org_b_id)
        assert running_a <= 2
        assert running_b <= 2
        assert running_b >= 1

        # 2. Expire leases & verify stale worker cannot complete recovered jobs
        later = now + timedelta(seconds=60)
        with session_factory() as db:
            recovered = recover_expired_leases(
                db,
                retry_policy=RetryPolicy(base_delay_seconds=1.0, jitter_ratio=0.0),
                now=later,
            )
            assert len(recovered) == len(claimed_ids)
            for rj in recovered:
                assert complete_job(db, job_id=rj.id, worker_id="pg-m73-w1", now=later) is False

            for job_row in db.scalars(
                select(ExecutionJob).where(ExecutionJob.organization_id.in_(created_org_ids))
            ).all():
                job_row.status = "cancelled"
                job_row.cancel_requested = True
                job_row.cancelled_at = later
            db.commit()

            # Submit a job in Org B pointing to Org A's agent_a_id (scheduled_at <= wall clock)
            bad_job, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(agent_a_id), "prompt": "cross-tenant"},
                ),
                organization_id=org_b_id,
                validate_resources=False,
                now=now,
            )
            bad_job_id = bad_job.id

        async def _run_worker() -> None:
            w = DurableWorker(
                session_factory,
                pg_settings,
                config=WorkerConfig(worker_id="pg-m73-iso", max_concurrent_jobs=2),
            )
            await w.run_once()
            await w.shutdown()

        asyncio.run(_run_worker())

        with session_factory() as db:
            refreshed_bad = db.get(ExecutionJob, bad_job_id)
            assert refreshed_bad is not None
            assert refreshed_bad.status == "failed"
            assert refreshed_bad.last_error_category == "permanent_failure"
            assert (
                db.query(AgentRun).filter(AgentRun.organization_id == org_b_id).count() == 0
            )
    finally:
        with engine.begin() as conn:
            for oid in created_org_ids:
                conn.execute(
                    text("DELETE FROM execution_jobs WHERE organization_id = :oid"), {"oid": oid}
                )
                conn.execute(
                    text("DELETE FROM agent_definitions WHERE organization_id = :oid"), {"oid": oid}
                )
                conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": oid})
        engine.dispose()
        get_settings.cache_clear()


def test_postgres_atomic_tenant_concurrency_and_release(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify M7.3.1 atomic per-org concurrency cap (1 & 2), barrier races, and slot release."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta
    from threading import Barrier

    from sqlalchemy import func, select

    from app.db.session import create_session_factory
    from app.models.agent import AgentDefinition
    from app.models.identity import Organization
    from app.orchestration.cancellation import finalize_cancelled_job, request_job_cancellation
    from app.orchestration.models import ExecutionJob
    from app.orchestration.queue import (
        claim_next_jobs,
        complete_job,
        enqueue_job,
        fail_or_retry_job,
        get_job_lease_token,
    )
    from app.orchestration.recovery import recover_expired_leases
    from app.orchestration.retry import RetryPolicy
    from app.orchestration.schemas import JobSubmitRequest

    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    monkeypatch.setenv("API_KEY", "pg-m731-key")
    get_settings.cache_clear()

    engine = create_db_engine(pg_settings)
    session_factory = create_session_factory(engine)
    suffix = uuid.uuid4().hex[:8]
    created_org_ids: list[uuid.UUID] = []

    try:
        with session_factory() as db:
            org_a = Organization(
                name=f"M731 Org A {suffix}", slug=f"m731-a-{suffix}", status="active"
            )
            org_b = Organization(
                name=f"M731 Org B {suffix}", slug=f"m731-b-{suffix}", status="active"
            )
            db.add_all([org_a, org_b])
            db.flush()
            created_org_ids.extend([org_a.id, org_b.id])

            agent_a = AgentDefinition(
                organization_id=org_a.id,
                name=f"m731-agent-a-{suffix}",
                model_provider="test",
                model_name="test-model-v1",
                system_prompt="Alpha",
                configuration={},
            )
            agent_b = AgentDefinition(
                organization_id=org_b.id,
                name=f"m731-agent-b-{suffix}",
                model_provider="test",
                model_name="test-model-v1",
                system_prompt="Beta",
                configuration={},
            )
            db.add_all([agent_a, agent_b])
            db.commit()
            org_a_id, org_b_id = org_a.id, org_b.id
            agent_a_id, agent_b_id = agent_a.id, agent_b.id

        now = datetime.now(UTC)
        with session_factory() as db:
            for i in range(8):
                enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(agent_a_id), "prompt": f"a-{i}"},
                        priority=20,
                    ),
                    organization_id=org_a_id,
                    now=now,
                )
            for i in range(4):
                enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(agent_b_id), "prompt": f"b-{i}"},
                        priority=0,
                    ),
                    organization_id=org_b_id,
                    now=now,
                )

        def _running_count(oid: uuid.UUID) -> int:
            with session_factory() as cdb:
                return int(
                    cdb.scalar(
                        select(func.count(ExecutionJob.id)).where(
                            ExecutionJob.organization_id == oid,
                            ExecutionJob.status == "running",
                        )
                    )
                    or 0
                )

        # 1. Concurrency limit = 1 across 4 simultaneous workers (Barrier race)
        barrier1 = Barrier(4)

        def _race_claim_limit1(wid: str) -> list[tuple[uuid.UUID, uuid.UUID, str | None]]:
            barrier1.wait(timeout=10)
            with session_factory() as wdb:
                jobs = claim_next_jobs(
                    wdb,
                    worker_id=wid,
                    limit=2,
                    max_concurrent_jobs_per_org=1,
                    lease_duration_seconds=30,
                    now=now,
                )
                return [(j.id, j.organization_id, get_job_lease_token(j)) for j in jobs]

        with ThreadPoolExecutor(max_workers=4) as pool:
            batches1 = list(pool.map(_race_claim_limit1, [f"w1-{i}" for i in range(4)]))

        all_claimed1 = [pair for b in batches1 for pair in b]
        assert len({jid for jid, _, _ in all_claimed1}) == len(all_claimed1)
        assert _running_count(org_a_id) == 1
        assert _running_count(org_b_id) == 1

        # 2. Complete Org A's job and cancel Org B's job -> slots released immediately
        a_job1, _, a_tok1 = next(item for item in all_claimed1 if item[1] == org_a_id)
        b_job1, _, b_tok1 = next(item for item in all_claimed1 if item[1] == org_b_id)
        a_worker1 = next(
            f"w1-{idx}"
            for idx, batch in enumerate(batches1)
            if any(j == a_job1 for j, _, _ in batch)
        )
        b_worker1 = next(
            f"w1-{idx}"
            for idx, batch in enumerate(batches1)
            if any(j == b_job1 for j, _, _ in batch)
        )
        with session_factory() as db:
            assert (
                complete_job(
                    db, job_id=a_job1, worker_id=a_worker1, lease_token=a_tok1, now=now
                )
                is True
            )
            request_job_cancellation(db, b_job1, organization_id=org_b_id, now=now)
            assert (
                finalize_cancelled_job(
                    db, job_id=b_job1, worker_id=b_worker1, lease_token=b_tok1, now=now
                )
                is True
            )
        assert _running_count(org_a_id) == 0
        assert _running_count(org_b_id) == 0

        # 3. Concurrency limit = 2 across 4 simultaneous workers (Barrier race)
        barrier2 = Barrier(4)

        def _race_claim_limit2(wid: str) -> list[tuple[uuid.UUID, uuid.UUID, str | None]]:
            barrier2.wait(timeout=10)
            with session_factory() as wdb:
                jobs = claim_next_jobs(
                    wdb,
                    worker_id=wid,
                    limit=2,
                    max_concurrent_jobs_per_org=2,
                    lease_duration_seconds=30,
                    now=now,
                )
                return [(j.id, j.organization_id, get_job_lease_token(j)) for j in jobs]

        with ThreadPoolExecutor(max_workers=4) as pool:
            batches2 = list(pool.map(_race_claim_limit2, [f"w2-{i}" for i in range(4)]))

        all_claimed2 = [pair for b in batches2 for pair in b]
        assert len({jid for jid, _, _ in all_claimed2}) == len(all_claimed2)
        assert _running_count(org_a_id) <= 2
        assert _running_count(org_b_id) <= 2
        assert _running_count(org_a_id) == 2
        assert _running_count(org_b_id) == 2

        # 4. Retry transition on Org A job releases slot; lease expiry on remaining releases slot
        a_job2, _, a_tok2 = next(item for item in all_claimed2 if item[1] == org_a_id)
        a_worker2 = next(
            f"w2-{idx}"
            for idx, batch in enumerate(batches2)
            if any(j == a_job2 for j, _, _ in batch)
        )
        with session_factory() as db:
            new_status = fail_or_retry_job(
                db,
                job_id=a_job2,
                worker_id=a_worker2,
                error_category="transient_provider_error",
                error_message="upstream 503",
                retry_policy=RetryPolicy(base_delay_seconds=1.0, jitter_ratio=0.0),
                lease_token=a_tok2,
                now=now,
            )
            assert new_status == "retrying"
        assert _running_count(org_a_id) == 1

        later = now + timedelta(seconds=60)
        with session_factory() as db:
            recovered = recover_expired_leases(
                db,
                retry_policy=RetryPolicy(base_delay_seconds=1.0, jitter_ratio=0.0),
                now=later,
            )
            assert len(recovered) == 3  # 1 remaining from Org A + 2 from Org B
        assert _running_count(org_a_id) == 0
        assert _running_count(org_b_id) == 0

        # 5. Sustained concurrent worker loop: cap=2 never exceeded for either org
        def _sustained_worker(wid: str) -> None:
            for step in range(5):
                with session_factory() as wdb:
                    claimed = claim_next_jobs(
                        wdb,
                        worker_id=wid,
                        limit=2,
                        max_concurrent_jobs_per_org=2,
                        lease_duration_seconds=30,
                        now=later + timedelta(seconds=step),
                    )
                    assert _running_count(org_a_id) <= 2
                    assert _running_count(org_b_id) <= 2
                    for j in claimed:
                        complete_job(
                            wdb,
                            job_id=j.id,
                            worker_id=wid,
                            lease_token=get_job_lease_token(j),
                            now=later + timedelta(seconds=step),
                        )

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(_sustained_worker, ["ws-1", "ws-2", "ws-3"]))

        assert _running_count(org_a_id) == 0
        assert _running_count(org_b_id) == 0
    finally:
        with engine.begin() as conn:
            for oid in created_org_ids:
                conn.execute(
                    text("DELETE FROM execution_jobs WHERE organization_id = :oid"), {"oid": oid}
                )
                conn.execute(
                    text("DELETE FROM agent_definitions WHERE organization_id = :oid"), {"oid": oid}
                )
                conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": oid})
        engine.dispose()
        get_settings.cache_clear()


def test_postgres_concurrent_last_owner_protection_and_membership_races(
    pg_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify M7.5 concurrent last-Owner protection under Barrier-synchronized PG 16 races."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import func, select

    from app.auth.passwords import hash_password
    from app.db.session import create_session_factory
    from app.models.identity import Organization, OrganizationMembership, User
    from app.services.auth_service import AuthConflictError, update_membership_role_or_status

    monkeypatch.setenv("DATABASE_URL", pg_settings.database_url)
    monkeypatch.setenv("API_KEY", "pg-m75-owner-key")
    get_settings.cache_clear()

    engine = create_db_engine(pg_settings)
    session_factory = create_session_factory(engine)
    suffix = uuid.uuid4().hex[:8]
    created_org_ids: list[uuid.UUID] = []
    created_user_ids: list[uuid.UUID] = []

    def _active_owners(oid: uuid.UUID) -> int:
        with session_factory() as db:
            return int(
                db.scalar(
                    select(func.count(OrganizationMembership.id)).where(
                        OrganizationMembership.organization_id == oid,
                        OrganizationMembership.role == "owner",
                        OrganizationMembership.status == "active",
                    )
                )
                or 0
            )

    try:
        with session_factory() as db:
            org1 = Organization(
                name=f"M75 Org1 {suffix}", slug=f"m75-1-{suffix}", status="active"
            )
            org2 = Organization(
                name=f"M75 Org2 {suffix}", slug=f"m75-2-{suffix}", status="active"
            )
            db.add_all([org1, org2])
            db.flush()
            created_org_ids.extend([org1.id, org2.id])

            pw = hash_password("PgStrongPassword!123")
            users = [
                User(
                    email=f"m75-u{i}-{suffix}@example.com",
                    password_hash=pw,
                    full_name=f"U{i}",
                )
                for i in range(5)
            ]
            db.add_all(users)
            db.flush()
            created_user_ids.extend(u.id for u in users)

            db.add_all([
                OrganizationMembership(
                    organization_id=org1.id, user_id=users[0].id, role="owner", status="active"
                ),
                OrganizationMembership(
                    organization_id=org1.id, user_id=users[1].id, role="owner", status="active"
                ),
                OrganizationMembership(
                    organization_id=org1.id,
                    user_id=users[2].id,
                    role="developer",
                    status="active",
                ),
                OrganizationMembership(
                    organization_id=org2.id, user_id=users[3].id, role="owner", status="active"
                ),
                OrganizationMembership(
                    organization_id=org2.id, user_id=users[4].id, role="owner", status="active"
                ),
            ])
            db.commit()
            org1_id, org2_id = org1.id, org2.id
            uids = [u.id for u in users]

        # 1. Two Owners concurrently attempting to demote each other (Barrier(2))
        b_demote = Barrier(2)

        def _demote(oid: uuid.UUID, uid: uuid.UUID) -> str:
            b_demote.wait(timeout=10)
            with session_factory() as wdb:
                try:
                    update_membership_role_or_status(
                        wdb, organization_id=oid, user_id=uid, new_role="admin"
                    )
                    return "ok"
                except AuthConflictError:
                    wdb.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            res1 = list(pool.map(lambda uid: _demote(org1_id, uid), [uids[0], uids[1]]))
        assert res1.count("ok") == 1
        assert res1.count("conflict") == 1
        assert _active_owners(org1_id) == 1

        with session_factory() as db:
            for uid in (uids[0], uids[1]):
                update_membership_role_or_status(
                    db, organization_id=org1_id, user_id=uid, new_role="owner", new_status="active"
                )

        # 2. Two Owners concurrently attempting to revoke each other (Barrier(2))
        b_revoke = Barrier(2)

        def _revoke(oid: uuid.UUID, uid: uuid.UUID) -> str:
            b_revoke.wait(timeout=10)
            with session_factory() as wdb:
                try:
                    update_membership_role_or_status(
                        wdb, organization_id=oid, user_id=uid, new_status="revoked"
                    )
                    return "ok"
                except AuthConflictError:
                    wdb.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            res2 = list(pool.map(lambda uid: _revoke(org1_id, uid), [uids[0], uids[1]]))
        assert res2.count("ok") == 1
        assert res2.count("conflict") == 1
        assert _active_owners(org1_id) == 1

        with session_factory() as db:
            for uid in (uids[0], uids[1]):
                update_membership_role_or_status(
                    db, organization_id=org1_id, user_id=uid, new_role="owner", new_status="active"
                )

        # 3. Two Owners concurrently attempting to suspend each other (Barrier(2))
        b_suspend = Barrier(2)

        def _suspend(oid: uuid.UUID, uid: uuid.UUID) -> str:
            b_suspend.wait(timeout=10)
            with session_factory() as wdb:
                try:
                    update_membership_role_or_status(
                        wdb, organization_id=oid, user_id=uid, new_status="suspended"
                    )
                    return "ok"
                except AuthConflictError:
                    wdb.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            res3 = list(pool.map(lambda uid: _suspend(org2_id, uid), [uids[3], uids[4]]))
        assert res3.count("ok") == 1
        assert res3.count("conflict") == 1
        assert _active_owners(org2_id) == 1

        # 4. Concurrent owner assignment + owner demotion + cross-org operations (Barrier(4))
        b_mixed = Barrier(4)

        def _mixed_op(idx: int) -> str:
            b_mixed.wait(timeout=10)
            with session_factory() as wdb:
                try:
                    if idx == 0:
                        update_membership_role_or_status(
                            wdb, organization_id=org1_id, user_id=uids[2], new_role="owner"
                        )
                    elif idx == 1:
                        update_membership_role_or_status(
                            wdb, organization_id=org1_id, user_id=uids[0], new_role="viewer"
                        )
                    elif idx == 2:
                        update_membership_role_or_status(
                            wdb, organization_id=org1_id, user_id=uids[1], new_role="viewer"
                        )
                    else:
                        update_membership_role_or_status(
                            wdb,
                            organization_id=org2_id,
                            user_id=uids[4],
                            new_role="owner",
                            new_status="active",
                        )
                    return "ok"
                except AuthConflictError:
                    wdb.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_mixed_op, range(4)))
        assert _active_owners(org1_id) >= 1
        assert _active_owners(org2_id) >= 1
    finally:
        with engine.begin() as conn:
            for uid in created_user_ids:
                conn.execute(
                    text("DELETE FROM organization_memberships WHERE user_id = :uid"),
                    {"uid": uid},
                )
            for oid in created_org_ids:
                conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": oid})
            for uid in created_user_ids:
                conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        engine.dispose()
        get_settings.cache_clear()


def test_postgres_concurrent_api_rate_limit_and_audit_isolation() -> None:
    """Verify atomic PostgreSQL rate limiting under concurrency and SecurityAuditLog isolation."""
    from concurrent.futures import ThreadPoolExecutor

    from app.db.session import create_session_factory
    from app.models.audit_log import AuditLogImmutableError
    from app.models.identity import Organization
    from app.services.audit_service import list_security_audit_logs, record_security_audit_event
    from app.services.rate_limit_service import ApiRateLimitedError, enforce_api_rate_limit

    assert POSTGRES_URL is not None
    settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    limited_settings = settings.model_copy(
        update={
            "rate_limit_agent_runs_max": 3,
            "rate_limit_agent_runs_window_seconds": 60,
        }
    )

    org_a_id: uuid.UUID | None = None
    org_b_id: uuid.UUID | None = None
    try:
        with session_factory() as db:
            org_a = Organization(
                name="PG RL Org A",
                slug=f"pg-rl-a-{uuid.uuid4().hex[:8]}",
                status="active",
            )
            org_b = Organization(
                name="PG RL Org B",
                slug=f"pg-rl-b-{uuid.uuid4().hex[:8]}",
                status="active",
            )
            db.add_all([org_a, org_b])
            db.commit()
            db.refresh(org_a)
            db.refresh(org_b)
            org_a_id = org_a.id
            org_b_id = org_b.id

        def _hit_rate_limit(_idx: int) -> str:
            with session_factory() as wdb:
                try:
                    enforce_api_rate_limit(
                        wdb,
                        limited_settings,
                        endpoint_group="agent_runs",
                        organization_id=org_a_id,
                        user_id=None,
                    )
                    return "allowed"
                except ApiRateLimitedError as exc:
                    assert exc.retry_after_seconds >= 1
                    return "limited"

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(_hit_rate_limit, range(8)))

        assert outcomes.count("allowed") == 3
        assert outcomes.count("limited") == 5

        with session_factory() as db:
            assert org_a_id is not None and org_b_id is not None
            entry_a = record_security_audit_event(
                db,
                organization_id=org_a_id,
                event_type="membership.added",
                resource_type="organization",
                resource_id=str(org_a_id),
                metadata={"role": "developer"},
                commit=True,
            )
            assert entry_a is not None
            items_a, total_a = list_security_audit_logs(db, organization_id=org_a_id)
            items_b, total_b = list_security_audit_logs(db, organization_id=org_b_id)
            assert total_a == 1
            assert items_a[0].id == entry_a.id
            assert total_b == 0
            assert items_b == []

            entry_a.event_type = "mutated"
            with pytest.raises(AuditLogImmutableError):
                db.flush()
            db.rollback()
    finally:
        with engine.begin() as conn:
            if org_a_id is not None:
                conn.execute(
                    text("DELETE FROM api_rate_limits WHERE organization_id = :oid"),
                    {"oid": org_a_id},
                )
                conn.execute(
                    text("DELETE FROM security_audit_logs WHERE organization_id = :oid"),
                    {"oid": org_a_id},
                )
                conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_a_id})
            if org_b_id is not None:
                conn.execute(
                    text("DELETE FROM security_audit_logs WHERE organization_id = :oid"),
                    {"oid": org_b_id},
                )
                conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_b_id})
        engine.dispose()
        get_settings.cache_clear()


def test_postgres_isolated_audit_session_rls_simulation_and_pool_cleanup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Simulate M8.2 FORCE RLS on security_audit_logs and verify isolated audit_db context."""
    from fastapi import HTTPException
    from sqlalchemy import create_engine
    from sqlalchemy.exc import ProgrammingError

    from app.api.rate_limit import _record_rate_limit_audit_isolated, enforce_route_rate_limit
    from app.db.session import create_session_factory
    from app.models.identity import Organization

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    role_name = f"aegis_rls_sim_{uuid.uuid4().hex[:8]}"
    policy_name = f"p_sim_audit_org_{uuid.uuid4().hex[:8]}"
    role_pw = "SimRlsPass!123"
    org_a_id: uuid.UUID | None = None
    org_b_id: uuid.UUID | None = None
    sim_engine = None
    had_rls = False
    had_force_rls = False
    ddl_committed = False

    try:
        with admin_factory() as db:
            org_a = Organization(
                name="PG RLS Sim A",
                slug=f"pg-rls-a-{uuid.uuid4().hex[:8]}",
                status="active",
            )
            org_b = Organization(
                name="PG RLS Sim B",
                slug=f"pg-rls-b-{uuid.uuid4().hex[:8]}",
                status="active",
            )
            db.add_all([org_a, org_b])
            db.commit()
            db.refresh(org_a)
            db.refresh(org_b)
            org_a_id = org_a.id
            org_b_id = org_b.id

        with admin_engine.begin() as conn:
            rls_row = conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity "
                    "FROM pg_class WHERE oid = 'security_audit_logs'::regclass"
                )
            ).one()
            had_rls = bool(rls_row[0])
            had_force_rls = bool(rls_row[1])
            existing_policy = int(
                conn.execute(
                    text(
                        "SELECT count(*) FROM pg_policies "
                        "WHERE schemaname = current_schema() "
                        "AND tablename = 'security_audit_logs' "
                        "AND policyname = :pname"
                    ),
                    {"pname": policy_name},
                ).scalar_one()
            )
            assert existing_policy == 0
            conn.execute(
                text(
                    f"CREATE ROLE {role_name} LOGIN PASSWORD '{role_pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS IN ROLE aegis_app"
                )
            )
            conn.execute(
                text(f"GRANT SELECT, INSERT, UPDATE ON api_rate_limits TO {role_name}")
            )
            conn.execute(
                text(f"GRANT SELECT, INSERT ON security_audit_logs TO {role_name}")
            )
            has_rls_fn = conn.execute(
                text(
                    "SELECT 1 FROM pg_proc p "
                    "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
                    "WHERE ns.nspname = 'public' AND p.proname = '_aegis_rls_org_allowed'"
                )
            ).scalar()
            if has_rls_fn:
                conn.execute(
                    text(
                        "GRANT EXECUTE ON FUNCTION "
                        f"public._aegis_rls_org_allowed(uuid) TO {role_name}"
                    )
                )
            if not had_rls:
                conn.execute(text("ALTER TABLE security_audit_logs ENABLE ROW LEVEL SECURITY"))
            if not had_force_rls:
                conn.execute(text("ALTER TABLE security_audit_logs FORCE ROW LEVEL SECURITY"))
            conn.execute(
                text(
                    f"CREATE POLICY {policy_name} ON security_audit_logs "
                    "USING ("
                    "  organization_id = CASE "
                    "    WHEN current_setting('app.current_organization_id', true) "
                    "      ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                    "[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' "
                    "    THEN current_setting('app.current_organization_id', true)::uuid "
                    "    ELSE NULL "
                    "  END"
                    ") "
                    "WITH CHECK ("
                    "  organization_id = CASE "
                    "    WHEN current_setting('app.current_organization_id', true) "
                    "      ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                    "[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$' "
                    "    THEN current_setting('app.current_organization_id', true)::uuid "
                    "    ELSE NULL "
                    "  END"
                    ")"
                )
            )
        ddl_committed = True

        # Build a pool_size=1 engine as the non-owner, NOBYPASSRLS role
        from sqlalchemy.engine import make_url

        parsed = make_url(POSTGRES_URL)
        sim_url = parsed.set(username=role_name, password=role_pw).render_as_string(
            hide_password=False
        )
        sim_engine = create_engine(sim_url, pool_size=1, max_overflow=0, pool_pre_ping=True)
        sim_factory = create_session_factory(sim_engine)
        sim_settings = admin_settings.model_copy(
            update={
                "rate_limit_jobs_max": 1,
                "rate_limit_jobs_window_seconds": 60,
            }
        )

        with sim_factory() as sim_db:
            assert org_a_id is not None and org_b_id is not None
            # Without app.current_organization_id set, direct INSERT fails WITH CHECK
            with pytest.raises(ProgrammingError):
                sim_db.execute(
                    text(
                        "INSERT INTO security_audit_logs "
                        "(id, organization_id, event_type, safe_metadata, created_at) "
                        "VALUES (:id, :oid, 'unscoped.test', '{}'::jsonb, now())"
                    ),
                    {"id": uuid.uuid4(), "oid": org_a_id},
                )
            sim_db.rollback()

            # Direct isolated audit write (insert + commit + post-commit db.refresh)
            # must succeed under FORCE RLS without raising.
            _record_rate_limit_audit_isolated(
                sim_db,
                organization_id=org_a_id,
                user_id=None,
                endpoint_group="jobs",
                retry_after_seconds=60,
            )

            # 1st request allowed; 2nd request hits 429 and isolated audit_db sets GUC & succeeds!
            enforce_route_rate_limit(
                sim_db,
                sim_settings,
                endpoint_group="jobs",
                organization_id=org_a_id,
                user_id=None,
            )
            with caplog.at_level("WARNING"), pytest.raises(HTTPException) as exc_info:
                enforce_route_rate_limit(
                    sim_db,
                    sim_settings,
                    endpoint_group="jobs",
                    organization_id=org_a_id,
                    user_id=None,
                )
            assert exc_info.value.status_code == 429
            assert "rate_limit.audit_write_failed" not in caplog.text

            # Visibility check under FORCE RLS: visible to Org A, hidden from Org B and unscoped
            sim_db.execute(
                text("SELECT set_config('app.current_organization_id', :oid, true)"),
                {"oid": str(org_a_id)},
            )
            visible_a = int(
                sim_db.execute(
                    text(
                        "SELECT count(*) FROM security_audit_logs "
                        "WHERE event_type = 'security.rate_limit_exceeded'"
                    )
                ).scalar_one()
            )
            assert visible_a == 2
            sim_db.commit()

            sim_db.execute(
                text("SELECT set_config('app.current_organization_id', :oid, true)"),
                {"oid": str(org_b_id)},
            )
            visible_b = int(
                sim_db.execute(
                    text(
                        "SELECT count(*) FROM security_audit_logs "
                        "WHERE event_type = 'security.rate_limit_exceeded'"
                    )
                ).scalar_one()
            )
            assert visible_b == 0
            sim_db.commit()

        # Subsequent transaction on a reused pooled connection (pool_size=1)
        # must have zero leaked tenant context.
        with sim_factory() as reused_db:
            guc_after = reused_db.execute(
                text("SELECT current_setting('app.current_organization_id', true)")
            ).scalar()
            assert guc_after in (None, "")
            visible_unscoped = int(
                reused_db.execute(
                    text("SELECT count(*) FROM security_audit_logs")
                ).scalar_one()
            )
            assert visible_unscoped == 0

        # Verify audit rows actually persisted for Org A
        with admin_factory() as db:
            count_a = int(
                db.execute(
                    text(
                        "SELECT count(*) FROM security_audit_logs "
                        "WHERE organization_id = :oid "
                        "AND event_type = 'security.rate_limit_exceeded'"
                    ),
                    {"oid": org_a_id},
                ).scalar_one()
            )
            assert count_a == 2
    finally:
        if sim_engine is not None:
            sim_engine.dispose()
        try:
            # Admin cleanup uses the test/migration owner connection (privileged for DDL and
            # test teardown) and sets transaction-local app.current_organization_id per org
            # before deleting audit rows so teardown also succeeds if FORCE RLS is active.
            with admin_engine.begin() as conn:
                if ddl_committed:
                    conn.execute(
                        text(f"DROP POLICY IF EXISTS {policy_name} ON security_audit_logs")
                    )
                    if not had_force_rls:
                        conn.execute(
                            text("ALTER TABLE security_audit_logs NO FORCE ROW LEVEL SECURITY")
                        )
                    if not had_rls:
                        conn.execute(
                            text("ALTER TABLE security_audit_logs DISABLE ROW LEVEL SECURITY")
                        )
                if org_a_id is not None:
                    conn.execute(
                        text("SELECT set_config('app.current_organization_id', :oid, true)"),
                        {"oid": str(org_a_id)},
                    )
                    conn.execute(
                        text("DELETE FROM api_rate_limits WHERE organization_id = :oid"),
                        {"oid": org_a_id},
                    )
                    conn.execute(
                        text("DELETE FROM security_audit_logs WHERE organization_id = :oid"),
                        {"oid": org_a_id},
                    )
                    conn.execute(
                        text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_a_id}
                    )
                if org_b_id is not None:
                    conn.execute(
                        text("SELECT set_config('app.current_organization_id', :oid, true)"),
                        {"oid": str(org_b_id)},
                    )
                    conn.execute(
                        text("DELETE FROM security_audit_logs WHERE organization_id = :oid"),
                        {"oid": org_b_id},
                    )
                    conn.execute(
                        text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_b_id}
                    )
                if ddl_committed:
                    conn.execute(text(f"REVOKE ALL ON api_rate_limits FROM {role_name}"))
                    conn.execute(text(f"REVOKE ALL ON security_audit_logs FROM {role_name}"))
                    conn.execute(text(f"DROP OWNED BY {role_name}"))
                    conn.execute(text(f"DROP ROLE IF EXISTS {role_name}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_worker_identity_lease_and_tenant_isolation() -> None:
    """Adversarial PG16 test for M8.2A DB-verified worker identity, lease tokens & isolation."""
    import asyncio

    from sqlalchemy import Engine, create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import DataError, InterfaceError, OperationalError, ProgrammingError
    from sqlalchemy.orm import Session, sessionmaker

    from app.db.session import create_session_factory
    from app.models.agent import AgentDefinition
    from app.models.identity import Organization
    from app.orchestration.provision import (
        provision_worker_identity,
        revoke_worker_identity,
        revoke_worker_org_scope,
        rotate_worker_principal,
    )
    from app.orchestration.queue import (
        claim_next_jobs,
        complete_job,
        enqueue_job,
        fail_or_retry_job,
        get_job_lease_token,
        renew_lease,
        update_job_result_reference,
    )
    from app.orchestration.recovery import recover_expired_leases
    from app.orchestration.retry import RetryPolicy
    from app.orchestration.schemas import JobSubmitRequest
    from app.orchestration.worker import DurableWorker, WorkerConfig

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_a_name = f"worker-a-{suffix}"
    w_b_name = f"worker-b-{suffix}"
    role_aq = f"aegis_wq_a_{suffix}"
    role_aq_v2 = f"aegis_wq_a2_{suffix}"
    role_ae = f"aegis_we_a_{suffix}"
    role_bq = f"aegis_wq_b_{suffix}"
    role_be = f"aegis_we_b_{suffix}"
    role_reaper = f"aegis_reaper_t_{suffix}"
    role_unknown = f"aegis_unk_{suffix}"
    role_pw = "M82aRolePass!123"

    org_a_id: uuid.UUID | None = None
    org_b_id: uuid.UUID | None = None
    engines_to_dispose: list[Engine] = []

    def _role_factory(role: str) -> sessionmaker[Session]:
        parsed = make_url(POSTGRES_URL)
        url = parsed.set(username=role, password=role_pw).render_as_string(hide_password=False)
        eng = create_engine(url, pool_size=2, max_overflow=0, pool_pre_ping=True)
        engines_to_dispose.append(eng)
        return create_session_factory(eng)

    try:
        with admin_factory() as db:
            org_a = Organization(name="M82A Org A", slug=f"m82a-a-{suffix}", status="active")
            org_b = Organization(name="M82A Org B", slug=f"m82a-b-{suffix}", status="active")
            db.add_all([org_a, org_b])
            db.commit()
            db.refresh(org_a)
            db.refresh(org_b)
            org_a_id = org_a.id
            org_b_id = org_b.id

            agent_b = AgentDefinition(
                organization_id=org_b_id,
                name=f"m82a-agent-b-{suffix}",
                model_provider="test",
                model_name="test-model-v1",
                system_prompt="Be concise.",
            )
            db.add(agent_b)
            db.commit()
            db.refresh(agent_b)

            provision_worker_identity(
                db,
                worker_name=w_a_name,
                queue_db_role=role_aq,
                exec_db_role=role_ae,
                organization_ids=[org_a_id],
                queue_password=role_pw,
                exec_password=role_pw,
                create_pg_roles=True,
            )
            provision_worker_identity(
                db,
                worker_name=w_b_name,
                queue_db_role=role_bq,
                exec_db_role=role_be,
                organization_ids=[org_b_id],
                queue_password=role_pw,
                exec_password=role_pw,
                create_pg_roles=True,
            )
            db.execute(
                text(
                    f"CREATE ROLE {role_reaper} LOGIN PASSWORD '{role_pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
            )
            db.execute(text(f"GRANT aegis_reaper TO {role_reaper}"))
            db.execute(
                text(
                    f"CREATE ROLE {role_unknown} LOGIN PASSWORD '{role_pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
            )
            db.execute(text(f"GRANT aegis_queue TO {role_unknown}"))
            db.commit()

        aq_factory = _role_factory(role_aq)
        ae_factory = _role_factory(role_ae)
        bq_factory = _role_factory(role_bq)
        be_factory = _role_factory(role_be)
        reaper_factory = _role_factory(role_reaper)
        unk_factory = _role_factory(role_unknown)

        # 1. Privilege boundaries: queue role cannot SELECT execution_jobs or call reaper;
        #    exec role cannot call claim; unknown role cannot claim.
        with aq_factory() as aq_db:
            with pytest.raises(ProgrammingError):
                aq_db.execute(text("SELECT id FROM execution_jobs LIMIT 1"))
            aq_db.rollback()
            with pytest.raises(ProgrammingError):
                aq_db.execute(text("SELECT * FROM public.aegis_recover_expired_leases()"))
            aq_db.rollback()

        with ae_factory() as ae_db:
            with pytest.raises(ProgrammingError):
                claim_next_jobs(ae_db, worker_id=w_a_name, limit=1, use_db_principal=True)
            ae_db.rollback()

        with unk_factory() as unk_db:
            with pytest.raises(ProgrammingError):
                claim_next_jobs(unk_db, worker_id=w_a_name, limit=1, use_db_principal=True)
            unk_db.rollback()

        # 2. Enqueue job in Org A and job in Org B
        with admin_factory() as db:
            job_a, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(uuid.uuid4()), "prompt": "org-a-secret"},
                ),
                organization_id=org_a_id,
                validate_resources=False,
            )
            job_b, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(agent_b.id), "prompt": "org-b-run"},
                ),
                organization_id=org_b_id,
                validate_resources=False,
            )

        # 3. Worker A (scoped to Org A) claims job_a even if caller passes spoofed worker_id
        with aq_factory() as aq_db:
            claimed_a = claim_next_jobs(
                aq_db,
                worker_id=w_b_name,  # spoofed! Must be ignored in favor of session_user
                limit=5,
                lease_duration_seconds=30,
                use_db_principal=True,
            )
            assert [j.id for j in claimed_a] == [job_a.id]
            assert claimed_a[0].worker_id == w_a_name
            tok_a = get_job_lease_token(claimed_a[0])
            assert tok_a is not None and len(tok_a) == 64

        # 4. Worker B cannot heartbeat, fail, or complete Worker A's job
        with bq_factory() as bq_db:
            assert (
                renew_lease(
                    bq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    lease_duration_seconds=30,
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                == (False, False)
            )
            assert (
                complete_job(
                    bq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                is False
            )
            assert (
                fail_or_retry_job(
                    bq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    error_category="permanent_failure",
                    error_message="hijack",
                    retry_policy=RetryPolicy(),
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                is None
            )

        # 5. Forged timestamps, parameter bounds & expired lease rejection
        with aq_factory() as aq_db:
            assert (
                renew_lease(
                    aq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    lease_duration_seconds=30,
                    lease_token="forged-token",
                    use_db_principal=True,
                )
                == (False, False)
            )
            # Forged timestamp parameter does not exist on worker functions
            with pytest.raises(ProgrammingError):
                aq_db.execute(
                    text(
                        "SELECT * FROM public.aegis_claim_next_jobs("
                        "1, 60, NULL, '1970-01-01'::timestamptz)"
                    )
                )
            aq_db.rollback()
            # Direct clock/lease tampering on execution_jobs is denied
            with pytest.raises(ProgrammingError):
                aq_db.execute(
                    text(
                        "UPDATE public.execution_jobs "
                        "SET lease_expires_at = clock_timestamp() + interval '1 hour'"
                    )
                )
            aq_db.rollback()
            # Out-of-bounds p_limit / lease_duration_seconds rejected
            with pytest.raises((ProgrammingError, DataError)):
                aq_db.execute(text("SELECT * FROM public.aegis_claim_next_jobs(101, 60, NULL)"))
            aq_db.rollback()
            with pytest.raises((ProgrammingError, DataError)):
                aq_db.execute(text("SELECT * FROM public.aegis_claim_next_jobs(1, 99999, NULL)"))
            aq_db.rollback()

        # Expire job_a lease in DB via privileged test owner, then verify worker operations reject
        with admin_factory() as db:
            db.execute(
                text(
                    "UPDATE public.execution_jobs "
                    "SET lease_expires_at = pg_catalog.clock_timestamp() - interval '30 seconds' "
                    "WHERE id = :jid"
                ),
                {"jid": job_a.id},
            )
            db.commit()

        with aq_factory() as aq_db:
            assert (
                renew_lease(
                    aq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    lease_duration_seconds=30,
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                == (False, False)
            )
            assert (
                complete_job(
                    aq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                is False
            )
            assert (
                update_job_result_reference(
                    aq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    result_reference={"tamper": True},
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                is False
            )
            assert (
                fail_or_retry_job(
                    aq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    error_category="permanent_failure",
                    error_message="expired",
                    retry_policy=RetryPolicy(),
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                is None
            )

        with reaper_factory() as rep_db:
            recovered = recover_expired_leases(
                rep_db,
                retry_policy=RetryPolicy(base_delay_seconds=0.1, max_delay_seconds=1.0),
                use_db_principal=True,
            )
            assert any(j.id == job_a.id and j.status == "retrying" for j in recovered)

        # Replayed tok_a is rejected after recovery
        with aq_factory() as aq_db:
            assert (
                complete_job(
                    aq_db,
                    job_id=job_a.id,
                    worker_id=w_a_name,
                    lease_token=tok_a,
                    use_db_principal=True,
                )
                is False
            )

        # 6. Scope revocation blocks claiming; rotation & revocation disable/terminate PG roles
        with admin_factory() as db:
            revoke_worker_org_scope(db, worker_name=w_a_name, organization_id=org_a_id)
        with aq_factory() as aq_db:
            assert (
                claim_next_jobs(
                    aq_db,
                    worker_id=w_a_name,
                    limit=5,
                    use_db_principal=True,
                )
                == []
            )

        with admin_factory() as db:
            rotate_worker_principal(
                db,
                worker_name=w_a_name,
                role_kind="queue",
                new_db_role=role_aq_v2,
                new_password=role_pw,
                create_pg_role=True,
            )
        aq_v2_factory = _role_factory(role_aq_v2)

        # Old rotated principal fails immediately (NOLOGIN + terminated + revoked in registry)
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            with aq_factory() as aq_db:
                claim_next_jobs(aq_db, worker_id=w_a_name, limit=1, use_db_principal=True)

        # Keep existing open connections for BOTH queue (aq2) and execution (ae) before revocation
        aq2_open = aq_v2_factory()
        ae_open = ae_factory()
        assert aq2_open.execute(text("SELECT 1")).scalar() == 1
        org_cnt = int(
            ae_open.execute(text("SELECT count(*) FROM public.organizations")).scalar_one()
        )
        assert org_cnt >= 2

        with admin_factory() as db:
            revoke_worker_identity(db, worker_name=w_a_name)

        # Previously established sessions are terminated and cannot continue
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            aq2_open.execute(text("SELECT * FROM public.aegis_claim_next_jobs(1, 30, NULL)"))
        aq2_open.close()
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            ae_open.execute(text("SELECT count(*) FROM public.organizations"))
        ae_open.close()

        # New connections with revoked queue or execution credentials fail login
        parsed_chk = make_url(POSTGRES_URL)
        for revoked_role in (role_aq_v2, role_ae):
            bad_eng = create_engine(
                parsed_chk.set(username=revoked_role, password=role_pw).render_as_string(
                    hide_password=False
                )
            )
            try:
                with pytest.raises(OperationalError), bad_eng.connect() as conn:
                    conn.execute(text("SELECT 1"))
            finally:
                bad_eng.dispose()

        # 7. DurableWorker end-to-end with separate queue & exec engines executes Org B job
        worker_b = DurableWorker(
            bq_factory,
            admin_settings,
            config=WorkerConfig(worker_id=w_b_name, lease_duration_seconds=30),
            exec_session_factory=be_factory,
            use_db_principal=True,
        )
        async def _run_worker_b() -> int:
            count = await worker_b.run_once()
            await worker_b.shutdown()
            return count

        dispatched = asyncio.run(_run_worker_b())
        assert dispatched == 1

        with admin_factory() as db:
            from app.orchestration.models import ExecutionJob

            refreshed_b = db.get(ExecutionJob, job_b.id)
            assert refreshed_b is not None
            assert refreshed_b.status == "succeeded"
            assert refreshed_b.worker_id == w_b_name
            assert refreshed_b.lease_token_hash is None
    finally:
        for eng in engines_to_dispose:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                cleanup_orgs = [o for o in (org_a_id, org_b_id) if o is not None]
                for oid in cleanup_orgs:
                        conn.execute(
                            text(
                                "DELETE FROM execution_spans WHERE trace_id IN ("
                                "SELECT trace_id FROM execution_traces "
                                "WHERE organization_id = :oid)"
                            ),
                            {"oid": oid},
                        )
                        conn.execute(
                            text("DELETE FROM execution_traces WHERE organization_id = :oid"),
                            {"oid": oid},
                        )
                        conn.execute(
                            text("DELETE FROM execution_jobs WHERE organization_id = :oid"),
                            {"oid": oid},
                        )
                        conn.execute(
                            text("DELETE FROM agent_runs WHERE organization_id = :oid"),
                            {"oid": oid},
                        )
                        conn.execute(
                            text("DELETE FROM agent_definitions WHERE organization_id = :oid"),
                            {"oid": oid},
                        )
                        conn.execute(
                            text(
                                "DELETE FROM worker_organization_scopes "
                                "WHERE organization_id = :oid"
                            ),
                            {"oid": oid},
                        )
                for wname in (w_a_name, w_b_name):
                    conn.execute(
                        text("DELETE FROM worker_heartbeats WHERE worker_id = :wn"),
                        {"wn": wname},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM worker_principals WHERE worker_id IN "
                            "(SELECT id FROM workers WHERE name = :wn)"
                        ),
                        {"wn": wname},
                    )
                    conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": wname})
                cleanup_orgs = [o for o in (org_a_id, org_b_id) if o is not None]
                for oid in cleanup_orgs:
                        conn.execute(
                            text("DELETE FROM organizations WHERE id = :oid"),
                            {"oid": oid},
                        )
                for rname in (
                    role_aq,
                    role_aq_v2,
                    role_ae,
                    role_bq,
                    role_be,
                    role_reaper,
                    role_unknown,
                ):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rname},
                    ).scalar()
                    if exists:
                        conn.execute(
                            text(
                                f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {rname}"
                            )
                        )
                        conn.execute(text(f"DROP OWNED BY {rname}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rname}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_concurrent_claim_single_owner() -> None:
    """Two DB-authenticated workers racing aegis_claim_next_jobs cannot double-own a job."""
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import Engine, create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session, sessionmaker

    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration.models import ExecutionJob
    from app.orchestration.provision import provision_worker_identity
    from app.orchestration.queue import claim_next_jobs, enqueue_job
    from app.orchestration.schemas import JobSubmitRequest

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w1 = f"worker-race1-{suffix}"
    w2 = f"worker-race2-{suffix}"
    r1_q = f"aegis_race1_q_{suffix}"
    r1_e = f"aegis_race1_e_{suffix}"
    r2_q = f"aegis_race2_q_{suffix}"
    r2_e = f"aegis_race2_e_{suffix}"
    pw = "RacePass!123"
    org_id: uuid.UUID | None = None
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org = Organization(name="Race Org", slug=f"race-org-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            provision_worker_identity(
                db,
                worker_name=w1,
                queue_db_role=r1_q,
                exec_db_role=r1_e,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            provision_worker_identity(
                db,
                worker_name=w2,
                queue_db_role=r2_q,
                exec_db_role=r2_e,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            job, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(uuid.uuid4()), "prompt": "race"},
                ),
                organization_id=org_id,
                validate_resources=False,
            )

        def _make_factory(role: str) -> sessionmaker[Session]:
            u = make_url(POSTGRES_URL).set(username=role, password=pw).render_as_string(
                hide_password=False
            )
            eng = create_engine(u, pool_size=2)
            engines.append(eng)
            return create_session_factory(eng)

        f1 = _make_factory(r1_q)
        f2 = _make_factory(r2_q)

        def _claim(factory: sessionmaker[Session], wname: str) -> list[ExecutionJob]:
            with factory() as db:
                return claim_next_jobs(
                    db,
                    worker_id=wname,
                    limit=1,
                    max_concurrent_jobs_per_org=2,
                    use_db_principal=True,
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut1 = pool.submit(_claim, f1, w1)
            fut2 = pool.submit(_claim, f2, w2)
            res1 = fut1.result()
            res2 = fut2.result()

        total_claimed = len(res1) + len(res2)
        assert total_claimed == 1
        winner = (res1 or res2)[0]
        assert winner.id == job.id
        assert winner.worker_id in {w1, w2}
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM execution_jobs WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM worker_organization_scopes WHERE organization_id = :oid"
                        ),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                for wn in (w1, w2):
                    conn.execute(
                        text(
                            "DELETE FROM worker_principals WHERE worker_id IN "
                            "(SELECT id FROM workers WHERE name = :wn)"
                        ),
                        {"wn": wn},
                    )
                    conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": wn})
                for rn in (r1_q, r1_e, r2_q, r2_e):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_role_hardening_and_concurrent_revocation() -> None:
    """Verify _ensure_pg_role rejects unsafe existing roles and concurrent revocation is safe."""
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import Engine, create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError

    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration.models import ExecutionJob
    from app.orchestration.provision import (
        RoleRevocationError,
        UnsafePostgresRoleError,
        provision_worker_identity,
        revoke_worker_identity,
    )
    from app.orchestration.queue import (
        claim_next_jobs,
        enqueue_job,
        get_job_lease_token,
        renew_lease,
    )
    from app.orchestration.schemas import JobSubmitRequest

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    r_super = f"aegis_bad_sup_{suffix}"
    r_bypass = f"aegis_bad_byp_{suffix}"
    r_create = f"aegis_bad_cre_{suffix}"
    r_member = f"aegis_bad_mem_{suffix}"
    r_safe_q = f"aegis_safe_q_{suffix}"
    r_safe_e = f"aegis_safe_e_{suffix}"
    r_ghost_q = f"aegis_ghost_q_{suffix}"
    r_ghost_e = f"aegis_ghost_e_{suffix}"
    w_safe = f"worker-safe-{suffix}"
    w_ghost = f"worker-ghost-{suffix}"
    pw = "SafeRolePass!123"
    org_id: uuid.UUID | None = None
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org = Organization(name="Role Hardening", slug=f"rh-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            # Pre-create unsafe roles + one safe role
            db.execute(text(f"CREATE ROLE {r_super} LOGIN SUPERUSER PASSWORD '{pw}'"))
            db.execute(text(f"CREATE ROLE {r_bypass} LOGIN BYPASSRLS PASSWORD '{pw}'"))
            db.execute(text(f"CREATE ROLE {r_create} LOGIN CREATEROLE PASSWORD '{pw}'"))
            db.execute(
                text(
                    f"CREATE ROLE {r_member} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
            )
            db.execute(text(f"GRANT aegis_reaper TO {r_member}"))
            db.execute(
                text(
                    f"CREATE ROLE {r_safe_q} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                )
            )
            db.execute(
                text(
                    f"CREATE ROLE {r_safe_e} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                )
            )
            db.commit()

            for unsafe_role in (r_super, r_bypass, r_create, r_member):
                with pytest.raises(UnsafePostgresRoleError):
                    provision_worker_identity(
                        db,
                        worker_name=f"bad-{unsafe_role}",
                        queue_db_role=unsafe_role,
                        exec_db_role=r_safe_e,
                        organization_ids=[org_id],
                        queue_password=pw,
                        exec_password=pw,
                        create_pg_roles=True,
                    )

            # Safe existing roles succeed
            provision_worker_identity(
                db,
                worker_name=w_safe,
                queue_db_role=r_safe_q,
                exec_db_role=r_safe_e,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )

            # Missing PG role during revocation fails closed
            provision_worker_identity(
                db,
                worker_name=w_ghost,
                queue_db_role=r_ghost_q,
                exec_db_role=r_ghost_e,
                organization_ids=[org_id],
                create_pg_roles=False,
            )
            with pytest.raises(RoleRevocationError):
                revoke_worker_identity(db, worker_name=w_ghost, manage_pg_roles=True)

            job, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(uuid.uuid4()), "prompt": "concurrent-revoke"},
                ),
                organization_id=org_id,
                validate_resources=False,
            )

        q_url = make_url(POSTGRES_URL).set(username=r_safe_q, password=pw).render_as_string(
            hide_password=False
        )
        q_eng = create_engine(q_url, pool_size=2)
        engines.append(q_eng)
        q_factory = create_session_factory(q_eng)

        with q_factory() as q_db:
            claimed = claim_next_jobs(
                q_db, worker_id=w_safe, limit=1, lease_duration_seconds=30, use_db_principal=True
            )
            assert len(claimed) == 1
            tok = get_job_lease_token(claimed[0])

        def _try_renew() -> tuple[bool, bool]:
            try:
                with q_factory() as r_db:
                    return renew_lease(
                        r_db,
                        job_id=job.id,
                        worker_id=w_safe,
                        lease_duration_seconds=30,
                        lease_token=tok,
                        use_db_principal=True,
                    )
            except (OperationalError, InterfaceError, ProgrammingError):
                return False, False

        def _do_revoke() -> None:
            with admin_factory() as a_db:
                revoke_worker_identity(a_db, worker_name=w_safe)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_rev = pool.submit(_do_revoke)
            f_ren = pool.submit(_try_renew)
            f_rev.result()
            _ = f_ren.result()

        # After revocation finishes, subsequent renewals must fail and lease_token_hash is NULL
        assert _try_renew() == (False, False)
        with admin_factory() as a_db:
            refreshed = a_db.get(ExecutionJob, job.id)
            assert refreshed is not None and refreshed.lease_token_hash is None
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM execution_jobs WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM worker_organization_scopes WHERE organization_id = :oid"
                        ),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                for wn in (w_safe, w_ghost):
                    conn.execute(
                        text(
                            "DELETE FROM worker_principals WHERE worker_id IN "
                            "(SELECT id FROM workers WHERE name = :wn)"
                        ),
                        {"wn": wn},
                    )
                    conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": wn})
                for rn in (r_super, r_bypass, r_create, r_member, r_safe_q, r_safe_e):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(
                            text(
                                f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {rn}"
                            )
                        )
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_comprehensive_revocation_matrix() -> None:
    """Adversarial PG16 tests A-H for full membership, object-privilege & session revocation."""
    from unittest.mock import patch

    from sqlalchemy import Engine, create_engine, select
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError

    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration.identity_models import Worker, WorkerPrincipal
    from app.orchestration.provision import (
        RoleRevocationError,
        provision_worker_identity,
        revoke_worker_identity,
    )

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_target = f"worker-rev-t-{suffix}"
    w_fail = f"worker-rev-f-{suffix}"
    r_tq = f"aegis_rev_tq_{suffix}"
    r_te = f"aegis_rev_te_{suffix}"
    r_fq = f"aegis_rev_fq_{suffix}"
    r_fe = f"aegis_rev_fe_{suffix}"
    r_extra = f"aegis_rev_extra_{suffix}"
    r_unrel = f"aegis_rev_unrel_{suffix}"
    sch_name = f"sch_rev_{suffix}"
    seq_name = f"seq_rev_{suffix}"
    fn_name = f"fn_rev_{suffix}"
    pw = "RevMatrixPass!123"
    org_id: uuid.UUID | None = None
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org = Organization(name="Rev Matrix", slug=f"rev-m-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            # Create extra group role, unrelated role, custom schema, sequence, and function
            db.execute(text(f"CREATE ROLE {r_extra} NOLOGIN"))
            db.execute(
                text(
                    f"CREATE ROLE {r_unrel} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
            )
            db.execute(text(f"CREATE SCHEMA {sch_name}"))
            db.execute(text(f"CREATE SEQUENCE public.{seq_name}"))
            db.execute(
                text(
                    f"CREATE FUNCTION public.{fn_name}() RETURNS INTEGER "
                    "LANGUAGE SQL AS $$ SELECT 42 $$"
                )
            )
            db.execute(text(f"REVOKE ALL ON FUNCTION public.{fn_name}() FROM PUBLIC"))
            db.commit()

            # Provision target worker and fail-test worker
            provision_worker_identity(
                db,
                worker_name=w_target,
                queue_db_role=r_tq,
                exec_db_role=r_te,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            provision_worker_identity(
                db,
                worker_name=w_fail,
                queue_db_role=r_fq,
                exec_db_role=r_fe,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )

            # Grant unexpected memberships & privileges (Tests A-E) to target worker roles
            db.execute(text(f"GRANT {r_extra}, aegis_reaper TO {r_tq}"))
            db.execute(text(f"GRANT {r_extra} TO {r_te}"))
            db.execute(text(f"GRANT SELECT ON public.execution_jobs, public.users TO {r_tq}"))
            db.execute(text(f"GRANT USAGE, SELECT ON SEQUENCE public.{seq_name} TO {r_tq}"))
            db.execute(text(f"GRANT USAGE, CREATE ON SCHEMA {sch_name} TO {r_te}"))
            db.execute(text(f"GRANT EXECUTE ON FUNCTION public.{fn_name}() TO {r_te}"))

            # Grant parallel privileges to unrelated role (Test H)
            db.execute(text(f"GRANT {r_extra} TO {r_unrel}"))
            db.execute(text(f"GRANT SELECT ON public.organizations TO {r_unrel}"))
            db.execute(text(f"GRANT USAGE, SELECT ON SEQUENCE public.{seq_name} TO {r_unrel}"))
            db.execute(text(f"GRANT USAGE ON SCHEMA {sch_name} TO {r_unrel}"))
            db.execute(text(f"GRANT EXECUTE ON FUNCTION public.{fn_name}() TO {r_unrel}"))
            db.commit()

        # Test F: open authenticated sessions for r_tq and r_te BEFORE revocation
        parsed = make_url(POSTGRES_URL)
        tq_eng = create_engine(
            parsed.set(username=r_tq, password=pw).render_as_string(hide_password=False)
        )
        te_eng = create_engine(
            parsed.set(username=r_te, password=pw).render_as_string(hide_password=False)
        )
        engines.extend([tq_eng, te_eng])
        tq_conn = tq_eng.connect()
        te_conn = te_eng.connect()
        assert tq_conn.execute(text("SELECT 1")).scalar() == 1
        assert te_conn.execute(text(f"SELECT public.{fn_name}()")).scalar() == 42

        # Revoke target worker
        with admin_factory() as db:
            revoke_worker_identity(db, worker_name=w_target)

        # Verify Test F: existing sessions terminated & new logins fail
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            tq_conn.execute(text("SELECT 1"))
        tq_conn.close()
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            te_conn.execute(text("SELECT 1"))
        te_conn.close()

        for rev_role in (r_tq, r_te):
            bad_eng = create_engine(
                parsed.set(username=rev_role, password=pw).render_as_string(hide_password=False)
            )
            try:
                with pytest.raises(OperationalError), bad_eng.connect() as conn:
                    conn.execute(text("SELECT 1"))
            finally:
                bad_eng.dispose()

        with admin_factory() as db:
            # Verify Test A: zero role memberships remain for r_tq and r_te
            for role_chk in (r_tq, r_te):
                mem_cnt = int(
                    db.scalar(
                        text(
                            "SELECT count(*) FROM pg_auth_members m "
                            "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = :rn"
                        ),
                        {"rn": role_chk},
                    )
                    or 0
                )
                assert mem_cnt == 0

            # Verify Test B: unexpected table privileges removed
            assert bool(
                db.scalar(
                    text("SELECT has_table_privilege(:rn, 'public.execution_jobs', 'SELECT')"),
                    {"rn": r_tq},
                )
            ) is False
            assert bool(
                db.scalar(
                    text("SELECT has_table_privilege(:rn, 'public.users', 'SELECT')"),
                    {"rn": r_tq},
                )
            ) is False
            assert bool(
                db.scalar(
                    text("SELECT has_table_privilege(:rn, 'public.organizations', 'SELECT')"),
                    {"rn": r_te},
                )
            ) is False

            # Verify Test C: sequence privileges removed
            assert bool(
                db.scalar(
                    text(
                        "SELECT has_sequence_privilege(:rn, :seq, 'USAGE, SELECT')"
                    ),
                    {"rn": r_tq, "seq": f"public.{seq_name}"},
                )
            ) is False

            # Verify Test D: schema privileges removed
            assert bool(
                db.scalar(
                    text("SELECT has_schema_privilege(:rn, :sch, 'USAGE, CREATE')"),
                    {"rn": r_te, "sch": sch_name},
                )
            ) is False

            # Verify Test E: function EXECUTE removed
            assert bool(
                db.scalar(
                    text("SELECT has_function_privilege(:rn, :fn, 'EXECUTE')"),
                    {"rn": r_te, "fn": f"public.{fn_name}()"},
                )
            ) is False

            # Verify Test H: unrelated role memberships and privileges remain intact
            unrel_can_login = bool(
                db.scalar(
                    text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rn"),
                    {"rn": r_unrel},
                )
            )
            assert unrel_can_login is True
            unrel_mem = int(
                db.scalar(
                    text(
                        "SELECT count(*) FROM pg_auth_members m "
                        "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = :rn"
                    ),
                    {"rn": r_unrel},
                )
                or 0
            )
            assert unrel_mem == 1
            assert bool(
                db.scalar(
                    text("SELECT has_table_privilege(:rn, 'public.organizations', 'SELECT')"),
                    {"rn": r_unrel},
                )
            ) is True
            assert bool(
                db.scalar(
                    text("SELECT has_sequence_privilege(:rn, :seq, 'USAGE')"),
                    {"rn": r_unrel, "seq": f"public.{seq_name}"},
                )
            ) is True
            assert bool(
                db.scalar(
                    text("SELECT has_schema_privilege(:rn, :sch, 'USAGE')"),
                    {"rn": r_unrel, "sch": sch_name},
                )
            ) is True
            assert bool(
                db.scalar(
                    text("SELECT has_function_privilege(:rn, :fn, 'EXECUTE')"),
                    {"rn": r_unrel, "fn": f"public.{fn_name}()"},
                )
            ) is True

            # Verify Test G: Stage A failure during login-block rolls back; worker stays active
            with (
                patch(
                    "app.orchestration.provision._block_pg_role_login",
                    side_effect=RoleRevocationError("simulated Stage A login-block failure"),
                ),
                pytest.raises(RoleRevocationError),
            ):
                revoke_worker_identity(db, worker_name=w_fail)

            w_row = db.scalar(select(Worker).where(Worker.name == w_fail))
            assert w_row is not None and w_row.status == "active"
            p_rows = list(
                db.scalars(
                    select(WorkerPrincipal).where(WorkerPrincipal.worker_id == w_row.id)
                ).all()
            )
            assert all(p.status == "active" for p in p_rows)
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM worker_organization_scopes WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                for wn in (w_target, w_fail):
                    conn.execute(
                        text(
                            "DELETE FROM worker_principals WHERE worker_id IN "
                            "(SELECT id FROM workers WHERE name = :wn)"
                        ),
                        {"wn": wn},
                    )
                    conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": wn})
                conn.execute(text(f"DROP FUNCTION IF EXISTS public.{fn_name}()"))
                conn.execute(text(f"DROP SEQUENCE IF EXISTS public.{seq_name}"))
                conn.execute(text(f"DROP SCHEMA IF EXISTS {sch_name} CASCADE"))
                for rn in (r_tq, r_te, r_fq, r_fe, r_unrel, r_extra):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(
                            text(
                                f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {rn}"
                            )
                        )
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_concurrent_auth_during_revocation() -> None:
    """Adversarial PG16 test: durable NOLOGIN blocks concurrent auth before session termination."""
    import threading
    from unittest.mock import patch

    from sqlalchemy import Engine, create_engine, select
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError

    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration import provision as provision_mod
    from app.orchestration.identity_models import Worker, WorkerPrincipal
    from app.orchestration.models import ExecutionJob
    from app.orchestration.provision import provision_worker_identity, revoke_worker_identity
    from app.orchestration.queue import (
        claim_next_jobs,
        complete_job,
        enqueue_job,
        get_job_lease_token,
        renew_lease,
    )
    from app.orchestration.schemas import JobSubmitRequest

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_name = f"worker-conc-auth-{suffix}"
    r_q = f"aegis_ca_q_{suffix}"
    r_e = f"aegis_ca_e_{suffix}"
    pw = "ConcAuthPass!123"
    org_id: uuid.UUID | None = None
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org = Organization(name="Conc Auth Org", slug=f"conc-auth-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            provision_worker_identity(
                db,
                worker_name=w_name,
                queue_db_role=r_q,
                exec_db_role=r_e,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            job, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(uuid.uuid4()), "prompt": "concurrent-auth"},
                ),
                organization_id=org_id,
                validate_resources=False,
            )

        q_url = make_url(POSTGRES_URL).set(username=r_q, password=pw).render_as_string(
            hide_password=False
        )
        e_url = make_url(POSTGRES_URL).set(username=r_e, password=pw).render_as_string(
            hide_password=False
        )
        q_eng = create_engine(q_url, pool_size=1)
        e_eng = create_engine(e_url, pool_size=1)
        engines.extend([q_eng, e_eng])

        q_conn = q_eng.connect()
        e_conn = e_eng.connect()
        assert q_conn.execute(text("SELECT session_user")).scalar() == r_q
        assert e_conn.execute(text("SELECT session_user")).scalar() == r_e

        q_factory = create_session_factory(q_eng)
        with q_factory() as q_db:
            claimed = claim_next_jobs(
                q_db, worker_id=w_name, limit=1, lease_duration_seconds=30, use_db_principal=True
            )
            assert len(claimed) == 1
            lease_tok = get_job_lease_token(claimed[0])
            assert lease_tok is not None

        stage_a_committed = threading.Event()
        concurrent_auth_checked = threading.Event()
        concurrent_results: dict[str, str] = {}

        def _concurrent_login_attacker() -> None:
            assert stage_a_committed.wait(timeout=10)
            for label, target_url in (("queue", q_url), ("execution", e_url)):
                att_eng = create_engine(target_url, pool_size=1)
                try:
                    with att_eng.connect() as conn:
                        conn.execute(text("SELECT 1"))
                    concurrent_results[label] = "unexpected_success"
                except (OperationalError, InterfaceError, ProgrammingError) as exc:
                    concurrent_results[label] = f"rejected:{type(exc).__name__}"
                finally:
                    att_eng.dispose()
            concurrent_auth_checked.set()

        orig_terminate = provision_mod._terminate_pg_role_sessions

        def _coordinated_terminate(db_sess: object, *, db_role: str, **kwargs: object) -> None:
            if not stage_a_committed.is_set():
                stage_a_committed.set()
                assert concurrent_auth_checked.wait(timeout=10)
            orig_terminate(db_sess, db_role=db_role, **kwargs)  # type: ignore[arg-type]

        attacker_thread = threading.Thread(target=_concurrent_login_attacker, daemon=True)
        attacker_thread.start()

        with (
            patch.object(
                provision_mod, "_terminate_pg_role_sessions", side_effect=_coordinated_terminate
            ),
            admin_factory() as db,
        ):
            revoke_worker_identity(db, worker_name=w_name)

        attacker_thread.join(timeout=10)
        assert not attacker_thread.is_alive()
        assert concurrent_results.get("queue", "").startswith("rejected:")
        assert concurrent_results.get("execution", "").startswith("rejected:")

        # Pre-existing authenticated sessions must have been terminated
        for existing_conn in (q_conn, e_conn):
            with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
                existing_conn.execute(text("SELECT 1"))
            existing_conn.close()

        # Zero authenticated sessions remain and DB/app records report revoked
        with admin_factory() as db:
            active_sessions = int(
                db.scalar(
                    text(
                        "SELECT COUNT(*) FROM pg_stat_activity "
                        "WHERE usename IN (:rq, :re)"
                    ),
                    {"rq": r_q, "re": r_e},
                )
                or 0
            )
            assert active_sessions == 0

            w_row = db.scalar(select(Worker).where(Worker.name == w_name))
            assert w_row is not None and w_row.status == "revoked"
            p_rows = list(
                db.scalars(
                    select(WorkerPrincipal).where(WorkerPrincipal.worker_id == w_row.id)
                ).all()
            )
            assert len(p_rows) == 2 and all(p.status == "revoked" for p in p_rows)

            job_row = db.get(ExecutionJob, job.id)
            assert job_row is not None and job_row.lease_token_hash is None

        # Even if a lease operation were attempted, it fails (DB login blocked + lease cleared)
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            with q_factory() as q_db:
                renew_lease(
                    q_db,
                    job_id=job.id,
                    worker_id=w_name,
                    lease_duration_seconds=30,
                    lease_token=lease_tok,
                    use_db_principal=True,
                )
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            with q_factory() as q_db:
                complete_job(
                    q_db,
                    job_id=job.id,
                    worker_id=w_name,
                    lease_token=lease_tok,
                    use_db_principal=True,
                )
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM execution_jobs WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM worker_organization_scopes WHERE organization_id = :oid"
                        ),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                conn.execute(
                    text(
                        "DELETE FROM worker_principals WHERE worker_id IN "
                        "(SELECT id FROM workers WHERE name = :wn)"
                    ),
                    {"wn": w_name},
                )
                conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": w_name})
                for rn in (r_q, r_e):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_default_privileges_revocation() -> None:
    """Verify pg_default_acl cleanup for schema-specific and global default privileges."""
    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration.provision import provision_worker_identity, revoke_worker_identity

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_name = f"worker-dacl-{suffix}"
    r_q = f"aegis_dacl_q_{suffix}"
    r_e = f"aegis_dacl_e_{suffix}"
    r_unrel = f"aegis_dacl_unrel_{suffix}"
    sch_name = f"sch_dacl_{suffix}"
    pw = "DefaultAclPass!123"
    org_id: uuid.UUID | None = None

    try:
        with admin_factory() as db:
            org = Organization(name="Default ACL Org", slug=f"dacl-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            db.execute(
                text(
                    f"CREATE ROLE {r_unrel} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
            )
            db.execute(text(f"CREATE SCHEMA {sch_name}"))
            db.commit()

            provision_worker_identity(
                db,
                worker_name=w_name,
                queue_db_role=r_q,
                exec_db_role=r_e,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )

            # Grant schema-specific default privileges (tables, sequences, functions) + global
            db.execute(
                text(
                    f"ALTER DEFAULT PRIVILEGES IN SCHEMA {sch_name} "
                    f"GRANT SELECT ON TABLES TO {r_e}, {r_unrel}"
                )
            )
            db.execute(
                text(
                    f"ALTER DEFAULT PRIVILEGES IN SCHEMA {sch_name} "
                    f"GRANT USAGE ON SEQUENCES TO {r_e}, {r_unrel}"
                )
            )
            db.execute(
                text(
                    f"ALTER DEFAULT PRIVILEGES IN SCHEMA {sch_name} "
                    f"GRANT EXECUTE ON FUNCTIONS TO {r_e}, {r_unrel}"
                )
            )
            db.execute(
                text(f"ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {r_q}, {r_unrel}")
            )
            db.commit()

            def _count_default_acls(role_name: str) -> int:
                return int(
                    db.scalar(
                        text(
                            "SELECT COUNT(*) FROM pg_default_acl d "
                            "CROSS JOIN LATERAL aclexplode(d.defaclacl) acl "
                            "JOIN pg_roles g ON g.oid = acl.grantee "
                            "WHERE g.rolname = :rn"
                        ),
                        {"rn": role_name},
                    )
                    or 0
                )

            assert _count_default_acls(r_e) >= 3
            assert _count_default_acls(r_q) >= 1
            unrel_before = _count_default_acls(r_unrel)
            assert unrel_before >= 4

            revoke_worker_identity(db, worker_name=w_name)

            # Target worker roles must no longer appear in pg_default_acl
            assert _count_default_acls(r_e) == 0
            assert _count_default_acls(r_q) == 0
            # Unrelated role's default privileges must be preserved
            assert _count_default_acls(r_unrel) == unrel_before

            # Newly created objects after revocation must not grant access to r_e, but do to r_unrel
            db.execute(text(f"CREATE TABLE {sch_name}.post_tbl (id INT)"))
            db.execute(text(f"CREATE SEQUENCE {sch_name}.post_seq"))
            db.execute(
                text(
                    f"CREATE FUNCTION {sch_name}.post_fn() RETURNS INT "
                    "LANGUAGE SQL AS $$ SELECT 1 $$"
                )
            )
            db.execute(text(f"REVOKE ALL ON FUNCTION {sch_name}.post_fn() FROM PUBLIC"))
            db.commit()

            assert bool(
                db.scalar(
                    text("SELECT has_table_privilege(:rn, :obj, 'SELECT')"),
                    {"rn": r_e, "obj": f"{sch_name}.post_tbl"},
                )
            ) is False
            assert bool(
                db.scalar(
                    text("SELECT has_sequence_privilege(:rn, :obj, 'USAGE')"),
                    {"rn": r_e, "obj": f"{sch_name}.post_seq"},
                )
            ) is False
            assert bool(
                db.scalar(
                    text("SELECT has_function_privilege(:rn, :obj, 'EXECUTE')"),
                    {"rn": r_e, "obj": f"{sch_name}.post_fn()"},
                )
            ) is False
            assert bool(
                db.scalar(
                    text("SELECT has_table_privilege(:rn, :obj, 'SELECT')"),
                    {"rn": r_unrel, "obj": f"{sch_name}.post_tbl"},
                )
            ) is True
    finally:
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM worker_organization_scopes WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                conn.execute(
                    text(
                        "DELETE FROM worker_principals WHERE worker_id IN "
                        "(SELECT id FROM workers WHERE name = :wn)"
                    ),
                    {"wn": w_name},
                )
                conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": w_name})
                conn.execute(text(f"DROP SCHEMA IF EXISTS {sch_name} CASCADE"))
                for rn in (r_q, r_e, r_unrel):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(
                            text(f"ALTER DEFAULT PRIVILEGES REVOKE ALL ON TABLES FROM {rn}")
                        )
                        conn.execute(
                            text(f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {rn}")
                        )
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_staged_partial_failure_and_retry() -> None:
    """Real PG16 partial failure after Stage A/B + real REVOKE keeps fail-closed state & retries."""
    from unittest.mock import patch

    from sqlalchemy import Engine, create_engine, select
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError

    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration import provision as provision_mod
    from app.orchestration.identity_models import Worker, WorkerPrincipal
    from app.orchestration.provision import (
        RoleRevocationError,
        provision_worker_identity,
        revoke_worker_identity,
    )

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_name = f"worker-pfail-{suffix}"
    r_q = f"aegis_pf_q_{suffix}"
    r_e = f"aegis_pf_e_{suffix}"
    r_extra = f"aegis_pf_extra_{suffix}"
    pw = "PartialFailPass!123"
    org_id: uuid.UUID | None = None
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org = Organization(name="Partial Fail Org", slug=f"pfail-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            db.execute(text(f"CREATE ROLE {r_extra} NOLOGIN"))
            db.commit()

            provision_worker_identity(
                db,
                worker_name=w_name,
                queue_db_role=r_q,
                exec_db_role=r_e,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            db.execute(text(f"GRANT {r_extra} TO {r_q}"))
            db.commit()

        q_url = make_url(POSTGRES_URL).set(username=r_q, password=pw).render_as_string(
            hide_password=False
        )
        q_eng = create_engine(q_url, pool_size=1)
        engines.append(q_eng)
        q_conn = q_eng.connect()
        assert q_conn.execute(text("SELECT session_user")).scalar() == r_q

        # Allow Stage A, Stage B, and first role's Stage C _finalize_pg_role_cleanup to execute,
        # then inject failure on the second role inside Stage C!
        orig_finalize_cleanup = provision_mod._finalize_pg_role_cleanup
        calls = {"count": 0}

        def _fail_on_second_role(db_sess: object, *, db_role: str) -> None:
            calls["count"] += 1
            orig_finalize_cleanup(db_sess, db_role=db_role)  # type: ignore[arg-type]
            if calls["count"] == 2:
                raise RoleRevocationError("injected Stage C failure after real REVOKE")

        with (
            patch.object(
                provision_mod, "_finalize_pg_role_cleanup", side_effect=_fail_on_second_role
            ),
            admin_factory() as db,
            pytest.raises(RoleRevocationError, match="injected Stage C failure"),
        ):
            revoke_worker_identity(db, worker_name=w_name)

        # Verify partial-failure state:
        # 1. Stage C Tx 2 rolled back (r_extra membership on r_q was rolled back with Tx 2)
        # 2. Stage A NOLOGIN + app status='revoked' remained durably committed
        # 3. Stage B terminated existing q_conn session
        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            q_conn.execute(text("SELECT 1"))
        q_conn.close()

        with admin_factory() as db:
            for rn in (r_q, r_e):
                assert bool(
                    db.scalar(
                        text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    )
                ) is False
            w_row = db.scalar(select(Worker).where(Worker.name == w_name))
            assert w_row is not None and w_row.status == "revoked"
            p_rows = list(
                db.scalars(
                    select(WorkerPrincipal).where(WorkerPrincipal.worker_id == w_row.id)
                ).all()
            )
            assert all(p.status == "revoked" for p in p_rows)

            # Retry completes Stage C cleanly
            revoke_worker_identity(db, worker_name=w_name)
            rem_mems = int(
                db.scalar(
                    text(
                        "SELECT COUNT(*) FROM pg_auth_members m "
                        "JOIN pg_roles u ON u.oid = m.member "
                        "WHERE u.rolname IN (:rq, :re)"
                    ),
                    {"rq": r_q, "re": r_e},
                )
                or 0
            )
            assert rem_mems == 0
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM worker_organization_scopes WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                conn.execute(
                    text(
                        "DELETE FROM worker_principals WHERE worker_id IN "
                        "(SELECT id FROM workers WHERE name = :wn)"
                    ),
                    {"wn": w_name},
                )
                conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": w_name})
                for rn in (r_q, r_e, r_extra):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_rotation_failure_and_recovery() -> None:
    """Adversarial PG16 tests for rotation failures across all stages & recovery cleanup."""
    from unittest.mock import patch

    from sqlalchemy import Engine, create_engine, select
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ProgrammingError

    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration import provision as provision_mod
    from app.orchestration.identity_models import WorkerPrincipal
    from app.orchestration.provision import (
        RoleRevocationError,
        UnsafePostgresRoleError,
        cleanup_revoked_pg_role,
        provision_worker_identity,
        rotate_worker_principal,
    )
    from app.orchestration.queue import claim_next_jobs, enqueue_job
    from app.orchestration.schemas import JobSubmitRequest

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_name = f"worker-rot-{suffix}"
    r_q1 = f"aegis_rot_q1_{suffix}"
    r_e1 = f"aegis_rot_e1_{suffix}"
    r_unsafe = f"aegis_rot_unsafe_{suffix}"
    r_q2 = f"aegis_rot_q2_{suffix}"
    r_q3 = f"aegis_rot_q3_{suffix}"
    pw = "RotateHardPass!123"
    org_id: uuid.UUID | None = None
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org = Organization(name="Rotate Org", slug=f"rot-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            db.execute(
                text(
                    f"CREATE ROLE {r_unsafe} LOGIN PASSWORD '{pw}' SUPERUSER"
                )
            )
            db.commit()

            worker = provision_worker_identity(
                db,
                worker_name=w_name,
                queue_db_role=r_q1,
                exec_db_role=r_e1,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            worker_id = worker.id
            enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(uuid.uuid4()), "prompt": "rot-check"},
                ),
                organization_id=org_id,
                validate_resources=False,
            )

            # 1. Failure during replacement role provisioning (unsafe role) -> rolls back cleanly
            with pytest.raises(UnsafePostgresRoleError):
                rotate_worker_principal(
                    db,
                    worker_name=w_name,
                    role_kind="queue",
                    new_db_role=r_unsafe,
                    new_password=pw,
                    create_pg_role=True,
                )
            assert bool(
                db.scalar(
                    text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rn"),
                    {"rn": r_q1},
                )
            ) is True
            active_q = list(
                db.scalars(
                    select(WorkerPrincipal).where(
                        WorkerPrincipal.worker_id == worker_id,
                        WorkerPrincipal.role_kind == "queue",
                        WorkerPrincipal.status == "active",
                    )
                ).all()
            )
            assert [p.db_role for p in active_q] == [r_q1]

            # 2. Failure during old-role login blocking -> Tx 1 rolls back cleanly
            with (
                patch.object(
                    provision_mod,
                    "_block_pg_role_login",
                    side_effect=RoleRevocationError("block fail"),
                ),
                pytest.raises(RoleRevocationError),
            ):
                rotate_worker_principal(
                    db,
                    worker_name=w_name,
                    role_kind="queue",
                    new_db_role=r_q2,
                    new_password=pw,
                    create_pg_role=True,
                )
            assert (
                db.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :rn"), {"rn": r_q2}) is None
            )
            active_q = list(
                db.scalars(
                    select(WorkerPrincipal).where(
                        WorkerPrincipal.worker_id == worker_id,
                        WorkerPrincipal.role_kind == "queue",
                        WorkerPrincipal.status == "active",
                    )
                ).all()
            )
            assert [p.db_role for p in active_q] == [r_q1]

            # 3. Failure during new-principal activation (commit failure) -> Tx 1 rolls back cleanly
            with (
                patch.object(db, "commit", side_effect=RuntimeError("commit fail")),
                pytest.raises(RuntimeError, match="commit fail"),
            ):
                rotate_worker_principal(
                    db,
                    worker_name=w_name,
                    role_kind="queue",
                    new_db_role=r_q2,
                    new_password=pw,
                    create_pg_role=True,
                )
            assert (
                db.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :rn"), {"rn": r_q2}) is None
            )
            assert bool(
                db.scalar(
                    text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rn"),
                    {"rn": r_q1},
                )
            ) is True

        # 4. Failure during old-session termination (after Tx 1 commits)
        q1_url = make_url(POSTGRES_URL).set(username=r_q1, password=pw).render_as_string(
            hide_password=False
        )
        q1_eng = create_engine(q1_url, pool_size=1)
        engines.append(q1_eng)
        q1_factory = create_session_factory(q1_eng)
        # Establish an authenticated session BEFORE rotation begins
        with q1_factory() as pre_db:
            assert pre_db.scalar(text("SELECT session_user")) == r_q1
            with (
                patch.object(
                    provision_mod,
                    "_terminate_pg_role_sessions",
                    side_effect=RoleRevocationError("term fail"),
                ),
                admin_factory() as db,
                pytest.raises(RoleRevocationError, match="term fail"),
            ):
                rotate_worker_principal(
                    db,
                    worker_name=w_name,
                    role_kind="queue",
                    new_db_role=r_q2,
                    new_password=pw,
                    create_pg_role=True,
                )

            # Old role is NOLOGIN & revoked in worker_principals; stale q1 session cannot claim!
            with pytest.raises(ProgrammingError):
                claim_next_jobs(
                    pre_db, worker_id=w_name, limit=1, use_db_principal=True
                )
        q1_eng.dispose()

        with admin_factory() as db:
            assert bool(
                db.scalar(
                    text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rn"),
                    {"rn": r_q1},
                )
            ) is False
            active_q = list(
                db.scalars(
                    select(WorkerPrincipal).where(
                        WorkerPrincipal.worker_id == worker_id,
                        WorkerPrincipal.role_kind == "queue",
                        WorkerPrincipal.status == "active",
                    )
                ).all()
            )
            assert [p.db_role for p in active_q] == [r_q2]
            # Recover old role cleanup
            cleanup_revoked_pg_role(db, db_role=r_q1)

        # 5. Failure during Stage C privilege cleanup -> recover via cleanup_revoked_pg_role
        with (
            patch.object(
                provision_mod,
                "_finalize_pg_role_cleanup",
                side_effect=RoleRevocationError("priv cleanup fail"),
            ),
            admin_factory() as db,
            pytest.raises(RoleRevocationError, match="priv cleanup fail"),
        ):
            rotate_worker_principal(
                db,
                worker_name=w_name,
                role_kind="queue",
                new_db_role=r_q3,
                new_password=pw,
                create_pg_role=True,
            )

        with admin_factory() as db:
            cleanup_revoked_pg_role(db, db_role=r_q2)
            rem_mems = int(
                db.scalar(
                    text(
                        "SELECT COUNT(*) FROM pg_auth_members m "
                        "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = :rn"
                    ),
                    {"rn": r_q2},
                )
                or 0
            )
            assert rem_mems == 0

        # Newest active principal r_q3 works end-to-end
        q3_url = make_url(POSTGRES_URL).set(username=r_q3, password=pw).render_as_string(
            hide_password=False
        )
        q3_eng = create_engine(q3_url, pool_size=1)
        engines.append(q3_eng)
        q3_factory = create_session_factory(q3_eng)
        with q3_factory() as q3_db:
            claimed = claim_next_jobs(q3_db, worker_id=w_name, limit=1, use_db_principal=True)
            assert len(claimed) == 1
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM execution_jobs WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM worker_organization_scopes WHERE organization_id = :oid"
                        ),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                conn.execute(
                    text(
                        "DELETE FROM worker_principals WHERE worker_id IN "
                        "(SELECT id FROM workers WHERE name = :wn)"
                    ),
                    {"wn": w_name},
                )
                conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": w_name})
                for rn in (r_q1, r_e1, r_unsafe, r_q2, r_q3):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_existing_exec_session_blocked_at_stage_a() -> None:
    """Adversarial PG16 test: existing execution/queue sessions are blocked immediately at Stage A.

    Also verifies open-transaction subsequent statements (D), failure immediately after Stage A
    commit (E), concurrent new login rejection (C), and unrelated worker/tenant safety (G).
    """
    import threading
    from unittest.mock import patch

    from sqlalchemy import Engine, create_engine, select
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import InterfaceError, InternalError, OperationalError, ProgrammingError

    from app.db.session import create_session_factory
    from app.models.agent import AgentDefinition
    from app.models.identity import Organization
    from app.orchestration import provision as provision_mod
    from app.orchestration.identity_models import Worker, WorkerPrincipal
    from app.orchestration.models import ExecutionJob
    from app.orchestration.provision import (
        RoleRevocationError,
        provision_worker_identity,
        revoke_worker_identity,
    )
    from app.orchestration.queue import (
        claim_next_jobs,
        enqueue_job,
        get_job_lease_token,
        renew_lease,
        upsert_worker_heartbeat,
    )
    from app.orchestration.schemas import JobSubmitRequest

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_target = f"worker-exec-t-{suffix}"
    w_unrel = f"worker-exec-u-{suffix}"
    r_tq = f"aegis_et_q_{suffix}"
    r_te = f"aegis_et_e_{suffix}"
    r_uq = f"aegis_eu_q_{suffix}"
    r_ue = f"aegis_eu_e_{suffix}"
    pw = "ExecRevPass!123"
    org_t_id: uuid.UUID | None = None
    org_u_id: uuid.UUID | None = None
    agent_t_id = uuid.uuid4()
    agent_u_id = uuid.uuid4()
    inserted_agent_id = uuid.uuid4()
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org_t = Organization(name="Target Org", slug=f"et-{suffix}", status="active")
            org_u = Organization(name="Unrel Org", slug=f"eu-{suffix}", status="active")
            db.add_all([org_t, org_u])
            db.commit()
            db.refresh(org_t)
            db.refresh(org_u)
            org_t_id = org_t.id
            org_u_id = org_u.id

            db.add_all(
                [
                    AgentDefinition(
                        id=agent_t_id,
                        organization_id=org_t_id,
                        name=f"agent-t-{suffix}",
                        description="target",
                        model_provider="test",
                        model_name="deterministic-test",
                        system_prompt="hi",
                        configuration={},
                    ),
                    AgentDefinition(
                        id=agent_u_id,
                        organization_id=org_u_id,
                        name=f"agent-u-{suffix}",
                        description="unrel",
                        model_provider="test",
                        model_name="deterministic-test",
                        system_prompt="hi",
                        configuration={},
                    ),
                ]
            )
            db.commit()

            provision_worker_identity(
                db,
                worker_name=w_target,
                queue_db_role=r_tq,
                exec_db_role=r_te,
                organization_ids=[org_t_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            provision_worker_identity(
                db,
                worker_name=w_unrel,
                queue_db_role=r_uq,
                exec_db_role=r_ue,
                organization_ids=[org_u_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )
            job_t, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="agent_execution",
                    payload={"agent_id": str(agent_t_id), "prompt": "exec-stage-a"},
                ),
                organization_id=org_t_id,
                validate_resources=False,
            )

        def _make_eng(role_name: str) -> Engine:
            u = make_url(POSTGRES_URL).set(username=role_name, password=pw).render_as_string(
                hide_password=False
            )
            eng = create_engine(u, pool_size=1)
            engines.append(eng)
            return eng

        tq_eng = _make_eng(r_tq)
        te_eng = _make_eng(r_te)
        te_tx_eng = _make_eng(r_te)
        uq_eng = _make_eng(r_uq)
        ue_eng = _make_eng(r_ue)

        # Authenticate all connections BEFORE revocation begins
        tq_factory = create_session_factory(tq_eng)
        with tq_factory() as tq_claim_db:
            claimed = claim_next_jobs(
                tq_claim_db,
                worker_id=w_target,
                limit=1,
                lease_duration_seconds=30,
                use_db_principal=True,
            )
            assert len(claimed) == 1
            lease_tok = get_job_lease_token(claimed[0])
            assert lease_tok is not None

        tq_conn = tq_eng.connect()
        te_conn = te_eng.connect()
        te_tx_conn = te_tx_eng.connect()
        ue_conn = ue_eng.connect()
        uq_factory = create_session_factory(uq_eng)

        # Verify legitimate execution permissions BEFORE revocation (SELECT, INSERT, UPDATE)
        te_conn.execute(
            text("SELECT set_config('app.current_organization_id', :oid, false)"),
            {"oid": str(org_t_id)},
        )
        ue_conn.execute(
            text("SELECT set_config('app.current_organization_id', :oid, false)"),
            {"oid": str(org_u_id)},
        )
        assert (
            te_conn.execute(
                text("SELECT name FROM agent_definitions WHERE id = :aid"), {"aid": agent_t_id}
            ).scalar()
            == f"agent-t-{suffix}"
        )
        te_conn.execute(
            text(
                "INSERT INTO agent_definitions "
                "(id, organization_id, name, description, model_provider, model_name, "
                "system_prompt, configuration, created_at, updated_at) "
                "VALUES (:id, :oid, :name, 'd', 'test', 'deterministic-test', 'p', '{}', "
                "now(), now())"
            ),
            {"id": inserted_agent_id, "oid": org_t_id, "name": f"ins-{suffix}"},
        )
        te_conn.execute(
            text("UPDATE agent_definitions SET description = 'before-rev' WHERE id = :aid"),
            {"aid": inserted_agent_id},
        )
        te_conn.commit()

        # Open an explicit transaction on te_tx_conn BEFORE revocation starts (Scenario D)
        te_tx_conn.begin()
        te_tx_conn.execute(
            text("SELECT set_config('app.current_organization_id', :oid, true)"),
            {"oid": str(org_t_id)},
        )
        assert (
            te_tx_conn.execute(
                text("SELECT name FROM agent_definitions WHERE id = :aid"), {"aid": agent_t_id}
            ).scalar()
            == f"agent-t-{suffix}"
        )

        # Coordinate deterministic pause right after Stage A commits and BEFORE Stage B terminates
        stage_a_committed = threading.Event()
        pause_verified = threading.Event()
        mid_revoke_checks: dict[str, object] = {}

        orig_terminate = provision_mod._terminate_pg_role_sessions

        def _pause_before_stage_b(db_sess: object, *, db_role: str, **kwargs: object) -> None:
            if not stage_a_committed.is_set():
                stage_a_committed.set()
                assert pause_verified.wait(timeout=10)
            orig_terminate(db_sess, db_role=db_role, **kwargs)  # type: ignore[arg-type]

        def _revoke_thread() -> None:
            with (
                patch.object(
                    provision_mod, "_terminate_pg_role_sessions", side_effect=_pause_before_stage_b
                ),
                admin_factory() as r_db,
            ):
                revoke_worker_identity(r_db, worker_name=w_target)

        t_rev = threading.Thread(target=_revoke_thread, daemon=True)
        t_rev.start()
        assert stage_a_committed.wait(timeout=10)

        try:
            # Scenario A: Existing authenticated execution session blocked BEFORE Stage B
            for op_name, sql_str, params in (
                (
                    "exec_select",
                    "SELECT name FROM agent_definitions WHERE id = :aid",
                    {"aid": agent_t_id},
                ),
                (
                    "exec_insert",
                    "INSERT INTO agent_definitions "
                    "(id, organization_id, name, description, model_provider, model_name, "
                    "system_prompt, configuration, created_at, updated_at) "
                    "VALUES (:id, :oid, :name, 'd', 'test', 'm', 'p', '{}', now(), now())",
                    {"id": uuid.uuid4(), "oid": org_t_id, "name": f"blocked-{suffix}"},
                ),
                (
                    "exec_update",
                    "UPDATE agent_definitions SET description = 'hacked' WHERE id = :aid",
                    {"aid": agent_t_id},
                ),
            ):
                try:
                    te_conn.execute(text(sql_str), params)
                    mid_revoke_checks[op_name] = "unexpected_success"
                except ProgrammingError as exc:
                    mid_revoke_checks[op_name] = f"blocked:{type(exc).__name__}"
                    te_conn.rollback()

            # Scenario D: Already-open transaction on te_tx_conn blocked on next statement
            try:
                te_tx_conn.execute(
                    text("UPDATE agent_definitions SET description = 'tx-hack' WHERE id = :aid"),
                    {"aid": agent_t_id},
                )
                mid_revoke_checks["open_tx_next_stmt"] = "unexpected_success"
            except ProgrammingError as exc:
                mid_revoke_checks["open_tx_next_stmt"] = f"blocked:{type(exc).__name__}"
                te_tx_conn.rollback()

            # Scenario B: Existing authenticated queue session blocked BEFORE Stage B
            try:
                tq_conn.execute(
                    text("SELECT * FROM public.aegis_renew_lease(:jid, 30, :tok)"),
                    {"jid": job_t.id, "tok": lease_tok},
                )
                mid_revoke_checks["queue_renew"] = "unexpected_success"
            except ProgrammingError as exc:
                mid_revoke_checks["queue_renew"] = f"blocked:{type(exc).__name__}"
                tq_conn.rollback()

            # Scenario C: New connection attempts rejected for both queue and execution roles
            for label, role_name in (("new_queue", r_tq), ("new_exec", r_te)):
                u = make_url(POSTGRES_URL).set(username=role_name, password=pw).render_as_string(
                    hide_password=False
                )
                att_eng = create_engine(u, pool_size=1)
                try:
                    with att_eng.connect() as conn:
                        conn.execute(text("SELECT 1"))
                    mid_revoke_checks[label] = "unexpected_success"
                except OperationalError as exc:
                    mid_revoke_checks[label] = f"rejected:{type(exc).__name__}"
                finally:
                    att_eng.dispose()

            # Scenario G: Unrelated worker & tenant remain fully operational
            assert (
                ue_conn.execute(
                    text("SELECT name FROM agent_definitions WHERE id = :aid"), {"aid": agent_u_id}
                ).scalar()
                == f"agent-u-{suffix}"
            )
            with uq_factory() as uq_db:
                upsert_worker_heartbeat(
                    uq_db,
                    worker_id=w_unrel,
                    active_jobs=0,
                    max_concurrent_jobs=1,
                    status="running",
                    use_db_principal=True,
                )
        finally:
            pause_verified.set()
            t_rev.join(timeout=15)

        t_rev.join(timeout=15)
        assert not t_rev.is_alive()

        for key in (
            "exec_select",
            "exec_insert",
            "exec_update",
            "open_tx_next_stmt",
            "queue_renew",
        ):
            assert str(mid_revoke_checks.get(key, "")).startswith("blocked:"), mid_revoke_checks
        assert str(mid_revoke_checks.get("new_queue", "")).startswith("rejected:")
        assert str(mid_revoke_checks.get("new_exec", "")).startswith("rejected:")

        # After Stage B completes, existing sessions are terminated and 0 sessions remain
        for dead_conn in (te_conn, te_tx_conn, tq_conn):
            with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
                dead_conn.execute(text("SELECT 1"))
            dead_conn.close()

        # Scenario E: Failure immediately after Stage A commits -> fail-closed & recoverable
        with admin_factory() as db:
            w_row = db.scalar(select(Worker).where(Worker.name == w_target))
            assert w_row is not None and w_row.status == "revoked"
            p_rows = list(
                db.scalars(
                    select(WorkerPrincipal).where(WorkerPrincipal.worker_id == w_row.id)
                ).all()
            )
            assert all(p.status == "revoked" for p in p_rows)
            job_row = db.get(ExecutionJob, job_t.id)
            assert job_row is not None and job_row.lease_token_hash is None
            assert (
                renew_lease(
                    db,
                    job_id=job_t.id,
                    worker_id=w_target,
                    lease_duration_seconds=30,
                    lease_token=lease_tok,
                )
                == (False, False)
            )

        with (
            patch.object(
                provision_mod,
                "_verify_pg_role_login_blocked",
                side_effect=RoleRevocationError("post-stage-a failure"),
            ),
            admin_factory() as db,
            pytest.raises(RoleRevocationError, match="post-stage-a failure"),
        ):
            revoke_worker_identity(db, worker_name=w_target)

        # Retry completes cleanly and unrelated worker is still active
        with admin_factory() as db:
            revoke_worker_identity(db, worker_name=w_target)
            u_row = db.scalar(select(Worker).where(Worker.name == w_unrel))
            assert u_row is not None and u_row.status == "active"
            assert bool(
                db.scalar(
                    text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rn"),
                    {"rn": r_ue},
                )
            ) is True
        ue_conn.close()
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                for oid in (org_t_id, org_u_id):
                    if oid is not None:
                        conn.execute(
                            text("DELETE FROM execution_jobs WHERE organization_id = :oid"),
                            {"oid": oid},
                        )
                        conn.execute(
                            text("DELETE FROM agent_definitions WHERE organization_id = :oid"),
                            {"oid": oid},
                        )
                        conn.execute(
                            text(
                                "DELETE FROM worker_organization_scopes "
                                "WHERE organization_id = :oid"
                            ),
                            {"oid": oid},
                        )
                        conn.execute(
                            text("DELETE FROM organizations WHERE id = :oid"), {"oid": oid}
                        )
                for wn in (w_target, w_unrel):
                    conn.execute(
                        text(
                            "DELETE FROM worker_principals WHERE worker_id IN "
                            "(SELECT id FROM workers WHERE name = :wn)"
                        ),
                        {"wn": wn},
                    )
                    conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": wn})
                for rn in (r_tq, r_te, r_uq, r_ue):
                    for attempt in range(3):
                        try:
                            with admin_engine.begin() as role_conn:
                                exists = role_conn.execute(
                                    text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                                    {"rn": rn},
                                ).scalar()
                                if exists:
                                    role_conn.execute(text(f"DROP OWNED BY {rn}"))
                                    role_conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
                            break
                        except InternalError:
                            if attempt == 2:
                                raise
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_exec_rotation_existing_session_blocked() -> None:
    """Adversarial PG16 test: old execution session is blocked at Tx 1 during rotation."""
    import threading
    from unittest.mock import patch

    from sqlalchemy import Engine, create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError

    from app.db.session import create_session_factory
    from app.models.agent import AgentDefinition
    from app.models.identity import Organization
    from app.orchestration import provision as provision_mod
    from app.orchestration.provision import provision_worker_identity, rotate_worker_principal

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_name = f"worker-erot-{suffix}"
    r_q = f"aegis_er_q_{suffix}"
    r_e1 = f"aegis_er_e1_{suffix}"
    r_e2 = f"aegis_er_e2_{suffix}"
    pw = "ExecRotPass!123"
    org_id: uuid.UUID | None = None
    agent_id = uuid.uuid4()
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            org = Organization(name="Exec Rot Org", slug=f"erot-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            db.add(
                AgentDefinition(
                    id=agent_id,
                    organization_id=org_id,
                    name=f"agent-erot-{suffix}",
                    description="rot",
                    model_provider="test",
                    model_name="deterministic-test",
                    system_prompt="hi",
                    configuration={},
                )
            )
            db.commit()

            provision_worker_identity(
                db,
                worker_name=w_name,
                queue_db_role=r_q,
                exec_db_role=r_e1,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )

        e1_url = make_url(POSTGRES_URL).set(username=r_e1, password=pw).render_as_string(
            hide_password=False
        )
        e1_eng = create_engine(e1_url, pool_size=1)
        engines.append(e1_eng)
        e1_conn = e1_eng.connect()
        e1_conn.execute(
            text("SELECT set_config('app.current_organization_id', :oid, false)"),
            {"oid": str(org_id)},
        )
        assert (
            e1_conn.execute(
                text("SELECT name FROM agent_definitions WHERE id = :aid"), {"aid": agent_id}
            ).scalar()
            == f"agent-erot-{suffix}"
        )

        tx1_committed = threading.Event()
        mid_checked = threading.Event()
        mid_results: dict[str, str] = {}
        orig_terminate = provision_mod._terminate_pg_role_sessions

        def _pause_before_term(db_sess: object, *, db_role: str, **kwargs: object) -> None:
            if not tx1_committed.is_set():
                tx1_committed.set()
                assert mid_checked.wait(timeout=10)
            orig_terminate(db_sess, db_role=db_role, **kwargs)  # type: ignore[arg-type]

        def _do_rotate() -> None:
            with (
                patch.object(
                    provision_mod, "_terminate_pg_role_sessions", side_effect=_pause_before_term
                ),
                admin_factory() as db,
            ):
                rotate_worker_principal(
                    db,
                    worker_name=w_name,
                    role_kind="execution",
                    new_db_role=r_e2,
                    new_password=pw,
                    create_pg_role=True,
                )

        t_rot = threading.Thread(target=_do_rotate, daemon=True)
        t_rot.start()
        assert tx1_committed.wait(timeout=10)

        try:
            for op_name, sql_str in (
                ("select", "SELECT name FROM agent_definitions WHERE id = :aid"),
                ("update", "UPDATE agent_definitions SET description = 'stale' WHERE id = :aid"),
            ):
                try:
                    e1_conn.execute(text(sql_str), {"aid": agent_id})
                    mid_results[op_name] = "unexpected_success"
                except ProgrammingError as exc:
                    mid_results[op_name] = f"blocked:{type(exc).__name__}"
                    e1_conn.rollback()

            att_eng = create_engine(e1_url, pool_size=1)
            try:
                with att_eng.connect() as conn:
                    conn.execute(text("SELECT 1"))
                mid_results["new_auth"] = "unexpected_success"
            except OperationalError as exc:
                mid_results["new_auth"] = f"rejected:{type(exc).__name__}"
            finally:
                att_eng.dispose()
        finally:
            mid_checked.set()

        t_rot.join(timeout=15)
        assert not t_rot.is_alive()
        assert mid_results.get("select", "").startswith("blocked:")
        assert mid_results.get("update", "").startswith("blocked:")
        assert mid_results.get("new_auth", "").startswith("rejected:")

        with pytest.raises((OperationalError, InterfaceError, ProgrammingError)):
            e1_conn.execute(text("SELECT 1"))
        e1_conn.close()

        # New execution role r_e2 works end-to-end
        e2_url = make_url(POSTGRES_URL).set(username=r_e2, password=pw).render_as_string(
            hide_password=False
        )
        e2_eng = create_engine(e2_url, pool_size=1)
        engines.append(e2_eng)
        with e2_eng.connect() as e2_conn:
            e2_conn.execute(
                text("SELECT set_config('app.current_organization_id', :oid, true)"),
                {"oid": str(org_id)},
            )
            assert (
                e2_conn.execute(
                    text("SELECT name FROM agent_definitions WHERE id = :aid"), {"aid": agent_id}
                ).scalar()
                == f"agent-erot-{suffix}"
            )
    finally:
        for eng in engines:
            eng.dispose()
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM agent_definitions WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM worker_organization_scopes WHERE organization_id = :oid"
                        ),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                conn.execute(
                    text(
                        "DELETE FROM worker_principals WHERE worker_id IN "
                        "(SELECT id FROM workers WHERE name = :wn)"
                    ),
                    {"wn": w_name},
                )
                conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": w_name})
                for rn in (r_q, r_e1, r_e2):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2a_ownership_and_effective_privilege_audit() -> None:
    """Adversarial PG16 audit: object ownership, PUBLIC/nested inheritance, and reactivation."""
    from app.db.session import create_session_factory
    from app.models.identity import Organization
    from app.orchestration.provision import (
        EffectivePrivilegeError,
        RevokedIdentityReuseError,
        RoleRevocationError,
        UnsafePostgresRoleError,
        UnsafeRoleOwnershipError,
        _find_pg_role_ownership,
        provision_worker_identity,
        revoke_worker_identity,
        rotate_worker_principal,
    )

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    w_name = f"worker-aud-{suffix}"
    r_q = f"aegis_aud_q_{suffix}"
    r_e = f"aegis_aud_e_{suffix}"
    r_e_rot = f"aegis_aud_erot_{suffix}"
    r_own_tbl = f"aegis_aud_otbl_{suffix}"
    r_own_seq = f"aegis_aud_oseq_{suffix}"
    r_own_sch = f"aegis_aud_osch_{suffix}"
    r_own_fn = f"aegis_aud_ofn_{suffix}"
    r_own_q = f"aegis_aud_oq_{suffix}"
    r_trusted_owner = f"aegis_aud_trusted_{suffix}"
    r_unrel = f"aegis_aud_unrel_{suffix}"
    r_nest_a = f"aegis_aud_na_{suffix}"
    r_nest_b = f"aegis_aud_nb_{suffix}"
    sch_owned = f"sch_aud_own_{suffix}"
    sch_pub = f"sch_aud_pub_{suffix}"
    tbl_owned = f"tbl_aud_own_{suffix}"
    tbl_pub = f"tbl_aud_pub_{suffix}"
    tbl_nest = f"tbl_aud_nest_{suffix}"
    seq_owned = f"seq_aud_own_{suffix}"
    fn_owned = f"fn_aud_own_{suffix}"
    fn_pub = f"fn_aud_pub_{suffix}"
    pw = "AuditPass!123"
    org_id: uuid.UUID | None = None

    try:
        with admin_factory() as db:
            org = Organization(name="Audit Org", slug=f"aud-{suffix}", status="active")
            db.add(org)
            db.commit()
            db.refresh(org)
            org_id = org.id

            # Trusted non-login owner, unrelated user, nested roles, and candidate owner roles
            db.execute(text(f"CREATE ROLE {r_trusted_owner} NOLOGIN"))
            db.execute(
                text(
                    f"CREATE ROLE {r_unrel} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                )
            )
            db.execute(text(f"CREATE ROLE {r_nest_a} NOLOGIN"))
            db.execute(text(f"CREATE ROLE {r_nest_b} NOLOGIN"))
            db.execute(text(f"GRANT {r_nest_a} TO {r_nest_b}"))

            for rn in (r_own_tbl, r_own_seq, r_own_sch, r_own_fn, r_own_q):
                db.execute(
                    text(
                        f"CREATE ROLE {rn} LOGIN PASSWORD '{pw}' "
                        "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
                    )
                )

            db.execute(text(f"CREATE TABLE public.{tbl_owned} (id INT)"))
            db.execute(text(f"ALTER TABLE public.{tbl_owned} OWNER TO {r_own_tbl}"))

            db.execute(text(f"CREATE SEQUENCE public.{seq_owned}"))
            db.execute(text(f"ALTER SEQUENCE public.{seq_owned} OWNER TO {r_own_seq}"))

            db.execute(text(f"CREATE SCHEMA {sch_owned} AUTHORIZATION {r_own_sch}"))

            db.execute(
                text(
                    f"CREATE FUNCTION public.{fn_owned}() RETURNS INT "
                    "LANGUAGE SQL AS $$ SELECT 1 $$"
                )
            )
            db.execute(text(f"REVOKE ALL ON FUNCTION public.{fn_owned}() FROM PUBLIC"))
            db.execute(text(f"ALTER FUNCTION public.{fn_owned}() OWNER TO {r_own_fn}"))

            # Queue role inheriting ownership via r_nest_a -> r_own_q
            db.execute(text(f"CREATE TABLE public.{tbl_nest} (id INT)"))
            db.execute(text(f"ALTER TABLE public.{tbl_nest} OWNER TO {r_nest_a}"))
            db.execute(text(f"GRANT {r_nest_a} TO {r_own_q}"))

            # Unrelated protected table & function for PUBLIC and nested-membership tests
            db.execute(text(f"CREATE SCHEMA {sch_pub}"))
            db.execute(text(f"CREATE TABLE {sch_pub}.{tbl_pub} (id INT)"))
            db.execute(text(f"GRANT SELECT ON {sch_pub}.{tbl_pub} TO {r_unrel}"))
            db.execute(
                text(
                    f"CREATE FUNCTION {sch_pub}.{fn_pub}() RETURNS INT "
                    "LANGUAGE SQL AS $$ SELECT 7 $$"
                )
            )
            db.execute(text(f"REVOKE ALL ON FUNCTION {sch_pub}.{fn_pub}() FROM PUBLIC"))
            db.execute(text(f"GRANT EXECUTE ON FUNCTION {sch_pub}.{fn_pub}() TO {r_unrel}"))
            db.commit()

            # Provision valid worker first
            provision_worker_identity(
                db,
                worker_name=w_name,
                queue_db_role=r_q,
                exec_db_role=r_e,
                organization_ids=[org_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )

            # Part A: Existing roles owning table / schema / function / inherited-owned rejected
            for bad_exec in (r_own_tbl, r_own_sch, r_own_fn):
                with pytest.raises(UnsafeRoleOwnershipError):
                    provision_worker_identity(
                        db,
                        worker_name=f"{w_name}-bad",
                        queue_db_role=f"aegis_aud_tmpq_{suffix}",
                        exec_db_role=bad_exec,
                        organization_ids=[org_id],
                        queue_password=pw,
                        exec_password=pw,
                        create_pg_roles=True,
                    )

            with pytest.raises(UnsafeRoleOwnershipError):
                provision_worker_identity(
                    db,
                    worker_name=f"{w_name}-badq",
                    queue_db_role=r_own_q,
                    exec_db_role=f"aegis_aud_tmpe_{suffix}",
                    organization_ids=[org_id],
                    queue_password=pw,
                    exec_password=pw,
                    create_pg_roles=True,
                )
            # Clear tbl_nest ownership from r_nest_a before reusing r_nest_a for Part B1 privs
            db.execute(text(f"ALTER TABLE public.{tbl_nest} OWNER TO {r_trusted_owner}"))
            db.commit()

            with pytest.raises(UnsafeRoleOwnershipError):
                rotate_worker_principal(
                    db,
                    worker_name=w_name,
                    role_kind="execution",
                    new_db_role=r_own_seq,
                    new_password=pw,
                    create_pg_role=True,
                )

            # Rotate execution role cleanly to r_e_rot; r_e is now revoked
            rotate_worker_principal(
                db,
                worker_name=w_name,
                role_kind="execution",
                new_db_role=r_e_rot,
                new_password=pw,
                create_pg_role=True,
            )

            # Part B1: Grant nested membership + PUBLIC SELECT/EXECUTE -> revocation detects PUBLIC
            db.execute(text(f"GRANT SELECT ON {sch_pub}.{tbl_pub} TO {r_nest_a}"))
            db.execute(text(f"GRANT {r_nest_b} TO {r_e_rot}"))
            db.execute(text(f"GRANT SELECT ON {sch_pub}.{tbl_pub} TO PUBLIC"))
            db.commit()

            with pytest.raises(EffectivePrivilegeError, match="PUBLIC grant"):
                revoke_worker_identity(db, worker_name=w_name)

            # Narrow remediation: remove only the unsafe PUBLIC table grant; r_unrel keeps access
            db.execute(text(f"REVOKE SELECT ON {sch_pub}.{tbl_pub} FROM PUBLIC"))
            db.commit()
            assert bool(
                db.scalar(
                    text("SELECT has_table_privilege(:rn, :obj, 'SELECT')"),
                    {"rn": r_unrel, "obj": f"{sch_pub}.{tbl_pub}"},
                )
            ) is True

            # Part B2: PUBLIC EXECUTE on protected function -> detected, then narrowed & cleared
            db.execute(text(f"GRANT EXECUTE ON FUNCTION {sch_pub}.{fn_pub}() TO PUBLIC"))
            db.commit()
            with pytest.raises(EffectivePrivilegeError, match="PUBLIC grant"):
                revoke_worker_identity(db, worker_name=w_name)

            db.execute(text(f"REVOKE EXECUTE ON FUNCTION {sch_pub}.{fn_pub}() FROM PUBLIC"))
            db.commit()
            assert bool(
                db.scalar(
                    text("SELECT has_function_privilege(:rn, :fn, 'EXECUTE')"),
                    {"rn": r_unrel, "fn": f"{sch_pub}.{fn_pub}()"},
                )
            ) is True

            # Part A2: If active worker acquires ownership, revocation fails closed until fixed
            db.execute(text(f"ALTER TABLE public.{tbl_owned} OWNER TO {r_e_rot}"))
            db.commit()
            with pytest.raises(RoleRevocationError, match="owns or inherits ownership"):
                revoke_worker_identity(db, worker_name=w_name)

            # Transfer ownership to designated trusted non-login owner role -> revocation succeeds
            db.execute(text(f"ALTER TABLE public.{tbl_owned} OWNER TO {r_trusted_owner}"))
            db.commit()
            revoke_worker_identity(db, worker_name=w_name)

            # Part C & D: Post-revocation invariants & reactivation policy
            for rn in (r_q, r_e, r_e_rot):
                assert _find_pg_role_ownership(db, db_role=rn) == []
                assert bool(
                    db.scalar(
                        text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    )
                ) is False
                assert bool(
                    db.scalar(
                        text("SELECT has_table_privilege(:rn, :obj, 'SELECT')"),
                        {"rn": rn, "obj": f"{sch_pub}.{tbl_pub}"},
                    )
                ) is False
                assert bool(
                    db.scalar(
                        text("SELECT has_function_privilege(:rn, :fn, 'EXECUTE')"),
                        {"rn": rn, "fn": f"{sch_pub}.{fn_pub}()"},
                    )
                ) is False
                assert bool(
                    db.scalar(
                        text("SELECT has_schema_privilege(:rn, 'public', 'CREATE')"),
                        {"rn": rn},
                    )
                ) is False

            # Silent reactivation rejected; explicit reactivation with NOLOGIN role rejected
            with pytest.raises(RevokedIdentityReuseError):
                provision_worker_identity(
                    db,
                    worker_name=w_name,
                    queue_db_role=f"aegis_aud_newq_{suffix}",
                    exec_db_role=f"aegis_aud_newe_{suffix}",
                    organization_ids=[org_id],
                    queue_password=pw,
                    exec_password=pw,
                    create_pg_roles=True,
                )
            with pytest.raises(UnsafePostgresRoleError, match="NOLOGIN"):
                provision_worker_identity(
                    db,
                    worker_name=w_name,
                    queue_db_role=f"aegis_aud_newq2_{suffix}",
                    exec_db_role=r_trusted_owner,
                    organization_ids=[org_id],
                    queue_password=pw,
                    exec_password=pw,
                    create_pg_roles=True,
                    allow_reactivate_worker=True,
                )

            # OBS-M82A-02: Full grant checks reject queue->tool_policies and exec->aegis_renew_lease
            db.execute(text(f"GRANT SELECT ON public.tool_policies TO {r_unrel}"))
            db.commit()
            with pytest.raises(UnsafePostgresRoleError, match="tool_policies"):
                provision_worker_identity(
                    db,
                    worker_name=f"{w_name}-tp",
                    queue_db_role=r_unrel,
                    exec_db_role=f"aegis_aud_tmpe2_{suffix}",
                    organization_ids=[org_id],
                    queue_password=pw,
                    exec_password=pw,
                    create_pg_roles=True,
                )
            db.execute(text(f"REVOKE ALL ON public.tool_policies FROM {r_unrel}"))
            db.execute(
                text(
                    "GRANT EXECUTE ON FUNCTION public.aegis_renew_lease(uuid, text, integer) "
                    f"TO {r_unrel}"
                )
            )
            db.commit()
            with pytest.raises(UnsafePostgresRoleError, match="aegis_renew_lease"):
                provision_worker_identity(
                    db,
                    worker_name=f"{w_name}-rn",
                    queue_db_role=f"aegis_aud_tmpq2_{suffix}",
                    exec_db_role=r_unrel,
                    organization_ids=[org_id],
                    queue_password=pw,
                    exec_password=pw,
                    create_pg_roles=True,
                )
            db.execute(
                text(
                    "REVOKE EXECUTE ON FUNCTION public.aegis_renew_lease(uuid, text, integer) "
                    f"FROM {r_unrel}"
                )
            )
            db.commit()

            # OBS-M82A-01: ':' in password succeeds via exec_driver_sql; '\' is rejected
            with pytest.raises(ValueError, match="Invalid role password"):
                provision_worker_identity(
                    db,
                    worker_name=f"{w_name}-bs",
                    queue_db_role=f"aegis_aud_bsq_{suffix}",
                    exec_db_role=f"aegis_aud_bse_{suffix}",
                    organization_ids=[org_id],
                    queue_password="bad\\pass",
                    exec_password=pw,
                    create_pg_roles=True,
                )
            provision_worker_identity(
                db,
                worker_name=f"{w_name}-colon",
                queue_db_role=f"aegis_aud_colq_{suffix}",
                exec_db_role=f"aegis_aud_cole_{suffix}",
                organization_ids=[org_id],
                queue_password="Safe:Colon:Pass!123",
                exec_password="Safe:Exec:Pass!123",
                create_pg_roles=True,
            )
            revoke_worker_identity(db, worker_name=f"{w_name}-colon")
    finally:
        try:
            with admin_engine.begin() as conn:
                if org_id is not None:
                    conn.execute(
                        text("DELETE FROM worker_organization_scopes WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                    conn.execute(text("DELETE FROM organizations WHERE id = :oid"), {"oid": org_id})
                for wn in (
                    w_name,
                    f"{w_name}-bad",
                    f"{w_name}-badq",
                    f"{w_name}-tp",
                    f"{w_name}-rn",
                    f"{w_name}-bs",
                    f"{w_name}-colon",
                ):
                    conn.execute(
                        text(
                            "DELETE FROM worker_principals WHERE worker_id IN "
                            "(SELECT id FROM workers WHERE name = :wn)"
                        ),
                        {"wn": wn},
                    )
                    conn.execute(text("DELETE FROM workers WHERE name = :wn"), {"wn": wn})
                conn.execute(text(f"DROP FUNCTION IF EXISTS public.{fn_owned}()"))
                conn.execute(text(f"DROP TABLE IF EXISTS public.{tbl_owned}"))
                conn.execute(text(f"DROP TABLE IF EXISTS public.{tbl_nest}"))
                conn.execute(text(f"DROP SEQUENCE IF EXISTS public.{seq_owned}"))
                conn.execute(text(f"DROP SCHEMA IF EXISTS {sch_owned} CASCADE"))
                conn.execute(text(f"DROP SCHEMA IF EXISTS {sch_pub} CASCADE"))
                for rn in (
                    r_q,
                    r_e,
                    r_e_rot,
                    r_own_tbl,
                    r_own_seq,
                    r_own_sch,
                    r_own_fn,
                    r_own_q,
                    r_trusted_owner,
                    r_unrel,
                    r_nest_a,
                    r_nest_b,
                    f"aegis_aud_colq_{suffix}",
                    f"aegis_aud_cole_{suffix}",
                ):
                    exists = conn.execute(
                        text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                        {"rn": rn},
                    ).scalar()
                    if exists:
                        conn.execute(text(f"DROP OWNED BY {rn}"))
                        conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2b_force_rls_and_context_isolation() -> None:
    """Adversarial PG16 suite for M8.2B 12-table FORCE RLS, audit immutability & pool reuse."""
    from contextlib import suppress
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from fastapi import HTTPException
    from sqlalchemy import Engine, create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ProgrammingError

    from app.auth.dependencies import require_active_organization
    from app.auth.passwords import hash_password
    from app.db.session import create_session_factory, get_db
    from app.models.agent import AgentDefinition, AgentRun
    from app.models.audit_log import SecurityAuditLog
    from app.models.console_auth import ConsoleSession
    from app.models.evaluation import (
        EvaluationCase,
        EvaluationDataset,
        EvaluationResult,
        EvaluationRun,
    )
    from app.models.identity import Organization, OrganizationMembership, User
    from app.models.observability import ExecutionSpan, ExecutionTrace
    from app.models.tool import ToolAuditLog, ToolPolicy
    from app.orchestration.models import ExecutionJob
    from app.orchestration.provision import provision_worker_identity, revoke_worker_identity
    from app.services.auth_service import verify_user_session

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    r_app_login = f"aegis_rls_app_{suffix}"
    r_wq = f"aegis_rls_wq_{suffix}"
    r_we = f"aegis_rls_we_{suffix}"
    w_name = f"worker-rls-{suffix}"
    pw = "RlsAuditPass!123"
    org_a_id: uuid.UUID | None = None
    org_b_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    engines: list[Engine] = []

    try:
        with admin_factory() as db:
            # Verify runtime roles are NOBYPASSRLS and not table owners
            for role_name in ("aegis_app", "aegis_queue", "aegis_reaper"):
                bypass = db.scalar(
                    text("SELECT rolbypassrls FROM pg_roles WHERE rolname = :rn"),
                    {"rn": role_name},
                )
                assert bypass is False

            db.execute(
                text(
                    f"CREATE ROLE {r_app_login} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
                    "NOBYPASSRLS IN ROLE aegis_app"
                )
            )
            org_a = Organization(name="RLS Org A", slug=f"rls-a-{suffix}", status="active")
            org_b = Organization(name="RLS Org B", slug=f"rls-b-{suffix}", status="active")
            user = User(
                email=f"rls-{suffix}@aegis.test",
                password_hash=hash_password(pw),
                full_name="RLS User",
                status="active",
            )
            db.add_all([org_a, org_b, user])
            db.flush()
            org_a_id = org_a.id
            org_b_id = org_b.id
            user_id = user.id
            db.add_all(
                [
                    OrganizationMembership(
                        user_id=user.id, organization_id=org_a.id, role="admin", status="active"
                    ),
                    OrganizationMembership(
                        user_id=user.id, organization_id=org_b.id, role="developer", status="active"
                    ),
                ]
            )
            db.commit()

            # Seed rows in all 12 RLS-protected tables for both Org A and Org B
            ids_by_org: dict[uuid.UUID, dict[str, uuid.UUID]] = {}
            for oid, tag in ((org_a_id, "a"), (org_b_id, "b")):
                ag_id = uuid.uuid4()
                run_id = uuid.uuid4()
                tr_id = uuid.uuid4()
                sp_id = uuid.uuid4()
                tp_id = uuid.uuid4()
                ta_id = uuid.uuid4()
                ds_id = uuid.uuid4()
                cs_id = uuid.uuid4()
                er_id = uuid.uuid4()
                res_id = uuid.uuid4()
                job_id = uuid.uuid4()
                aud_id = uuid.uuid4()

                now_ts = datetime.now(UTC)
                tr_key = f"tr-{tag}-{suffix}"
                db.add(
                    AgentDefinition(
                        id=ag_id,
                        organization_id=oid,
                        name=f"ag-{tag}-{suffix}",
                        description="rls",
                        model_provider="test",
                        model_name="deterministic-test",
                        system_prompt="hi",
                        configuration={},
                    )
                )
                db.flush()
                db.add_all(
                    [
                        AgentRun(
                            id=run_id,
                            organization_id=oid,
                            agent_id=ag_id,
                            status="completed",
                            input={"prompt": "hi"},
                        ),
                        ToolPolicy(
                            id=tp_id,
                            organization_id=oid,
                            agent_id=ag_id,
                            tool_name=f"tool-{tag}-{suffix}",
                            effect="allow",
                        ),
                        EvaluationDataset(
                            id=ds_id,
                            organization_id=oid,
                            name=f"ds-{tag}-{suffix}",
                            version=1,
                        ),
                    ]
                )
                db.flush()
                db.add_all(
                    [
                        ExecutionTrace(
                            id=tr_id,
                            organization_id=oid,
                            trace_id=tr_key,
                            run_id=run_id,
                            agent_id=ag_id,
                            provider="test",
                            model="deterministic-test",
                            status="completed",
                            started_at=now_ts,
                        ),
                        ToolAuditLog(
                            id=ta_id,
                            organization_id=oid,
                            agent_id=ag_id,
                            run_id=run_id,
                            tool_name=f"tool-{tag}-{suffix}",
                            decision="allowed",
                            reason="policy match",
                            execution_status="completed",
                        ),
                        EvaluationCase(
                            id=cs_id,
                            dataset_id=ds_id,
                            case_key=f"case-{tag}",
                            input_prompt="q",
                        ),
                        EvaluationRun(
                            id=er_id,
                            organization_id=oid,
                            dataset_id=ds_id,
                            dataset_version=1,
                            agent_id=ag_id,
                            agent_snapshot={"name": f"ag-{tag}-{suffix}"},
                            status="completed",
                        ),
                    ]
                )
                db.flush()
                db.add_all(
                    [
                        ExecutionSpan(
                            id=sp_id,
                            trace_id=tr_key,
                            span_id=f"sp-{tag}-{suffix}",
                            operation_name="agent_run",
                            started_at=now_ts,
                            ended_at=now_ts,
                            status="completed",
                        ),
                        EvaluationResult(
                            id=res_id,
                            evaluation_run_id=er_id,
                            case_id=cs_id,
                            passed=True,
                        ),
                        ExecutionJob(
                            id=job_id,
                            organization_id=oid,
                            job_type="agent_execution",
                            status="queued",
                            payload={"agent_id": str(ag_id)},
                        ),
                        SecurityAuditLog(
                            id=aud_id,
                            organization_id=oid,
                            actor_user_id=user_id,
                            event_type="auth.login.succeeded",
                            resource_type="session",
                        ),
                    ]
                )
                ids_by_org[oid] = {
                    "agent_definitions": ag_id,
                    "agent_runs": run_id,
                    "execution_traces": tr_id,
                    "execution_spans": sp_id,
                    "tool_policies": tp_id,
                    "tool_audit_logs": ta_id,
                    "evaluation_datasets": ds_id,
                    "evaluation_cases": cs_id,
                    "evaluation_runs": er_id,
                    "evaluation_results": res_id,
                    "execution_jobs": job_id,
                    "security_audit_logs": aud_id,
                }
            db.commit()

            # Provision worker scoped ONLY to Org A
            provision_worker_identity(
                db,
                worker_name=w_name,
                queue_db_role=r_wq,
                exec_db_role=r_we,
                organization_ids=[org_a_id],
                queue_password=pw,
                exec_password=pw,
                create_pg_roles=True,
            )

        app_url = (
            make_url(POSTGRES_URL)
            .set(username=r_app_login, password=pw)
            .render_as_string(hide_password=False)
        )
        app_eng = create_engine(app_url, pool_size=1, max_overflow=0)
        engines.append(app_eng)
        app_factory = create_session_factory(app_eng)

        rls_tables = (
            "agent_definitions",
            "agent_runs",
            "execution_traces",
            "execution_spans",
            "tool_policies",
            "tool_audit_logs",
            "evaluation_datasets",
            "evaluation_cases",
            "evaluation_runs",
            "evaluation_results",
            "execution_jobs",
            "security_audit_logs",
        )

        # Gate 1: Unset, empty, and malformed GUC must return 0 rows across all 12 tables
        with app_factory() as app_db:
            for bad_ctx in (None, "", "not-a-uuid"):
                if bad_ctx is not None:
                    app_db.execute(
                        text("SELECT set_config('app.current_organization_id', :v, true)"),
                        {"v": bad_ctx},
                    )
                for tbl in rls_tables:
                    cnt = int(
                        app_db.scalar(
                            text(f"SELECT COUNT(*) FROM public.{tbl} WHERE id IN (:ida, :idb)"),
                            {
                                "ida": ids_by_org[org_a_id][tbl],
                                "idb": ids_by_org[org_b_id][tbl],
                            },
                        )
                        or 0
                    )
                    assert cnt == 0, f"{tbl} leaked {cnt} rows under bad_ctx={bad_ctx!r}"
                # INSERT without valid context must fail WITH CHECK (42501)
                with pytest.raises(ProgrammingError):
                    app_db.execute(
                        text(
                            "INSERT INTO public.agent_definitions "
                            "(id, organization_id, name, description, model_provider, model_name, "
                            "system_prompt, configuration, created_at, updated_at) "
                            "VALUES (:id, :oid, :name, 'd', 'test', 'm', 'p', '{}', now(), now())"
                        ),
                        {"id": uuid.uuid4(), "oid": org_a_id, "name": f"bad-{suffix}"},
                    )
                app_db.rollback()

            # Under Org A context, only Org A rows are visible across all 12 tables
            app_db.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_a_id)},
            )
            for tbl in rls_tables:
                assert (
                    app_db.scalar(
                        text(f"SELECT COUNT(*) FROM public.{tbl} WHERE id = :ida"),
                        {"ida": ids_by_org[org_a_id][tbl]},
                    )
                    == 1
                )
                assert (
                    app_db.scalar(
                        text(f"SELECT COUNT(*) FROM public.{tbl} WHERE id = :idb"),
                        {"idb": ids_by_org[org_b_id][tbl]},
                    )
                    == 0
                )

            # Cross-tenant INSERT / UPDATE / DELETE into Org B must fail
            with pytest.raises(ProgrammingError):
                app_db.execute(
                    text(
                        "INSERT INTO public.agent_definitions "
                        "(id, organization_id, name, description, model_provider, model_name, "
                        "system_prompt, configuration, created_at, updated_at) "
                        "VALUES (:id, :oid, :name, 'd', 'test', 'm', 'p', '{}', now(), now())"
                    ),
                    {"id": uuid.uuid4(), "oid": org_b_id, "name": f"cross-{suffix}"},
                )
            app_db.rollback()
            # Child table cross-tenant INSERT (Org B parent under Org A context) must fail
            app_db.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_a_id)},
            )
            with pytest.raises(ProgrammingError):
                app_db.execute(
                    text(
                        "INSERT INTO public.evaluation_cases "
                        "(id, dataset_id, case_key, input_prompt, created_at, updated_at) "
                        "VALUES (:id, :dsid, 'cross-case', 'p', now(), now())"
                    ),
                    {"id": uuid.uuid4(), "dsid": ids_by_org[org_b_id]["evaluation_datasets"]},
                )
            app_db.rollback()
            # Cross-tenant UPDATE/DELETE under Org A context affects 0 Org B rows
            app_db.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_a_id)},
            )
            upd_res = app_db.scalar(
                text(
                    "UPDATE public.agent_definitions SET description = 'x' "
                    "WHERE id = :id RETURNING id"
                ),
                {"id": ids_by_org[org_b_id]["agent_definitions"]},
            )
            assert upd_res is None
            del_res = app_db.scalar(
                text("DELETE FROM public.agent_definitions WHERE id = :id RETURNING id"),
                {"id": ids_by_org[org_b_id]["agent_definitions"]},
            )
            assert del_res is None
            app_db.rollback()

            # Verify pg_class relrowsecurity & relforcerowsecurity are true on all 12 tables
            with admin_factory() as cat_db:
                rls_flags = cat_db.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                        "FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = ANY(:tbls)"
                    ),
                    {"tbls": list(rls_tables)},
                ).all()
                assert len(rls_flags) == 12
                for relname, relrow, relforce in rls_flags:
                    assert relrow is True and relforce is True, relname

            # Gate 2: Append-only security_audit_logs rejects UPDATE and DELETE
            app_db.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_a_id)},
            )
            with pytest.raises(ProgrammingError):
                app_db.execute(
                    text(
                        "UPDATE public.security_audit_logs "
                        "SET event_type = 'tamper' WHERE id = :id"
                    ),
                    {"id": ids_by_org[org_a_id]["security_audit_logs"]},
                )
            app_db.rollback()
            app_db.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_a_id)},
            )
            with pytest.raises(ProgrammingError):
                app_db.execute(
                    text("DELETE FROM public.security_audit_logs WHERE id = :id"),
                    {"id": ids_by_org[org_a_id]["security_audit_logs"]},
                )
            app_db.rollback()

            # Gate 5: Commit, rollback, and SAVEPOINT preservation via Session.info
            app_db.info["organization_id"] = str(org_a_id)
            app_db.commit()
            assert (
                app_db.scalar(text("SELECT current_setting('app.current_organization_id', true)"))
                == str(org_a_id)
            )
            try:
                with app_db.begin_nested():
                    app_db.execute(text("SELECT 1"))
                    raise RuntimeError("force savepoint rollback")
            except RuntimeError:
                pass
            assert (
                app_db.scalar(text("SELECT current_setting('app.current_organization_id', true)"))
                == str(org_a_id)
            )
            assert (
                app_db.scalar(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": ids_by_org[org_a_id]["agent_definitions"]},
                )
                == 1
            )
            app_db.rollback()
            assert (
                app_db.scalar(text("SELECT current_setting('app.current_organization_id', true)"))
                == str(org_a_id)
            )
            app_db.info.pop("organization_id", None)

        # Gate 3 & 4: API first-query protection + pool_size=1 connection reuse
        sess_hash_a = f"rls-sess-a-{suffix}"
        sess_hash_b = f"rls-sess-b-{suffix}"
        with admin_factory() as db:
            db.add(
                ConsoleSession(
                    session_id_hash=sess_hash_a,
                    user_id=user_id,
                    active_organization_id=org_a_id,
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
            db.add(
                ConsoleSession(
                    session_id_hash=sess_hash_b,
                    user_id=user_id,
                    active_organization_id=org_b_id,
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
            db.commit()

        fake_req = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(session_factory=app_factory))
        )
        for shash, expected_oid, other_oid in (
            (sess_hash_a, org_a_id, org_b_id),
            (sess_hash_b, org_b_id, org_a_id),
        ):
            gen = get_db(fake_req)  # type: ignore[arg-type]
            req_db = next(gen)
            try:
                vctx = verify_user_session(req_db, session_id_hash=shash)
                assert vctx is not None
                org_ctx = require_active_organization(vctx, req_db)
                assert org_ctx.organization.id == expected_oid
                # First domain query immediately after require_active_organization (no commit!)
                assert (
                    req_db.scalar(
                        text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                        {"id": ids_by_org[expected_oid]["agent_definitions"]},
                    )
                    == 1
                )
                assert (
                    req_db.scalar(
                        text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                        {"id": ids_by_org[other_oid]["agent_definitions"]},
                    )
                    == 0
                )
            finally:
                with suppress(StopIteration):
                    next(gen)

        # Pooled connection reuse without context must see 0 rows
        with app_factory() as clean_db:
            assert (
                clean_db.scalar(
                    text("SELECT NULLIF(current_setting('app.current_organization_id', true), '')")
                )
                is None
            )
            assert clean_db.scalar(text("SELECT COUNT(*) FROM public.agent_definitions")) == 0

        # Gate 6: Worker exec_db set_config tampering cannot escape worker_organization_scopes
        we_url = make_url(POSTGRES_URL).set(username=r_we, password=pw).render_as_string(
            hide_password=False
        )
        wq_url = make_url(POSTGRES_URL).set(username=r_wq, password=pw).render_as_string(
            hide_password=False
        )
        we_eng = create_engine(we_url, pool_size=1)
        wq_eng = create_engine(wq_url, pool_size=1)
        engines.extend([we_eng, wq_eng])

        with we_eng.connect() as we_conn:
            we_conn.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_a_id)},
            )
            assert (
                we_conn.scalar(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": ids_by_org[org_a_id]["agent_definitions"]},
                )
                == 1
            )
            # Tamper set_config to Org B (not in worker_organization_scopes) -> 0 rows!
            we_conn.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_b_id)},
            )
            assert (
                we_conn.scalar(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": ids_by_org[org_b_id]["agent_definitions"]},
                )
                == 0
            )
            we_conn.rollback()

        with wq_eng.connect() as wq_conn:
            with pytest.raises(ProgrammingError):
                wq_conn.execute(text("SELECT COUNT(*) FROM public.execution_jobs"))
            wq_conn.rollback()
            with pytest.raises(ProgrammingError):
                wq_conn.execute(text("SELECT * FROM public.aegis_recover_expired_leases(1, 0, 0)"))
            wq_conn.rollback()

        # Verify require_active_organization fails closed if set_config fails
        with app_factory() as fail_db:
            with admin_factory() as adm_db:
                vctx = verify_user_session(adm_db, session_id_hash=sess_hash_a)
                assert vctx is not None
            fail_db.begin()
            from unittest.mock import patch

            with (
                patch.object(fail_db, "execute", side_effect=RuntimeError("guc fail")),
                pytest.raises(HTTPException) as exc_info,
            ):
                require_active_organization(vctx, fail_db)
            assert exc_info.value.status_code == 403
            assert "organization_id" not in fail_db.info
            fail_db.rollback()

        with admin_factory() as db:
            revoke_worker_identity(db, worker_name=w_name)
    finally:
        for eng in engines:
            eng.dispose()
        try:
            from sqlalchemy.exc import InternalError as SaInternalError

            cleanup_orgs = [o for o in (org_a_id, org_b_id) if o is not None]
            for oid in cleanup_orgs:
                for stmt in (
                    "DELETE FROM security_audit_logs WHERE organization_id = :oid",
                    "DELETE FROM execution_jobs WHERE organization_id = :oid",
                    "DELETE FROM evaluation_results WHERE evaluation_run_id IN "
                    "(SELECT id FROM evaluation_runs WHERE organization_id = :oid)",
                    "DELETE FROM evaluation_runs WHERE organization_id = :oid",
                    "DELETE FROM evaluation_cases WHERE dataset_id IN "
                    "(SELECT id FROM evaluation_datasets WHERE organization_id = :oid)",
                    "DELETE FROM evaluation_datasets WHERE organization_id = :oid",
                    "DELETE FROM tool_audit_logs WHERE organization_id = :oid",
                    "DELETE FROM tool_policies WHERE organization_id = :oid",
                    "DELETE FROM execution_spans WHERE trace_id IN "
                    "(SELECT trace_id FROM execution_traces WHERE organization_id = :oid)",
                    "DELETE FROM execution_traces WHERE organization_id = :oid",
                    "DELETE FROM agent_runs WHERE organization_id = :oid",
                    "DELETE FROM agent_definitions WHERE organization_id = :oid",
                    "DELETE FROM worker_organization_scopes WHERE organization_id = :oid",
                    "DELETE FROM organizations WHERE id = :oid",
                ):
                    with suppress(Exception):
                        with admin_engine.begin() as conn:
                            conn.execute(text(stmt), {"oid": oid})
            if user_id is not None:
                for stmt in (
                    "DELETE FROM console_sessions WHERE user_id = :uid",
                    "DELETE FROM organization_memberships WHERE user_id = :uid",
                    "DELETE FROM users WHERE id = :uid",
                ):
                    with suppress(Exception):
                        with admin_engine.begin() as conn:
                            conn.execute(text(stmt), {"uid": user_id})
            for stmt in (
                "DELETE FROM worker_principals WHERE worker_id IN "
                "(SELECT id FROM workers WHERE name = :wn)",
                "DELETE FROM workers WHERE name = :wn",
            ):
                with suppress(Exception):
                    with admin_engine.begin() as conn:
                        conn.execute(text(stmt), {"wn": w_name})
            for rn in (r_app_login, r_wq, r_we):
                for _attempt in range(3):
                    try:
                        with admin_engine.begin() as conn:
                            exists = conn.execute(
                                text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                                {"rn": rn},
                            ).scalar()
                            if exists:
                                conn.execute(text(f"DROP OWNED BY {rn}"))
                                conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
                        break
                    except SaInternalError:
                        continue
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()


def test_postgres_m8_2b_default_deny_and_api_identity_remediation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify default-deny _aegis_rls_org_allowed, provision_api_identity, and prod role guard."""
    from contextlib import suppress

    from sqlalchemy import Engine, create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import InternalError as SaInternalError
    from sqlalchemy.exc import ProgrammingError

    from app.db.session import create_session_factory, verify_runtime_db_role_least_privilege
    from app.models.agent import AgentDefinition
    from app.models.identity import Organization
    from app.orchestration.provision import provision_api_identity

    assert POSTGRES_URL is not None
    admin_settings = Settings(environment="test", database_url=POSTGRES_URL, api_key="pg-int-key")
    admin_engine = create_db_engine(admin_settings)
    admin_factory = create_session_factory(admin_engine)

    suffix = uuid.uuid4().hex[:8]
    r_api = f"aegis_rem_api_{suffix}"
    r_unreg = f"aegis_rem_unreg_{suffix}"
    pw = "RemApiPass!123"
    org_id: uuid.UUID | None = None
    ag_id = uuid.uuid4()
    engines: list[Engine] = []

    def _dsn(user: str) -> str:
        return (
            make_url(POSTGRES_URL)
            .set(username=user, password=pw)
            .render_as_string(hide_password=False)
        )

    try:
        with admin_factory() as db:
            org = Organization(name="Rem Org", slug=f"rem-org-{suffix}", status="active")
            db.add(org)
            db.flush()
            org_id = org.id
            db.add(
                AgentDefinition(
                    id=ag_id,
                    organization_id=org_id,
                    name=f"rem-ag-{suffix}",
                    description="rem",
                    model_provider="test",
                    model_name="deterministic-test",
                    system_prompt="hi",
                    configuration={},
                )
            )
            db.commit()

            provision_api_identity(db, db_role=r_api, password=pw)
            # Idempotent re-provisioning / rotation of existing valid API role
            provision_api_identity(db, db_role=r_api, password=pw)

            db.execute(
                text(
                    f"CREATE ROLE {r_unreg} LOGIN PASSWORD '{pw}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                )
            )
            db.execute(text(f"GRANT SELECT ON public.agent_definitions TO {r_unreg}"))
            db.execute(
                text(f"GRANT EXECUTE ON FUNCTION public._aegis_rls_org_allowed(uuid) TO {r_unreg}")
            )
            db.commit()

        api_dsn = _dsn(r_api)
        unreg_dsn = _dsn(r_unreg)
        api_eng = create_engine(api_dsn, pool_size=1, max_overflow=0)
        unreg_eng = create_engine(unreg_dsn, pool_size=1, max_overflow=0)
        engines.extend([api_eng, unreg_eng])

        # 1. Unregistered NOBYPASSRLS role is denied by _aegis_rls_org_allowed despite matching GUC
        with unreg_eng.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_id)},
            )
            assert (
                conn.scalar(
                    text("SELECT public._aegis_rls_org_allowed(:oid)"),
                    {"oid": org_id},
                )
                is False
            )
            assert (
                conn.scalar(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": ag_id},
                )
                == 0
            )

        # 2. verify_runtime_db_role_least_privilege enforces NOBYPASSRLS + aegis_app in production
        prod_api_settings = Settings(
            environment="production",
            database_url=api_dsn,
            migration_database_url=POSTGRES_URL,
            api_key="prod-key",
        )
        verify_runtime_db_role_least_privilege(api_eng, prod_api_settings)
        staging_api_settings = prod_api_settings.model_copy(update={"environment": "staging"})
        verify_runtime_db_role_least_privilege(api_eng, staging_api_settings)

        prod_admin_settings = Settings(
            environment="production",
            database_url=POSTGRES_URL,
            api_key="prod-key",
        )
        with pytest.raises(RuntimeError, match="SUPERUSER or BYPASSRLS"):
            verify_runtime_db_role_least_privilege(admin_engine, prod_admin_settings)

        with pytest.raises(RuntimeError, match="member of aegis_app"):
            verify_runtime_db_role_least_privilege(unreg_eng, prod_api_settings)

        # 3. API role enforces FORCE RLS and blocks audit mutation
        with api_eng.begin() as conn:
            assert (
                conn.scalar(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": ag_id},
                )
                == 0
            )
            conn.execute(
                text("SELECT set_config('app.current_organization_id', :v, true)"),
                {"v": str(org_id)},
            )
            assert (
                conn.scalar(
                    text("SELECT COUNT(*) FROM public.agent_definitions WHERE id = :id"),
                    {"id": ag_id},
                )
                == 1
            )
            with pytest.raises(ProgrammingError):
                conn.execute(text("DELETE FROM public.security_audit_logs"))
        with api_eng.begin() as conn:
            with pytest.raises(ProgrammingError):
                conn.execute(text("UPDATE public.security_audit_logs SET event_type = 'x'"))

        # 4. Verify MIGRATION_DATABASE_URL separation
        monkeypatch.setenv("DATABASE_URL", api_dsn)
        monkeypatch.setenv("MIGRATION_DATABASE_URL", POSTGRES_URL)
        get_settings.cache_clear()
        resolved = get_settings()
        assert (resolved.migration_database_url or resolved.database_url) == POSTGRES_URL
        assert resolved.database_url == api_dsn
    finally:
        for eng in engines:
            eng.dispose()
        try:
            if org_id is not None:
                for stmt in (
                    "DELETE FROM agent_definitions WHERE organization_id = :oid",
                    "DELETE FROM organizations WHERE id = :oid",
                ):
                    with suppress(Exception):
                        with admin_engine.begin() as conn:
                            conn.execute(text(stmt), {"oid": org_id})
            for rn in (r_api, r_unreg):
                for _attempt in range(3):
                    try:
                        with admin_engine.begin() as conn:
                            exists = conn.execute(
                                text("SELECT 1 FROM pg_roles WHERE rolname = :rn"),
                                {"rn": rn},
                            ).scalar()
                            if exists:
                                conn.execute(text(f"DROP OWNED BY {rn}"))
                                conn.execute(text(f"DROP ROLE IF EXISTS {rn}"))
                        break
                    except SaInternalError:
                        continue
        finally:
            admin_engine.dispose()
            get_settings.cache_clear()
