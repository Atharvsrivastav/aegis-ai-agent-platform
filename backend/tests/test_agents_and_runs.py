"""Tests for Milestone 1 Agent Registry, Execution Runtime, and v1 API."""

import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app


def _agent_payload(
    name: str = "test-agent",
    *,
    model_provider: str = "test",
    model_name: str = "test-model-v1",
    configuration: dict[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": name,
        "description": "Deterministic test agent",
        "model_provider": model_provider,
        "model_name": model_name,
        "system_prompt": "You are a helpful, concise assistant.",
    }
    if configuration is not None:
        payload["configuration"] = configuration
    return payload


def test_register_and_retrieve_agent(client: TestClient) -> None:
    """POST /api/v1/agents should persist an agent and GET should retrieve it."""
    create_resp = client.post("/api/v1/agents", json=_agent_payload("alpha-agent"))
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["name"] == "alpha-agent"
    assert created["model_provider"] == "test"
    assert created["configuration"]["timeout_seconds"] == 30

    get_resp = client.get(f"/api/v1/agents/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == created["id"]


def test_duplicate_agent_name_returns_409(client: TestClient) -> None:
    """Registering two agents with the same name should return 409 Conflict."""
    first = client.post("/api/v1/agents", json=_agent_payload("dup-agent"))
    assert first.status_code == 201

    second = client.post("/api/v1/agents", json=_agent_payload("dup-agent"))
    assert second.status_code == 409


def test_list_agents_pagination(client: TestClient) -> None:
    """GET /api/v1/agents should support limit and offset pagination."""
    for idx in range(3):
        resp = client.post("/api/v1/agents", json=_agent_payload(f"agent-{idx}"))
        assert resp.status_code == 201

    page_1 = client.get("/api/v1/agents?limit=2&offset=0").json()
    assert page_1["total"] == 3
    assert page_1["limit"] == 2
    assert page_1["offset"] == 0
    assert len(page_1["items"]) == 2

    page_2 = client.get("/api/v1/agents?limit=2&offset=2").json()
    assert page_2["total"] == 3
    assert len(page_2["items"]) == 1


def test_get_missing_agent_returns_404(client: TestClient) -> None:
    """GET /api/v1/agents/{agent_id} should return 404 for unknown UUID."""
    resp = client.get(f"/api/v1/agents/{uuid.uuid4()}")
    assert resp.status_code == 404


def test_invalid_agent_configurations_return_422(client: TestClient) -> None:
    """Unsupported providers, extra/secret keys, or invalid bounds must fail with 422."""
    bad_provider = client.post(
        "/api/v1/agents",
        json=_agent_payload("bad-prov", model_provider="unsupported"),
    )
    assert bad_provider.status_code == 422

    extra_secret_key = client.post(
        "/api/v1/agents",
        json=_agent_payload(
            "secret-key-agent",
            configuration={"api_key": "sk-should-be-rejected"},
        ),
    )
    assert extra_secret_key.status_code == 422

    bad_timeout = client.post(
        "/api/v1/agents",
        json=_agent_payload("bad-timeout", configuration={"timeout_seconds": 999}),
    )
    assert bad_timeout.status_code == 422


def test_execute_agent_run_success_and_persistence(client: TestClient) -> None:
    """POST /api/v1/agents/runs should execute PydanticAI and persist structured output."""
    agent = client.post("/api/v1/agents", json=_agent_payload("exec-agent")).json()

    run_resp = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": agent["id"],
            "input": {
                "prompt": "Summarize AEGIS reliability goals.",
                "context": {"env": "test"},
            },
        },
    )
    assert run_resp.status_code == 201
    run = run_resp.json()
    assert run["status"] == "completed"
    assert run["agent_id"] == agent["id"]
    assert run["output"]["confidence"] == 0.95
    assert "Summarize AEGIS reliability goals." in run["output"]["answer"]
    assert run["token_usage"] == {
        "input_tokens": 24,
        "output_tokens": 36,
        "total_tokens": 60,
    }
    assert run["estimated_cost"] == "0.000000"
    assert run["error"] is None
    assert run["started_at"] is not None
    assert run["completed_at"] is not None

    fetched = client.get(f"/api/v1/agents/runs/{run['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == run["id"]

    agent_runs = client.get(f"/api/v1/agents/{agent['id']}/runs?limit=10&offset=0")
    assert agent_runs.status_code == 200
    assert agent_runs.json()["total"] == 1
    assert agent_runs.json()["items"][0]["id"] == run["id"]


def test_execute_run_structured_output_validation_failure(client: TestClient) -> None:
    """Invalid structured output from model should transition run to failed."""
    agent = client.post(
        "/api/v1/agents",
        json=_agent_payload(
            "invalid-json-agent",
            configuration={"test_behavior": "invalid_json"},
        ),
    ).json()

    run = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": agent["id"], "input": {"prompt": "Hello"}},
    ).json()
    assert run["status"] == "failed"
    assert run["output"] is None
    assert run["error"]["category"] == "validation_error"


def test_execute_run_timeout_handling(client: TestClient) -> None:
    """Slow model exceeding timeout_seconds should transition run to timed_out."""
    agent = client.post(
        "/api/v1/agents",
        json=_agent_payload(
            "slow-agent",
            configuration={"timeout_seconds": 1, "test_behavior": "slow"},
        ),
    ).json()

    run = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": agent["id"], "input": {"prompt": "Take too long"}},
    ).json()
    assert run["status"] == "timed_out"
    assert run["error"]["category"] == "timeout"
    assert run["completed_at"] is not None


def test_execute_run_provider_failure_and_missing_api_key(client: TestClient) -> None:
    """Provider errors and missing API keys should be classified cleanly without secrets."""
    err_agent = client.post(
        "/api/v1/agents",
        json=_agent_payload(
            "err-agent",
            configuration={"test_behavior": "error"},
        ),
    ).json()
    err_run = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": err_agent["id"], "input": {"prompt": "Trigger error"}},
    ).json()
    assert err_run["status"] == "failed"
    assert err_run["error"]["category"] == "provider_error"

    openai_agent = client.post(
        "/api/v1/agents",
        json=_agent_payload(
            "openai-no-key",
            model_provider="openai",
            model_name="gpt-4o-mini",
        ),
    ).json()
    auth_run = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": openai_agent["id"], "input": {"prompt": "Hello"}},
    ).json()
    assert auth_run["status"] == "failed"
    assert auth_run["error"]["category"] == "provider_auth_error"


def test_execute_run_token_budget_enforcement(client: TestClient) -> None:
    """Exceeding max_total_tokens should fail the run with budget_exceeded."""
    agent = client.post(
        "/api/v1/agents",
        json=_agent_payload(
            "budget-agent",
            configuration={"max_total_tokens": 200, "test_behavior": "high_tokens"},
        ),
    ).json()

    run = client.post(
        "/api/v1/agents/runs",
        json={"agent_id": agent["id"], "input": {"prompt": "Exceed budget"}},
    ).json()
    assert run["status"] == "failed"
    assert run["error"]["category"] == "budget_exceeded"
    assert run["output"] is None


def test_execute_run_input_size_limit(tmp_path: Path) -> None:
    """Prompts exceeding Settings.max_input_chars should return 422."""
    db_path = tmp_path / "limit_test.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        max_input_chars=100,
    )
    app = create_app(settings)
    with TestClient(app) as limited_client:
        Base.metadata.create_all(bind=app.state.engine)
        agent = limited_client.post(
            "/api/v1/agents",
            json=_agent_payload("limit-agent"),
        ).json()
        resp = limited_client.post(
            "/api/v1/agents/runs",
            json={"agent_id": agent["id"], "input": {"prompt": "x" * 101}},
        )
        assert resp.status_code == 422
