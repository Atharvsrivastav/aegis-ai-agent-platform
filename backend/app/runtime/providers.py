"""LLM provider abstraction and deterministic test provider."""

import asyncio
import json
from decimal import Decimal

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RequestUsage

from app.core.config import Settings
from app.runtime.schemas import AgentConfiguration, TokenUsage


class ProviderConfigurationError(Exception):
    """Raised when a configured LLM provider lacks required credentials or setup."""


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
) -> Model:
    """Resolve a PydanticAI Model instance from provider configuration and env secrets."""
    if provider == "test":
        if settings.environment in {"staging", "production"}:
            raise ProviderConfigurationError(
                "The 'test' model provider is disabled in staging and production."
            )
        return _build_test_model(model_name, config)

    if provider == "openai":
        if settings.openai_api_key is None or not settings.openai_api_key.get_secret_value():
            raise ProviderConfigurationError("OPENAI_API_KEY is not configured.")
        return OpenAIChatModel(
            model_name,
            provider=OpenAIProvider(api_key=settings.openai_api_key.get_secret_value()),
        )

    if provider == "anthropic":
        if (
            settings.anthropic_api_key is None
            or not settings.anthropic_api_key.get_secret_value()
        ):
            raise ProviderConfigurationError("ANTHROPIC_API_KEY is not configured.")
        return AnthropicModel(
            model_name,
            provider=AnthropicProvider(
                api_key=settings.anthropic_api_key.get_secret_value()
            ),
        )

    raise ProviderConfigurationError(f"Unsupported model provider: {provider}")


def estimate_cost_usd(
    provider: str,
    model_name: str,
    usage: TokenUsage,
) -> Decimal | None:
    """Estimate execution cost in USD when deterministic pricing is known."""
    if provider == "test":
        return Decimal("0.000000")
    return None
