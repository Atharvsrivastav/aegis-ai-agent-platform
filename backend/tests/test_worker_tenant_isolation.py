"""M7.3 Adversarial Verification: Worker Tenant Isolation, Fair Scheduling & Fencing."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.models.agent import AgentDefinition, AgentRun
from app.models.evaluation import EvaluationDataset, EvaluationRun
from app.models.identity import Organization
from app.orchestration.cancellation import finalize_cancelled_job, request_job_cancellation
from app.orchestration.handlers import (
    handle_agent_execution,
    handle_evaluation_execution,
)
from app.orchestration.models import ExecutionJob
from app.orchestration.queue import (
    JobNotFoundError,
    claim_next_jobs,
    complete_job,
    enqueue_job,
    fail_or_retry_job,
    renew_lease,
    retry_job,
    update_job_result_reference,
)
from app.orchestration.recovery import recover_expired_leases
from app.orchestration.retry import RetryPolicy
from app.orchestration.schemas import JobSubmitRequest
from app.orchestration.worker import DurableWorker, WorkerConfig


def _seed_two_orgs(sf: Any) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    """Seed Org A, Org B, Agent A, Agent B, Dataset A."""
    with sf() as db:
        org_a = Organization(name="Worker Org A", slug="worker-org-a", status="active")
        org_b = Organization(name="Worker Org B", slug="worker-org-b", status="active")
        db.add_all([org_a, org_b])
        db.flush()

        agent_a = AgentDefinition(
            organization_id=org_a.id,
            name="agent-a",
            model_provider="test",
            model_name="test-model-v1",
            system_prompt="Alpha",
            configuration={},
        )
        agent_b = AgentDefinition(
            organization_id=org_b.id,
            name="agent-b",
            model_provider="test",
            model_name="test-model-v1",
            system_prompt="Beta",
            configuration={},
        )
        ds_a = EvaluationDataset(
            organization_id=org_a.id,
            name="ds-a",
            version=1,
        )
        db.add_all([agent_a, agent_b, ds_a])
        db.commit()
        return org_a.id, org_b.id, agent_a.id, agent_b.id, ds_a.id


@pytest.mark.anyio
async def test_worker_rejects_forged_payload_foreign_resources_and_inactive_org(
    test_settings: Settings,
) -> None:
    """Handlers fail closed on forged org_id, foreign agent/dataset/eval_run, and inactive org."""
    app = create_app(test_settings)
    with TestClient(app):
        Base.metadata.create_all(bind=cast(Any, app).state.engine)
        sf = cast(Any, app).state.session_factory
        org_a_id, org_b_id, agent_a_id, agent_b_id, ds_a_id = _seed_two_orgs(sf)

        with sf() as db:
            # 1. Forged organization_id inside job.payload -> rejected by extra="forbid"
            forged_job = ExecutionJob(
                organization_id=org_b_id,
                job_type="agent_execution",
                status="running",
                worker_id="w-test",
                payload={
                    "agent_id": str(agent_a_id),
                    "prompt": "forged",
                    "organization_id": str(org_a_id),
                },
            )
            db.add(forged_job)
            db.commit()
            db.refresh(forged_job)
            out_forged = await handle_agent_execution(db, test_settings, forged_job)
            assert out_forged.succeeded is False
            assert out_forged.error_category == "validation_error"

            # 2. Foreign-org agent_id in agent_execution -> permanent_failure, zero runs created
            foreign_agent_job = ExecutionJob(
                organization_id=org_b_id,
                job_type="agent_execution",
                status="running",
                worker_id="w-test",
                payload={"agent_id": str(agent_a_id), "prompt": "steal"},
            )
            db.add(foreign_agent_job)
            db.commit()
            db.refresh(foreign_agent_job)
            out_foreign_agent = await handle_agent_execution(db, test_settings, foreign_agent_job)
            assert out_foreign_agent.succeeded is False
            assert out_foreign_agent.error_category == "permanent_failure"
            assert db.query(AgentRun).count() == 0

            # 3. Foreign-org dataset_id in evaluation_execution -> permanent_failure
            foreign_ds_job = ExecutionJob(
                organization_id=org_b_id,
                job_type="evaluation_execution",
                status="running",
                worker_id="w-test",
                payload={"dataset_id": str(ds_a_id), "agent_id": str(agent_b_id)},
            )
            db.add(foreign_ds_job)
            db.commit()
            db.refresh(foreign_ds_job)
            out_foreign_ds = await handle_evaluation_execution(db, test_settings, foreign_ds_job)
            assert out_foreign_ds.succeeded is False
            assert out_foreign_ds.error_category == "permanent_failure"

            # 4. Mismatched / foreign evaluation_run_id in result_reference -> permanent_failure
            eval_run_a = EvaluationRun(
                organization_id=org_a_id,
                dataset_id=ds_a_id,
                agent_id=agent_a_id,
                status="running",
                dataset_version=1,
                agent_snapshot={"id": str(agent_a_id)},
                evaluator_config={},
                total_cases=1,
            )
            db.add(eval_run_a)
            db.commit()
            db.refresh(eval_run_a)

            tampered_res_job = ExecutionJob(
                organization_id=org_b_id,
                job_type="evaluation_execution",
                status="running",
                worker_id="w-test",
                payload={"dataset_id": str(ds_a_id), "agent_id": str(agent_b_id)},
                result_reference={"evaluation_run_id": str(eval_run_a.id)},
            )
            db.add(tampered_res_job)
            db.commit()
            db.refresh(tampered_res_job)
            out_tampered = await handle_evaluation_execution(db, test_settings, tampered_res_job)
            assert out_tampered.succeeded is False
            assert out_tampered.error_category == "permanent_failure"

            # 5. Suspended organization fails closed at worker boundary
            org_a = db.get(Organization, org_a_id)
            assert org_a is not None
            org_a.status = "suspended"
            db.commit()
            suspended_job = ExecutionJob(
                organization_id=org_a_id,
                job_type="agent_execution",
                status="running",
                worker_id="w-test",
                payload={"agent_id": str(agent_a_id), "prompt": "hi"},
            )
            db.add(suspended_job)
            db.commit()
            db.refresh(suspended_job)
            out_susp = await handle_agent_execution(db, test_settings, suspended_job)
            assert out_susp.succeeded is False
            assert out_susp.error_category == "permanent_failure"

            # 6. Legacy organization fails closed at worker boundary
            legacy_org = Organization(
                name="Legacy", slug="legacy-default", status="active", is_legacy=True
            )
            db.add(legacy_org)
            db.flush()
            legacy_job = ExecutionJob(
                organization_id=legacy_org.id,
                job_type="agent_execution",
                status="running",
                worker_id="w-test",
                payload={"agent_id": str(agent_a_id), "prompt": "legacy"},
            )
            db.add(legacy_job)
            db.commit()
            db.refresh(legacy_job)
            out_leg = await handle_agent_execution(db, test_settings, legacy_job)
            assert out_leg.succeeded is False
            assert out_leg.error_category == "permanent_failure"


def test_fair_scheduling_per_org_cap_and_cross_tenant_control(
    test_settings: Settings,
) -> None:
    """Verify per-org concurrency cap, uneven workload fairness, and org-scoped cancel/retry."""
    app = create_app(test_settings)
    with TestClient(app):
        Base.metadata.create_all(bind=cast(Any, app).state.engine)
        sf = cast(Any, app).state.session_factory
        org_a_id, org_b_id, agent_a_id, agent_b_id, _ = _seed_two_orgs(sf)
        now = datetime.now(UTC)

        with sf() as db:
            # Org A submits 6 high-priority jobs; Org B submits 2 normal-priority jobs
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
            b_jobs: list[ExecutionJob] = []
            for i in range(2):
                jb, _ = enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(agent_b_id), "prompt": f"b-{i}"},
                        priority=0,
                    ),
                    organization_id=org_b_id,
                    now=now,
                )
                b_jobs.append(jb)

            # Claim up to 4 jobs with max_concurrent_jobs_per_org=2:
            # Must claim 2 from Org A and 2 from Org B (no starvation!)
            claimed = claim_next_jobs(
                db,
                worker_id="w-fair",
                limit=4,
                max_concurrent_jobs_per_org=2,
                now=now,
            )
            assert len(claimed) == 4
            claimed_a = [j for j in claimed if j.organization_id == org_a_id]
            claimed_b = [j for j in claimed if j.organization_id == org_b_id]
            assert len(claimed_a) == 2
            assert len(claimed_b) == 2

            # While Org A has 2 running jobs, another claim with cap=2 cannot claim more A jobs
            claimed_more = claim_next_jobs(
                db,
                worker_id="w-fair-2",
                limit=4,
                max_concurrent_jobs_per_org=2,
                now=now,
            )
            assert claimed_more == []

            # Cross-tenant cancellation & DLQ retry rejected with JobNotFoundError
            with pytest.raises(JobNotFoundError):
                request_job_cancellation(db, b_jobs[0].id, organization_id=org_a_id, now=now)

            # Expire lease on claimed_b[0], recover, and verify stale worker is fenced
            later = now + timedelta(seconds=120)
            recovered = recover_expired_leases(
                db,
                retry_policy=RetryPolicy(base_delay_seconds=1.0, jitter_ratio=0.0),
                now=later,
            )
            assert len(recovered) == 4
            # Ownership preserved on all recovered jobs
            for rj in recovered:
                if rj.id in {j.id for j in claimed_b}:
                    assert rj.organization_id == org_b_id
                else:
                    assert rj.organization_id == org_a_id

            stale_ok, _ = renew_lease(
                db,
                job_id=claimed_b[0].id,
                worker_id="w-fair",
                lease_duration_seconds=60,
                now=later,
            )
            assert stale_ok is False
            assert complete_job(db, job_id=claimed_b[0].id, worker_id="w-fair", now=later) is False
            assert (
                update_job_result_reference(
                    db,
                    job_id=claimed_b[0].id,
                    worker_id="w-fair",
                    result_reference={"tampered": True},
                    now=later,
                )
                is False
            )
            assert (
                finalize_cancelled_job(
                    db, job_id=claimed_b[0].id, worker_id="w-fair", now=later
                )
                is False
            )

            # Force claimed_b[0] to dead_letter and verify Org A cannot retry it
            claimed_b[0].status = "running"
            claimed_b[0].worker_id = "w-dlq"
            claimed_b[0].max_attempts = 1
            claimed_b[0].attempts = 1
            db.commit()
            fail_or_retry_job(
                db,
                job_id=claimed_b[0].id,
                worker_id="w-dlq",
                error_category="transient_provider_error",
                error_message="boom",
                retry_policy=RetryPolicy(),
                now=later,
            )
            with pytest.raises(JobNotFoundError):
                retry_job(db, claimed_b[0].id, organization_id=org_a_id, now=later)


@pytest.mark.anyio
async def test_durable_worker_enforces_per_org_cap_end_to_end(
    test_settings: Settings,
) -> None:
    """DurableWorker dispatches at most max_concurrent_jobs_per_org per org in run_once()."""
    app = create_app(test_settings)
    with TestClient(app):
        Base.metadata.create_all(bind=cast(Any, app).state.engine)
        sf = cast(Any, app).state.session_factory
        org_a_id, _, agent_a_id, _, _ = _seed_two_orgs(sf)

        with sf() as db:
            for i in range(4):
                enqueue_job(
                    db,
                    JobSubmitRequest(
                        job_type="agent_execution",
                        payload={"agent_id": str(agent_a_id), "prompt": f"cap-{i}"},
                    ),
                    organization_id=org_a_id,
                )

        worker = DurableWorker(
            sf,
            test_settings,
            config=WorkerConfig(
                worker_id="w-cap-e2e",
                max_concurrent_jobs=4,
                max_concurrent_jobs_per_org=2,
            ),
        )
        dispatched1 = await worker.run_once()
        assert dispatched1 == 2
        await worker.shutdown()

        # Second cycle claims and completes the remaining 2
        worker2 = DurableWorker(
            sf,
            test_settings,
            config=WorkerConfig(
                worker_id="w-cap-e2e-2",
                max_concurrent_jobs=4,
                max_concurrent_jobs_per_org=2,
            ),
        )
        dispatched2 = await worker2.run_once()
        assert dispatched2 == 2
        await worker2.shutdown()

        with sf() as db:
            jobs = list(
                db.scalars(
                    select(ExecutionJob).where(ExecutionJob.organization_id == org_a_id)
                ).all()
            )
            assert len(jobs) == 4
            assert all(j.status == "succeeded" for j in jobs)
