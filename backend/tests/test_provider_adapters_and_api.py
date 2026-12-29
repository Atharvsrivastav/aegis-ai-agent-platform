"""Comprehensive tests for multi-provider adapters, discovery, error classification, and API."""

from __future__ import annotations

import asyncio
import base64
import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.bedrock import BedrockConverseModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.runtime.providers import (
    ProviderConfigurationError,
    classify_provider_exception,
    estimate_cost_usd,
    resolve_model,
)
from app.runtime.providers import (
    test_and_discover_provider as probe_and_discover_provider,
)
from app.runtime.schemas import AgentConfiguration, TokenUsage


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "environment": "test",
        "database_url": "sqlite:///:memory:",
        "api_key": "test-api-key",
        "provider_encryption_key": base64.b64encode(os.urandom(32)).decode("ascii"),
        "provider_encryption_key_id": "v1",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_resolve_all_seven_provider_adapters() -> None:
    cfg = AgentConfiguration()
    settings = _make_settings()

    assert isinstance(
        resolve_model("openai", "gpt-4o", settings, cfg, credentials={"api_key": "sk-123"}),
        OpenAIChatModel,
    )
    assert isinstance(
        resolve_model(
            "anthropic",
            "claude-sonnet-4-20250514",
            settings,
            cfg,
            credentials={"api_key": "sk-ant-123"},
        ),
        AnthropicModel,
    )
    assert isinstance(
        resolve_model(
            "google", "gemini-2.5-flash", settings, cfg, credentials={"api_key": "AIza-123"}
        ),
        GoogleModel,
    )
    assert isinstance(
        resolve_model(
            "openai_compatible",
            "deepseek-chat",
            settings,
            cfg,
            credentials={"api_key": "sk-compat-123"},
            connection_config={"base_url": "https://api.deepseek.com/v1"},
        ),
        OpenAIChatModel,
    )
    assert isinstance(
        resolve_model(
            "ollama",
            "llama3.2",
            settings,
            cfg,
            credentials={},
            connection_config={"base_url": "http://127.0.0.1:11434"},
        ),
        OpenAIChatModel,
    )
    assert isinstance(
        resolve_model(
            "azure_openai",
            "gpt-4o",
            settings,
            cfg,
            credentials={"api_key": "az-key-123"},
            connection_config={
                "endpoint": "https://example.openai.azure.com",
                "api_version": "2024-10-21",
                "deployment_name": "gpt-4o-prod",
            },
        ),
        OpenAIChatModel,
    )
    assert isinstance(
        resolve_model(
            "bedrock",
            "anthropic.claude-3-5-sonnet-20241022-v2:0",
            settings,
            cfg,
            credentials={
                "aws_access_key_id": "AKIA1234567890ABCDEF",
                "aws_secret_access_key": "secret-key",
            },
            connection_config={"region": "us-east-1"},
        ),
        BedrockConverseModel,
    )


def test_missing_credentials_and_test_disabled_in_prod() -> None:
    cfg = AgentConfiguration()
    prod = _make_settings(
        environment="production",
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
    )
    with pytest.raises(ProviderConfigurationError):
        resolve_model("test", "test-model-v1", prod, cfg)

    for provider, conn_cfg in (
        ("openai", None),
        ("anthropic", None),
        ("google", None),
        ("openai_compatible", {"base_url": "https://openrouter.ai/api/v1"}),
        ("ollama", None),
        ("azure_openai", {"endpoint": "https://example.openai.azure.com"}),
        ("bedrock", {"region": "us-east-1"}),
    ):
        with pytest.raises(ProviderConfigurationError):
            resolve_model(
                provider,
                "any-model",
                prod,
                cfg,
                credentials={},
                connection_config=conn_cfg,
            )


def test_provider_error_classification_and_redaction() -> None:
    class _FakeHttpErr(Exception):
        def __init__(self, msg: str, status_code: int) -> None:
            super().__init__(msg)
            self.status_code = status_code

    auth_err = classify_provider_exception(
        _FakeHttpErr("Incorrect API key provided: sk-secret-1234567890", 401),
        known_secrets=("sk-secret-1234567890",),
    )
    assert auth_err.category == "provider_auth_error"
    assert auth_err.retryable is False
    assert "sk-secret-1234567890" not in auth_err.message

    model_err = classify_provider_exception(
        _FakeHttpErr("Model not found: unknown-model-x", 404)
    )
    assert model_err.category == "validation_error"
    assert model_err.retryable is False

    rate_err = classify_provider_exception(_FakeHttpErr("Rate limit exceeded", 429))
    assert rate_err.category == "provider_error"
    assert rate_err.retryable is True


def test_pricing_fallback_for_real_models() -> None:
    cost = estimate_cost_usd(
        "openai",
        "gpt-4o",
        TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000, total_tokens=2_000_000),
    )
    assert cost == Decimal("12.500000")
    assert (
        estimate_cost_usd(
            "openai",
            "unknown-custom-model",
            TokenUsage(input_tokens=100, output_tokens=100, total_tokens=200),
        )
        is None
    )


def test_connection_test_and_discovery_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings()

    async def _fake_get(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        if "api.openai.com" in url:
            return httpx.Response(
                200,
                json={"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]},
                request=httpx.Request("GET", url),
            )
        if "generativelanguage.googleapis.com" in url:
            return httpx.Response(
                401,
                text="Invalid API key AIzaFakeKey1234567890123456",
                request=httpx.Request("GET", url),
            )
        return httpx.Response(
            200,
            json={"models": [{"name": "llama3.2"}]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)

    async def _run() -> None:
        ok, msg, models = await probe_and_discover_provider(
            "openai", settings, credentials={"api_key": "sk-test-123456"}
        )
        assert ok is True
        assert "2 models" in msg
        assert [m["id"] for m in models] == ["gpt-4o", "gpt-4o-mini"]

        ok_g, msg_g, models_g = await probe_and_discover_provider(
            "google", settings, credentials={"api_key": "AIzaFakeKey1234567890123456"}
        )
        assert ok_g is False
        assert "AIzaFakeKey" not in msg_g
        assert models_g == []

        ok_o, _, models_o = await probe_and_discover_provider(
            "ollama",
            settings,
            credentials={},
            connection_config={"base_url": "http://127.0.0.1:11434"},
        )
        assert ok_o is True
        assert models_o == [{"id": "llama3.2", "display_name": "llama3.2"}]

    asyncio.run(_run())


def test_provider_api_crud_org_isolation_and_agent_binding(tmp_path: Path) -> None:
    db_path = tmp_path / "provider_api.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        api_key=SecretStr("test-api-key"),
        provider_encryption_key=SecretStr(base64.b64encode(os.urandom(32)).decode("ascii")),
        provider_encryption_key_id="v1",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        Base.metadata.create_all(bind=app.state.engine)

        def _reg_and_login(email: str, org_name: str) -> dict[str, str]:
            r = client.post(
                "/api/v1/auth/register",
                headers={"X-API-Key": "test-api-key"},
                json={
                    "email": email,
                    "password": "TestOwnerPassword!123",
                    "full_name": "Owner",
                    "organization_name": org_name,
                },
            )
            assert r.status_code == 201
            login = client.post(
                "/api/v1/auth/login",
                headers={"X-API-Key": "test-api-key"},
                json={"email": email, "password": "TestOwnerPassword!123"},
            )
            assert login.status_code == 200
            return {
                "X-API-Key": "test-api-key",
                "X-Session-Token": login.json()["session_token"],
            }

        headers_a = _reg_and_login("owner-a@aegis.test", "Org A")
        headers_b = _reg_and_login("owner-b@aegis.test", "Org B")

        cat_res = client.get("/api/v1/providers/catalog", headers=headers_a)
        assert cat_res.status_code == 200
        assert any(p["id"] == "google" for p in cat_res.json()["providers"])

        create_res = client.post(
            "/api/v1/providers/connections",
            headers=headers_a,
            json={
                "name": "openai-byok",
                "provider": "openai",
                "auth_mode": "byok",
                "credentials": {"api_key": "sk-live-secret-9999"},
                "config": {},
            },
        )
        assert create_res.status_code == 201
        conn_data = create_res.json()
        assert conn_data["credential_hint"] == "****9999"
        assert "sk-live-secret" not in str(conn_data)

        # Org B cannot see or revoke Org A's connection
        list_b = client.get("/api/v1/providers/connections", headers=headers_b)
        assert list_b.status_code == 200
        assert list_b.json()["total"] == 0

        revoke_b = client.post(
            f"/api/v1/providers/connections/{conn_data['id']}/revoke",
            headers=headers_b,
        )
        assert revoke_b.status_code == 404

        # Register agent linked to Org A connection
        agent_res = client.post(
            "/api/v1/agents",
            headers=headers_a,
            json={
                "name": "multi-provider-agent",
                "model_provider": "openai",
                "model_name": "gpt-4o",
                "provider_connection_id": conn_data["id"],
                "system_prompt": "Be concise.",
            },
        )
        assert agent_res.status_code == 201
        assert agent_res.json()["provider_connection_id"] == conn_data["id"]
        assert agent_res.json()["validation_status"] == "unvalidated"

        # Org B cannot bind to Org A's connection
        agent_b = client.post(
            "/api/v1/agents",
            headers=headers_b,
            json={
                "name": "cross-org-agent",
                "model_provider": "openai",
                "model_name": "gpt-4o",
                "provider_connection_id": conn_data["id"],
                "system_prompt": "Be concise.",
            },
        )
        assert agent_b.status_code == 422

        # Org B cannot delete Org A's connection
        del_b = client.delete(
            f"/api/v1/providers/connections/{conn_data['id']}",
            headers=headers_b,
        )
        assert del_b.status_code == 404

        # Cannot delete connection while referenced by an agent
        del_conflict = client.delete(
            f"/api/v1/providers/connections/{conn_data['id']}",
            headers=headers_a,
        )
        assert del_conflict.status_code == 409

        # Create & delete an unreferenced open-source provider connection (NVIDIA NIM)
        nim_res = client.post(
            "/api/v1/providers/connections",
            headers=headers_a,
            json={
                "name": "nvidia-nim-temp",
                "provider": "nvidia",
                "auth_mode": "byok",
                "credentials": {"api_key": "nvapi-test-secret-1234"},
            },
        )
        assert nim_res.status_code == 201
        nim_id = nim_res.json()["id"]

        del_ok = client.delete(
            f"/api/v1/providers/connections/{nim_id}",
            headers=headers_a,
        )
        assert del_ok.status_code == 204


def test_open_source_provider_presets_and_catalog_cost_fallback(
    test_settings: Settings,
) -> None:
    """Verify NVIDIA, OpenRouter, Groq, Together, HuggingFace adapters and catalog pricing."""
    from app.runtime.schemas import AgentConfiguration
    from app.telemetry.pricing import calculate_cost_for_execution

    for provider_id in ("nvidia", "openrouter", "groq", "together", "huggingface"):
        model = resolve_model(
            provider_id,
            "test-model",
            test_settings,
            AgentConfiguration(),
            credentials={"api_key": "test-key-xyz"},
        )
        assert isinstance(model, OpenAIChatModel)

    app = create_app(test_settings)
    with TestClient(app):
        Base.metadata.create_all(bind=app.state.engine)
        sf = app.state.session_factory
        with sf() as db:
            gem = calculate_cost_for_execution(
                db,
                provider="google",
                model_name="gemini-2.5-flash",
                input_tokens=405,
                output_tokens=63,
            )
            assert gem.pricing_source == "catalog_reference"
            assert gem.pricing_version == "catalog-v1"
            assert gem.total_estimated_cost == Decimal("0.000099")

            nim = calculate_cost_for_execution(
                db,
                provider="nvidia",
                model_name="meta/llama-3.3-70b-instruct",
                input_tokens=1000,
                output_tokens=500,
            )
            assert nim.pricing_source == "catalog_reference"
            assert nim.total_estimated_cost == Decimal("0.000000")
