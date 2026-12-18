"""Tests for Milestone 1 Agent Registry, Execution Runtime, and v1 API."""

import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from tests.auth_helpers import authenticate_test_client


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
        api_key=SecretStr("limit-key"),
    )
    app = create_app(settings)
    with TestClient(app) as limited_client:
        Base.metadata.create_all(bind=app.state.engine)
        authenticate_test_client(limited_client, api_key="limit-key")
        agent = limited_client.post(
            "/api/v1/agents",
            json=_agent_payload("limit-agent"),
        ).json()
        resp = limited_client.post(
            "/api/v1/agents/runs",
            json={"agent_id": agent["id"], "input": {"prompt": "x" * 101}},
        )
        assert resp.status_code == 422


def test_unauthenticated_and_invalid_api_key_rejected(test_settings: Settings) -> None:
    """Requests to /api/v1/agents* without a valid X-API-Key must fail with 401."""
    app = create_app(test_settings)
    with TestClient(app) as unauth_client:
        Base.metadata.create_all(bind=app.state.engine)

        assert unauth_client.get("/api/v1/agents").status_code == 401
        assert (
            unauth_client.post("/api/v1/agents", json=_agent_payload("unauth")).status_code
            == 401
        )
        assert (
            unauth_client.get(f"/api/v1/agents/{uuid.uuid4()}").status_code == 401
        )
        assert (
            unauth_client.post(
                "/api/v1/agents/runs",
                json={"agent_id": str(uuid.uuid4()), "input": {"prompt": "hi"}},
            ).status_code
            == 401
        )
        assert (
            unauth_client.get(f"/api/v1/agents/runs/{uuid.uuid4()}").status_code == 401
        )
        assert (
            unauth_client.get(f"/api/v1/agents/{uuid.uuid4()}/runs").status_code == 401
        )

        bad_headers = {"X-API-Key": "wrong-key"}
        assert unauth_client.get("/api/v1/agents", headers=bad_headers).status_code == 401


def test_context_size_validation_counts_utf8_bytes(client: TestClient) -> None:
    """Multibyte UTF-8 context exceeding 32000 bytes must fail with 422."""
    agent = client.post("/api/v1/agents", json=_agent_payload("utf8-agent")).json()

    # 8001 * 4-byte emoji = 32004 UTF-8 bytes (< 32000 characters, > 32000 bytes)
    oversized_resp = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": agent["id"],
            "input": {"prompt": "Check UTF-8", "context": {"data": "🚀" * 8001}},
        },
    )
    assert oversized_resp.status_code == 422

    # 7990 * 4-byte emoji = 31960 UTF-8 bytes + JSON overhead < 32000 bytes
    ok_resp = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": agent["id"],
            "input": {"prompt": "Check UTF-8", "context": {"data": "🚀" * 7990}},
        },
    )
    assert ok_resp.status_code == 201


@pytest.mark.parametrize(
    ("env_name", "expected_status"),
    [
        ("development", 201),
        ("test", 201),
        ("staging", 422),
        ("production", 422),
    ],
)
def test_test_provider_restricted_by_environment(
    tmp_path: Path,
    env_name: str,
    expected_status: int,
) -> None:
    """The 'test' provider is allowed in development/test and rejected in staging/prod."""
    db_path = tmp_path / f"{env_name}.db"
    settings = Settings(
        _env_file=None,
        environment=env_name,
        database_url=f"sqlite:///{db_path.as_posix()}",
        api_key=SecretStr("env-test-api-key"),
        allow_public_registration=True,
    )
    app = create_app(settings)
    with TestClient(app) as env_client:
        Base.metadata.create_all(bind=app.state.engine)
        authenticate_test_client(env_client, api_key="env-test-api-key")
        resp = env_client.post(
            "/api/v1/agents",
            json=_agent_payload(f"test-prov-{env_name}"),
        )
        assert resp.status_code == expected_status


def test_unconfigured_api_key_fails_closed_with_503(tmp_path: Path) -> None:
    """Server with no API_KEY configured must fail closed (503) on protected routes."""
    db_path = tmp_path / "no_key.db"
    settings = Settings(
        _env_file=None,
        environment="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        api_key=None,
    )
    app = create_app(settings)
    with TestClient(app) as no_key_client:
        Base.metadata.create_all(bind=app.state.engine)
        resp = no_key_client.get("/api/v1/agents", headers={"X-API-Key": "anything"})
        assert resp.status_code == 503


def test_production_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Staging and production must reject startup when API_KEY is missing."""
    monkeypatch.delenv("API_KEY", raising=False)
    with pytest.raises(ValidationError, match="API_KEY"):
        Settings(
            _env_file=None,
            environment="production",
            database_url="postgresql+psycopg://prod:strong@db.internal:5432/aegis",
        )


def test_test_behavior_rejected_for_live_providers(client: TestClient) -> None:
    """test_behavior must be rejected when model_provider is openai or anthropic."""
    resp = client.post(
        "/api/v1/agents",
        json=_agent_payload(
            "bad-live-config",
            model_provider="openai",
            model_name="gpt-4o-mini",
            configuration={"test_behavior": "slow"},
        ),
    )
    assert resp.status_code == 422


def test_global_token_ceiling_overrides_agent_budget(tmp_path: Path) -> None:
    """Settings.max_allowed_total_tokens must cap per-agent max_total_tokens."""
    db_path = tmp_path / "ceiling.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        api_key=SecretStr("ceiling-key"),
        max_allowed_total_tokens=40,
    )
    app = create_app(settings)
    with TestClient(app) as capped_client:
        Base.metadata.create_all(bind=app.state.engine)
        authenticate_test_client(capped_client, api_key="ceiling-key")
        agent = capped_client.post(
            "/api/v1/agents",
            json=_agent_payload(
                "capped-agent",
                configuration={"max_total_tokens": 4096},
            ),
        ).json()
        run = capped_client.post(
            "/api/v1/agents/runs",
            json={"agent_id": agent["id"], "input": {"prompt": "Test ceiling"}},
        ).json()
        assert run["status"] == "failed"
        assert run["error"]["category"] == "budget_exceeded"


def test_unexpected_executor_crash_persists_failed_run(client: TestClient) -> None:
    """If AgentExecutor.execute raises unexpectedly, AgentRun must not stay running."""
    agent = client.post("/api/v1/agents", json=_agent_payload("crash-agent")).json()

    with patch(
        "app.services.run_service.AgentExecutor.execute",
        new=AsyncMock(side_effect=RuntimeError("unhandled crash")),
    ):
        run_resp = client.post(
            "/api/v1/agents/runs",
            json={"agent_id": agent["id"], "input": {"prompt": "Crash safely"}},
        )

    assert run_resp.status_code == 201
    run = run_resp.json()
    assert run["status"] == "failed"
    assert run["error"]["category"] == "internal_error"
    assert "unhandled crash" not in run["error"]["message"]
    assert run["completed_at"] is not None


def test_update_agent_definition(client: TestClient) -> None:
    """PATCH /api/v1/agents/{id} updates mutable fields and enforces provider rules."""
    agent = client.post("/api/v1/agents", json=_agent_payload("patch-agent")).json()
    res = client.patch(
        f"/api/v1/agents/{agent['id']}",
        json={
            "description": "Updated description",
            "system_prompt": "Updated prompt",
            "configuration": {"temperature": 0.3, "max_tokens": 256},
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["description"] == "Updated description"
    assert data["system_prompt"] == "Updated prompt"
    assert data["configuration"]["temperature"] == 0.3

    bad = client.patch(
        f"/api/v1/agents/{agent['id']}",
        json={
            "model_provider": "openai",
            "model_name": "gpt-4o-mini",
            "configuration": {"test_behavior": "slow"},
        },
    )
    assert bad.status_code == 422
