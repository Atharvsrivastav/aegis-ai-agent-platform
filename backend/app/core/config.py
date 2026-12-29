"""Application settings loaded from environment variables."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_DEV_DATABASE_URL = (
    "postgresql+psycopg://aegis:aegis_local_dev_password@localhost:5432/aegis"
)


class Settings(BaseSettings):
    """Typed runtime configuration for the AEGIS backend."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = Field(default="AEGIS", min_length=1)
    app_version: str = Field(default="0.1.0", min_length=1)
    environment: Literal["development", "test", "staging", "production"] = "development"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    database_url: str = Field(
        default=_DEFAULT_DEV_DATABASE_URL,
        min_length=1,
    )
    migration_database_url: str | None = Field(default=None, min_length=1)
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_connect_timeout: int = Field(default=5, ge=1, le=60)
    db_echo: bool = False

    # API authentication (environment-only, fail-closed when unset)
    api_key: SecretStr | None = None
    api_key_previous: SecretStr | None = None

    # Webhook signing secret encryption keys (M9)
    webhook_encryption_key: SecretStr | None = None
    webhook_encryption_key_id: str = "v1"
    webhook_encryption_key_previous: SecretStr | None = None
    webhook_encryption_key_previous_id: str | None = None

    # Provider connection BYOK credential encryption keys (M10)
    provider_encryption_key: SecretStr | None = None
    provider_encryption_key_id: str = "v1"
    provider_encryption_key_previous: SecretStr | None = None
    provider_encryption_key_previous_id: str | None = None

    # Public registration & output secret redaction (M8.3)
    allow_public_registration: bool | None = None
    redact_persisted_secrets: bool = True

    @property
    def is_public_registration_allowed(self) -> bool:
        """Default public registration to False in staging/production unless explicitly set."""
        if self.allow_public_registration is not None:
            return self.allow_public_registration
        return self.environment in {"development", "test"}

    # LLM provider credentials (environment-only, never stored in DB)
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    google_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    nvidia_api_key: SecretStr | None = None
    together_api_key: SecretStr | None = None
    huggingface_api_key: SecretStr | None = None
    deepseek_api_key: SecretStr | None = None
    mistral_api_key: SecretStr | None = None
    openai_compatible_api_key: SecretStr | None = None
    openai_compatible_base_url: str | None = None
    ollama_base_url: str | None = None
    azure_openai_api_key: SecretStr | None = None
    azure_openai_endpoint: str | None = None
    azure_openai_api_version: str = "2024-10-21"
    aws_access_key_id: SecretStr | None = None
    aws_secret_access_key: SecretStr | None = None
    aws_session_token: SecretStr | None = None
    aws_region: str | None = None

    # Execution safety limits
    default_execution_timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_execution_timeout_seconds: int = Field(default=60, ge=1, le=300)
    max_allowed_total_tokens: int = Field(default=16_384, ge=1, le=128_000)
    max_input_chars: int = Field(default=32_000, ge=100, le=200_000)

    # Durable worker & retry configuration
    worker_id: str | None = Field(default=None, min_length=1, max_length=128)
    worker_queue_database_url: str | None = Field(default=None, min_length=1)
    worker_exec_database_url: str | None = Field(default=None, min_length=1)
    reaper_database_url: str | None = Field(default=None, min_length=1)
    worker_require_db_identity: bool = False
    worker_poll_interval_seconds: float = Field(default=1.0, gt=0.0, le=60.0)
    worker_max_concurrent_jobs: int = Field(default=4, ge=1, le=64)
    worker_max_concurrent_jobs_per_org: int = Field(default=2, ge=1, le=64)
    worker_lease_duration_seconds: int = Field(default=60, ge=5, le=3600)
    worker_heartbeat_interval_seconds: float = Field(default=15.0, gt=0.0, le=300.0)
    worker_shutdown_grace_seconds: float = Field(default=30.0, gt=0.0, le=300.0)
    job_retry_base_delay_seconds: float = Field(default=2.0, gt=0.0, le=300.0)
    job_retry_max_delay_seconds: float = Field(default=60.0, gt=1.0, le=3600.0)

    # Console login rate limiting (PostgreSQL-backed)
    console_login_max_attempts: int = Field(default=5, ge=1, le=100)
    console_login_window_seconds: int = Field(default=60, ge=5, le=3600)

    # API endpoint rate limiting (PostgreSQL-backed, AEGIS-SEC-02)
    rate_limit_agent_runs_max: int = Field(default=30, ge=1, le=10_000)
    rate_limit_agent_runs_window_seconds: int = Field(default=60, ge=1, le=86_400)
    rate_limit_evaluation_runs_max: int = Field(default=10, ge=1, le=10_000)
    rate_limit_evaluation_runs_window_seconds: int = Field(default=60, ge=1, le=86_400)
    rate_limit_jobs_max: int = Field(default=60, ge=1, le=10_000)
    rate_limit_jobs_window_seconds: int = Field(default=60, ge=1, le=86_400)
    rate_limit_change_password_max: int = Field(default=5, ge=1, le=100)
    rate_limit_change_password_window_seconds: int = Field(default=300, ge=5, le=86_400)

    @model_validator(mode="after")
    def validate_non_dev_database_url(self) -> Self:
        """Prevent staging/production deployments from using insecure defaults."""
        if self.environment in {"staging", "production"}:
            worker_mode = bool(
                self.worker_queue_database_url
                and self.worker_exec_database_url
                and self.reaper_database_url
            )
            if self.database_url == _DEFAULT_DEV_DATABASE_URL and not worker_mode:
                raise ValueError(
                    "DATABASE_URL must be explicitly configured for staging and "
                    "production environments."
                )
            if self.api_key is None or not self.api_key.get_secret_value().strip():
                raise ValueError(
                    "API_KEY must be explicitly configured for staging and "
                    "production environments."
                )
        if self.worker_heartbeat_interval_seconds >= self.worker_lease_duration_seconds:
            raise ValueError(
                "WORKER_HEARTBEAT_INTERVAL_SECONDS must be less than "
                "WORKER_LEASE_DURATION_SECONDS."
            )
        if self.job_retry_base_delay_seconds > self.job_retry_max_delay_seconds:
            raise ValueError(
                "JOB_RETRY_BASE_DELAY_SECONDS must be <= JOB_RETRY_MAX_DELAY_SECONDS."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
