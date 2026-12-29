"""LLM provider abstraction, multi-provider adapters, discovery, and error classification."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.bedrock import BedrockConverseModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.azure import AzureProvider
from pydantic_ai.providers.bedrock import BedrockProvider
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RequestUsage

from app.core.config import Settings
from app.core.provider_crypto import redact_provider_secrets
from app.runtime.provider_registry import get_model_capability, get_provider_spec
from app.runtime.schemas import AgentConfiguration, RunError, TokenUsage

_ONE_MILLION = Decimal("1000000")
_QUANTIZE_6 = Decimal("0.000001")
_METADATA_HOSTS = frozenset({"169.254.169.254", "metadata.google.internal", "metadata"})


class ProviderConfigurationError(Exception):
    """Raised when a configured LLM provider lacks required credentials or setup."""


def validate_provider_url(
    url: str,
    *,
    allow_http: bool = False,
    label: str = "base_url",
) -> str:
    """Validate provider endpoint URL and block cloud metadata hosts."""
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    allowed_schemes = ("https", "http") if allow_http else ("https",)
    if parsed.scheme not in allowed_schemes or not parsed.netloc:
        raise ProviderConfigurationError(
            f"Invalid {label}: must use {'http/https' if allow_http else 'https'} scheme."
        )
    hostname = (parsed.hostname or "").lower()
    if not hostname or hostname in _METADATA_HOSTS:
        raise ProviderConfigurationError(f"Prohibited host in {label}.")
    return cleaned


_OPENAI_COMPAT_PRESETS: dict[str, tuple[str, str]] = {
    "nvidia": ("https://integrate.api.nvidia.com/v1", "nvidia_api_key"),
    "openrouter": ("https://openrouter.ai/api/v1", "openrouter_api_key"),
    "groq": ("https://api.groq.com/openai/v1", "groq_api_key"),
    "together": ("https://api.together.xyz/v1", "together_api_key"),
    "huggingface": ("https://router.huggingface.co/v1", "huggingface_api_key"),
}


def _normalize_ollama_v1_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    return cleaned if cleaned.endswith("/v1") else f"{cleaned}/v1"


def _normalize_ollama_root_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    return cleaned[:-3] if cleaned.endswith("/v1") else cleaned


def _resolve_env_credentials(
    provider: str,
    settings: Settings,
    config: dict[str, Any],
) -> tuple[dict[str, str], dict[str, Any]]:
    """Resolve central environment-managed credentials and non-secret config."""
    merged_cfg = dict(config)
    if provider == "openai":
        key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
        return ({"api_key": key} if key else {}), merged_cfg
    if provider == "anthropic":
        key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else ""
        return ({"api_key": key} if key else {}), merged_cfg
    if provider == "google":
        key = settings.google_api_key.get_secret_value() if settings.google_api_key else ""
        return ({"api_key": key} if key else {}), merged_cfg
    if provider in _OPENAI_COMPAT_PRESETS:
        default_url, attr_name = _OPENAI_COMPAT_PRESETS[provider]
        secret = getattr(settings, attr_name, None)
        key = secret.get_secret_value() if secret else ""
        if not merged_cfg.get("base_url"):
            merged_cfg["base_url"] = default_url
        return ({"api_key": key} if key else {}), merged_cfg
    if provider == "openai_compatible":
        vendor = str(merged_cfg.get("vendor") or "").lower()
        key = ""
        if vendor == "openrouter" and settings.openrouter_api_key:
            key = settings.openrouter_api_key.get_secret_value()
        elif vendor == "groq" and settings.groq_api_key:
            key = settings.groq_api_key.get_secret_value()
        elif vendor == "deepseek" and settings.deepseek_api_key:
            key = settings.deepseek_api_key.get_secret_value()
        elif vendor == "mistral" and settings.mistral_api_key:
            key = settings.mistral_api_key.get_secret_value()
        elif settings.openai_compatible_api_key:
            key = settings.openai_compatible_api_key.get_secret_value()
        if not merged_cfg.get("base_url") and settings.openai_compatible_base_url:
            merged_cfg["base_url"] = settings.openai_compatible_base_url
        return ({"api_key": key} if key else {}), merged_cfg
    if provider == "ollama":
        if not merged_cfg.get("base_url") and settings.ollama_base_url:
            merged_cfg["base_url"] = settings.ollama_base_url
        return {}, merged_cfg
    if provider == "azure_openai":
        key = (
            settings.azure_openai_api_key.get_secret_value()
            if settings.azure_openai_api_key
            else ""
        )
        if not merged_cfg.get("endpoint") and settings.azure_openai_endpoint:
            merged_cfg["endpoint"] = settings.azure_openai_endpoint
        if not merged_cfg.get("api_version"):
            merged_cfg["api_version"] = settings.azure_openai_api_version
        return ({"api_key": key} if key else {}), merged_cfg
    if provider == "bedrock":
        creds: dict[str, str] = {}
        if settings.aws_access_key_id:
            creds["aws_access_key_id"] = settings.aws_access_key_id.get_secret_value()
        if settings.aws_secret_access_key:
            creds["aws_secret_access_key"] = settings.aws_secret_access_key.get_secret_value()
        if settings.aws_session_token:
            creds["aws_session_token"] = settings.aws_session_token.get_secret_value()
        if not merged_cfg.get("region") and settings.aws_region:
            merged_cfg["region"] = settings.aws_region
        return creds, merged_cfg
    return {}, merged_cfg


def has_env_credentials_for_provider(provider: str, settings: Settings) -> bool:
    """Return True when central environment credentials/config exist for a provider."""
    if provider == "test":
        return settings.environment not in {"staging", "production"}
    creds, cfg = _resolve_env_credentials(provider, settings, {})
    if provider == "ollama":
        return bool(cfg.get("base_url"))
    if provider == "azure_openai":
        return bool(creds.get("api_key") and cfg.get("endpoint"))
    if provider == "bedrock":
        return bool(
            creds.get("aws_access_key_id")
            and creds.get("aws_secret_access_key")
            and cfg.get("region")
        )
    if provider in _OPENAI_COMPAT_PRESETS:
        return bool(creds.get("api_key") and cfg.get("base_url"))
    if provider == "openai_compatible":
        return bool(creds.get("api_key") and cfg.get("base_url"))
    return bool(creds.get("api_key"))


def _build_test_model(model_name: str, config: AgentConfiguration) -> FunctionModel:
    """Create a deterministic PydanticAI FunctionModel for offline automated tests."""
    behavior = config.test_behavior or "normal"

    async def _respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if behavior == "slow":
            await asyncio.sleep(config.timeout_seconds + 1.0)
        if behavior == "error":
            raise RuntimeError("Simulated upstream provider failure.")
        if behavior == "invalid_json":
            return ModelResponse(
                parts=[TextPart("This is plain text, not valid structured JSON.")],
                usage=RequestUsage(input_tokens=12, output_tokens=8),
            )
        if behavior == "high_tokens":
            over_budget = config.max_total_tokens + 250
            payload = {
                "summary": "High-token response exceeding budget.",
                "answer": "Budget test output.",
                "confidence": 0.5,
                "metadata": {"provider": "test", "model": model_name},
            }
            return ModelResponse(
                parts=[TextPart(json.dumps(payload))],
                usage=RequestUsage(input_tokens=50, output_tokens=over_budget),
            )

        last_prompt = ""
        if behavior == "tool_call":
            has_tool_return = any(
                isinstance(part, ToolReturnPart)
                for msg in messages
                for part in msg.parts
            )
            if not has_tool_return:
                tool_name = "echo"
                tool_args: dict[str, object] = {"message": "hello"}
                if messages:
                    for part in reversed(messages[-1].parts):
                        content = getattr(part, "content", None)
                        if isinstance(content, str) and "Context:\n" in content:
                            _, raw_ctx = content.split("Context:\n", 1)
                            try:
                                ctx = json.loads(raw_ctx)
                                if isinstance(ctx.get("tool_name"), str):
                                    tool_name = ctx["tool_name"]
                                if isinstance(ctx.get("tool_args"), dict):
                                    tool_args = ctx["tool_args"]
                            except json.JSONDecodeError:
                                pass
                            break
                return ModelResponse(
                    parts=[ToolCallPart(tool_name=tool_name, args=tool_args)],
                    usage=RequestUsage(input_tokens=15, output_tokens=12),
                )

            tool_output = ""
            for msg in reversed(messages):
                for part in msg.parts:
                    if isinstance(part, ToolReturnPart):
                        tool_output = str(part.content)
                        break
                if tool_output:
                    break
            payload = {
                "summary": f"Completed tool_call with {model_name}",
                "answer": f"Tool returned: {tool_output}",
                "confidence": 0.99,
                "metadata": {"provider": "test", "tool_invoked": True},
            }
            return ModelResponse(
                parts=[TextPart(json.dumps(payload))],
                usage=RequestUsage(input_tokens=20, output_tokens=25),
            )

        if messages:
            for part in reversed(messages[-1].parts):
                content = getattr(part, "content", None)
                if isinstance(content, str):
                    last_prompt = content
                    break

        payload = {
            "summary": f"Processed request with {model_name}",
            "answer": f"Deterministic response for: {last_prompt[:200]}",
            "confidence": 0.95,
            "metadata": {
                "provider": "test",
                "model": model_name,
                "output_schema": "StructuredAgentOutput",
            },
        }
        return ModelResponse(
            parts=[TextPart(json.dumps(payload))],
            usage=RequestUsage(input_tokens=24, output_tokens=36),
        )

    return FunctionModel(_respond)


def resolve_model(
    provider: str,
    model_name: str,
    settings: Settings,
    config: AgentConfiguration,
    *,
    credentials: dict[str, str] | None = None,
    connection_config: dict[str, Any] | None = None,
) -> Model:
    """Resolve a PydanticAI Model instance from BYOK credentials or central env secrets."""
    if provider == "test":
        if settings.environment in {"staging", "production"}:
            raise ProviderConfigurationError(
                "The 'test' model provider is disabled in staging and production."
            )
        return _build_test_model(model_name, config)

    spec = get_provider_spec(provider)
    if spec is None:
        raise ProviderConfigurationError(f"Unsupported model provider: {provider}")

    env_creds, merged_cfg = _resolve_env_credentials(
        provider, settings, connection_config or {}
    )
    eff_creds = credentials if credentials is not None else env_creds
    allow_http = settings.environment in {"development", "test"}

    if provider == "openai":
        api_key = eff_creds.get("api_key", "").strip()
        if not api_key:
            raise ProviderConfigurationError("OPENAI_API_KEY is not configured.")
        return OpenAIChatModel(model_name, provider=OpenAIProvider(api_key=api_key))

    if provider == "anthropic":
        api_key = eff_creds.get("api_key", "").strip()
        if not api_key:
            raise ProviderConfigurationError("ANTHROPIC_API_KEY is not configured.")
        return AnthropicModel(model_name, provider=AnthropicProvider(api_key=api_key))

    if provider == "google":
        api_key = eff_creds.get("api_key", "").strip()
        if not api_key:
            raise ProviderConfigurationError("GOOGLE_API_KEY is not configured.")
        return GoogleModel(model_name, provider=GoogleProvider(api_key=api_key))

    if provider in _OPENAI_COMPAT_PRESETS or provider == "openai_compatible":
        default_url = (
            _OPENAI_COMPAT_PRESETS[provider][0]
            if provider in _OPENAI_COMPAT_PRESETS
            else ""
        )
        api_key = eff_creds.get("api_key", "").strip()
        raw_base_url = str(merged_cfg.get("base_url") or default_url).strip()
        if not raw_base_url:
            raise ProviderConfigurationError(
                f"{provider} provider requires base_url."
            )
        if not api_key:
            raise ProviderConfigurationError(
                f"{provider} provider requires an API key."
            )
        safe_url = validate_provider_url(raw_base_url, allow_http=allow_http)
        return OpenAIChatModel(
            model_name,
            provider=OpenAIProvider(base_url=safe_url, api_key=api_key),
        )

    if provider == "ollama":
        raw_base_url = str(merged_cfg.get("base_url") or "").strip()
        if not raw_base_url:
            raise ProviderConfigurationError("Ollama provider requires base_url.")
        safe_url = validate_provider_url(raw_base_url, allow_http=True)
        return OpenAIChatModel(
            model_name,
            provider=OllamaProvider(base_url=_normalize_ollama_v1_url(safe_url)),
        )

    if provider == "azure_openai":
        api_key = eff_creds.get("api_key", "").strip()
        raw_endpoint = str(merged_cfg.get("endpoint") or "").strip()
        api_version = str(
            merged_cfg.get("api_version") or settings.azure_openai_api_version
        ).strip()
        deployment = str(merged_cfg.get("deployment_name") or model_name).strip()
        if not raw_endpoint or not api_key:
            raise ProviderConfigurationError(
                "Azure OpenAI requires endpoint and api_key."
            )
        safe_endpoint = validate_provider_url(
            raw_endpoint, allow_http=allow_http, label="endpoint"
        )
        return OpenAIChatModel(
            deployment,
            provider=AzureProvider(
                azure_endpoint=safe_endpoint,
                api_version=api_version,
                api_key=api_key,
            ),
        )

    if provider == "bedrock":
        access_key = eff_creds.get("aws_access_key_id", "").strip()
        secret_key = eff_creds.get("aws_secret_access_key", "").strip()
        session_token = eff_creds.get("aws_session_token", "").strip() or None
        region = str(merged_cfg.get("region") or "").strip()
        if not access_key or not secret_key or not region:
            raise ProviderConfigurationError(
                "AWS Bedrock requires region, aws_access_key_id, and aws_secret_access_key."
            )
        return BedrockConverseModel(
            model_name,
            provider=BedrockProvider(
                region_name=region,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                aws_session_token=session_token,
            ),
        )

    raise ProviderConfigurationError(f"Unsupported model provider: {provider}")


def classify_provider_exception(
    exc: Exception,
    known_secrets: tuple[str, ...] = (),
) -> RunError:
    """Classify upstream provider failures into retryable/non-retryable RunError."""
    status_code = getattr(exc, "status_code", None)
    raw_msg = redact_provider_secrets(str(exc), known_secrets=known_secrets)
    lowered = raw_msg.lower()

    if status_code in (401, 403) or any(
        tok in lowered
        for tok in (
            "invalid api key",
            "incorrect api key",
            "authentication",
            "unauthorized",
            "permission denied",
            "access denied",
            "invalid x-api-key",
            "api_key_invalid",
        )
    ):
        return RunError(
            category="provider_auth_error",
            message=raw_msg[:1000] or "Provider authentication failed.",
            retryable=False,
        )

    if status_code in (400, 404, 422) or any(
        tok in lowered
        for tok in ("model not found", "does not exist", "unsupported model", "invalid model")
    ):
        return RunError(
            category="validation_error",
            message=raw_msg[:1000] or "Provider rejected model or request parameters.",
            retryable=False,
        )

    return RunError(
        category="provider_error",
        message=raw_msg[:1000] or "Upstream model provider execution failed.",
        retryable=True,
    )


async def test_and_discover_provider(
    provider: str,
    settings: Settings,
    *,
    credentials: dict[str, str] | None = None,
    connection_config: dict[str, Any] | None = None,
    timeout_seconds: float = 10.0,
) -> tuple[bool, str, list[dict[str, Any]]]:
    """Perform a live provider connectivity check and discover models where supported."""
    if provider == "test":
        if settings.environment in {"staging", "production"}:
            return False, "The 'test' provider is disabled in staging and production.", []
        return True, "Deterministic test provider is available.", [{"id": "test-model-v1"}]

    env_creds, merged_cfg = _resolve_env_credentials(
        provider, settings, connection_config or {}
    )
    eff_creds = credentials if credentials is not None else env_creds
    allow_http = settings.environment in {"development", "test"}
    known_secrets = tuple(v for v in eff_creds.values() if v)

    try:
        async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False) as client:
            if provider == "openai":
                api_key = eff_creds.get("api_key", "").strip()
                if not api_key:
                    return False, "OPENAI_API_KEY is not configured.", []
                resp = await client.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                return _parse_openai_models_response(resp, known_secrets)

            if provider == "anthropic":
                api_key = eff_creds.get("api_key", "").strip()
                if not api_key:
                    return False, "ANTHROPIC_API_KEY is not configured.", []
                resp = await client.get(
                    "https://api.anthropic.com/v1/models",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                    },
                )
                return _parse_openai_models_response(resp, known_secrets)

            if provider == "google":
                api_key = eff_creds.get("api_key", "").strip()
                if not api_key:
                    return False, "GOOGLE_API_KEY is not configured.", []
                resp = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": api_key},
                )
                if resp.status_code >= 400:
                    return False, _format_http_error(resp, known_secrets), []
                data = resp.json()
                models = [
                    {
                        "id": str(m.get("name", "")).removeprefix("models/"),
                        "display_name": m.get("displayName"),
                        "context_window": m.get("inputTokenLimit"),
                        "max_output_tokens": m.get("outputTokenLimit"),
                    }
                    for m in data.get("models", [])
                    if isinstance(m, dict) and m.get("name")
                ]
                return True, f"Connected ({len(models)} models discovered).", models[:50]

            if provider in _OPENAI_COMPAT_PRESETS or provider == "openai_compatible":
                default_url = (
                    _OPENAI_COMPAT_PRESETS[provider][0]
                    if provider in _OPENAI_COMPAT_PRESETS
                    else ""
                )
                api_key = eff_creds.get("api_key", "").strip()
                raw_url = str(merged_cfg.get("base_url") or default_url).strip()
                if not raw_url or not api_key:
                    return False, f"{provider} provider requires base_url and api_key.", []
                safe_url = validate_provider_url(raw_url, allow_http=allow_http)
                resp = await client.get(
                    f"{safe_url}/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                return _parse_openai_models_response(resp, known_secrets)

            if provider == "ollama":
                raw_url = str(merged_cfg.get("base_url") or "").strip()
                if not raw_url:
                    return False, "Ollama provider requires base_url.", []
                safe_url = validate_provider_url(raw_url, allow_http=True)
                root_url = _normalize_ollama_root_url(safe_url)
                resp = await client.get(f"{root_url}/api/tags")
                if resp.status_code >= 400:
                    return False, _format_http_error(resp, known_secrets), []
                data = resp.json()
                models = [
                    {"id": str(m.get("name")), "display_name": str(m.get("name"))}
                    for m in data.get("models", [])
                    if isinstance(m, dict) and m.get("name")
                ]
                return True, f"Connected to Ollama ({len(models)} local models).", models[:50]

            if provider == "azure_openai":
                api_key = eff_creds.get("api_key", "").strip()
                raw_endpoint = str(merged_cfg.get("endpoint") or "").strip()
                api_version = str(
                    merged_cfg.get("api_version") or settings.azure_openai_api_version
                ).strip()
                if not raw_endpoint or not api_key:
                    return False, "Azure OpenAI requires endpoint and api_key.", []
                safe_endpoint = validate_provider_url(
                    raw_endpoint, allow_http=allow_http, label="endpoint"
                )
                resp = await client.get(
                    f"{safe_endpoint}/openai/models",
                    params={"api-version": api_version},
                    headers={"api-key": api_key},
                )
                if resp.status_code >= 400:
                    return False, _format_http_error(resp, known_secrets), []
                return True, "Connected to Azure OpenAI endpoint.", []

            if provider == "bedrock":
                access_key = eff_creds.get("aws_access_key_id", "").strip()
                secret_key = eff_creds.get("aws_secret_access_key", "").strip()
                session_token = eff_creds.get("aws_session_token", "").strip() or None
                region = str(merged_cfg.get("region") or "").strip()
                if not access_key or not secret_key or not region:
                    return (
                        False,
                        "AWS Bedrock requires region, aws_access_key_id, and "
                        "aws_secret_access_key.",
                        [],
                    )
                return await asyncio.to_thread(
                    _test_bedrock_sync,
                    region,
                    access_key,
                    secret_key,
                    session_token,
                    known_secrets,
                )
    except Exception as exc:
        msg = redact_provider_secrets(str(exc), known_secrets=known_secrets)
        return False, msg[:500] or "Provider connection test failed.", []

    return False, f"Unsupported provider: {provider}", []


def _test_bedrock_sync(
    region: str,
    access_key: str,
    secret_key: str,
    session_token: str | None,
    known_secrets: tuple[str, ...],
) -> tuple[bool, str, list[dict[str, Any]]]:
    import boto3  # type: ignore[import-untyped]

    try:
        client = boto3.client(
            "bedrock",
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            aws_session_token=session_token,
        )
        resp = client.list_foundation_models(byOutputModality="TEXT")
        models = [
            {
                "id": str(m.get("modelId")),
                "display_name": m.get("modelName"),
            }
            for m in resp.get("modelSummaries", [])
            if isinstance(m, dict) and m.get("modelId")
        ]
        return True, f"Connected to AWS Bedrock ({len(models)} models).", models[:50]
    except Exception as exc:
        msg = redact_provider_secrets(str(exc), known_secrets=known_secrets)
        return False, msg[:500] or "AWS Bedrock connection failed.", []


def _format_http_error(resp: httpx.Response, known_secrets: tuple[str, ...]) -> str:
    body = redact_provider_secrets(resp.text[:300], known_secrets=known_secrets)
    return f"HTTP {resp.status_code}: {body}".strip()


def _parse_openai_models_response(
    resp: httpx.Response,
    known_secrets: tuple[str, ...],
) -> tuple[bool, str, list[dict[str, Any]]]:
    if resp.status_code >= 400:
        return False, _format_http_error(resp, known_secrets), []
    data = resp.json()
    models = [
        {"id": str(m.get("id")), "display_name": str(m.get("id"))}
        for m in data.get("data", [])
        if isinstance(m, dict) and m.get("id")
    ]
    return True, f"Connected ({len(models)} models discovered).", models[:50]


def estimate_cost_usd(
    provider: str,
    model_name: str,
    usage: TokenUsage,
) -> Decimal | None:
    """Estimate execution cost in USD using deterministic or catalog reference pricing."""
    if provider == "test":
        return Decimal("0.000000")
    cap = get_model_capability(provider, model_name)
    if (
        cap is None
        or cap.input_cost_per_1m_usd is None
        or cap.output_cost_per_1m_usd is None
    ):
        return None
    input_cost = (Decimal(usage.input_tokens) / _ONE_MILLION) * cap.input_cost_per_1m_usd
    output_cost = (Decimal(usage.output_tokens) / _ONE_MILLION) * cap.output_cost_per_1m_usd
    return (input_cost + output_cost).quantize(_QUANTIZE_6)
