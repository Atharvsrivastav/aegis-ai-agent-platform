"""Canonical multi-provider and model capability registry."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

ProviderId = Literal[
    "openai",
    "anthropic",
    "google",
    "nvidia",
    "openrouter",
    "groq",
    "together",
    "huggingface",
    "openai_compatible",
    "ollama",
    "azure_openai",
    "bedrock",
    "test",
]

ALL_PROVIDER_IDS: tuple[str, ...] = (
    "openai",
    "anthropic",
    "google",
    "nvidia",
    "openrouter",
    "groq",
    "together",
    "huggingface",
    "openai_compatible",
    "ollama",
    "azure_openai",
    "bedrock",
    "test",
)


@dataclass(frozen=True)
class ModelCapability:
    """Capability and reference pricing metadata for a supported model."""

    id: str
    display_name: str
    context_window: int | None
    max_output_tokens: int
    supports_temperature: bool = True
    supports_tools: bool = True
    supports_structured_output: bool = True
    input_cost_per_1m_usd: Decimal | None = None
    output_cost_per_1m_usd: Decimal | None = None


@dataclass(frozen=True)
class ProviderSpec:
    """Static definition of an AI provider integration."""

    id: ProviderId
    display_name: str
    description: str
    supports_env_managed: bool
    supports_byok: bool
    supports_model_discovery: bool
    requires_base_url: bool
    config_fields: tuple[str, ...]
    credential_fields: tuple[str, ...]
    models: tuple[ModelCapability, ...]


PROVIDER_CATALOG: dict[str, ProviderSpec] = {
    "openai": ProviderSpec(
        id="openai",
        display_name="OpenAI",
        description="OpenAI Chat Completions API (GPT-4o, GPT-4.1, o-series).",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="gpt-4o",
                display_name="GPT-4o",
                context_window=128_000,
                max_output_tokens=16_384,
                input_cost_per_1m_usd=Decimal("2.50"),
                output_cost_per_1m_usd=Decimal("10.00"),
            ),
            ModelCapability(
                id="gpt-4o-mini",
                display_name="GPT-4o mini",
                context_window=128_000,
                max_output_tokens=16_384,
                input_cost_per_1m_usd=Decimal("0.15"),
                output_cost_per_1m_usd=Decimal("0.60"),
            ),
            ModelCapability(
                id="gpt-4.1",
                display_name="GPT-4.1",
                context_window=1_047_576,
                max_output_tokens=32_768,
                input_cost_per_1m_usd=Decimal("2.00"),
                output_cost_per_1m_usd=Decimal("8.00"),
            ),
            ModelCapability(
                id="gpt-4.1-mini",
                display_name="GPT-4.1 mini",
                context_window=1_047_576,
                max_output_tokens=32_768,
                input_cost_per_1m_usd=Decimal("0.40"),
                output_cost_per_1m_usd=Decimal("1.60"),
            ),
            ModelCapability(
                id="o3-mini",
                display_name="o3-mini",
                context_window=200_000,
                max_output_tokens=100_000,
                supports_temperature=False,
                input_cost_per_1m_usd=Decimal("1.10"),
                output_cost_per_1m_usd=Decimal("4.40"),
            ),
        ),
    ),
    "anthropic": ProviderSpec(
        id="anthropic",
        display_name="Anthropic",
        description="Anthropic Messages API (Claude Sonnet, Haiku, Opus).",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="claude-sonnet-4-20250514",
                display_name="Claude Sonnet 4",
                context_window=200_000,
                max_output_tokens=64_000,
                input_cost_per_1m_usd=Decimal("3.00"),
                output_cost_per_1m_usd=Decimal("15.00"),
            ),
            ModelCapability(
                id="claude-3-7-sonnet-20250219",
                display_name="Claude 3.7 Sonnet",
                context_window=200_000,
                max_output_tokens=64_000,
                input_cost_per_1m_usd=Decimal("3.00"),
                output_cost_per_1m_usd=Decimal("15.00"),
            ),
            ModelCapability(
                id="claude-3-5-haiku-20241022",
                display_name="Claude 3.5 Haiku",
                context_window=200_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.80"),
                output_cost_per_1m_usd=Decimal("4.00"),
            ),
        ),
    ),
    "google": ProviderSpec(
        id="google",
        display_name="Google Gemini",
        description="Google Gemini Developer API via google-genai SDK.",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="gemini-2.5-flash",
                display_name="Gemini 2.5 Flash",
                context_window=1_048_576,
                max_output_tokens=65_536,
                input_cost_per_1m_usd=Decimal("0.15"),
                output_cost_per_1m_usd=Decimal("0.60"),
            ),
            ModelCapability(
                id="gemini-2.5-pro",
                display_name="Gemini 2.5 Pro",
                context_window=1_048_576,
                max_output_tokens=65_536,
                input_cost_per_1m_usd=Decimal("1.25"),
                output_cost_per_1m_usd=Decimal("10.00"),
            ),
            ModelCapability(
                id="gemini-2.0-flash",
                display_name="Gemini 2.0 Flash",
                context_window=1_048_576,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.10"),
                output_cost_per_1m_usd=Decimal("0.40"),
            ),
        ),
    ),
    "nvidia": ProviderSpec(
        id="nvidia",
        display_name="NVIDIA NIM",
        description=(
            "NVIDIA NIM serverless inference (free developer credits; "
            "Llama, DeepSeek, Qwen, Nemotron)."
        ),
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="meta/llama-3.3-70b-instruct",
                display_name="Llama 3.3 70B Instruct (NIM)",
                context_window=128_000,
                max_output_tokens=4_096,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="deepseek-ai/deepseek-r1",
                display_name="DeepSeek R1 (NIM)",
                context_window=128_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="qwen/qwen2.5-72b-instruct",
                display_name="Qwen 2.5 72B Instruct (NIM)",
                context_window=32_768,
                max_output_tokens=4_096,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="nvidia/llama-3.1-nemotron-70b-instruct",
                display_name="Nemotron 70B Instruct (NIM)",
                context_window=128_000,
                max_output_tokens=4_096,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
        ),
    ),
    "openrouter": ProviderSpec(
        id="openrouter",
        display_name="OpenRouter",
        description="OpenRouter unified gateway including free open-source :free models.",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="meta-llama/llama-3.3-70b-instruct:free",
                display_name="Llama 3.3 70B (:free)",
                context_window=128_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="deepseek/deepseek-chat-v3-0324:free",
                display_name="DeepSeek V3 (:free)",
                context_window=64_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="google/gemma-3-27b-it:free",
                display_name="Gemma 3 27B (:free)",
                context_window=96_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="qwen/qwen3-32b:free",
                display_name="Qwen 3 32B (:free)",
                context_window=32_768,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
        ),
    ),
    "groq": ProviderSpec(
        id="groq",
        display_name="Groq",
        description="Groq LPU fast inference with free developer tier for open-weight models.",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="llama-3.3-70b-versatile",
                display_name="Llama 3.3 70B Versatile",
                context_window=128_000,
                max_output_tokens=32_768,
                input_cost_per_1m_usd=Decimal("0.59"),
                output_cost_per_1m_usd=Decimal("0.79"),
            ),
            ModelCapability(
                id="llama-3.1-8b-instant",
                display_name="Llama 3.1 8B Instant",
                context_window=128_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.05"),
                output_cost_per_1m_usd=Decimal("0.08"),
            ),
            ModelCapability(
                id="qwen-qwq-32b",
                display_name="Qwen QwQ 32B",
                context_window=128_000,
                max_output_tokens=16_384,
                input_cost_per_1m_usd=Decimal("0.29"),
                output_cost_per_1m_usd=Decimal("0.39"),
            ),
            ModelCapability(
                id="gemma2-9b-it",
                display_name="Gemma 2 9B",
                context_window=8_192,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.20"),
                output_cost_per_1m_usd=Decimal("0.20"),
            ),
        ),
    ),
    "together": ProviderSpec(
        id="together",
        display_name="Together AI",
        description=(
            "Together AI open-source inference including free-tier "
            "Llama and DeepSeek models."
        ),
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="meta-llama/Llama-3.3-70B-Instruct-Turbo-Free",
                display_name="Llama 3.3 70B Turbo (Free)",
                context_window=128_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="deepseek-ai/DeepSeek-R1-Distill-Llama-70B-free",
                display_name="DeepSeek R1 Distill 70B (Free)",
                context_window=128_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="Qwen/Qwen2.5-72B-Instruct-Turbo",
                display_name="Qwen 2.5 72B Instruct Turbo",
                context_window=32_768,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("1.20"),
                output_cost_per_1m_usd=Decimal("1.20"),
            ),
        ),
    ),
    "huggingface": ProviderSpec(
        id="huggingface",
        display_name="Hugging Face",
        description="Hugging Face Serverless Inference Router for open-source models.",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=(),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="meta-llama/Llama-3.3-70B-Instruct",
                display_name="Llama 3.3 70B Instruct (HF)",
                context_window=128_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="Qwen/Qwen2.5-72B-Instruct",
                display_name="Qwen 2.5 72B Instruct (HF)",
                context_window=32_768,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="mistralai/Mistral-7B-Instruct-v0.3",
                display_name="Mistral 7B Instruct v0.3 (HF)",
                context_window=32_768,
                max_output_tokens=4_096,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
        ),
    ),
    "openai_compatible": ProviderSpec(
        id="openai_compatible",
        display_name="OpenAI-Compatible",
        description="OpenRouter, Groq, DeepSeek, Mistral, or custom OpenAI-compatible endpoints.",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=True,
        config_fields=("base_url", "vendor"),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="deepseek-chat",
                display_name="DeepSeek Chat (V3)",
                context_window=64_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.27"),
                output_cost_per_1m_usd=Decimal("1.10"),
            ),
            ModelCapability(
                id="llama-3.3-70b-versatile",
                display_name="Llama 3.3 70B (Groq)",
                context_window=128_000,
                max_output_tokens=32_768,
                input_cost_per_1m_usd=Decimal("0.59"),
                output_cost_per_1m_usd=Decimal("0.79"),
            ),
            ModelCapability(
                id="mistral-large-latest",
                display_name="Mistral Large",
                context_window=128_000,
                max_output_tokens=16_384,
                input_cost_per_1m_usd=Decimal("2.00"),
                output_cost_per_1m_usd=Decimal("6.00"),
            ),
        ),
    ),
    "ollama": ProviderSpec(
        id="ollama",
        display_name="Ollama",
        description="Self-hosted Ollama server (/v1 chat completions and /api/tags discovery).",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=True,
        config_fields=("base_url",),
        credential_fields=(),
        models=(
            ModelCapability(
                id="llama3.2",
                display_name="Llama 3.2",
                context_window=128_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
            ModelCapability(
                id="qwen2.5:14b",
                display_name="Qwen 2.5 14B",
                context_window=32_768,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
        ),
    ),
    "azure_openai": ProviderSpec(
        id="azure_openai",
        display_name="Azure OpenAI",
        description="Azure OpenAI Service deployments with Entra/API key authentication.",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=False,
        requires_base_url=True,
        config_fields=("endpoint", "api_version", "deployment_name"),
        credential_fields=("api_key",),
        models=(
            ModelCapability(
                id="gpt-4o",
                display_name="Azure GPT-4o Deployment",
                context_window=128_000,
                max_output_tokens=16_384,
                input_cost_per_1m_usd=Decimal("2.50"),
                output_cost_per_1m_usd=Decimal("10.00"),
            ),
            ModelCapability(
                id="gpt-4o-mini",
                display_name="Azure GPT-4o mini Deployment",
                context_window=128_000,
                max_output_tokens=16_384,
                input_cost_per_1m_usd=Decimal("0.15"),
                output_cost_per_1m_usd=Decimal("0.60"),
            ),
        ),
    ),
    "bedrock": ProviderSpec(
        id="bedrock",
        display_name="AWS Bedrock",
        description="Amazon Bedrock Converse API via boto3.",
        supports_env_managed=True,
        supports_byok=True,
        supports_model_discovery=True,
        requires_base_url=False,
        config_fields=("region",),
        credential_fields=("aws_access_key_id", "aws_secret_access_key"),
        models=(
            ModelCapability(
                id="anthropic.claude-3-5-sonnet-20241022-v2:0",
                display_name="Claude 3.5 Sonnet v2 (Bedrock)",
                context_window=200_000,
                max_output_tokens=8_192,
                input_cost_per_1m_usd=Decimal("3.00"),
                output_cost_per_1m_usd=Decimal("15.00"),
            ),
            ModelCapability(
                id="amazon.nova-pro-v1:0",
                display_name="Amazon Nova Pro",
                context_window=300_000,
                max_output_tokens=5_000,
                input_cost_per_1m_usd=Decimal("0.80"),
                output_cost_per_1m_usd=Decimal("3.20"),
            ),
        ),
    ),
    "test": ProviderSpec(
        id="test",
        display_name="Deterministic Test Provider",
        description="Offline deterministic FunctionModel for local development and CI tests only.",
        supports_env_managed=True,
        supports_byok=False,
        supports_model_discovery=False,
        requires_base_url=False,
        config_fields=(),
        credential_fields=(),
        models=(
            ModelCapability(
                id="test-model-v1",
                display_name="Test Model v1",
                context_window=128_000,
                max_output_tokens=16_384,
                input_cost_per_1m_usd=Decimal("0.00"),
                output_cost_per_1m_usd=Decimal("0.00"),
            ),
        ),
    ),
}


def list_provider_specs(*, environment: str) -> list[ProviderSpec]:
    """Return supported provider specs, excluding 'test' in staging and production."""
    hide_test = environment in {"staging", "production"}
    return [
        spec
        for key, spec in PROVIDER_CATALOG.items()
        if not (hide_test and key == "test")
    ]


def get_provider_spec(provider: str) -> ProviderSpec | None:
    """Look up a provider specification by ID."""
    return PROVIDER_CATALOG.get(provider)


def get_model_capability(provider: str, model_name: str) -> ModelCapability | None:
    """Look up static capability and reference pricing for a provider/model pair."""
    spec = PROVIDER_CATALOG.get(provider)
    if spec is None:
        return None
    for model in spec.models:
        if model.id == model_name:
            return model
    return None
