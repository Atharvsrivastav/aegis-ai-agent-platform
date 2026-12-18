"""Unit and worker-runtime tests for Milestone 5 durable job orchestration."""

import asyncio
import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.orchestration.cancellation import request_job_cancellation
from app.orchestration.models import ExecutionJob
from app.orchestration.queue import (
    claim_next_jobs,
    complete_job,
    enqueue_job,
    fail_or_retry_job,
    get_job_lease_token,
    renew_lease,
)
from app.orchestration.recovery import recover_expired_leases
from app.orchestration.retry import (
    RetryPolicy,
    classify_runtime_error_category,
    compute_backoff_seconds,
    is_retryable_category,
)
from app.orchestration.schemas import JobSubmitRequest
from app.orchestration.states import InvalidJobTransitionError, validate_job_transition
from app.orchestration.worker import DurableWorker, WorkerConfig


def test_jobs_endpoints_require_api_key(client: TestClient) -> None:
    """All /api/v1/jobs endpoints must reject missing API keys."""
    unauth = TestClient(client.app)
    assert unauth.get("/api/v1/jobs").status_code == 401
    assert unauth.get("/api/v1/jobs/metrics").status_code == 401
    assert unauth.get("/api/v1/jobs/dead-letter").status_code == 401
    assert (
        unauth.post(
            "/api/v1/jobs",
            json={
                "job_type": "agent_execution",
                "payload": {"agent_id": str(uuid.uuid4()), "prompt": "hi"},
            },
        ).status_code
        == 401
    )


def test_state_transitions_and_retry_classification() -> None:
    """Verify legal transitions, backoff math, jitter bounds, and error taxonomy."""
    validate_job_transition("queued", "running")
    validate_job_transition("running", "retrying")
    validate_job_transition("retrying", "running")
    validate_job_transition("running", "dead_letter")

    with pytest.raises(InvalidJobTransitionError):
        validate_job_transition("succeeded", "cancelled")
    with pytest.raises(InvalidJobTransitionError):
        validate_job_transition("cancelled", "running")

    # Backoff without jitter: min(2 * 2^(attempt-1), 10)
    assert compute_backoff_seconds(1, base_delay=2.0, max_delay=10.0, jitter_ratio=0.0) == 2.0
    assert compute_backoff_seconds(2, base_delay=2.0, max_delay=10.0, jitter_ratio=0.0) == 4.0
    assert compute_backoff_seconds(3, base_delay=2.0, max_delay=10.0, jitter_ratio=0.0) == 8.0
    assert compute_backoff_seconds(4, base_delay=2.0, max_delay=10.0, jitter_ratio=0.0) == 10.0

    # Jitter bounds
    rng = random.Random(42)
    for _ in range(20):
        delay = compute_backoff_seconds(
            2, base_delay=2.0, max_delay=60.0, jitter_ratio=0.25, rng=rng
        )
        assert 4.0 <= delay <= 5.0

    assert is_retryable_category("transient_provider_error") is True
    assert is_retryable_category("provider_rate_limited") is True
    assert is_retryable_category("provider_timeout") is True
    assert is_retryable_category("worker_interrupted") is True
    assert is_retryable_category("database_transient_error") is True

    assert is_retryable_category("provider_auth_error") is False
    assert is_retryable_category("validation_error") is False
    assert is_retryable_category("tool_permission_denied") is False
    assert is_retryable_category("budget_exceeded") is False
    assert is_retryable_category("permanent_failure") is False

    assert (
        classify_runtime_error_category("provider_error", "429 rate limit exceeded")
        == "provider_rate_limited"
    )
    assert classify_runtime_error_category("timeout") == "provider_timeout"
    assert classify_runtime_error_category("provider_auth_error") == "provider_auth_error"


def test_job_submission_idempotency_and_payload_validation(client: TestClient) -> None:
    """POST /api/v1/jobs returns 202, deduplicates idempotency_key, and validates payloads."""
    aid = client.post(
        "/api/v1/agents",
        json={
            "name": "job-submit-agent",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "Be concise.",
        },
    ).json()["id"]
    r1 = client.post(
        "/api/v1/jobs",
        json={
            "job_type": "agent_execution",
            "payload": {"agent_id": aid, "prompt": "Hello durable world"},
            "idempotency_key": "idem-key-1",
            "priority": 5,
        },
    )
    assert r1.status_code == 202
    d1 = r1.json()
    assert d1["status"] == "queued"
    assert d1["status_url"] == f"/api/v1/jobs/{d1['job_id']}"

    # Duplicate idempotency_key returns the same job_id
    r2 = client.post(
        "/api/v1/jobs",
        json={
            "job_type": "agent_execution",
            "payload": {"agent_id": aid, "prompt": "Hello durable world"},
            "idempotency_key": "idem-key-1",
        },
    )
    assert r2.status_code == 202
    assert r2.json()["job_id"] == d1["job_id"]

    # Extra unknown keys in payload must be rejected
    bad = client.post(
        "/api/v1/jobs",
        json={
            "job_type": "agent_execution",
            "payload": {"agent_id": aid, "prompt": "hi", "api_key": "secret"},
        },
    )
    assert bad.status_code == 422


def test_scheduling_priority_lease_recovery_and_dead_letter(client: TestClient) -> None:
    """Verify priority ordering, scheduled_at gating, lease fencing, recovery, and DLQ."""
    sf = cast(Any, client.app).state.session_factory
    org_id = uuid.UUID(client.get("/api/v1/auth/me").json()["active_organization_id"])
    now = datetime.now(UTC)

    with sf() as db:
        low, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": str(uuid.uuid4()), "prompt": "low"},
                priority=1,
            ),
            organization_id=org_id,
            validate_resources=False,
            now=now,
        )
        high, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": str(uuid.uuid4()), "prompt": "high"},
                priority=10,
            ),
            organization_id=org_id,
            validate_resources=False,
            now=now,
        )
        future, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": str(uuid.uuid4()), "prompt": "future"},
                priority=100,
                scheduled_at=now + timedelta(minutes=10),
            ),
            organization_id=org_id,
            validate_resources=False,
            now=now,
        )
        assert future.status == "scheduled"

        # Claim 1 -> must pick high priority, not future or low
        claimed1 = claim_next_jobs(db, worker_id="w-1", limit=1, now=now)
        assert [j.id for j in claimed1] == [high.id]
        assert claimed1[0].attempts == 1
        assert claimed1[0].worker_id == "w-1"

        # Non-owning worker cannot renew or complete
        ok_renew, _ = renew_lease(
            db, job_id=high.id, worker_id="w-stale", lease_duration_seconds=60, now=now
        )
        assert ok_renew is False
        assert complete_job(db, job_id=high.id, worker_id="w-stale", now=now) is False

        # Owning worker renews lease
        tok1 = get_job_lease_token(claimed1[0])
        ok_own, cancel_req = renew_lease(
            db,
            job_id=high.id,
            worker_id="w-1",
            lease_duration_seconds=30,
            lease_token=tok1,
            now=now,
        )
        assert ok_own is True
        assert cancel_req is False

        # Simulate lease expiration -> recover_expired_leases transitions to retrying
        later = now + timedelta(seconds=60)
        recovered = recover_expired_leases(
            db,
            retry_policy=RetryPolicy(
                base_delay_seconds=1.0, max_delay_seconds=5.0, jitter_ratio=0.0
            ),
            now=later,
        )
        assert [j.id for j in recovered] == [high.id]
        assert recovered[0].status == "retrying"
        assert recovered[0].last_error_category == "worker_interrupted"

        # Stale worker w-1 cannot complete recovered job
        assert (
            complete_job(db, job_id=high.id, worker_id="w-1", lease_token=tok1, now=later)
            is False
        )

        # Exhaust max_attempts on low job -> dead_letter
        claimed_low = claim_next_jobs(db, worker_id="w-2", limit=1, now=now)
        assert [j.id for j in claimed_low] == [low.id]
        tok_low = get_job_lease_token(claimed_low[0])
        policy = RetryPolicy(base_delay_seconds=1.0, max_delay_seconds=5.0, jitter_ratio=0.0)
        for attempt_idx in range(2):
            fail_or_retry_job(
                db,
                job_id=low.id,
                worker_id="w-2",
                error_category="transient_provider_error",
                error_message="upstream 503",
                retry_policy=policy,
                lease_token=tok_low,
                now=now + timedelta(seconds=attempt_idx * 10),
            )
            next_claimed = claim_next_jobs(
                db, worker_id="w-2", limit=1, now=now + timedelta(seconds=(attempt_idx + 1) * 10)
            )
            tok_low = get_job_lease_token(next_claimed[0])
        final_status = fail_or_retry_job(
            db,
            job_id=low.id,
            worker_id="w-2",
            error_category="transient_provider_error",
            error_message="upstream 503",
            retry_policy=policy,
            lease_token=tok_low,
            now=now + timedelta(seconds=20),
        )
        assert final_status == "dead_letter"

    # Inspect dead-letter via API and retry it
    dl_list = client.get("/api/v1/jobs/dead-letter").json()
    assert dl_list["total"] == 1
    assert dl_list["items"][0]["id"] == str(low.id)

    dl_detail = client.get(f"/api/v1/jobs/dead-letter/{low.id}")
    assert dl_detail.status_code == 200

    retried = client.post(f"/api/v1/jobs/{low.id}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "queued"
    assert retried.json()["attempts"] == 0


def test_cancellation_immediate_cooperative_and_idempotent(client: TestClient) -> None:
    """Verify immediate cancellation, cooperative running cancellation, and 409 on terminal."""
    sf = cast(Any, client.app).state.session_factory
    org_id = uuid.UUID(client.get("/api/v1/auth/me").json()["active_organization_id"])
    aid = client.post(
        "/api/v1/agents",
        json={
            "name": "cancel-job-agent",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "Be concise.",
        },
    ).json()["id"]

    # Queued job cancels immediately
    q_resp = client.post(
        "/api/v1/jobs",
        json={
            "job_type": "agent_execution",
            "payload": {"agent_id": aid, "prompt": "cancel me"},
        },
    ).json()
    c1 = client.post(f"/api/v1/jobs/{q_resp['job_id']}/cancel")
    assert c1.status_code == 200
    assert c1.json()["status"] == "cancelled"

    # Repeated cancel is idempotent
    c2 = client.post(f"/api/v1/jobs/{q_resp['job_id']}/cancel")
    assert c2.status_code == 200
    assert c2.json()["status"] == "cancelled"

    # Running job gets cancel_requested=True and heartbeat sees it
    with sf() as db:
        j, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": str(uuid.uuid4()), "prompt": "running"},
            ),
            organization_id=org_id,
            validate_resources=False,
        )
        claimed_cancel = claim_next_jobs(db, worker_id="w-cancel", limit=1)
        tok_cancel = get_job_lease_token(claimed_cancel[0])
        cancelled = request_job_cancellation(db, j.id, organization_id=org_id)
        assert cancelled.status == "running"
        assert cancelled.cancel_requested is True
        valid, cancel_req = renew_lease(
            db,
            job_id=j.id,
            worker_id="w-cancel",
            lease_duration_seconds=60,
            lease_token=tok_cancel,
        )
        assert valid is True
        assert cancel_req is True

        # Complete another job and verify retroactive cancel returns 409
        j_done, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": str(uuid.uuid4()), "prompt": "done"},
            ),
            organization_id=org_id,
            validate_resources=False,
        )
        claimed_done = claim_next_jobs(db, worker_id="w-done", limit=1)
        complete_job(
            db,
            job_id=j_done.id,
            worker_id="w-done",
            lease_token=get_job_lease_token(claimed_done[0]),
        )

    c_done = client.post(f"/api/v1/jobs/{j_done.id}/cancel")
    assert c_done.status_code == 409


@pytest.mark.anyio
async def test_durable_worker_executes_agent_and_evaluation_jobs(
    client: TestClient,
    test_settings: Settings,
) -> None:
    """Verify DurableWorker executes agent & evaluation jobs, tool guardrails, and shutdown."""
    sf = cast(Any, client.app).state.session_factory
    if True:

        agent_resp = client.post(
            "/api/v1/agents",
            json={
                "name": "worker-agent",
                "model_provider": "test",
                "model_name": "test-model-v1",
                "system_prompt": "Be concise.",
            },
        )
        assert agent_resp.status_code == 201
        agent_id = agent_resp.json()["id"]

        # Submit agent_execution job
        job1_resp = client.post(
            "/api/v1/jobs",
            json={
                "job_type": "agent_execution",
                "payload": {"agent_id": agent_id, "prompt": "Say hello"},
            },
        )
        assert job1_resp.status_code == 202
        job1_id = job1_resp.json()["job_id"]

        # Create evaluation dataset + case and submit evaluation_execution job
        ds_id = client.post(
            "/api/v1/evaluations/datasets",
            json={"name": "worker-eval-ds"},
        ).json()["id"]
        client.post(
            f"/api/v1/evaluations/datasets/{ds_id}/cases",
            json={"case_key": "k1", "input_prompt": "Prompt 1"},
        )
        job2_resp = client.post(
            "/api/v1/jobs",
            json={
                "job_type": "evaluation_execution",
                "payload": {"dataset_id": ds_id, "agent_id": agent_id},
            },
        )
        assert job2_resp.status_code == 202
        job2_id = job2_resp.json()["job_id"]

        # Run DurableWorker for one cycle and drain cleanly
        worker = DurableWorker(
            sf,
            test_settings,
            config=WorkerConfig(
                worker_id="test-worker-1",
                max_concurrent_jobs=2,
                heartbeat_interval_seconds=0.5,
                lease_duration_seconds=30,
                shutdown_grace_seconds=10.0,
            ),
        )
        dispatched = await worker.run_once()
        assert dispatched == 2
        worker.request_shutdown()
        await worker.shutdown()

        j1 = client.get(f"/api/v1/jobs/{job1_id}").json()
        assert j1["status"] == "succeeded"
        assert j1["result_reference"]["agent_run_id"] is not None
        assert j1["result_reference"]["trace_id"] is not None

        j2 = client.get(f"/api/v1/jobs/{job2_id}").json()
        assert j2["status"] == "succeeded"
        assert j2["result_reference"]["evaluation_run_id"] is not None
        assert j2["result_reference"]["evaluation_status"] == "completed"

        # Tool guardrail still enforced when executed via worker
        blocked_agent = client.post(
            "/api/v1/agents",
            json={
                "name": "worker-blocked-tool-agent",
                "model_provider": "test",
                "model_name": "test-model-v1",
                "system_prompt": "Call tool.",
                "configuration": {"test_behavior": "tool_call"},
            },
        ).json()["id"]
        j_tool = client.post(
            "/api/v1/jobs",
            json={
                "job_type": "agent_execution",
                "payload": {
                    "agent_id": blocked_agent,
                    "prompt": "Call echo",
                    "context": {"tool_name": "echo", "tool_args": {"message": "nope"}},
                },
            },
        ).json()["job_id"]
        assert await worker.run_once() == 0  # shutdown was requested
        worker2 = DurableWorker(
            sf,
            test_settings,
            config=WorkerConfig(worker_id="test-worker-2"),
        )
        assert await worker2.run_once() == 1
        await asyncio.sleep(0)
        await worker2.shutdown()

        j_tool_data = client.get(f"/api/v1/jobs/{j_tool}").json()
        assert j_tool_data["status"] == "failed"
        assert j_tool_data["last_error_category"] == "tool_permission_denied"

        metrics = client.get("/api/v1/jobs/metrics").json()
        assert metrics["total_jobs"] == 3
        assert metrics["succeeded"] == 2
        assert metrics["failed"] == 1

        # Sanity check DB record exists
        with sf() as db:
            assert db.get(ExecutionJob, uuid.UUID(job1_id)) is not None

        # Verify worker heartbeat fleet endpoint reflects stopped worker
        fleet = client.get("/api/v1/jobs/workers").json()
        assert len(fleet["workers"]) >= 1
        assert fleet["healthy_workers"] == 0


@pytest.mark.anyio
async def test_evaluation_resumption_and_agent_idempotent_retry(
    client: TestClient,
    test_settings: Settings,
) -> None:
    """Interrupted evaluation jobs resume the same EvaluationRun without duplicating results."""
    from app.models.agent import AgentRun
    from app.models.evaluation import EvaluationResult, EvaluationRun
    from app.orchestration.handlers import (
        handle_agent_execution,
        handle_evaluation_execution,
    )

    sf = cast(Any, client.app).state.session_factory
    agent_id = client.post(
        "/api/v1/agents",
        json={
            "name": "resume-eval-agent",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "Be concise.",
        },
    ).json()["id"]

    ds_id = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "resume-eval-ds"},
    ).json()["id"]
    for i in range(3):
        client.post(
            f"/api/v1/evaluations/datasets/{ds_id}/cases",
            json={"case_key": f"r{i}", "input_prompt": f"Resume prompt {i}"},
        )

    # Simulate an EvaluationRun that completed 1 case and wrote 2 unexecuted placeholders
    org_id = uuid.UUID(client.get("/api/v1/auth/me").json()["active_organization_id"])
    with sf() as db:
        job, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="evaluation_execution",
                payload={"dataset_id": ds_id, "agent_id": agent_id},
            ),
            organization_id=org_id,
        )
        claim_next_jobs(db, worker_id="w-resume", limit=1)

        from app.models.evaluation import EvaluationCase

        cases = list(
            db.query(EvaluationCase)
            .filter(EvaluationCase.dataset_id == uuid.UUID(ds_id))
            .order_by(EvaluationCase.case_key.asc())
            .all()
        )
        eval_run = EvaluationRun(
            organization_id=org_id,
            dataset_id=uuid.UUID(ds_id),
            agent_id=uuid.UUID(agent_id),
            status="partial_failure",
            dataset_version=1,
            agent_snapshot={"id": agent_id},
            evaluator_config={},
            total_cases=3,
            completed_cases=1,
            passed_cases=1,
            failed_cases=2,
            pass_rate=0.3333,
            total_tokens=60,
        )
        db.add(eval_run)
        db.commit()
        db.refresh(eval_run)

        existing_agent_run = AgentRun(
            organization_id=org_id,
            agent_id=uuid.UUID(agent_id),
            status="completed",
            input={"prompt": "Resume prompt 0", "context": {}},
        )
        db.add(existing_agent_run)
        db.commit()
        db.refresh(existing_agent_run)

        # Case 0 executed, Cases 1 & 2 are unexecuted placeholders
        db.add(
            EvaluationResult(
                evaluation_run_id=eval_run.id,
                case_id=cases[0].id,
                agent_run_id=existing_agent_run.id,
                passed=True,
                details={"executed": True},
            )
        )
        for idx in (1, 2):
            db.add(
                EvaluationResult(
                    evaluation_run_id=eval_run.id,
                    case_id=cases[idx].id,
                    agent_run_id=None,
                    passed=False,
                    details={"executed": False},
                )
            )
        job.result_reference = {"evaluation_run_id": str(eval_run.id)}
        db.commit()
        db.refresh(job)

        outcome = await handle_evaluation_execution(db, test_settings, job)
        assert outcome.succeeded is True
        assert outcome.result_reference is not None
        assert outcome.result_reference["evaluation_run_id"] == str(eval_run.id)

        resumed_run = db.get(EvaluationRun, eval_run.id)
        assert resumed_run is not None
        assert resumed_run.status == "completed"
        assert resumed_run.completed_cases == 3
        assert resumed_run.passed_cases == 3
        # Case 0 kept its original agent_run_id without re-execution
        c0_res = (
            db.query(EvaluationResult)
            .filter(
                EvaluationResult.evaluation_run_id == eval_run.id,
                EvaluationResult.case_id == cases[0].id,
            )
            .one()
        )
        assert c0_res.agent_run_id == existing_agent_run.id

        # AgentRun idempotent short-circuit: completed AgentRun in result_reference skips LLM
        agent_job, _ = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="agent_execution",
                payload={"agent_id": agent_id, "prompt": "Already done"},
            ),
            organization_id=org_id,
        )
        claim_next_jobs(db, worker_id="w-agent-idem", limit=1)
        agent_job.result_reference = {"agent_run_id": str(existing_agent_run.id)}
        db.commit()
        db.refresh(agent_job)

        before_count = db.query(AgentRun).count()
        a_outcome = await handle_agent_execution(db, test_settings, agent_job)
        after_count = db.query(AgentRun).count()
        assert a_outcome.succeeded is True
        assert a_outcome.result_reference is not None
        assert a_outcome.result_reference["agent_run_id"] == str(existing_agent_run.id)
        assert after_count == before_count
