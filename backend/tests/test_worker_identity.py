"""Unit tests for M8.2A worker identity provisioning, lease tokens, and fail-closed startup."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.base import Base
from app.models.identity import Organization
from app.orchestration.cancellation import finalize_cancelled_job
from app.orchestration.identity_models import WorkerOrganizationScope, WorkerPrincipal
from app.orchestration.models import ExecutionJob
from app.orchestration.provision import (
    RevokedIdentityReuseError,
    cleanup_revoked_pg_role,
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
)
from app.orchestration.retry import RetryPolicy
from app.orchestration.schemas import JobSubmitRequest
from app.orchestration.worker import main as worker_main


def _make_sqlite_session_factory(tmp_path: Path) -> sessionmaker[Session]:
    db_path = tmp_path / "worker_id.db"
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def test_worker_main_fails_closed_in_production_without_distinct_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Staging/production DurableWorker must refuse shared or missing worker DB URLs."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://app:pw@db:5432/aegis")
    monkeypatch.setenv("API_KEY", "prod-api-key")
    monkeypatch.delenv("WORKER_QUEUE_DATABASE_URL", raising=False)
    monkeypatch.delenv("WORKER_EXEC_DATABASE_URL", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit, match="WORKER_QUEUE_DATABASE_URL"):
            worker_main()

        # Identical queue and api URLs must also be rejected
        monkeypatch.setenv(
            "WORKER_QUEUE_DATABASE_URL",
            "postgresql+psycopg://app:pw@db:5432/aegis",
        )
        monkeypatch.setenv(
            "WORKER_EXEC_DATABASE_URL",
            "postgresql+psycopg://exec:pw@db:5432/aegis",
        )
        monkeypatch.setenv(
            "REAPER_DATABASE_URL",
            "postgresql+psycopg://reaper:pw@db:5432/aegis",
        )
        get_settings.cache_clear()
        with pytest.raises(SystemExit, match="distinct"):
            worker_main()

        # Worker-only production mode succeeds in Settings without DATABASE_URL
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setenv(
            "WORKER_QUEUE_DATABASE_URL",
            "postgresql+psycopg://queue:pw@db:5432/aegis",
        )
        get_settings.cache_clear()
        worker_only = get_settings()
        assert worker_only.worker_queue_database_url is not None
        assert worker_only.reaper_database_url is not None

        # Missing REAPER_DATABASE_URL fails closed in production worker startup
        monkeypatch.delenv("REAPER_DATABASE_URL", raising=False)
        get_settings.cache_clear()
        with pytest.raises(ValueError, match="DATABASE_URL"):
            get_settings()
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("failing_role", ["queue", "execution", "reaper"])
def test_worker_startup_fails_when_any_db_unreachable(
    monkeypatch: pytest.MonkeyPatch,
    failing_role: str,
) -> None:
    """Verify worker startup fails cleanly and disposes all engines if any DB is unreachable."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("WORKER_QUEUE_DATABASE_URL", "postgresql+psycopg://q:pw@db:5432/aegis")
    monkeypatch.setenv("WORKER_EXEC_DATABASE_URL", "postgresql+psycopg://e:pw@db:5432/aegis")
    monkeypatch.setenv("REAPER_DATABASE_URL", "postgresql+psycopg://r:pw@db:5432/aegis")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()

    disposed: list[str] = []

    class _FakeEngine:
        def __init__(self, label: str) -> None:
            self.label = label

        def dispose(self) -> None:
            disposed.append(self.label)

    def _fake_create_engine(s: object) -> _FakeEngine:
        url = str(getattr(s, "database_url", ""))
        if "q:pw@" in url:
            return _FakeEngine("queue")
        if "e:pw@" in url:
            return _FakeEngine("execution")
        return _FakeEngine("reaper")

    def _fake_check(eng: _FakeEngine) -> bool:
        return eng.label != failing_role

    monkeypatch.setattr("app.orchestration.worker.create_db_engine", _fake_create_engine)
    monkeypatch.setattr("app.orchestration.worker.check_database_connection", _fake_check)
    try:
        with pytest.raises(SystemExit, match=failing_role):
            worker_main()
        assert set(disposed) == {"queue", "execution", "reaper"}
    finally:
        get_settings.cache_clear()


def test_provision_rotate_and_revoke_worker_identity(tmp_path: Path) -> None:
    """Verify worker provisioning, principal rotation, org-scope revocation, and lease clearing."""
    sf = _make_sqlite_session_factory(tmp_path)
    with sf() as db:
        org = Organization(name="Org A", slug="org-a-prov", status="active")
        db.add(org)
        db.commit()
        db.refresh(org)

        worker = provision_worker_identity(
            db,
            worker_name="worker-alpha",
            queue_db_role="aegis_worker_q_alpha",
            exec_db_role="aegis_worker_e_alpha",
            organization_ids=[org.id],
        )
        assert worker.status == "active"

        # Rotate queue principal: old becomes revoked, new becomes active
        new_p = rotate_worker_principal(
            db,
            worker_name="worker-alpha",
            role_kind="queue",
            new_db_role="aegis_worker_q_alpha_v2",
        )
        assert new_p.status == "active"
        old_p = db.scalar(
            select(WorkerPrincipal).where(WorkerPrincipal.db_role == "aegis_worker_q_alpha")
        )
        assert old_p is not None and old_p.status == "revoked"

        # Claim a job, then revoke worker -> lease_token_hash cleared synchronously
        job, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": str(uuid.uuid4()), "prompt": "hi"},
            ),
            organization_id=org.id,
            validate_resources=False,
        )
        claimed = claim_next_jobs(db, worker_id="worker-alpha", limit=1)
        assert len(claimed) == 1
        token = get_job_lease_token(claimed[0])
        assert token is not None and len(token) == 64

        revoke_worker_identity(db, worker_name="worker-alpha")
        refreshed = db.get(ExecutionJob, job.id)
        assert refreshed is not None
        assert refreshed.lease_token_hash is None

        # Revoke org scope
        revoke_worker_org_scope(db, worker_name="worker-alpha", organization_id=org.id)
        scope = db.scalar(
            select(WorkerOrganizationScope).where(
                WorkerOrganizationScope.worker_id == worker.id,
                WorkerOrganizationScope.organization_id == org.id,
            )
        )
        assert scope is not None and scope.status == "revoked"


def test_lease_token_hash_and_forged_or_expired_rejection(tmp_path: Path) -> None:
    """Lease tokens are hashed with SHA-256 and forged/expired/replayed tokens are rejected."""
    sf = _make_sqlite_session_factory(tmp_path)
    now = datetime.now(UTC)
    with sf() as db:
        org = Organization(name="Org Tok", slug="org-tok", status="active")
        db.add(org)
        db.commit()
        db.refresh(org)

        job, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": str(uuid.uuid4()), "prompt": "tok"},
            ),
            organization_id=org.id,
            validate_resources=False,
            now=now,
        )
        claimed = claim_next_jobs(
            db, worker_id="w-tok", limit=1, lease_duration_seconds=30, now=now
        )
        token = get_job_lease_token(claimed[0])
        assert token is not None
        assert claimed[0].lease_token_hash == hashlib.sha256(token.encode("utf-8")).digest()

        # Forged / empty tokens rejected
        assert renew_lease(
            db, job_id=job.id, worker_id="w-tok", lease_duration_seconds=30,
            lease_token="forged-token", now=now,
        ) == (False, False)
        assert complete_job(
            db, job_id=job.id, worker_id="w-tok", lease_token="", now=now,
        ) is False
        assert fail_or_retry_job(
            db, job_id=job.id, worker_id="w-tok", error_category="permanent_failure",
            error_message="err", retry_policy=RetryPolicy(), lease_token="wrong", now=now,
        ) is None
        assert finalize_cancelled_job(
            db, job_id=job.id, worker_id="w-tok", lease_token="wrong", now=now,
        ) is False

        # Expired lease rejected even with valid token
        expired_at = now + timedelta(seconds=61)
        assert renew_lease(
            db, job_id=job.id, worker_id="w-tok", lease_duration_seconds=30,
            lease_token=token, now=expired_at,
        ) == (False, False)

        # Valid completion clears lease_token_hash and blocks replay
        assert complete_job(
            db, job_id=job.id, worker_id="w-tok", lease_token=token, now=now,
        ) is True
        reloaded = db.get(ExecutionJob, job.id)
        assert reloaded is not None and reloaded.lease_token_hash is None
        assert complete_job(
            db, job_id=job.id, worker_id="w-tok", lease_token=token, now=now,
        ) is False


def test_cleanup_revoked_pg_role_refuses_active_principal(tmp_path: Path) -> None:
    """cleanup_revoked_pg_role must refuse to clean up an active or missing principal."""
    sf = _make_sqlite_session_factory(tmp_path)
    with sf() as db:
        org = Organization(name="Org Clean", slug="org-clean", status="active")
        db.add(org)
        db.commit()
        db.refresh(org)

        provision_worker_identity(
            db,
            worker_name="w-clean",
            queue_db_role="aegis_w_clean_q",
            exec_db_role="aegis_w_clean_e",
            organization_ids=[org.id],
        )

        with pytest.raises(ValueError, match="Refusing cleanup for active principal"):
            cleanup_revoked_pg_role(db, db_role="aegis_w_clean_q")

        with pytest.raises(ValueError, match="not found"):
            cleanup_revoked_pg_role(db, db_role="aegis_w_missing")


def test_provision_rejects_silent_reactivation_and_revoked_principal_reuse(
    tmp_path: Path,
) -> None:
    """Revoked workers cannot be silently reactivated and revoked principals cannot be reused."""
    sf = _make_sqlite_session_factory(tmp_path)
    with sf() as db:
        org = Organization(name="Org Re", slug="org-re", status="active")
        db.add(org)
        db.commit()
        db.refresh(org)

        provision_worker_identity(
            db,
            worker_name="w-react",
            queue_db_role="aegis_w_re_q1",
            exec_db_role="aegis_w_re_e1",
            organization_ids=[org.id],
        )
        revoke_worker_identity(db, worker_name="w-react")

        # Silent reactivation rejected
        with pytest.raises(RevokedIdentityReuseError, match="silently reactivate"):
            provision_worker_identity(
                db,
                worker_name="w-react",
                queue_db_role="aegis_w_re_q2",
                exec_db_role="aegis_w_re_e2",
                organization_ids=[org.id],
            )

        # Even with explicit allow_reactivate_worker=True, reusing a revoked principal is rejected
        with pytest.raises(RevokedIdentityReuseError, match="previously revoked principal"):
            provision_worker_identity(
                db,
                worker_name="w-react",
                queue_db_role="aegis_w_re_q1",
                exec_db_role="aegis_w_re_e2",
                organization_ids=[org.id],
                allow_reactivate_worker=True,
            )

        # Explicit reactivation with fresh principals succeeds
        reactivated = provision_worker_identity(
            db,
            worker_name="w-react",
            queue_db_role="aegis_w_re_q2",
            exec_db_role="aegis_w_re_e2",
            organization_ids=[org.id],
            allow_reactivate_worker=True,
        )
        assert reactivated.status == "active"

        # Rotating back to a previously revoked principal is also rejected
        with pytest.raises(RevokedIdentityReuseError, match="previously revoked principal"):
            rotate_worker_principal(
                db,
                worker_name="w-react",
                role_kind="queue",
                new_db_role="aegis_w_re_q1",
            )
