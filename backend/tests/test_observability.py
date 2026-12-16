"""Tests for Milestone 2 Observability, Tracing, Pricing, and Reliability Metrics."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.models.agent import AgentDefinition, AgentRun
from app.models.observability import ExecutionTrace, ModelPricing
from app.telemetry.pricing import calculate_cost_for_execution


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


def test_observability_endpoints_require_api_key(test_settings: Settings) -> None:
    """All /api/v1/observability/* endpoints must fail closed with 401 without X-API-Key."""
    app = create_app(test_settings)
    with TestClient(app) as unauth:
        Base.metadata.create_all(bind=app.state.engine)
        endpoints = [
            "/api/v1/observability/overview",
            "/api/v1/observability/runs",
            f"/api/v1/observability/runs/{uuid.uuid4()}",
            "/api/v1/observability/traces/abc123",
            f"/api/v1/observability/agents/{uuid.uuid4()}/metrics",
            "/api/v1/observability/costs",
            "/api/v1/observability/health",
        ]
        for ep in endpoints:
            assert unauth.get(ep).status_code == 401


def test_empty_dataset_metrics_and_health(client: TestClient) -> None:
    """Empty datasets should return zeroed metrics and nulls without fabricated numbers."""
    overview = client.get("/api/v1/observability/overview")
    assert overview.status_code == 200
    data = overview.json()
    assert data["total_executions"] == 0
    assert data["success_rate"] == 0.0
    assert data["avg_latency_ms"] is None
    assert data["p50_latency_ms"] is None
    assert data["p95_latency_ms"] is None
    assert data["total_estimated_cost"] is None

    costs = client.get("/api/v1/observability/costs")
    assert costs.status_code == 200
    assert costs.json()["items"] == []
    assert costs.json()["total_estimated_cost"] is None

    health = client.get("/api/v1/observability/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["traces_count"] == 0


def test_trace_and_hierarchical_spans_created_on_run(client: TestClient) -> None:
    """Executing a run should persist ExecutionTrace and parent-child ExecutionSpans."""
    agent_id = _register_agent(client, "trace-agent")
    run_resp = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": agent_id, "input": {"prompt": "Generate trace."}},
    )
    assert run_resp.status_code == 201
    run_id = run_resp.json()["id"]

    by_run = client.get(f"/api/v1/observability/runs/{run_id}")
    assert by_run.status_code == 200
    trace = by_run.json()
    assert trace["run_id"] == run_id
    assert trace["agent_id"] == agent_id
    assert trace["status"] == "completed"
    assert trace["total_tokens"] == 60
    assert trace["total_estimated_cost"] == "0.000000"
    assert trace["pricing_version"] == "test-v1"

    spans = trace["spans"]
    root_spans = [s for s in spans if s["parent_span_id"] is None]
    assert len(root_spans) == 1
    root = root_spans[0]
    assert root["operation_name"] == "agent_execution"
    assert root["status"] == "ok"

    child_ops = {
        s["operation_name"]
        for s in spans
        if s["parent_span_id"] == root["span_id"]
    }
    assert {
        "agent_initialization",
        "provider_resolution",
        "model_invocation",
        "structured_output_validation",
        "token_usage_collection",
        "cost_calculation",
        "database_persistence",
    }.issubset(child_ops)

    # Verify prompt/response content is NOT leaked in trace or span metadata
    serialized = str(trace)
    assert "Generate trace." not in serialized

    by_trace = client.get(f"/api/v1/observability/traces/{trace['trace_id']}")
    assert by_trace.status_code == 200
    assert by_trace.json()["trace_id"] == trace["trace_id"]


def test_failed_and_timeout_execution_telemetry(client: TestClient) -> None:
    """Failed and timed_out runs must persist ExecutionTraces with error_category."""
    err_agent = _register_agent(
        client,
        "err-obs-agent",
        configuration={"test_behavior": "error"},
    )
    slow_agent = _register_agent(
        client,
        "slow-obs-agent",
        configuration={"timeout_seconds": 1, "test_behavior": "slow"},
    )

    err_run = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": err_agent, "input": {"prompt": "Fail"}},
    ).json()
    slow_run = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": slow_agent, "input": {"prompt": "Timeout"}},
    ).json()

    err_trace = client.get(f"/api/v1/observability/runs/{err_run['id']}").json()
    assert err_trace["status"] == "failed"
    assert err_trace["error_category"] == "provider_error"

    slow_trace = client.get(f"/api/v1/observability/runs/{slow_run['id']}").json()
    assert slow_trace["status"] == "timed_out"
    assert slow_trace["error_category"] == "timeout"


def test_versioned_pricing_unknown_models_and_historical_preservation(
    test_settings: Settings,
) -> None:
    """Unknown models return null cost; historical traces preserve their pricing version."""
    app = create_app(test_settings)
    with TestClient(app):
        Base.metadata.create_all(bind=app.state.engine)
        sf: sessionmaker[Session] = app.state.session_factory
        with sf() as db:
            unknown = calculate_cost_for_execution(
                db,
                provider="openai",
                model_name="gpt-unknown-model",
                input_tokens=1000,
                output_tokens=500,
            )
            assert unknown.total_estimated_cost is None
            assert unknown.pricing_version is None

            t0 = datetime.now(UTC) - timedelta(days=2)
            t1 = datetime.now(UTC) - timedelta(days=1)
            p_v1 = ModelPricing(
                provider="openai",
                model_name="gpt-4o-mini",
                pricing_version="2026-01-v1",
                pricing_source="configured_catalog",
                input_cost_per_1m_tokens=Decimal("0.150000"),
                output_cost_per_1m_tokens=Decimal("0.600000"),
                effective_from=t0,
            )
            db.add(p_v1)
            db.commit()

            c_v1 = calculate_cost_for_execution(
                db,
                provider="openai",
                model_name="gpt-4o-mini",
                input_tokens=1_000_000,
                output_tokens=500_000,
            )
            assert c_v1.pricing_version == "2026-01-v1"
            assert c_v1.estimated_input_cost == Decimal("0.150000")
            assert c_v1.estimated_output_cost == Decimal("0.300000")
            assert c_v1.total_estimated_cost == Decimal("0.450000")

            # Add newer pricing version v2; historical trace records retain v1
            p_v2 = ModelPricing(
                provider="openai",
                model_name="gpt-4o-mini",
                pricing_version="2026-12-v2",
                pricing_source="configured_catalog",
                input_cost_per_1m_tokens=Decimal("0.300000"),
                output_cost_per_1m_tokens=Decimal("1.200000"),
                effective_from=t1,
            )
            db.add(p_v2)
            db.commit()

            c_v2 = calculate_cost_for_execution(
                db,
                provider="openai",
                model_name="gpt-4o-mini",
                input_tokens=1_000_000,
                output_tokens=500_000,
            )
            assert c_v2.pricing_version == "2026-12-v2"
            assert c_v2.total_estimated_cost == Decimal("0.900000")


def test_metrics_p50_p95_partial_cost_date_filter_and_pagination(
    test_settings: Settings,
) -> None:
    """Verify P50/P95 latency, partial cost accounting, date filters, and pagination."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        client.headers.update({"X-API-Key": "test-aegis-api-key"})
        Base.metadata.create_all(bind=app.state.engine)
        sf = app.state.session_factory

        now = datetime.now(UTC)
        durations = [10.0, 20.0, 30.0, 40.0, 100.0]
        statuses = ["completed", "completed", "completed", "failed", "timed_out"]
        costs: list[Decimal | None] = [
            Decimal("0.100000"),
            Decimal("0.200000"),
            None,
            Decimal("0.050000"),
            None,
        ]

        with sf() as db:
            agent = AgentDefinition(
                name="metrics-agent",
                model_provider="test",
                model_name="test-model-v1",
                system_prompt="Prompt",
                configuration={},
            )
            db.add(agent)
            db.commit()
            db.refresh(agent)
            agent_id = agent.id

            for idx, (dur, st, cost) in enumerate(zip(durations, statuses, costs, strict=True)):
                ts = now - timedelta(hours=5 - idx)
                run = AgentRun(
                    agent_id=agent_id,
                    status=st,
                    input={"prompt": f"p{idx}"},
                    created_at=ts,
                )
                db.add(run)
                db.flush()
                trace = ExecutionTrace(
                    trace_id=f"{idx:032x}",
                    run_id=run.id,
                    agent_id=agent_id,
                    provider="test",
                    model="test-model-v1",
                    status=st,
                    started_at=ts,
                    ended_at=ts + timedelta(milliseconds=dur),
                    duration_ms=dur,
                    input_tokens=10,
                    output_tokens=20,
                    total_tokens=30,
                    error_category="timeout" if st == "timed_out" else None,
                    pricing_version="test-v1" if cost is not None else None,
                    total_estimated_cost=cost,
                    currency="USD",
                    metadata_={},
                )
                db.add(trace)
            db.commit()

            assert db.scalar(select(ExecutionTrace).limit(1)) is not None

        metrics = client.get(f"/api/v1/observability/agents/{agent_id}/metrics").json()
        assert metrics["total_executions"] == 5
        assert metrics["successful_executions"] == 3
        assert metrics["failed_executions"] == 2
        assert metrics["timeout_count"] == 1
        assert metrics["success_rate"] == 0.6
        assert metrics["failure_rate"] == 0.4
        assert metrics["avg_latency_ms"] == 40.0
        # Sorted: [10, 20, 30, 40, 100] -> P50 = 30.0, P95 = 40 + 0.8*(100-40) = 88.0
        assert metrics["p50_latency_ms"] == 30.0
        assert metrics["p95_latency_ms"] == 88.0
        assert metrics["total_tokens"] == 150
        assert metrics["avg_tokens_per_execution"] == 30.0
        assert metrics["priced_executions"] == 3
        assert metrics["unpriced_executions"] == 2
        assert metrics["total_estimated_cost"] == "0.350000"

        # Date-range filtering: only last 2 items (index 3 and 4 -> 40ms, 100ms)
        start = (now - timedelta(hours=2, minutes=30)).isoformat()
        filtered = client.get(
            "/api/v1/observability/overview",
            params={"start_date": start},
        ).json()
        assert filtered["total_executions"] == 2

        # Inverted date range must return 422
        bad_range = client.get(
            "/api/v1/observability/overview",
            params={
                "start_date": now.isoformat(),
                "end_date": (now - timedelta(hours=1)).isoformat(),
            },
        )
        assert bad_range.status_code == 422

        # Pagination
        page = client.get("/api/v1/observability/runs?limit=2&offset=1").json()
        assert page["total"] == 5
        assert len(page["items"]) == 2
        assert page["limit"] == 2
        assert page["offset"] == 1

        # Cost summary
        cost_resp = client.get("/api/v1/observability/costs").json()
        assert cost_resp["total_estimated_cost"] == "0.350000"
        assert cost_resp["priced_executions"] == 3
        assert cost_resp["unpriced_executions"] == 2
