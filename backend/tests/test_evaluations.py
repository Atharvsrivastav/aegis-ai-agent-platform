"""Tests for Milestone 4 Output Evaluation, Judge Isolation, and Failure Analysis."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.db.base import Base
from app.evaluations.deterministic import DeterministicAssertions, evaluate_deterministic
from app.evaluations.judge import JudgeConfig, build_judge_agent, run_llm_judge
from app.evaluations.taxonomy import classify_failure
from app.main import create_app
from app.models.evaluation import EvaluationResult, EvaluationRun
from app.schemas.evaluation import EvaluationRunCreateRequest
from app.services.evaluation_service import run_evaluation_suite
from tests.auth_helpers import authenticate_test_client


def _register_agent(
    client: TestClient,
    name: str,
    *,
    configuration: dict[str, object] | None = None,
) -> str:
    payload: dict[str, object] = {
        "name": name,
        "model_provider": "test",
        "model_name": "test-model-v1",
        "system_prompt": "Be concise.",
    }
    if configuration is not None:
        payload["configuration"] = configuration
    resp = client.post("/api/v1/agents", json=payload)
    assert resp.status_code == 201
    return str(resp.json()["id"])


def test_evaluation_endpoints_require_api_key(test_settings: Settings) -> None:
    """All /api/v1/evaluations/* endpoints must fail closed with 401 without X-API-Key."""
    app = create_app(test_settings)
    with TestClient(app) as unauth:
        Base.metadata.create_all(bind=app.state.engine)
        did = str(uuid.uuid4())
        rid = str(uuid.uuid4())
        aid = str(uuid.uuid4())
        assert unauth.get("/api/v1/evaluations/datasets").status_code == 401
        assert (
            unauth.post("/api/v1/evaluations/datasets", json={"name": "ds"}).status_code
            == 401
        )
        assert unauth.get(f"/api/v1/evaluations/datasets/{did}").status_code == 401
        assert unauth.get("/api/v1/evaluations/runs").status_code == 401
        assert unauth.get(f"/api/v1/evaluations/runs/{rid}").status_code == 401
        assert unauth.get(f"/api/v1/evaluations/agents/{aid}/metrics").status_code == 401


def test_dataset_versioning_immutability_and_isolation(client: TestClient) -> None:
    """Datasets lock on evaluation run, version cleanly, and never leak ground truth."""
    ds = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "core-qa", "description": "Core QA v1"},
    ).json()
    assert ds["version"] == 1
    assert ds["is_immutable"] is False

    case = client.post(
        f"/api/v1/evaluations/datasets/{ds['id']}/cases",
        json={
            "case_key": "q1",
            "input_prompt": "Explain AEGIS.",
            "input_context": {"topic": "security"},
            "expected_output": {"secret_ground_truth": "DO_NOT_LEAK_TO_AGENT"},
            "assertions": {
                "required_fields": ["summary", "answer"],
                "required_keywords": ["Deterministic"],
                "min_confidence": 0.9,
            },
        },
    ).json()
    assert case["case_key"] == "q1"

    # Update case while still mutable
    patch_resp = client.patch(
        f"/api/v1/evaluations/datasets/{ds['id']}/cases/{case['id']}",
        json={"input_prompt": "Explain AEGIS reliability."},
    )
    assert patch_resp.status_code == 200

    agent_id = _register_agent(client, "eval-target-agent")
    eval_run = client.post(
        "/api/v1/evaluations/runs",
        json={"dataset_id": ds["id"], "agent_id": agent_id},
    )
    assert eval_run.status_code == 201
    run_data = eval_run.json()
    assert run_data["status"] == "completed"
    assert run_data["total_cases"] == 1
    # expected_output does not match test model output, so deterministic check fails
    assert run_data["passed_cases"] == 0
    assert run_data["failed_cases"] == 1
    assert run_data["results"][0]["failure_category"] == "evaluator_assertion_failed"

    # Verify expected_output / assertions NEVER leaked into AgentRun.input
    agent_run_id = run_data["results"][0]["agent_run_id"]
    agent_run = client.get(f"/api/v1/agents/runs/{agent_run_id}").json()
    assert "DO_NOT_LEAK_TO_AGENT" not in str(agent_run["input"])
    assert agent_run["input"] == {
        "prompt": "Explain AEGIS reliability.",
        "context": {"topic": "security"},
    }

    # Dataset is now immutable -> POST/PATCH/DELETE must return 409 Conflict
    assert (
        client.post(
            f"/api/v1/evaluations/datasets/{ds['id']}/cases",
            json={"case_key": "q2", "input_prompt": "Blocked"},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/v1/evaluations/datasets/{ds['id']}/cases/{case['id']}",
            json={"input_prompt": "Blocked"},
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"/api/v1/evaluations/datasets/{ds['id']}/cases/{case['id']}"
        ).status_code
        == 409
    )

    # Creating v2 copying cases from v1 produces a mutable v2
    v2 = client.post(
        "/api/v1/evaluations/datasets/core-qa/versions",
        json={"copy_from_version": 1, "description": "Core QA v2"},
    )
    assert v2.status_code == 201
    assert v2.json()["version"] == 2
    assert v2.json()["is_immutable"] is False
    assert v2.json()["case_count"] == 1


def test_deterministic_evaluators() -> None:
    """Verify deterministic schema, keyword, exact_answer, latency, and token checks."""
    res = evaluate_deterministic(
        output={
            "summary": "Summary ok",
            "answer": "AEGIS enforces security.",
            "confidence": 0.92,
            "metadata": {},
        },
        expected_output=None,
        assertions=DeterministicAssertions(
            required_fields=["summary", "answer"],
            required_keywords=["security"],
            forbidden_keywords=["password"],
            min_confidence=0.9,
            max_latency_ms=500.0,
            max_tokens=100,
        ),
        latency_ms=120.0,
        total_tokens=60,
    )
    assert res.passed is True
    assert str(res.score) == "1.0000"


@pytest.mark.anyio
async def test_judge_has_zero_tools_and_blocks_tool_calls(
    test_settings: Settings,
) -> None:
    """LLM-as-judge must register zero tools and fail safely on tool-call attempts."""
    judge_agent = build_judge_agent(
        settings=test_settings,
        judge_config=JudgeConfig(enabled=True, model_provider="test"),
    )
    assert len(judge_agent._function_toolset.tools) == 0

    outcome = await run_llm_judge(
        settings=test_settings,
        judge_config=JudgeConfig(
            enabled=True,
            model_provider="test",
            test_behavior="tool_call",
        ),
        input_prompt="Prompt",
        agent_output={"summary": "s", "answer": "a", "confidence": 0.9, "metadata": {}},
        expected_output=None,
    )
    assert outcome.succeeded is False
    assert outcome.verdict is None


@pytest.mark.anyio
async def test_judge_timeout_and_budget(test_settings: Settings) -> None:
    """Judge timeouts and errors must fail without fabricating scores."""
    slow_outcome = await run_llm_judge(
        settings=test_settings,
        judge_config=JudgeConfig(
            enabled=True,
            model_provider="test",
            timeout_seconds=1,
            test_behavior="slow",
        ),
        input_prompt="Prompt",
        agent_output={"summary": "s", "answer": "a", "confidence": 0.9, "metadata": {}},
        expected_output=None,
    )
    assert slow_outcome.succeeded is False
    assert slow_outcome.verdict is None
    assert "timed out" in (slow_outcome.error_message or "")


def test_suite_token_budget_exhaustion_and_partial_failure(client: TestClient) -> None:
    """Exhausting suite_token_budget mid-run must halt remaining cases as partial_failure."""
    ds = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "budget-suite"},
    ).json()
    for i in range(3):
        client.post(
            f"/api/v1/evaluations/datasets/{ds['id']}/cases",
            json={"case_key": f"c{i}", "input_prompt": f"Prompt {i}"},
        )

    agent_id = _register_agent(client, "budget-eval-agent")
    run_resp = client.post(
        "/api/v1/evaluations/runs",
        json={
            "dataset_id": ds["id"],
            "agent_id": agent_id,
            "evaluator_config": {"suite_token_budget": 60},
        },
    )
    assert run_resp.status_code == 201
    data = run_resp.json()
    # First case consumes 60 tokens (== 60), so cases 2 & 3 are halted
    assert data["status"] == "partial_failure"
    assert data["completed_cases"] == 1
    assert data["passed_cases"] == 1
    assert data["failed_cases"] == 2
    assert data["costs_by_currency"] == [
        {"currency": "USD", "total_estimated_cost": "0.000000"}
    ]

    metrics = client.get(f"/api/v1/evaluations/agents/{agent_id}/metrics").json()
    assert metrics["total_evaluation_runs"] == 1
    assert metrics["total_cases_evaluated"] == 3
    assert metrics["passed_cases"] == 1
    assert metrics["failed_cases"] == 2
    breakdown = {
        b["failure_category"]: b["count"] for b in metrics["failure_breakdown"]
    }
    assert breakdown["budget_exceeded"] == 2


def test_judge_failure_in_eval_run_preserves_null_score(client: TestClient) -> None:
    """If LLM judge fails, result score must be null and category judge_execution_failed."""
    ds = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "judge-fail-suite"},
    ).json()
    client.post(
        f"/api/v1/evaluations/datasets/{ds['id']}/cases",
        json={"case_key": "c1", "input_prompt": "Hello"},
    )
    agent_id = _register_agent(client, "judge-fail-target")

    run_resp = client.post(
        "/api/v1/evaluations/runs",
        json={
            "dataset_id": ds["id"],
            "agent_id": agent_id,
            "evaluator_config": {
                "judge": {"enabled": True, "model_provider": "test", "test_behavior": "error"}
            },
        },
    )
    assert run_resp.status_code == 201
    result = run_resp.json()["results"][0]
    assert result["passed"] is False
    assert result["score"] is None
    assert result["failure_category"] == "judge_execution_failed"


def test_failure_taxonomy_classifier() -> None:
    """Verify canonical FailureCategory mapping."""
    assert (
        classify_failure(
            run_status="timed_out",
            run_error_category="timeout",
            judge_failed=False,
            deterministic_passed=False,
        )
        == "timeout"
    )
    assert (
        classify_failure(
            run_status="failed",
            run_error_category="tool_permission_denied",
            judge_failed=False,
            deterministic_passed=False,
        )
        == "tool_permission_denied"
    )
    assert (
        classify_failure(
            run_status="completed",
            run_error_category=None,
            judge_failed=True,
            deterministic_passed=True,
        )
        == "judge_execution_failed"
    )
    assert (
        classify_failure(
            run_status="completed",
            run_error_category=None,
            judge_failed=False,
            deterministic_passed=False,
        )
        == "evaluator_assertion_failed"
    )


def test_remaining_token_budget_propagated_to_agent_and_judge(
    client: TestClient,
) -> None:
    """Remaining suite budget must cap subsequent agent and judge invocations."""
    ds = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "prop-budget-suite"},
    ).json()
    for i in range(3):
        client.post(
            f"/api/v1/evaluations/datasets/{ds['id']}/cases",
            json={"case_key": f"c{i}", "input_prompt": f"Prompt {i}"},
        )

    # Case 1 uses 60 tokens; suite_token_budget=80 leaves 20 tokens for Case 2's agent,
    # which is < 60, so Case 2 fails with budget_exceeded and Case 3 never starts.
    agent_id = _register_agent(
        client,
        "prop-budget-agent",
        configuration={"max_total_tokens": 4096},
    )
    run = client.post(
        "/api/v1/evaluations/runs",
        json={
            "dataset_id": ds["id"],
            "agent_id": agent_id,
            "evaluator_config": {"suite_token_budget": 80},
        },
    ).json()
    assert run["status"] == "partial_failure"
    assert run["results"][0]["passed"] is True
    assert run["results"][1]["failure_category"] == "budget_exceeded"
    assert run["results"][1]["details"]["executed"] is True
    assert run["results"][2]["failure_category"] == "budget_exceeded"
    assert run["results"][2]["details"]["executed"] is False

    # Agent uses 60 tokens of 70 -> judge gets max_total_tokens_override=10 and fails
    ds_judge = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "judge-budget-suite"},
    ).json()
    client.post(
        f"/api/v1/evaluations/datasets/{ds_judge['id']}/cases",
        json={"case_key": "j1", "input_prompt": "Judge budget"},
    )
    j_run = client.post(
        "/api/v1/evaluations/runs",
        json={
            "dataset_id": ds_judge["id"],
            "agent_id": agent_id,
            "evaluator_config": {
                "suite_token_budget": 70,
                "judge": {
                    "enabled": True,
                    "model_provider": "test",
                    "max_total_tokens": 1024,
                },
            },
        },
    ).json()
    assert j_run["results"][0]["failure_category"] == "judge_execution_failed"
    assert j_run["results"][0]["score"] is None


def test_suite_deadline_caps_slow_agent_and_slow_judge(client: TestClient) -> None:
    """Suite deadline must bound slow target agents and slow judges."""
    ds = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "deadline-suite"},
    ).json()
    client.post(
        f"/api/v1/evaluations/datasets/{ds['id']}/cases",
        json={"case_key": "d1", "input_prompt": "Slow 1"},
    )
    client.post(
        f"/api/v1/evaluations/datasets/{ds['id']}/cases",
        json={"case_key": "d2", "input_prompt": "Slow 2"},
    )

    slow_agent = _register_agent(
        client,
        "slow-deadline-agent",
        configuration={"timeout_seconds": 10, "test_behavior": "slow"},
    )
    run = client.post(
        "/api/v1/evaluations/runs",
        json={
            "dataset_id": ds["id"],
            "agent_id": slow_agent,
            "evaluator_config": {"suite_deadline_seconds": 1},
        },
    ).json()
    assert run["status"] == "partial_failure"
    assert run["results"][0]["failure_category"] == "timeout"
    assert run["results"][1]["failure_category"] == "timeout"
    assert run["results"][1]["details"]["executed"] is False

    # Fast agent + slow judge capped by suite_deadline_seconds=1
    ds2 = client.post(
        "/api/v1/evaluations/datasets",
        json={"name": "judge-deadline-suite"},
    ).json()
    client.post(
        f"/api/v1/evaluations/datasets/{ds2['id']}/cases",
        json={"case_key": "jd1", "input_prompt": "Fast agent slow judge"},
    )
    fast_agent = _register_agent(client, "fast-judge-deadline-agent")
    j_run = client.post(
        "/api/v1/evaluations/runs",
        json={
            "dataset_id": ds2["id"],
            "agent_id": fast_agent,
            "evaluator_config": {
                "suite_deadline_seconds": 1,
                "judge": {
                    "enabled": True,
                    "model_provider": "test",
                    "timeout_seconds": 10,
                    "test_behavior": "slow",
                },
            },
        },
    ).json()
    assert j_run["results"][0]["failure_category"] == "judge_execution_failed"
    assert j_run["results"][0]["score"] is None


@pytest.mark.anyio
async def test_cancellation_persists_partial_progress_and_reraises(
    test_settings: Settings,
) -> None:
    """CancelledError must not be swallowed and already-committed results survive."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        Base.metadata.create_all(bind=app.state.engine)
        org_id = authenticate_test_client(client, api_key="test-aegis-api-key")
        ds = client.post(
            "/api/v1/evaluations/datasets",
            json={"name": "cancel-suite"},
        ).json()
        for i in range(2):
            client.post(
                f"/api/v1/evaluations/datasets/{ds['id']}/cases",
                json={"case_key": f"k{i}", "input_prompt": f"Prompt {i}"},
            )
        agent_id = _register_agent(client, "cancel-agent")

        sf = app.state.session_factory
        call_num = 0
        from app.services.run_service import execute_agent_run as orig_exec

        async def _cancel_on_second(*args: object, **kwargs: object) -> object:
            nonlocal call_num
            call_num += 1
            if call_num == 2:
                raise asyncio.CancelledError()
            return await orig_exec(*args, **kwargs)  # type: ignore[arg-type]

        with sf() as db:
            with patch(
                "app.services.evaluation_service.execute_agent_run",
                new=AsyncMock(side_effect=_cancel_on_second),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await run_evaluation_suite(
                        db,
                        test_settings,
                        EvaluationRunCreateRequest(
                            dataset_id=uuid.UUID(ds["id"]),
                            agent_id=uuid.UUID(agent_id),
                        ),
                        organization_id=org_id,
                    )

        runs = client.get("/api/v1/evaluations/runs").json()["items"]
        assert len(runs) == 1
        assert runs[0]["status"] == "partial_failure"
        assert runs[0]["completed_cases"] == 1
        assert runs[0]["passed_cases"] == 1


def test_stale_run_recovery_idempotency_and_unique_result_constraint(
    test_settings: Settings,
) -> None:
    """Stale recovery finalizes missing cases once; DB rejects duplicate results."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        Base.metadata.create_all(bind=app.state.engine)
        org_id = authenticate_test_client(client, api_key="test-aegis-api-key")
        ds = client.post(
            "/api/v1/evaluations/datasets",
            json={"name": "stale-suite"},
        ).json()
        c1 = client.post(
            f"/api/v1/evaluations/datasets/{ds['id']}/cases",
            json={"case_key": "s1", "input_prompt": "One"},
        ).json()
        client.post(
            f"/api/v1/evaluations/datasets/{ds['id']}/cases",
            json={"case_key": "s2", "input_prompt": "Two"},
        )
        agent_id = _register_agent(client, "stale-agent")

        sf = app.state.session_factory
        with sf() as db:
            stale_run = EvaluationRun(
                organization_id=org_id,
                dataset_id=uuid.UUID(ds["id"]),
                agent_id=uuid.UUID(agent_id),
                status="running",
                dataset_version=1,
                agent_snapshot={"id": agent_id},
                evaluator_config={},
                total_cases=2,
                started_at=datetime.now(UTC) - timedelta(minutes=10),
            )
            db.add(stale_run)
            db.flush()
            res1 = EvaluationResult(
                evaluation_run_id=stale_run.id,
                case_id=uuid.UUID(c1["id"]),
                agent_run_id=None,
                passed=True,
                failure_category=None,
                details={"executed": True},
            )
            db.add(res1)
            db.commit()
            run_id = str(stale_run.id)

            # Duplicate result for same (evaluation_run_id, case_id) must fail
            dup = EvaluationResult(
                evaluation_run_id=stale_run.id,
                case_id=uuid.UUID(c1["id"]),
                passed=False,
                details={},
            )
            db.add(dup)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        # Active window rejection (409)
        too_early = client.post(
            f"/api/v1/evaluations/runs/{run_id}/recover?stale_after_seconds=3600"
        )
        assert too_early.status_code == 409

        # Recover stale run
        rec_1 = client.post(
            f"/api/v1/evaluations/runs/{run_id}/recover?stale_after_seconds=60"
        )
        assert rec_1.status_code == 200
        d1 = rec_1.json()
        assert d1["status"] == "failed"
        assert len(d1["results"]) == 2
        assert d1["passed_cases"] == 1
        assert d1["failed_cases"] == 1

        # Second recovery call is idempotent (no duplicate results)
        rec_2 = client.post(
            f"/api/v1/evaluations/runs/{run_id}/recover?stale_after_seconds=60"
        )
        assert rec_2.status_code == 200
        assert len(rec_2.json()["results"]) == 2


@pytest.mark.anyio
async def test_persistent_deadline_survives_resume_with_deterministic_clock(
    client: TestClient,
    test_settings: Settings,
) -> None:
    """60s deadline with 40s elapsed before interrupt must leave ~20s (not 60s) on resume."""
    from typing import Any, cast

    if True:
        ds = client.post(
            "/api/v1/evaluations/datasets",
            json={"name": "m52-deadline-ds"},
        ).json()
        for i in range(2):
            client.post(
                f"/api/v1/evaluations/datasets/{ds['id']}/cases",
                json={"case_key": f"d{i}", "input_prompt": f"Deadline {i}"},
            )
        agent_id = _register_agent(client, "m52-deadline-agent")

        sf = cast(Any, client.app).state.session_factory
        t0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
        current_time = [t0]

        def _clock() -> datetime:
            return current_time[0]

        from app.schemas.evaluation import EvaluationRunCreateRequest, EvaluatorConfig
        from app.services.evaluation_service import run_evaluation_suite
        from app.services.run_service import execute_agent_run as orig_exec

        recorded_timeouts: list[float | None] = []
        call_num = 0

        async def _spy_exec(*args: object, **kwargs: object) -> object:
            nonlocal call_num
            call_num += 1
            recorded_timeouts.append(kwargs.get("timeout_override_seconds"))  # type: ignore[arg-type]
            if call_num == 1:
                # Case 1 runs, then 40s elapse before Case 2 triggers interruption
                res = await orig_exec(*args, **kwargs)  # type: ignore[arg-type]
                current_time[0] = t0 + timedelta(seconds=40)
                return res
            if call_num == 2:
                raise asyncio.CancelledError()
            return await orig_exec(*args, **kwargs)  # type: ignore[arg-type]

        req = EvaluationRunCreateRequest(
            dataset_id=uuid.UUID(ds["id"]),
            agent_id=uuid.UUID(agent_id),
            evaluator_config=EvaluatorConfig(suite_deadline_seconds=60),
        )

        created_id: uuid.UUID | None = None

        def _capture_id(rid: uuid.UUID) -> None:
            nonlocal created_id
            created_id = rid

        with sf() as db:
            with patch(
                "app.services.evaluation_service.execute_agent_run",
                new=AsyncMock(side_effect=_spy_exec),
            ):
                with pytest.raises(asyncio.CancelledError):
                    await run_evaluation_suite(
                        db,
                        test_settings,
                        req,
                        organization_id=uuid.UUID(
                            client.get("/api/v1/auth/me").json()["active_organization_id"]
                        ),
                        on_run_created=_capture_id,
                        clock=_clock,
                    )

        assert created_id is not None
        assert recorded_timeouts == [60.0, 20.0]

        # Resume at t0 + 40s: deadline_at must stay t0 + 60s, remaining must be 20s!
        with sf() as db:
            with patch(
                "app.services.evaluation_service.execute_agent_run",
                new=AsyncMock(side_effect=_spy_exec),
            ):
                resumed = await run_evaluation_suite(
                    db,
                    test_settings,
                    req,
                    organization_id=uuid.UUID(
                        client.get("/api/v1/auth/me").json()["active_organization_id"]
                    ),
                    existing_run_id=created_id,
                    clock=_clock,
                )

        assert resumed.status == "completed"
        assert resumed.recovery_count == 1
        assert resumed.deadline_at is not None
        dl = (
            resumed.deadline_at.replace(tzinfo=UTC)
            if resumed.deadline_at.tzinfo is None
            else resumed.deadline_at.astimezone(UTC)
        )
        assert dl == t0 + timedelta(seconds=60)
        assert recorded_timeouts[-1] == 20.0
        # Total tokens must not double-count Case 1 (60 tokens each -> 120 total)
        assert resumed.total_tokens == 120

        # If resumed AFTER deadline_at (t0 + 65s), no new agent runs execute
        current_time[0] = t0 + timedelta(seconds=65)
        with sf() as db:
            # Mark run partial_failure to simulate a retry after deadline expired
            r_row = db.get(EvaluationRun, created_id)
            assert r_row is not None
            r_row.status = "partial_failure"
            db.commit()

            # Delete one result to simulate an unexecuted case after deadline
            from app.models.evaluation import EvaluationResult as EvalResModel

            res_rows = db.query(EvalResModel).filter(
                EvalResModel.evaluation_run_id == created_id
            ).all()
            db.delete(res_rows[-1])
            db.commit()

            with patch(
                "app.services.evaluation_service.execute_agent_run",
                new=AsyncMock(side_effect=AssertionError("Should not execute past deadline")),
            ):
                expired_run = await run_evaluation_suite(
                    db,
                    test_settings,
                    req,
                    organization_id=uuid.UUID(
                        client.get("/api/v1/auth/me").json()["active_organization_id"]
                    ),
                    existing_run_id=created_id,
                    clock=_clock,
                )
            assert expired_run.status == "partial_failure"
            assert expired_run.recovery_count == 2
            assert expired_run.deadline_at is not None


@pytest.mark.anyio
async def test_judge_budget_exhaustion_and_expired_deadline_job_non_retryable(
    client: TestClient,
    test_settings: Settings,
) -> None:
    """Judge hitting suite budget halts next cases; expired suite deadline is non-retryable."""
    from typing import Any, cast

    from app.orchestration.handlers import handle_evaluation_execution
    from app.orchestration.queue import claim_next_jobs, enqueue_job
    from app.orchestration.schemas import JobSubmitRequest

    if True:
        ds = client.post(
            "/api/v1/evaluations/datasets",
            json={"name": "m52-judge-budget-ds"},
        ).json()
        for i in range(2):
            client.post(
                f"/api/v1/evaluations/datasets/{ds['id']}/cases",
                json={"case_key": f"jb{i}", "input_prompt": f"Prompt {i}"},
            )
        agent_id = _register_agent(client, "m52-judge-budget-agent")

        # Case 1 consumes 60 tokens of 60 -> 0 left for judge -> judge not called, Case 2 halted
        run = client.post(
            "/api/v1/evaluations/runs",
            json={
                "dataset_id": ds["id"],
                "agent_id": agent_id,
                "evaluator_config": {
                    "suite_token_budget": 60,
                    "judge": {
                        "enabled": True,
                        "model_provider": "test",
                        "model_name": "test-model-v1",
                    },
                },
            },
        ).json()
        assert run["status"] == "partial_failure"
        assert run["results"][0]["details"]["judge"]["succeeded"] is False
        assert "exhausted" in run["results"][0]["details"]["judge"]["error_message"].lower()
        assert run["results"][1]["details"]["executed"] is False
        assert run["results"][1]["failure_category"] == "budget_exceeded"

        # Expired suite deadline in handle_evaluation_execution -> permanent_failure (non-retryable)
        sf = cast(Any, client.app).state.session_factory
        with sf() as db:
            org_id = uuid.UUID(
                client.get("/api/v1/auth/me").json()["active_organization_id"]
            )
            eval_run = EvaluationRun(
                organization_id=org_id,
                dataset_id=uuid.UUID(ds["id"]),
                agent_id=uuid.UUID(agent_id),
                status="timed_out",
                dataset_version=1,
                agent_snapshot={"id": agent_id},
                evaluator_config={"suite_deadline_seconds": 10},
                total_cases=2,
                deadline_at=datetime.now(UTC) - timedelta(seconds=30),
                error_message="Suite deadline of 10s exceeded.",
            )
            db.add(eval_run)
            db.commit()
            db.refresh(eval_run)

            job, _ = enqueue_job(
                db,
                JobSubmitRequest(
                    job_type="evaluation_execution",
                    payload={"dataset_id": ds["id"], "agent_id": agent_id},
                ),
                organization_id=org_id,
            )
            claim_next_jobs(db, worker_id="w-expired-eval", limit=1)
            job.result_reference = {"evaluation_run_id": str(eval_run.id)}
            db.commit()
            db.refresh(job)

            outcome = await handle_evaluation_execution(db, test_settings, job)
            assert outcome.succeeded is False
            assert outcome.error_category == "permanent_failure"
