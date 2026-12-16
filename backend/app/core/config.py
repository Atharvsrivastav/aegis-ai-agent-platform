"""Application settings loaded from environment variables."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, model_validator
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
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_connect_timeout: int = Field(default=5, ge=1, le=60)
    db_echo: bool = False

    @model_validator(mode="after")
    def validate_non_dev_database_url(self) -> Self:
        """Prevent staging/production deployments from using the default local dev DSN."""
        if (
            self.environment in {"staging", "production"}
            and self.database_url == _DEFAULT_DEV_DATABASE_URL
        ):
            raise ValueError(
                "DATABASE_URL must be explicitly configured for staging and "
                "production environments."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
