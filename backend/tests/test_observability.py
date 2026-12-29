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

    obs_health = client.get("/api/v1/observability/health")
    assert obs_health.status_code == 200
    assert obs_health.json()["traces_count"] == 1
    assert obs_health.json()["spans_count"] == len(spans)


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

            # Future-dated pricing rule must be excluded until effective_from <= now
            p_future = ModelPricing(
                provider="openai",
                model_name="gpt-4o-mini",
                pricing_version="2027-01-future",
                pricing_source="configured_catalog",
                input_cost_per_1m_tokens=Decimal("9.990000"),
                output_cost_per_1m_tokens=Decimal("9.990000"),
                effective_from=datetime.now(UTC) + timedelta(days=7),
            )
            db.add(p_future)
            db.commit()

            c_now = calculate_cost_for_execution(
                db,
                provider="openai",
                model_name="gpt-4o-mini",
                input_tokens=1_000_000,
                output_tokens=500_000,
            )
            assert c_now.pricing_version == "2026-12-v2"
            assert c_now.total_estimated_cost == Decimal("0.900000")

            # Model with ONLY a future-dated pricing rule returns null cost
            p_only_future = ModelPricing(
                provider="anthropic",
                model_name="claude-future",
                pricing_version="2027-01-v1",
                pricing_source="configured_catalog",
                input_cost_per_1m_tokens=Decimal("3.000000"),
                output_cost_per_1m_tokens=Decimal("15.000000"),
                effective_from=datetime.now(UTC) + timedelta(days=2),
            )
            db.add(p_only_future)
            db.commit()

            c_future_only = calculate_cost_for_execution(
                db,
                provider="anthropic",
                model_name="claude-future",
                input_tokens=1000,
                output_tokens=1000,
            )
            assert c_future_only.total_estimated_cost is None
            assert c_future_only.pricing_version is None


def test_metrics_p50_p95_partial_cost_date_filter_and_pagination(
    test_settings: Settings,
) -> None:
    """Verify P50/P95 latency, partial cost accounting, date filters, and pagination."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        Base.metadata.create_all(bind=app.state.engine)
        org_id = authenticate_test_client(client, api_key="test-aegis-api-key")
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
                organization_id=org_id,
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
                    organization_id=org_id,
                    agent_id=agent_id,
                    status=st,
                    input={"prompt": f"p{idx}"},
                    created_at=ts,
                )
                db.add(run)
                db.flush()
                trace = ExecutionTrace(
                    organization_id=org_id,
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
        assert metrics["priced_successful_executions"] == 2
        assert metrics["total_estimated_cost"] == "0.350000"
        # Only completed priced runs (0.10 + 0.20) / 2 = 0.150000 (excludes 0.05 failed)
        assert metrics["cost_per_priced_successful_execution"] == "0.150000"
        assert metrics["currency"] == "USD"
        assert len(metrics["costs_by_currency"]) == 1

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
        assert cost_resp["currency"] == "USD"
        assert len(cost_resp["totals_by_currency"]) == 1


def test_multi_currency_costs_never_summed_together(
    test_settings: Settings,
) -> None:
    """Overview and cost summary must separate totals by currency without mixing."""
    app = create_app(test_settings)
    with TestClient(app) as client:
        Base.metadata.create_all(bind=app.state.engine)
        org_id = authenticate_test_client(client, api_key="test-aegis-api-key")
        sf = app.state.session_factory
        now = datetime.now(UTC)

        with sf() as db:
            agent = AgentDefinition(
                organization_id=org_id,
                name="multi-ccy-agent",
                model_provider="test",
                model_name="test-model-v1",
                system_prompt="Prompt",
                configuration={},
            )
            db.add(agent)
            db.commit()
            db.refresh(agent)

            entries: list[tuple[str, Decimal | None, str]] = [
                ("USD", Decimal("1.000000"), "completed"),
                ("USD", Decimal("9.000000"), "failed"),
                ("USD", Decimal("2.000000"), "completed"),
                ("USD", None, "completed"),
                ("EUR", Decimal("2.500000"), "completed"),
                ("EUR", Decimal("0.500000"), "failed"),
            ]
            for idx, (ccy, cost, st) in enumerate(entries):
                run = AgentRun(
                    organization_id=org_id,
                    agent_id=agent.id,
                    status=st,
                    input={"prompt": f"ccy-{idx}"},
                    created_at=now,
                )
                db.add(run)
                db.flush()
                db.add(
                    ExecutionTrace(
                        organization_id=org_id,
                        trace_id=f"ccy{idx:029x}",
                        run_id=run.id,
                        agent_id=agent.id,
                        provider="openai",
                        model="gpt-4o-mini",
                        status=st,
                        started_at=now,
                        ended_at=now,
                        duration_ms=10.0,
                        input_tokens=100,
                        output_tokens=50,
                        total_tokens=150,
                        pricing_version="v1" if cost is not None else None,
                        total_estimated_cost=cost,
                        currency=ccy,
                        metadata_={},
                    )
                )
            db.commit()

        overview = client.get("/api/v1/observability/overview").json()
        # Top-level single-currency fields must be None when multiple currencies exist
        assert overview["total_estimated_cost"] is None
        assert overview["cost_per_priced_successful_execution"] is None
        assert overview["currency"] is None
        assert overview["priced_executions"] == 5
        assert overview["unpriced_executions"] == 1
        assert overview["priced_successful_executions"] == 3

        by_ccy = {c["currency"]: c for c in overview["costs_by_currency"]}
        assert set(by_ccy.keys()) == {"EUR", "USD"}
        # USD: $1 completed + $9 failed + $2 completed = $12 total; ($1+$2)/2 = $1.50
        assert by_ccy["USD"]["total_estimated_cost"] == "12.000000"
        assert by_ccy["USD"]["priced_successful_executions"] == 2
        assert by_ccy["USD"]["cost_per_priced_successful_execution"] == "1.500000"
        # EUR: 2.50 completed + 0.50 failed = 3.00 total; 2.50/1 = 2.50
        assert by_ccy["EUR"]["total_estimated_cost"] == "3.000000"
        assert by_ccy["EUR"]["priced_successful_executions"] == 1
        assert by_ccy["EUR"]["cost_per_priced_successful_execution"] == "2.500000"

        costs = client.get("/api/v1/observability/costs").json()
        assert costs["total_estimated_cost"] is None
        assert costs["currency"] is None
        cost_ccy = {c["currency"]: c for c in costs["totals_by_currency"]}
        assert cost_ccy["USD"]["total_estimated_cost"] == "12.000000"
        assert cost_ccy["EUR"]["total_estimated_cost"] == "3.000000"
