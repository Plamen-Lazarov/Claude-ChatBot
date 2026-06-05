"""Application configuration loaded from environment variables.

All secrets and environment-specific values are read here via pydantic-settings,
which loads a local .env file (gitignored) in development. Import the shared
``settings`` instance elsewhere rather than reading os.environ directly.
"""

import logging
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Strongly-typed application settings.

    Values come from environment variables (or a .env file). See .env.example
    for the full list and expected formats.
    """

    # Anthropic (Claude)
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-4-6"

    # Application
    app_env: str = "development"
    log_level: str = "info"

    # Database
    database_url: str = "sqlite:///./clinicbot.db"

    # Google Calendar (service account)
    google_service_account_file: str = "./service-account.json"

    # Owner notifications
    notification_channel: str = "email"  # "email" | "log"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: bool = True

    # Abuse protection (slowapi rate limit string, e.g. "30/hour")
    rate_limit: str = "30/hour"
    # GDPR data retention: days after the appointment before PII is scrubbed
    retention_days: int = 90

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance (read env once per process)."""
    return Settings()


def configure_logging() -> None:
    """Configure logging from LOG_LEVEL.

    ``basicConfig`` is a no-op if the root logger already has handlers (e.g.
    when running under uvicorn), so this mainly helps standalone runs/scripts.
    """
    level = getattr(logging, get_settings().log_level.upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
